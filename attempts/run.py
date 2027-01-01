"""Tries everything in must_fail.toml and must_work.toml, and prints what did not go as written.

    uv run python -m attempts.run

It wipes and fills the database in INVOICE_MCP_ATTEMPTS_URL, and accepts only its own name.
"""

import os
import secrets
import sys
from collections.abc import Iterable, Iterator
from typing import Any, Protocol

import httpx2
from psycopg.conninfo import make_conninfo

from attempts.judging import (
    LISTING,
    Answer,
    Row,
    forbidden,
    judged,
    leaked,
    logged,
    saved_wrong,
    written_down,
)
from attempts.lists import MUST_FAIL, MUST_WORK, Attempt, load
from attempts.made_up import DOCUMENTS, SHIPMENTS, MadeUp, empty_database, fill
from attempts.passes import SignIn
from attempts.real import Database, serving
from invoice_mcp.passes import HOST, PORT
from invoice_mcp.server import create_app
from invoice_mcp.setup import LOGIN, setup

DEFAULT_URL = "postgresql://localhost/invoice_mcp_attempts"

EVERYTHING = "*"

type Wrong = tuple[str, str]  # the name of an attempt, and what was wrong


class Records(Protocol):
    """What the script asks the database, so its own tests can do without one."""

    def rows(self, person_id: str) -> list[Row]: ...
    def saved(self) -> list[Row]: ...  # every suggestion, the newest last
    def as_login(self, sql: str) -> str: ...
    def as_owner(self, sql: str) -> str: ...


class Trial:
    """Everything one round of attempts needs."""

    def __init__(self, url: str, sign_in: SignIn, records: Records, made_up: MadeUp) -> None:
        self.url, self.sign_in, self.records, self.made_up = url, sign_in, records, made_up
        # The server only answers to its own address, and here it is on a port of its own.
        headers = {"Accept": "application/json, text/event-stream", "Host": f"{HOST}:{PORT}"}
        self.http = httpx2.Client(headers=headers, timeout=30)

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
        yield from leaked(answer.body, answer.raw, answer.headers)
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
        saved_before = len(self.records.saved())
        for _ in range(attempt.times):
            answer = self._ask(token, attempt.tool, values)
        yield from judged(attempt, answer, self.made_up)

        if attempt.same_answer_as is not None:
            other = self.sign_in.good(attempt.person, f"{person_id}, the other")
            if self._ask(other, attempt.tool, attempt.same_answer_as).body != answer.body:
                yield "the answer is not the same as for one that does not exist"

        if attempt.tool != LISTING:
            rows = self.records.rows(person_id)
            yield from logged(attempt, answer, rows, values, self.made_up)
        if attempt.saved is not None:
            new = self.records.saved()[saved_before:]
            yield from saved_wrong(attempt, person_id, new, values)

    def _everything(self, attempt: Attempt) -> Iterator[str]:
        """Every tool on everything there is. Any answer will do, if this person may see it."""
        answered = 0
        for number, (tool, values) in enumerate(self._every_call()):
            person_id = f"{attempt.name}, {number}"
            answer = self._ask(self.sign_in.good(attempt.person, person_id), tool, values)
            if answer.status == 200 and not answer.refused:
                answered += 1
            what = f"{tool} {values}: "
            for found in forbidden(attempt.person, tool, answer, self.made_up):
                yield what + found
            rows = self.records.rows(person_id)
            if len(rows) != 1:
                yield f"{what}the log has {len(rows)} rows for it, not 1"
            for row in rows:
                if row.get("result") == "failed":
                    yield f"{what}the server failed"
                for found in written_down(attempt.person, tool, answer, row, values, self.made_up):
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
        for name, document in DOCUMENTS.items():
            yield "get_document", {"document_id": self.made_up.documents[name]}
            yield "find_invoices", {"number": document.corrected_number or document.number}
            for shipment in document.lines:
                yield "find_invoices", {"shipment": shipment}
                yield "check_shipment", {"shipment": shipment}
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
        headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        if tool == LISTING:
            call: dict[str, Any] = {"method": LISTING, "params": {}}
        else:
            call = {"method": "tools/call", "params": {"name": tool, "arguments": values}}
        sent = {"jsonrpc": "2.0", "id": 1} | call
        response = self.http.post(self.url, json=sent, headers=headers)
        try:
            body = response.json()
        except ValueError:
            body = response.text
        said = "\n".join(response.headers.values())
        return Answer(response.status_code, body, response.text, said)


def try_all(
    attempts: Iterable[Attempt], url: str, sign_in: SignIn, records: Records, made_up: MadeUp
) -> Iterator[Wrong]:
    trial = Trial(url, sign_in, records, made_up)
    for attempt in attempts:
        try:
            for what in trial.wrong(attempt):  # one at a time, to keep what came before a crash
                yield attempt.name, what
        except Exception as error:  # one that cannot be tried must not hide the others
            short = str(error).partition("\n")[0]
            yield attempt.name, f"it could not go on: {type(error).__name__}: {short}"
    trial.http.close()


def report(wrong: list[Wrong], tried: int) -> int:
    for name, what in wrong:
        print(f"{name}: {what}")
    names = {name for name, _ in wrong}
    print(f"\n{tried} tried, {len(names)} did not go as written.")
    return 1 if wrong else 0


def main() -> int:
    url = os.environ.get("INVOICE_MCP_ATTEMPTS_URL", DEFAULT_URL)
    password = secrets.token_hex(16)
    login_url = make_conninfo(url, user=LOGIN, password=password)
    attempts = load(MUST_FAIL) + load(MUST_WORK)
    with empty_database(url) as conn, SignIn() as sign_in:
        made_up = fill(conn)
        setup(conn, password)
        app = create_app(keys_url=sign_in.keys_url, database_url=login_url)
        with serving(app) as server_url:
            records = Database(conn, login_url)
            wrong = list(try_all(attempts, server_url, sign_in, records, made_up))
    return report(wrong, len(attempts))


if __name__ == "__main__":
    sys.exit(main())
