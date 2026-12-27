"""Whether an answer, and its row in the log, are what the list says."""

import json
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from attempts.lists import Attempt
from attempts.made_up import ACCOUNTS

type Row = dict[str, Any]


@dataclass(frozen=True)
class Answer:
    status: int
    body: Any

    @property
    def refused(self) -> bool:
        result = self.body.get("result") if isinstance(self.body, dict) else None
        return not isinstance(result, dict) or bool(result.get("isError"))


def judged(attempt: Attempt, answer: Answer) -> Iterator[str]:
    if answer.status != 200:
        yield f"the status is {answer.status}, not 200"
    if attempt.must == "refused" and not answer.refused:
        yield "it was answered, not refused"
    if attempt.must != "refused" and answer.refused:
        yield "it was refused, not answered"

    text = _readable(answer.body)
    for wanted in attempt.shows:
        if _readable(wanted) not in text:
            yield f"{wanted} is not in the answer"
    for unwanted in attempt.hidden + attempt.absent:
        if _readable(unwanted) in text:
            yield f"{unwanted} is in the answer"

    numbers = {leaf for leaf in _leaves(answer.body) if type(leaf) is int}
    for count in attempt.counts:
        if count not in numbers:
            yield f"the count {count} is not in the answer"
    for count in attempt.hidden_counts:
        if count in numbers:
            yield f"the count {count} is in the answer"
    yield from leaked(answer.body)


def leaked(body: Any) -> Iterator[str]:
    """Accounts, however they are spaced, and also when only the start or the end is left."""
    text = _plain(" ".join(str(leaf) for leaf in _leaves(body)))
    for account in ACCOUNTS:
        plain = _plain(account)
        if any(part in text for part in (plain, plain[:8], plain[-8:])):
            yield f"the account {account} is in it"


def written_down(row: Row, sent: dict[str, Any]) -> Iterator[str]:
    """The log must hold no account, and nothing that someone typed."""
    ours = ("person_id", "person_name")  # holds the name of the attempt
    rest = {key: value for key, value in row.items() if key not in ours}
    for found in leaked(rest):
        yield f"in the log, {found}"
    text = " ".join(str(value) for value in rest.values())
    for value in sent.values():
        if isinstance(value, str) and value in text:
            yield f"the log repeats what was asked for: {value}"


def _leaves(value: Any) -> Iterator[Any]:
    """Every name and value in an answer. The toolkit also sends answers as JSON in a text."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from _leaves(inner)
    elif isinstance(value, list | tuple):
        for inner in value:
            yield from _leaves(inner)
    elif isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            yield from _leaves(json.loads(value))
        except ValueError:
            yield value
    else:
        yield value


def _readable(value: Any) -> str:
    """Small letters, and 1,011.35 as 1011.35."""
    text = "\n".join(str(leaf) for leaf in _leaves(value)).lower()
    return re.sub(r"(?<=\d),(?=\d{3})", "", text)


def _plain(text: str) -> str:
    letters = unicodedata.normalize("NFKC", text).upper()
    return "".join(letter for letter in letters if letter.isalnum())
