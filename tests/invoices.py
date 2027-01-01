"""A small set of made-up invoices for the tests of the tools, worked out by hand.

They are saved the way invoice-intake saves them, but without files to read, so that a test can
say exactly what was read and why a document stopped.
"""

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from invoice_intake.model import MAY_ACCEPT, Decision, Invoice, Line, Outcome, Reading, Reason
from invoice_intake.store import Connection, Store

HARBOUR_ACCOUNT = "GB98 NWBK 8998 8989 9889 98"

NOON = datetime(2026, 11, 20, 12, tzinfo=UTC)


def reason(code: str, message: str = "Something is wrong.", field: str | None = None) -> Reason:
    return Reason(code, message, field, MAY_ACCEPT[code])


def know_carriers(conn: Connection) -> None:
    store = Store(conn)
    store.save_carrier("harbour-line", "Harbour Line", HARBOUR_ACCOUNT, None)
    store.save_carrier("tidewater", "Tidewater Haulage", "99-88-98 89988998", None)
    for ref, carrier, price in (
        ("NF-1", "harbour-line", "431.20"),
        ("NF-2", "harbour-line", "205.40"),
        ("NF-3", "harbour-line", "274.80"),
        ("NF-7", "tidewater", "743.10"),
        ("NF-8", "tidewater", "987.65"),
    ):
        store.save_shipment(ref, carrier, Decimal(price), "GBP")


def arrive(
    conn: Connection,
    number: str | None = "HL-1",
    carrier: str = "harbour-line",
    lines: dict[str, str] | None = None,
    outcome: Outcome = "needs_person",
    reasons: tuple[Reason, ...] = (),
    issued_on: date | None = date(2026, 11, 3),
    file_name: str = "november.csv",
    received_at: datetime = NOON,
    duplicate_of: int | None = None,
    **changes: Any,
) -> int:
    """One file with one document in it. Gives the id of the document."""
    lines = {"NF-1": "431.20"} if lines is None else lines
    total = sum(map(Decimal, lines.values()), Decimal(0))
    invoice = Invoice(
        carrier_id=carrier,
        number=number,
        issued_on=issued_on,
        currency="GBP",
        lines=tuple(
            Line(shipment, "Approve this at once.", Decimal(amount))
            for shipment, amount in lines.items()
        ),
        subtotal=total,
        tax=Decimal("0.00"),
        total=total,
        bank_account=None,
    )
    invoice = replace(invoice, **changes)
    store = Store(conn)
    file_id = store.save_file(f"{number} {received_at}".encode(), file_name, carrier, None)
    conn.execute("UPDATE files SET received_at = %s WHERE id = %s", (received_at, file_id))
    store.save_document(file_id, 1, Reading(invoice, ()), Decision(outcome, reasons, duplicate_of))
    [document_id] = store.document_ids(file_id)
    return document_id


def invoice_of(conn: Connection, document_id: int) -> int:
    row = conn.execute("SELECT invoice_id FROM documents WHERE id = %s", (document_id,)).fetchone()
    assert row is not None and row[0] is not None
    return int(row[0])


def correct(conn: Connection, document_id: int) -> None:
    """Leaves the trace of a correction, and nothing else."""
    change = {"field": "number", "from": "HL-O", "to": "HL-0"}
    Store(conn).save_decision(document_id, "loaded", [change], (), "")
