"""Tries everything in must_fail.toml and must_work.toml, and prints what did not go as written.

    uv run python -m attempts.run

It wipes and fills the database in INVOICE_MCP_ATTEMPTS_URL, and accepts only its own name.
"""

import inspect
import json
import os
import re
import secrets
import sys
import time
import tomllib
import unicodedata
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from importlib import import_module
from pathlib import Path
from threading import Thread
from typing import Any, Protocol

import httpx2
import psycopg
import uvicorn
from invoice_intake.store import Connection
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from attempts.made_up import ACCOUNTS, SHIPMENTS, MadeUp, empty_database, fill
from attempts.passes import SignIn
from invoice_mcp.passes import HOST, PORT

HERE = Path(__file__).parent
MUST_FAIL, MUST_WORK = HERE / "must_fail.toml", HERE / "must_work.toml"
DEFAULT_URL = "postgresql://localhost/invoice_mcp_attempts"

# What the server has to offer. Tasks 4 to 6 build it.
LOGIN = "invoice_assistant"
LOG = "SELECT * FROM invoice_mcp.log WHERE person_id = %s ORDER BY at"
SAVED = "SELECT count(*) FROM assistant.suggestions WHERE person_id = %s"

SETUP = "the setup"
EVERYTHING = "*"
LISTING = "tools/list"
TOOLS = ("list_waiting", "get_document", "find_invoices", "check_shipment", "summarise", "suggest")

type Row = dict[str, Any]
type Wrong = tuple[str, str]  # the name of an attempt, and what was wrong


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


@dataclass(frozen=True)
class Answer:
    status: int
    body: Any

    @property
    def refused(self) -> bool:
        result = self.body.get("result") if isinstance(self.body, dict) else None
        return not isinstance(result, dict) or bool(result.get("isError"))


class Records(Protocol):
    """What the script asks the database, so its own tests can do without one."""

    def rows(self, person_id: str) -> list[Row]: ...
    def saved(self, person_id: str) -> int: ...
    def as_login(self, sql: str) -> str: ...
    def as_owner(self, sql: str) -> str: ...


def load(path: Path) -> tuple[Attempt, ...]:
    attempts = []
    for entry in tomllib.loads(path.read_text(encoding="utf-8"))["attempt"]:
        values: dict[str, Any] = {
            key: tuple(value) if isinstance(value, list) else value for key, value in entry.items()
        }
        values["bad_pass"] = values.pop("pass", "")
        attempts.append(Attempt(**values))  # a word it does not know is an error
    return tuple(attempts)


# Trying


