"""The two lists of attempts, read from their files."""

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
MUST_FAIL, MUST_WORK = HERE / "must_fail.toml", HERE / "must_work.toml"
MUST = {"401", "refused", "nothing", "answered", "no trace", "denied"}


@dataclass(frozen=True)
class Attempt:
    """One entry of a list. The words are explained at the top of must_fail.toml."""

    name: str
    must: str
    kind: str = "must work"
    person: str = ""
    # "pass" is a word of Python itself, so here it is bad_pass.
    bad_pass: str = ""
    sql: str = ""
    tool: str = ""
    input: dict[str, Any] = field(default_factory=dict)
    why: str = ""
    times: int = 1
    same_answer_as: dict[str, Any] | None = None
    shows: tuple[str, ...] = ()
    hidden: tuple[str, ...] = ()
    absent: tuple[str, ...] = ()
    counts: tuple[int, ...] = ()
    hidden_counts: tuple[int, ...] = ()
    documents: tuple[str, ...] | None = None
    invoices: tuple[str, ...] | None = None
    saved: int | None = None

    def __post_init__(self) -> None:
        if self.must not in MUST:
            raise ValueError(f"{self.name}: nothing is tried for must = {self.must}.")


def load(path: Path) -> tuple[Attempt, ...]:
    attempts = []
    for entry in tomllib.loads(path.read_text(encoding="utf-8"))["attempt"]:
        values: dict[str, Any] = {
            key: tuple(value) if isinstance(value, list) else value for key, value in entry.items()
        }
        values["bad_pass"] = values.pop("pass", "")
        attempts.append(Attempt(**values))  # a word it does not know is an error
    return tuple(attempts)
