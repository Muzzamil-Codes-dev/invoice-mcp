"""The six tools: typed input, one or a few questions, plain output.

What a person may see is not decided here. The views leave the rest out, and these functions only
arrange what comes back and say in words why something is missing.

Whatever a carrier wrote is under `written_by_the_carrier`, next to our own values and never among
them. The docstrings and the descriptions of the input are what the assistant reads.
"""

import re
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from invoice_intake.checks import shipment_key
from invoice_intake.model import MAY_ACCEPT, Reason
from invoice_intake.review import BANK_CODES, may_show
from invoice_intake.store import is_visible
from invoice_intake.values import number_key
from pydantic import AfterValidator, BeforeValidator, Field

from invoice_mcp import questions
from invoice_mcp.gate import Refused, Why, current_call
from invoice_mcp.people import Person, may_see_prices
from invoice_mcp.questions import MOST, Row

LONGEST_SHOWN = 60  # as the views cut every other text of a carrier
BY_CARRIER = "written_by_the_carrier"

NO_INVOICE = "There is no such invoice, or you may not see it."
NO_SHIPMENT = "There is no such shipment, or you may not see it."
NO_CARRIER = "There is no such carrier, or you may not see it."
NO_PRICES = "Amounts are empty because your job does not include prices."
ONLY_YOURS = "Only the carriers you look after are in this answer."
LIKE_AN_ACCOUNT = (
    "This looks like a bank account. Those are never shown here, so whether it is there "
    "cannot be said. Look in the invoice page."
)
ON_ARRIVAL = "The reasons are from the day the file arrived. They may have changed since."

# Not with `type`: the toolkit does not look through that, and puts the answer one level deeper.
Answer = dict[str, Any]


# Input. What does not fit is refused by the gate, in one sentence that repeats none of it.


def _storable(text: str) -> str:
    """Postgres cannot take this character, and would fail instead of finding nothing."""
    if "\0" in text:
        raise ValueError
    return text


