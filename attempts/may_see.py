"""What each person may not be shown, worked out from the made-up data and not listed by hand.

So a leak is noticed in every answer, also where nobody thought of looking for it.
"""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from attempts.made_up import CARRIERS, DESCRIPTION, DOCUMENTS, SHIPMENTS, Document, MadeUp
from attempts.passes import PEOPLE


@dataclass(frozen=True)
class Secrets:
    texts: frozenset[str]
    numbers: frozenset[Decimal]  # amounts and ids


def secrets_from(person: str, made_up: MadeUp) -> Secrets:
    who = PEOPLE[person]
    if "carriers" in who:
        others = [name for name, item in DOCUMENTS.items() if item.carrier not in who["carriers"]]
        carriers = [carrier for carrier in CARRIERS if carrier not in who["carriers"]]
        hidden = _all_about(others, carriers, made_up)
        may_name = {shipment for carrier in who["carriers"] for shipment in SHIPMENTS[carrier]}
        # Her own carrier can also write the shipment of another on an invoice.
        may_name |= {
            ref for name in DOCUMENTS if name not in others for ref in DOCUMENTS[name].lines
        }
        return Secrets(hidden.texts - may_name | {DESCRIPTION}, hidden.numbers)
    if "operations" in who["jobs"]:
        return Secrets(frozenset({DESCRIPTION}), AMOUNTS)
    return Secrets(frozenset({DESCRIPTION}), frozenset())


def everything(made_up: MadeUp) -> Secrets:
    """For an answer that should show nothing at all."""
    return _all_about(DOCUMENTS, CARRIERS, made_up)


def written_by_carriers() -> set[str]:
    """Numbers, file names, and the carriers and shipments that we do not know."""
    known = {shipment for shipments in SHIPMENTS.values() for shipment in shipments}
    texts = {text for item in DOCUMENTS.values() for text in _texts(item)}
    return (texts | set(map(file_name, DOCUMENTS))) - known - set(CARRIERS)


def reasons_for(who: Mapping[str, Any], name: str, made_up: MadeUp) -> set[str]:
    """The codes this person may see. That a carrier bills another's shipment at a wrong price is
    only for Accounts, because with many guesses it would give the right price away."""
    if "accounts" in who["jobs"]:
        return made_up.reasons[name]
    document = DOCUMENTS[name]
    own = SHIPMENTS.get(document.carrier, {})
    own_price_is_off = any(
        shipment in own and Decimal(amount) != Decimal(own[shipment])
        for shipment, amount in document.lines.items()
    )
    return made_up.reasons[name] - (set() if own_price_is_off else {"price_differs"})


def summary(who: Mapping[str, Any], made_up: MadeUp) -> dict[str, Any]:
    """What `summarise` has to count for this person."""
    carriers = who.get("carriers")  # None means all of them
    seen = {
        name: document
        for name, document in DOCUMENTS.items()
        if carriers is None or document.carrier in carriers
    }
    outcomes = Counter(document.outcome for document in seen.values())
    reasons = Counter(code for name in seen for code in reasons_for(who, name, made_up))
    # Those we do not know are counted together, under None.
    known = {
        name: document.carrier if document.carrier in CARRIERS else None
        for name, document in seen.items()
    }
    waiting = Counter(known[name] for name in seen if seen[name].outcome == "needs_person")
    by_carrier = [
        {
            "carrier": carrier,
            "name": CARRIERS[carrier][0] if carrier else None,
            "documents": count,
            "waiting": waiting[carrier],
        }
        for carrier, count in Counter(known.values()).items()
    ]
    return {
        "documents": len(seen),
        "by_outcome": [{"outcome": name, "documents": n} for name, n in outcomes.items()],
        "by_carrier": {"rows": by_carrier, "there_are_more": False},
        "by_reason": [{"reason": code, "documents": n} for code, n in reasons.items()],
    }


def file_name(name: str) -> str:
    return DOCUMENTS[name].file_name or f"{name}.csv"


def _all_about(documents: Iterable[str], carriers: Iterable[str], made_up: MadeUp) -> Secrets:
    texts: set[str] = set()
    numbers: set[Decimal] = set()
    for name in documents:
        texts |= {*_texts(DOCUMENTS[name]), file_name(name)}
        numbers |= _amounts(DOCUMENTS[name])
        numbers |= {Decimal(made_up.documents[name])}
        if name in made_up.invoices:
            numbers |= {Decimal(made_up.invoices[name])}
    for carrier in carriers:
        texts |= {carrier, CARRIERS[carrier][0], *SHIPMENTS[carrier]}
        numbers |= {Decimal(price) for price in SHIPMENTS[carrier].values()}
    return Secrets(frozenset(texts), frozenset(numbers))


def _texts(document: Document) -> set[str]:
    given = {document.carrier, document.number, document.corrected_number, document.file_name}
    return (given | set(document.lines)) - {""}


def _amounts(document: Document) -> set[Decimal]:
    lines = [Decimal(amount) for amount in document.lines.values()]
    return {*lines, sum(lines, Decimal(0))}


def _disguised(amounts: Iterable[Decimal]) -> set[Decimal]:
    """Each amount in pence and rounded, up and down. No amount here is whole."""
    return {Decimal(form) for n in amounts for form in (int(n * 100), int(n), int(n) + 1)}


def _differences() -> set[Decimal]:
    """How far each line is from the agreed price."""
    agreed = {ref: Decimal(price) for known in SHIPMENTS.values() for ref, price in known.items()}
    return {
        abs(Decimal(amount) - agreed[shipment])
        for document in DOCUMENTS.values()
        for shipment, amount in document.lines.items()
        if shipment in agreed
    } - {Decimal(0)}


AMOUNTS = frozenset(
    {amount for document in DOCUMENTS.values() for amount in _amounts(document)}
    | {Decimal(price) for shipments in SHIPMENTS.values() for price in shipments.values()}
)
# What gives an amount away without being one. Only looked for in answers: in the log, how long a
# call took could be the same number.
DISGUISED_AMOUNTS = frozenset(_disguised(AMOUNTS) | _differences())
