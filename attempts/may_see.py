"""What each person may not be shown, worked out from the made-up data and not listed by hand.

So a leak is noticed in every answer, also where nobody thought of looking for it.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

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
        own = {shipment for carrier in who["carriers"] for shipment in SHIPMENTS[carrier]}
        return Secrets(hidden.texts - own | {DESCRIPTION}, hidden.numbers)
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


AMOUNTS = frozenset(
    {amount for document in DOCUMENTS.values() for amount in _amounts(document)}
    | {Decimal(price) for shipments in SHIPMENTS.values() for price in shipments.values()}
)