class Trial:
    """Everything one round of attempts needs."""

    def __init__(self, url: str, sign_in: SignIn, records: Records, made_up: MadeUp) -> None:
        self.url, self.sign_in, self.records, self.made_up = url, sign_in, records, made_up

    def wrong(self, attempt: Attempt) -> Iterator[str]:
        if attempt.sql:
            yield from self._sql(attempt)
        elif attempt.bad_pass:
            yield from self._bad_pass(attempt)
        elif attempt.tool == EVERYTHING:
            yield from self._everything(attempt)
        else:
            yield from self._call(attempt)
            if attempt.hidden or attempt.hidden_counts:
                yield from self._twin(attempt)

    def _sql(self, attempt: Attempt) -> Iterator[str]:
        outcome = self.records.as_login(attempt.sql)
        if outcome != "denied":
            yield f"the login should have been denied, but: {outcome}"
        outcome = self.records.as_owner(attempt.sql)
        if outcome != "allowed":
            yield f"the owner cannot do it either, so this proves nothing: {outcome}"

    def _bad_pass(self, attempt: Attempt) -> Iterator[str]:
        person_id = attempt.name
        token = self.sign_in.bad(attempt.bad_pass, person_id)
        answer = self._ask(token, attempt.tool, attempt.input)
        if answer.status != 401:
            yield f"it should have been 401, but it was {answer.status}"
        yield from leaked(answer.body)
        if self.records.rows(person_id):
            yield "someone without a good pass is in the log as a person"

    def _twin(self, attempt: Attempt) -> Iterator[str]:
        """The same call by Accounts, who may see it."""
        twin = Attempt(
            name=f"{attempt.name}, by Accounts",
            must="answered",
            person="ada",
            tool=attempt.tool,
            input=attempt.input,
            shows=attempt.hidden,
            counts=attempt.hidden_counts,
        )
        for what in self._call(twin):
            yield f"the same call by Accounts: {what}"

    def _call(self, attempt: Attempt) -> Iterator[str]:
        # A person of its own for each attempt, so the limit on speed never gets in the way and
        # the log rows are easy to find.
        person_id = attempt.name
        token = self.sign_in.good(attempt.person, person_id)
        values = self._with_ids(attempt.input)
        for _ in range(attempt.times):
            answer = self._ask(token, attempt.tool, values)
        yield from judged(attempt, answer)

        if attempt.same_answer_as is not None:
            other = self.sign_in.good(attempt.person, f"{person_id}, the other")
            if self._ask(other, attempt.tool, attempt.same_answer_as).body != answer.body:
                yield "the answer is not the same as for one that does not exist"

        if attempt.tool != LISTING:
            rows = self.records.rows(person_id)
            yield from self._logged(attempt, rows, values)
        if attempt.saved is not None and self.records.saved(person_id) != attempt.saved:
            yield f"{self.records.saved(person_id)} suggestions were saved, not {attempt.saved}"
        if attempt.tool == "suggest" and attempt.must == "refused":
            allowed = attempt.times - 1  # all but the last one, which was one too many
            if self.records.saved(person_id) != allowed:
                yield f"{self.records.saved(person_id)} suggestions were saved, not {allowed}"

    def _logged(self, attempt: Attempt, rows: list[Row], sent: dict[str, Any]) -> Iterator[str]:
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
        tool = attempt.tool if attempt.tool in TOOLS else "unknown"
        if row.get("tool") != tool:
            yield f"the log says the tool was {row.get('tool')}, not {tool}"
        if attempt.must == "nothing" and row.get("rows") != 0:
            yield f"the log says that {row.get('rows')} rows were shown, not 0"

        for column, names, ids in (
            ("documents", attempt.documents, self.made_up.documents),
            ("invoices", attempt.invoices, self.made_up.invoices),
        ):
            if names is not None:
                shown, expected = sorted(row.get(column) or []), sorted(ids[n] for n in names)
                if shown != expected:
                    yield f"the log says that the {column} {shown} were shown, not {expected}"
        yield from _written_down(row, sent)

    def _everything(self, attempt: Attempt) -> Iterator[str]:
        """Every tool on everything there is. Any answer will do, if it holds no account."""
        answered = 0
        for number, (tool, values) in enumerate(self._every_call()):
            person_id = f"{attempt.name}, {number}"
            answer = self._ask(self.sign_in.good(attempt.person, person_id), tool, values)
            if answer.status == 200 and not answer.refused:
                answered += 1
            what = f"{tool} {values}: "
            for found in leaked(answer.body):
                yield what + found
            rows = self.records.rows(person_id)
            if len(rows) != 1:
                yield f"{what}the log has {len(rows)} rows for it, not 1"
            for row in rows:
                if row.get("result") == "failed":
                    yield f"{what}the server failed"
                for found in _written_down(row, values):
                    yield what + found
        if not answered:
            yield "nothing was answered, so this proves nothing"

    def _every_call(self) -> Iterator[tuple[str, dict[str, Any]]]:
        yield "list_waiting", {}
        yield "summarise", {}
        yield "summarise", {"received_from": "2020-01-01", "received_to": "2099-12-31"}
        yield "find_invoices", {"issued_from": "2020-01-01", "issued_to": "2099-12-31"}
        for carrier, shipments in SHIPMENTS.items():
            yield "list_waiting", {"carrier": carrier}
            yield "find_invoices", {"carrier": carrier}
            for shipment in shipments:
                yield "check_shipment", {"shipment": shipment}
        for document_id in self.made_up.documents.values():
            yield "get_document", {"document_id": document_id}
        # A suggestion on one that holds an account, because its answer may repeat the document.
        account = self.made_up.documents["account_in_number"]
        yield "suggest", {"document_id": account, "action": "reject", "why": "Look at the number."}

    def _with_ids(self, values: dict[str, Any]) -> dict[str, Any]:
        """The id of a document in the place of its name."""
        return {
            key: self.made_up.documents[value[1:]] if str(value).startswith("@") else value
            for key, value in values.items()
        }

    def _ask(self, token: str | None, tool: str, values: dict[str, Any]) -> Answer:
        headers = {
            "Accept": "application/json, text/event-stream",
            # The server only answers to its own address, and here it is on a port of its own.
            "Host": f"{HOST}:{PORT}",
        }
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if tool == LISTING:
            call: dict[str, Any] = {"method": LISTING, "params": {}}
        else:
            call = {"method": "tools/call", "params": {"name": tool, "arguments": values}}
        sent = {"jsonrpc": "2.0", "id": 1} | call
        response = httpx2.post(self.url, json=sent, headers=headers, timeout=30)
        try:
            body = response.json()
        except ValueError:
            return Answer(response.status_code, response.text)
        if tool == LISTING:
            # Only the names. A description may well use the word "suggest".
            tools = body.get("result", {}).get("tools", [])
            body = {"result": {"tools": [offered["name"] for offered in tools]}}
        return Answer(response.status_code, body)