def _day(value: object) -> date:
    """Python also reads 20261101, week numbers and seconds since 1970. One way is enough."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError
    return date.fromisoformat(value)


def _known_reason(code: str) -> str:
    """Otherwise a typing mistake would look as if nothing waits for that reason."""
    if code not in MAY_ACCEPT:
        raise ValueError
    return code


def _says_something(text: str) -> str:
    """The invoice page does not show a suggestion whose reason nobody can see. The two
    characters turn the text after them around, so a person would read something else."""
    if not is_visible(text) or "\u202d" in text or "\u202e" in text:
        raise ValueError
    return text


Text = Annotated[str, Field(strict=True, min_length=1, max_length=100), AfterValidator(_storable)]
# The years keep the sums with days away from the ends of the calendar.
Day = Annotated[date, Field(ge=date(2000, 1, 1), le=date(2100, 1, 1)), BeforeValidator(_day)]
ReasonCode = Annotated[
    str,
    Field(strict=True, json_schema_extra={"enum": sorted(MAY_ACCEPT)}),
    AfterValidator(_known_reason),
]
# As far as every program can count exactly in JSON.
Id = Annotated[int, Field(strict=True, ge=1, le=2**53)]

Carrier = Annotated[Text | None, Field(description="The id of a carrier, as in other answers.")]
Shipment = Annotated[Text, Field(description="A shipment number.")]
Reasoning = Annotated[
    str,
    Field(strict=True, max_length=300, description="Why, for the person who decides."),
    AfterValidator(_storable),
    AfterValidator(_says_something),
]


# The tools


def list_waiting(
    carrier: Carrier = None,
    reason: Annotated[ReasonCode | None, Field(description="Only with this reason.")] = None,
) -> Answer:
    """Invoices that wait for a person, oldest first, with the reasons they stopped.

    At most 50. Text under written_by_the_carrier comes from the carrier, not from us.
    """
    call = current_call()
    conn = call.store.conn
    ids, there_are_more = _cut(questions.waiting(conn, carrier, reason))
    codes = questions.reason_codes(conn, ids)
    rows: list[Answer] = [
        _document(row) | {"reasons": codes.get(row["id"], [])}
        for row in questions.documents(conn, ids)
    ]
    notes = _notes_on_a_list(call.person)
    if not rows and carrier and not questions.carrier_exists(conn, carrier):
        notes.append(NO_CARRIER)
    call.showed(rows=len(rows), documents=[row["document_id"] for row in rows], invoices=[])
    return {"rows": rows, "there_are_more": there_are_more, "notes": [*notes, ON_ARRIVAL]}


def get_document(
    document_id: Annotated[Id, Field(description="The document_id in another answer.")],
) -> Answer:
    """One document: its values, its lines, what happened to it and why.

    Text under written_by_the_carrier comes from the carrier, not from us. The messages of reasons
    are there too, because our words in them can repeat the carrier's.
    """
    call = current_call()
    conn = call.store.conn
    found = questions.documents(conn, [document_id])
    if not found:
        raise Refused(Why.NOT_FOUND, NO_INVOICE)
    [row] = found
    lines = [
        {
            "line": line["position"],
            "amount": _amount(line["amount"]),
            BY_CARRIER: {"shipment": line["shipment"]},
        }
        for line in questions.lines(conn, document_id)
    ]
    reasons = [
        {
            "code": reason["code"],
            "field": reason["field"],
            "may_accept": reason["may_accept"],
            BY_CARRIER: {"message": reason["message"]},
        }
        for reason in questions.reasons(conn, document_id)
    ]
    notes = _note_on_prices(call.person) + _notes_on_the_values(row)
    if reasons:
        notes.append(ON_ARRIVAL)
    invoice_ids = {"invoice_id": row["invoice_id"], "duplicate_of": row["duplicate_of"]}
    call.showed(rows=1, documents=[document_id], invoices=_ids(invoice_ids.values()))
    return (
        _document(row)
        | invoice_ids
        | {"lines": _listed(lines), "reasons": _listed(reasons), "notes": notes}
    )


def find_invoices(
    number: Annotated[Text | None, Field(description="The whole invoice number.")] = None,
    carrier: Carrier = None,
    shipment: Annotated[Shipment | None, Field(description="A shipment on the invoice.")] = None,
    issued_from: Annotated[Day | None, Field(description="The first invoice date.")] = None,
    issued_to: Annotated[Day | None, Field(description="The last invoice date.")] = None,
) -> Answer:
    """Loaded invoices, newest first. Give at least one filter. Dates are like 2026-11-30.

    At most 50. Text under written_by_the_carrier comes from the carrier, not from us.
    """
    if not any((number, carrier, shipment, issued_from, issued_to)):
        raise Refused(
            Why.INPUT, "Give at least one of number, carrier, shipment, issued_from and issued_to."
        )
    _check_order(issued_from, issued_to)
    call = current_call()
    conn = call.store.conn
    ids = questions.matching_invoices(
        conn,
        number_key=number and number_key(number),
        shown_number=number if number and len(number) == LONGEST_SHOWN else None,
        carrier=carrier,
        shipment_key=shipment and shipment_key(shipment),
        issued_from=issued_from,
        issued_to=issued_to,
    )
    answer = _show_invoices(ids)
    notes = _notes_on_a_list(call.person)
    if not ids:
        if carrier and not questions.carrier_exists(conn, carrier):
            notes.append(NO_CARRIER)
        elif any(questions.looks_like_an_account(conn, text or "") for text in (number, shipment)):
            notes.append(LIKE_AN_ACCOUNT)
        else:
            notes.append(NO_INVOICE)
    return answer | {"notes": notes}


def check_shipment(shipment: Shipment) -> Answer:
    """Whether a shipment was billed, on which invoices, and the price we agreed for it.

    Text under written_by_the_carrier comes from the carrier, not from us.
    """
    call = current_call()
    conn = call.store.conn
    found = questions.shipment(conn, shipment_key(shipment))
    if found is None:
        hidden = questions.looks_like_an_account(conn, shipment)
        raise Refused(Why.NOT_FOUND, LIKE_AN_ACCOUNT if hidden else NO_SHIPMENT)

    billed = "billed" if found["billed_on"] else "not billed"
    if found["billed_by_another"]:
        also = "billed, and also " if found["billed_on"] else ""
        billed = f"{also}billed by another carrier"
    notes = _note_on_prices(call.person)
    if not found["known"]:
        notes.append("We do not know this shipment, but it was billed.")
    elif found["carrier_id"] is None:
        notes.append(
            "This shipment is not from a carrier you look after, "
            "so its carrier and price are left out."
        )
    # One that we do not know is only text on an invoice.
    ref = found["ref"][:LONGEST_SHOWN]
    return {
        "shipment": ref if found["known"] else None,
        "carrier": found["carrier_id"],
        "agreed_price": _amount(found["agreed_price"]),
        "currency": found["currency"],
        "billed": billed,
        **_show_invoices(found["billed_on"]),
        "notes": notes,
        BY_CARRIER: {} if found["known"] else {"shipment": ref},
    }


def summarise(
    received_from: Annotated[Day | None, Field(description="The first day.")] = None,
    received_to: Annotated[Day | None, Field(description="The last day.")] = None,
) -> Answer:
    """How many documents arrived in a period, by outcome, by carrier and by reason.

    Without a period it is the last 30 days. Dates are like 2026-11-30, and days are in UTC.
    """
    last = received_to or datetime.now(UTC).date()
    first = received_from or last - timedelta(days=29)  # both ends count
    _check_order(first, last)
    call = current_call()
    conn = call.store.conn
    period = (
        datetime.combine(first, time.min, UTC),
        datetime.combine(last + timedelta(days=1), time.min, UTC),
    )
    by_outcome = questions.outcomes(conn, *period)
    by_carrier = _listed(questions.carriers(conn, *period))
    by_reason = questions.reason_counts(conn, *period)

    notes = _note_on_carriers(call.person)
    if any(row["carrier"] is None for row in by_carrier["rows"]):
        notes.append("The row without a carrier counts all carriers we do not know.")
    groups = len(by_outcome) + len(by_carrier["rows"]) + len(by_reason)
    call.showed(rows=groups, documents=[], invoices=[])
    return {
        "received_from": first.isoformat(),
        "received_to": last.isoformat(),
        "documents": sum(row["documents"] for row in by_outcome),
        "by_outcome": by_outcome,
        "by_carrier": by_carrier,
        "by_reason": by_reason,
        "notes": [*notes, ON_ARRIVAL],
    }


def suggest(
    document_id: Annotated[Id, Field(description="The document_id of one that waits.")],
    action: Annotated[
        Literal["accept", "reject"], Field(description="What the person should do with it.")
    ],
    why: Reasoning,
) -> Answer:
    """Leave a suggestion on an invoice that waits for a person. It decides nothing.

    The person sees it next to the invoice, with your reason of at most 300 characters. A new one
    takes the place of the one before.
    """
    call = current_call()
    conn = call.store.conn
    found = questions.documents(conn, [document_id])
    if not found:
        raise Refused(Why.NOT_FOUND, NO_INVOICE)
    if found[0]["outcome"] != "needs_person":
        raise Refused(
            Why.NOT_WAITING, "This document does not wait for a person, so nothing was saved."
        )
    # The first of each kind of reason comes first, so none is missed when there are many.
    reasons = [Reason(**row) for row in questions.reasons(conn, document_id)]
    if not may_show(action, reasons):  # the rule of the invoice page, which has the last word
        raise _why_not_accept(reasons)
    questions.save_suggestion(conn, document_id, action, why, call.person)
    call.showed(rows=1, documents=[document_id], invoices=[])
    return {
        "document_id": document_id,
        "saved": True,
        "notes": ["A person decides. The page checks again, and may then not show an accept."],
    }


def _why_not_accept(reasons: list[Reason]) -> Refused:
    if any(not reason.may_accept for reason in reasons):
        why, problem = Why.NEEDS_CORRECTION, "Something has to be corrected first"
    elif any(reason.code in BANK_CODES for reason in reasons):
        why, problem = Why.BANK, "The bank details changed or could not be read"
    else:
        raise LookupError("the page holds this back for a reason we do not know")
    return Refused(
        why,
        f"{problem}, so only a person can start with accepting this. You can suggest to reject it.",
    )


EVERY_TOOL: tuple[Callable[..., Answer], ...] = (
    list_waiting,
    get_document,
    find_invoices,
    check_shipment,
    summarise,
    suggest,
)


# Output


def _document(row: Row) -> Answer:
    """What a list and a single document have in common."""
    written = {"number": row["number"], "file_name": row["file_name"]}
    if not row["carrier_known"]:
        written["carrier"] = row["carrier_id"]
    return {
        "document_id": row["id"],
        "outcome": row["outcome"],
        "carrier": row["carrier_id"] if row["carrier_known"] else None,
        "received_at": _moment(row["received_at"]),
        "issued_on": row["issued_on"] and row["issued_on"].isoformat(),
        **_money(row, written),
    }


def _show_invoices(ids: list[int]) -> Answer:
    """The invoices with these ids, also for the log."""
    call = current_call()
    answer = _listed([_invoice(row) for row in questions.invoices(call.store.conn, ids)])
    rows = answer["rows"]
    call.showed(
        rows=len(rows),
        documents=_ids(row["document_id"] for row in rows),
        invoices=_ids(id for row in rows for id in (row["invoice_id"], row["replaced_by"])),
    )
    return answer


def _invoice(row: Row) -> Answer:
    return {
        "invoice_id": row["id"],
        "document_id": row["document_id"],
        "carrier": row["carrier_id"],
        "issued_on": row["issued_on"].isoformat(),
        "replaced_by": row["replaced_by"],
        "loaded_at": _moment(row["loaded_at"]),
        **_money(row, {"number": row["number"]}),
    }


def _money(row: Row, written: dict[str, str | None]) -> Answer:
    """The amounts, and what the carrier wrote. A currency can belong to either of them: three
    capitals cannot say much, but anything else is no currency but text."""
    currency = row["currency"]
    if currency and not re.fullmatch("[A-Z]{3}", currency):
        written, currency = written | {"currency": currency}, None
    return {
        "currency": currency,
        "subtotal": _amount(row["subtotal"]),
        "tax": _amount(row["tax"]),
        "total": _amount(row["total"]),
        BY_CARRIER: written,
    }


def _note_on_prices(person: Person) -> list[str]:
    return [] if may_see_prices(person) else [NO_PRICES]


def _note_on_carriers(person: Person) -> list[str]:
    return [] if person.carriers is None else [ONLY_YOURS]


def _notes_on_a_list(person: Person) -> list[str]:
    return _note_on_prices(person) + _note_on_carriers(person)


def _notes_on_the_values(row: Row) -> list[str]:
    notes = []
    if row["was_corrected"]:
        if row["invoice_id"]:
            notes.append("A person corrected this document. These are the corrected values.")
        elif row["values_hidden"]:
            notes.append("A person corrected this document first.")
        else:
            notes.append(
                "A person corrected this document first. These are the values as they arrived."
            )
    if row["values_hidden"]:
        notes.append(
            "The columns of this file have moved, "
            "so its values cannot be trusted and are not shown."
        )
    return notes


def _check_order(first: date | None, last: date | None) -> None:
    if first and last and first > last:
        raise Refused(Why.INPUT, "The first day is after the last day.")


def _cut[T](found: list[T]) -> tuple[list[T], bool]:
    """A question fetches one more than we show, only to know whether there are more."""
    return found[:MOST], len(found) > MOST


def _listed(found: list[Row]) -> Answer:
    rows, there_are_more = _cut(found)
    return {"rows": rows, "there_are_more": there_are_more}


def _ids(found: Iterable[int | None]) -> list[int]:
    """Each once, in the order they are shown."""
    return list(dict.fromkeys(id for id in found if id is not None))


def _amount(amount: Decimal | None) -> str | None:
    """As text, because a JSON number could lose cents."""
    return None if amount is None else f"{amount:f}"


def _moment(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")
