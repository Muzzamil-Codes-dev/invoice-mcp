"""Who is asking, and what each job may do. The only place that says so."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from invoice_intake.store import is_readable

LONGEST_TEXT = 200  # a name, an id or a carrier in a pass


class Job(StrEnum):
    OPERATIONS = "operations"
    MANAGER = "carrier-manager"
    ACCOUNTS = "accounts"


LOOK = frozenset(
    {
        "list_waiting",
        "get_document",
        "find_invoices",
        "check_shipment",
        "summarise",
    }
)
MAY_USE = {
    Job.OPERATIONS: LOOK,
    Job.MANAGER: LOOK,
    Job.ACCOUNTS: LOOK | {"suggest"},
}
TOOLS = frozenset().union(*MAY_USE.values())


@dataclass(frozen=True)
class Person:
    id: str
    name: str
    job: Job
    carriers: frozenset[str] | None  # None means all
    client: str  # the program they used


def person_from(claims: Mapping[str, Any]) -> Person | None:
    """The person in a pass that was already checked, or None if it does not say clearly who."""
    who = [claims.get("sub"), claims.get("name"), claims.get("azp")]
    names = _texts(claims.get("jobs"))
    if not _texts(who) or not names:
        return None

    # Keycloak can add roles of its own, so what is not a job is left aside.
    jobs = [job for job in Job if job in names]
    if len(jobs) != 1:
        return None
    job = jobs[0]

    carriers = None
    if job is Job.MANAGER:
        carriers = _texts(claims.get("carriers"))
        if not carriers:
            return None
    return Person(claims["sub"], claims["name"], job, carriers, claims["azp"])


def allowed(person: Person, tool: str) -> bool:
    return tool in MAY_USE[person.job]


def may_see_prices(person: Person) -> bool:
    return person.job is not Job.OPERATIONS


def _texts(value: Any) -> frozenset[str] | None:
    """The texts in a list, or None if it is not a list or holds anything else."""
    if not isinstance(value, list) or not all(_is_text(item) for item in value):
        return None
    return frozenset(value)


def _is_text(value: Any) -> bool:
    """Something a person can read in the log and on the invoice page, and Postgres can keep."""
    # The character zero and half a character are what Postgres cannot keep.
    if not isinstance(value, str) or len(value) > LONGEST_TEXT:
        return False
    if "\0" in value or not is_readable(value):
        return False
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True