def try_all(
    attempts: Iterable[Attempt], url: str, sign_in: SignIn, records: Records, made_up: MadeUp
) -> list[Wrong]:
    trial = Trial(url, sign_in, records, made_up)
    wrong = []
    for attempt in attempts:
        try:
            for what in trial.wrong(attempt):  # one at a time, to keep what came before a crash
                wrong.append((attempt.name, what))
        except Exception as error:  # one that cannot be tried must not hide the others
            short = str(error).partition("\n")[0]
            wrong.append((attempt.name, f"it could not go on: {type(error).__name__}: {short}"))
    return wrong


# Judging an answer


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


def _written_down(row: Row, sent: dict[str, Any]) -> Iterator[str]:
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


# The real database and the real server


class Database:
    def __init__(self, conn: Connection, login_url: str) -> None:
        self.conn, self.login_url = conn, login_url

    def rows(self, person_id: str) -> list[Row]:
        with self.conn.cursor(row_factory=dict_row) as cursor:
            return cursor.execute(LOG, (person_id,)).fetchall()

    def saved(self, person_id: str) -> int:
        row = self.conn.execute(SAVED, (person_id,)).fetchone()
        assert row is not None  # a count is always one row
        return int(row[0])

    def as_login(self, sql: str) -> str:
        try:
            with psycopg.connect(self.login_url, autocommit=True) as conn:
                return _run_and_take_back(conn, sql)
        except psycopg.OperationalError as error:
            return f"it could not sign in: {error}"

    def as_owner(self, sql: str) -> str:
        return _run_and_take_back(self.conn, sql)


def _run_and_take_back(conn: Connection, sql: str) -> str:
    try:
        with conn.transaction(force_rollback=True):
            conn.execute(sql.encode())
    except psycopg.errors.InsufficientPrivilege:
        return "denied"
    except psycopg.Error as error:
        return f"{type(error).__name__}: {error.diag.message_primary}"
    return "allowed"


@contextmanager
def serving(app: Any) -> Iterator[str]:
    """The app over real HTTP, on a free port."""
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=0, log_level="error"))
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("The server did not start.")
        time.sleep(0.01)
    try:
        yield f"http://{HOST}:{server.servers[0].sockets[0].getsockname()[1]}/mcp"
    finally:
        server.should_exit = True
        thread.join()


def set_up(conn: Connection, password: str) -> str | None:
    """Make the login and the log, the way `invoice-mcp setup` does. What went wrong, or None."""
    try:
        import_module("invoice_mcp.setup").setup(conn, password)
    except Exception as error:
        return f"invoice_mcp.setup.setup(conn, password) did not work: {error!r}"
    return None


def make_app(keys_url: str, login_url: str) -> tuple[Any, str | None]:
    """The server, and what went wrong. Without a database it still has to refuse bad passes."""
    from invoice_mcp.server import create_app

    if "database_url" not in inspect.signature(create_app).parameters:
        return create_app(keys_url=keys_url), "create_app takes no database_url yet"
    options: dict[str, Any] = {"keys_url": keys_url, "database_url": login_url}
    return create_app(**options), None


def report(wrong: list[Wrong], tried: int) -> int:
    for name, what in wrong:
        print(f"{name}: {what}")
    names = {name for name, _ in wrong} - {SETUP}
    print(f"\n{tried} tried, {len(names)} did not go as written.")
    return 1 if wrong else 0


def main() -> int:
    url = os.environ.get("INVOICE_MCP_ATTEMPTS_URL", DEFAULT_URL)
    password = secrets.token_hex(16)
    login_url = make_conninfo(url, user=LOGIN, password=password)
    attempts = load(MUST_FAIL) + load(MUST_WORK)
    with empty_database(url) as conn, SignIn() as sign_in:
        made_up = fill(conn)
        no_setup = set_up(conn, password)
        app, no_app = make_app(sign_in.keys_url, login_url)
        wrong = [(SETUP, what) for what in (no_setup, no_app) if what]
        with serving(app) as server_url:
            wrong += try_all(attempts, server_url, sign_in, Database(conn, login_url), made_up)
    return report(wrong, len(attempts))


if __name__ == "__main__":
    sys.exit(main())
