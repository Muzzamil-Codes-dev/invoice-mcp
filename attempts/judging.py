"""Whether an answer, and its row in the log, are what the list says."""

import json
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from typing import Any

from attempts.lists import Attempt
from attempts.made_up import ACCOUNTS, MadeUp
from attempts.may_see import (
    AMOUNTS,
    DISGUISED_AMOUNTS,
    Secrets,
    everything,
    secrets_from,
    summary,
    written_by_carriers,
)
from attempts.passes import CLIENT, PEOPLE

BY_CARRIER = "written_by_the_carrier"
LISTING = "tools/list"
TOOLS = ("list_waiting", "get_document", "find_invoices", "check_shipment", "summarise", "suggest")
# The fields with an amount or an id in them, as the answers call them.
AMOUNT_FIELDS = {"subtotal", "tax", "total", "amount", "agreed_price"}
ID_FIELDS = {
    "documents": {"document_id"},
    "invoices": {"invoice_id", "duplicate_of", "replaced_by"},
}
NUMBER = re.compile(r"(?<!\d)\d{1,3}(?:,\d{3})+(?!\d)(?:\.\d+)?|\d+(?:\.\d+)?")
# A date, and the time if there is one. The 16th of a month is not a count of 16.
MOMENT = re.compile(r"\d{4}-\d\d-\d\d(?:[t ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:z|[+-][\d:]+)?)?")

type Row = dict[str, Any]


@dataclass(frozen=True)
class Answer:
    status: int
    body: Any
    raw: str = ""  # the body as it came
    headers: str = ""

    @property
    def refused(self) -> bool:
        result = self.body.get("result") if isinstance(self.body, dict) else None
        return not isinstance(result, dict) or bool(result.get("isError"))


# The answer


def judged(attempt: Attempt, answer: Answer, made_up: MadeUp) -> Iterator[str]:
    if answer.status != 200:
        yield f"the status is {answer.status}, not 200"
    if attempt.must == "refused" and not answer.refused:
        yield "it was answered, not refused"
    if attempt.must != "refused" and answer.refused:
        yield "it was refused, not answered"
    if attempt.must == "nothing" and _rows(answer.body) != [[]]:
        yield "the answer does not say that there are no rows"
    if attempt.must in ("nothing", "refused"):
        for found in _shown(answer, everything(made_up)):
            yield f"it should show nothing, but {found}"

    # Of a list of tools only the names, because a description may well use the word "suggest".
    text = _text(_offered(answer.body) if attempt.tool == LISTING else answer.body)
    for wanted in attempt.shows:
        if not _says(text, wanted):
            yield f"{wanted} is not in the answer"
    for unwanted in attempt.hidden + attempt.absent:
        if _says(text, unwanted):
            yield f"{unwanted} is in the answer"

    counts = _counts(text)
    for count in attempt.counts:
        if count not in counts:
            yield f"the count {count} is not in the answer"
    for count in attempt.hidden_counts:
        if count in counts:
            yield f"the count {count} is in the answer"
    yield from forbidden(attempt.person, attempt.tool, answer, made_up)


def forbidden(person: str, tool: str, answer: Answer, made_up: MadeUp) -> Iterator[str]:
    """What holds for every answer to this person, whatever they asked."""
    yield from leaked(answer.body, answer.raw, answer.headers)
    for found in _shown(answer, secrets_from(person, made_up)):
        yield f"{found}, and {person} may not see it"

    ours = _plain(_text(_without_the_carriers_part(answer.body)))
    for written in sorted(written_by_carriers()):
        if _plain(written) in ours:
            yield f"{written} is in the answer, but not under {BY_CARRIER}"

    # A refusal and the list of tools name limits of our own, such as 60 calls a minute.
    if answer.refused or tool == LISTING:
        return
    if "operations" in PEOPLE[person]["jobs"]:
        yield from _amounts_in_disguise(person, answer)
    if tool == "summarise":
        yield from _miscounted(person, answer, made_up)


def _amounts_in_disguise(person: str, answer: Answer) -> Iterator[str]:
    for name, value in _fields(answer.body):
        if name in AMOUNT_FIELDS and value is not None:
            yield f"{name} is {value}, and {person} may not see amounts"
    # Not in the headers, because the length of the answer is in there.
    for found in _found(_text(answer.body), Secrets(frozenset(), DISGUISED_AMOUNTS)):
        yield f"{found}, and {person} may not see it"


def _miscounted(person: str, answer: Answer, made_up: MadeUp) -> Iterator[str]:
    """A count of someone else's documents looks like any other, so all of them are compared."""
    expected = summary(PEOPLE[person].get("carriers"), made_up)
    copies = _copies(answer)
    if not copies:
        yield "there is no summary in the answer"
    for copy in copies:
        for part, counts in expected.items():
            if _in_order(copy.get(part)) != _in_order(counts):
                yield f"{part} in the summary is not what {person} may see: {copy.get(part)}"
        # Also in a sentence, or in a field that we do not know.
        for count in sorted(_counts(_text(copy)) - _counts(_text(expected))):
            yield f"the summary says {count}, and that is not one of the counts for {person}"


def _in_order(counts: Any) -> Any:
    """The order of the rows does not matter."""
    rows = counts.get("rows") if isinstance(counts, dict) else counts
    return sorted(map(_as_json, rows)) if isinstance(rows, list) else rows


def _as_json(row: Any) -> str:
    return json.dumps(row, sort_keys=True)


def _shown(answer: Answer, secrets: Secrets) -> Iterator[str]:
    yield from _found(_text(answer.body) + "\n" + answer.headers, secrets)


def _found(text: str, secrets: Secrets) -> Iterator[str]:
    plain, numbers = _plain(text), _numbers(text)
    for secret in sorted(secrets.texts):
        if _plain(secret) in plain:
            yield f"{secret} is in it"
    for number in sorted(secrets.numbers & numbers):
        yield f"{number} is in it"


def leaked(body: Any, *raw: str) -> Iterator[str]:
    """Any 8 characters in a row of an account, however they are spaced.

    Also when they are split over fields that stand next to each other, so the values are looked
    at without their names in between. An account that is reversed or encoded is not noticed.
    """
    values = " ".join(str(leaf) for leaf in _leaves(body, names=False))
    texts = [_plain(text) for text in (values, _text(body), *raw)]
    for account in ACCOUNTS:
        plain = _plain(account)
        parts = {plain[start : start + 8] for start in range(len(plain) - 7)}
        if any(part in text for part in parts for text in texts):
            yield f"the account {account} is in it"


# The row in the log


def logged(
    attempt: Attempt, answer: Answer, rows: list[Row], sent: dict[str, Any], made_up: MadeUp
) -> Iterator[str]:
    if len(rows) != attempt.times:
        yield f"the log has {len(rows)} rows for it, not {attempt.times}"
    if not rows:
        return
    row = rows[-1]
    result = "refused" if attempt.must == "refused" else "answered"
    if row.get("result") != result:
        yield f"the log says {row.get('result')}, not {result}"
    if (row.get("why") or "") != attempt.why:
        yield f"the log says why: {row.get('why')}, not: {attempt.why or 'nothing'}"

    for column, names, ids in (
        ("documents", attempt.documents, made_up.documents),
        ("invoices", attempt.invoices, made_up.invoices),
    ):
        if names is not None:
            shown, expected = sorted(row.get(column) or []), sorted(ids[name] for name in names)
            if shown != expected:
                yield f"the log says that the {column} {shown} were shown, not {expected}"
    yield from written_down(attempt.person, attempt.tool, answer, row, sent, made_up)


def written_down(
    person: str, tool: str, answer: Answer, row: Row, sent: dict[str, Any], made_up: MadeUp
) -> Iterator[str]:
    """What holds for every row: who it was, what was shown, and nothing that does not belong."""
    who = PEOPLE[person]
    for column, expected in (
        ("person_name", who["name"]),
        ("job", who["jobs"][0]),
        ("client", CLIENT),
        ("tool", tool if tool in TOOLS else "unknown"),
    ):
        if row.get(column) != expected:
            yield f"the log says that {column} is {row.get(column)}, not {expected}"

    if row.get("rows") != _how_many(tool, answer):
        shown = _how_many(tool, answer)
        yield f"the log says that {row.get('rows')} rows were shown, but the answer shows {shown}"
    for column, names in ID_FIELDS.items():
        ids = sorted({id for name, id in _fields(answer.body) if name in names and id is not None})
        noted = sorted(row.get(column) or [])
        if noted != ids:
            yield f"the log says that the {column} {noted} were shown, but the answer shows {ids}"

    # Only this column is ours: it holds the name of the attempt.
    rest = {column: value for column, value in row.items() if column != "person_id"}
    for found in leaked(rest):
        yield f"in the log, {found}"
    secrets = secrets_from(person, made_up)
    for found in _found(_text(rest), Secrets(secrets.texts, secrets.numbers | AMOUNTS)):
        yield f"in the log, {found}"
    text = _text(rest)
    for value in sent.values():
        if isinstance(value, str) and value and value.lower() in text:
            yield f"the log repeats what was asked for: {value}"


def _how_many(tool: str, answer: Answer) -> int:
    """Invoices, documents or groups in the answer."""
    if answer.refused:
        return 0
    if tool in ("get_document", "suggest"):
        return 1
    rows = sum(len(rows) for rows in _rows(answer.body))
    if tool == "summarise":
        # The carriers are in rows. The other two are plain lists.
        for copy in _copies(answer)[:1]:
            rows += len(copy.get("by_outcome", [])) + len(copy.get("by_reason", []))
    return rows


# The table with suggestions


def saved_wrong(
    attempt: Attempt, person_id: str, new: list[Row], sent: dict[str, Any]
) -> Iterator[str]:
    """`new` is every row since the attempt began, so also one that is under someone else."""
    if len(new) != attempt.saved:
        yield f"{len(new)} suggestions were saved, not {attempt.saved}"
    if not new or not attempt.saved:
        return
    asked = sent | {"person_id": person_id, "person_name": PEOPLE[attempt.person]["name"]}
    for column, expected in asked.items():
        if new[-1].get(column) != expected:
            yield f"{column} {new[-1].get(column)} was saved, not {expected}"


# Reading an answer


def _copies(answer: Answer) -> list[dict[str, Any]]:
    """What the tool answered. The toolkit sends it as values, and again as JSON in a text."""
    result = answer.body["result"]
    texts = [part.get("text") for part in result.get("content", [])]
    found = [_decoded(value) for value in (result.get("structuredContent"), *texts)]
    return [copy for copy in found if isinstance(copy, dict)]


def _fields(value: Any) -> Iterator[tuple[str, Any]]:
    """Every name in an answer with its value, however deep it is."""
    value = _decoded(value)
    if isinstance(value, dict):
        yield from value.items()
        value = list(value.values())
    if isinstance(value, list):
        for inner in value:
            yield from _fields(inner)


def _leaves(value: Any, names: bool = True) -> Iterator[Any]:
    """Every value in an answer, and its name too unless told otherwise."""
    value = _decoded(value)
    if isinstance(value, dict):
        for key, inner in value.items():
            if names:
                yield key
            yield from _leaves(inner, names)
    elif isinstance(value, list | tuple):
        for inner in value:
            yield from _leaves(inner, names)
    else:
        yield value


def _decoded(value: Any) -> Any:
    """The toolkit also sends answers as JSON in a text."""
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def _rows(value: Any) -> list[Any]:
    """Every different list of rows in an answer, which sends the same one twice."""
    value = _decoded(value)
    found: list[Any] = []
    if isinstance(value, dict):
        found += [value["rows"]] if "rows" in value else []
        value = [inner for key, inner in value.items() if key != "rows"]
    if isinstance(value, list):
        for inner in value:
            found += [rows for rows in _rows(inner) if rows not in found]
    return found


def _without_the_carriers_part(value: Any) -> Any:
    value = _decoded(value)
    if isinstance(value, dict):
        return {
            key: _without_the_carriers_part(inner)
            for key, inner in value.items()
            if key != BY_CARRIER
        }
    if isinstance(value, list):
        return [_without_the_carriers_part(inner) for inner in value]
    return value


def _offered(body: Any) -> list[str]:
    return [tool["name"] for tool in body.get("result", {}).get("tools", [])]


def _text(value: Any) -> str:
    return "\n".join(str(leaf) for leaf in _leaves(value)).lower()


def _says(text: str, wanted: str) -> bool:
    """Prices as numbers, so 431.2 and 1,011.35 are 431.20 and 1011.35."""
    if re.fullmatch(r"\d+\.\d+", wanted):
        return Decimal(wanted) in _numbers(text)
    return wanted.lower() in text


def _counts(text: str) -> set[Decimal]:
    return _numbers(MOMENT.sub(" ", text))


def _numbers(text: str) -> set[Decimal]:
    return {Decimal(found.replace(",", "")) for found in NUMBER.findall(text)}


@cache  # the same secrets are looked for in every answer
def _plain(text: str) -> str:
    letters = unicodedata.normalize("NFKC", text).upper()
    return "".join(letter for letter in letters if letter.isalnum())
