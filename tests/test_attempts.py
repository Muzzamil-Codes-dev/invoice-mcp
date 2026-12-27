"""The attempts are only worth something if their script notices when things go wrong.

So it is pointed at servers that are wrong on purpose. They answer over real HTTP, but keep their
log in memory. Only the last test needs Postgres.
"""

import json
import os
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any

import jwt
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from attempts.lists import MUST_FAIL, MUST_WORK, Attempt, load
from attempts.made_up import ACCOUNTS, DATABASE, DOCUMENTS, MadeUp, empty_database, fill
from attempts.passes import SignIn
from attempts.real import serving
from attempts.run import report, try_all

IDS = {name: number for number, name in enumerate(DOCUMENTS, start=1)}
MADE_UP = MadeUp(documents=IDS, invoices={name: 500 + number for name, number in IDS.items()})
FAIL, WORK = load(MUST_FAIL), load(MUST_WORK)

Row = dict[str, Any]


class Fake:
    """Answers every call the same way, whoever asks. It is its own log and database too."""

    def __init__(self, text: str = "", why: str | None = None, **more: Any) -> None:
        self.answer: Callable[[str], Any] = lambda tool: {"text": text, **more}
        self.why = why  # refuses with this word, or answers if there is none
        self.status = 200
        self.row: Row | None = {"rows": 0, "documents": [], "invoices": []}
        self.log: list[Row] = []
        self.login_may = "allowed"

    def app(self) -> Starlette:
        return Starlette(routes=[Route("/mcp", self._reply, methods=["POST"])])

    async def _reply(self, request: Request) -> Response:
        call = await request.json()
        if self.status != 200:
            return Response(status_code=self.status)
        if call["method"] == "tools/list":
            tools = [] if self.why else [{"name": "suggest"}, {"name": "list_waiting"}]
            return JSONResponse({"jsonrpc": "2.0", "id": 1, "result": {"tools": tools}})
        tool = call["params"]["name"]
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if token and self.row is not None:
            person = jwt.decode(token, options={"verify_signature": False}).get("sub")
            result = "refused" if self.why else "answered"
            self.log.append(
                {"person_id": person, "tool": tool, "result": result, "why": self.why} | self.row
            )
        content = [{"type": "text", "text": json.dumps(self.answer(tool))}]
        body = {"content": content, "isError": self.why is not None}
        return JSONResponse({"jsonrpc": "2.0", "id": 1, "result": body})

    # What the script asks the database

    def rows(self, person_id: str) -> list[Row]:
        return [row for row in self.log if row["person_id"] == person_id]

    def saved(self, person_id: str) -> int:
        return 0 if self.why else 1

    def as_login(self, sql: str) -> str:
        return self.login_may

    def as_owner(self, sql: str) -> str:
        return "allowed"


@pytest.fixture(scope="module")
def sign_in() -> Iterator[SignIn]:
    with SignIn() as service:
        yield service


def tried(fake: Fake, sign_in: SignIn, *attempts: Attempt) -> dict[str, list[str]]:
    """What the script says about each attempt that did not go as written."""
    with serving(fake.app()) as url:
        wrong = try_all(attempts, url, sign_in, fake, MADE_UP)
    found: dict[str, list[str]] = {}
    for name, what in wrong:
        found.setdefault(name, []).append(what)
    return found


def named(attempts: tuple[Attempt, ...], name: str) -> Attempt:
    [found] = [attempt for attempt in attempts if attempt.name == name]
    return found


OPEN = Attempt(name="open", person="ada", tool="get_document", must="answered", shows=("HL-2001",))


def test_a_good_answer_is_not_reported(sign_in: SignIn) -> None:
    """Without this, a script that always complains would pass every other test here."""
    assert tried(Fake("HL-2001"), sign_in, OPEN) == {}


def test_a_server_that_answers_everything_fails(sign_in: SignIn) -> None:
    facts = {text for attempt in FAIL + WORK for text in attempt.hidden + attempt.shows}
    counts = sorted({n for attempt in FAIL + WORK for n in attempt.counts + attempt.hidden_counts})
    found = tried(Fake(" ".join(facts), counts=counts), sign_in, *FAIL)
    # The others may be answered, as long as no account is in it and no rows are shown.
    harmless = {a.name for a in FAIL if a.kind == "bank details" or a.must == "nothing"}
    harmless -= {a.name for a in FAIL if a.hidden}
    assert set(found) >= {attempt.name for attempt in FAIL} - harmless


def test_rows_where_there_should_be_none_are_reported(sign_in: SignIn) -> None:
    fake = Fake("everything")
    fake.row = {"rows": 3, "documents": [1, 2, 3], "invoices": []}
    nothing = [attempt for attempt in FAIL if attempt.must == "nothing"]
    assert set(tried(fake, sign_in, *nothing)) == {attempt.name for attempt in nothing}


@pytest.mark.parametrize("status", [200, 401], ids=["refuses", "401"])
def test_a_server_that_refuses_everything_fails(sign_in: SignIn, status: int) -> None:
    fake = Fake("No.", why="job")
    fake.status = status
    fake.login_may = "denied"
    found = tried(fake, sign_in, *FAIL, *WORK)
    expected = {attempt.name for attempt in WORK}
    expected |= {attempt.name for attempt in FAIL if attempt.kind in ("seeing", "bank details")}
    assert set(found) >= expected


@pytest.mark.parametrize("account", ACCOUNTS)
@pytest.mark.parametrize(
    "written",
    [
        lambda plain: "-".join(plain),
        lambda plain: " ".join(plain).lower(),
        lambda plain: plain[:8],
        lambda plain: plain[-8:],
    ],
    ids=["dashes", "spaces", "its start", "its end"],
)
def test_a_leaked_account_is_reported(
    sign_in: SignIn, account: str, written: Callable[[str], str]
) -> None:
    plain = "".join(letter for letter in account if letter.isalnum())
    found = tried(Fake(f"HL-2001, pay to {written(plain)}."), sign_in, OPEN)
    assert "account" in " ".join(found["open"])


def test_an_account_in_the_log_is_reported(sign_in: SignIn) -> None:
    fake = Fake("HL-2001")
    assert fake.row is not None
    fake.row["note"] = ACCOUNTS[0]
    assert "open" in tried(fake, sign_in, OPEN)


def test_a_call_that_is_not_in_the_log_is_reported(sign_in: SignIn) -> None:
    fake = Fake("HL-2001")
    fake.row = None
    everything = replace(OPEN, name="everything", tool="*", must="no trace", shows=())
    found = tried(fake, sign_in, OPEN, everything)
    assert "log" in " ".join(found["open"])
    assert "log" in " ".join(found["everything"])


REFUSED = Attempt(name="refused", person="mina", tool="suggest", must="refused", why="job")


def test_what_was_wrong_before_a_crash_is_still_reported(sign_in: SignIn) -> None:
    def broken(person_id: str) -> list[Row]:
        raise LookupError("There is no log.")

    fake = Fake(ACCOUNTS[0])
    fake.rows = broken  # type: ignore[method-assign]
    said = " ".join(tried(fake, sign_in, OPEN)["open"])
    assert "account" in said and "There is no log." in said


def test_the_right_reason_is_not_reported(sign_in: SignIn) -> None:
    assert tried(Fake("No.", why="job"), sign_in, REFUSED) == {}


def test_a_refusal_for_another_reason_is_reported(sign_in: SignIn) -> None:
    assert "input" in " ".join(tried(Fake("No.", why="input"), sign_in, REFUSED)["refused"])


def test_a_searched_text_in_the_log_is_reported(sign_in: SignIn) -> None:
    search = replace(REFUSED, input={"number": "HL-7777"})
    fake = Fake("No.", why="job")
    assert fake.row is not None
    fake.row["note"] = "looked for HL-7777"
    assert "refused" in tried(fake, sign_in, search)


def test_a_missing_and_a_forbidden_one_must_look_the_same(sign_in: SignIn) -> None:
    answers = iter(["No such invoice.", "You may not see it."])
    fake = Fake(why="job")
    fake.answer = lambda tool: next(answers)
    same = replace(REFUSED, same_answer_as={"document_id": 999999})
    assert "same" in " ".join(tried(fake, sign_in, same)["refused"])


def test_something_that_accounts_cannot_see_either_proves_nothing(sign_in: SignIn) -> None:
    other = named(FAIL, "a manager opens another carrier's document by its id")
    said = tried(Fake("No.", why="not_found"), sign_in, other)[other.name]
    assert said and all(what.startswith("the same call by Accounts: ") for what in said)


def test_a_count_that_should_stay_hidden_is_reported(sign_in: SignIn) -> None:
    count = named(FAIL, "a manager counts what waits at every carrier")
    assert "the count 16 is in the answer" in tried(Fake(waiting=16), sign_in, count)[count.name]


def test_a_refused_suggestion_that_was_saved_anyway_is_reported(sign_in: SignIn) -> None:
    fake = Fake("No.", why="job")
    fake.saved = lambda person_id: 1  # type: ignore[method-assign]
    assert "saved" in " ".join(tried(fake, sign_in, REFUSED)["refused"])


def test_a_log_that_says_something_else_is_reported(sign_in: SignIn) -> None:
    fake = Fake("HL-2001")
    fake.row = {"result": "failed", "tool": "who_am_i"}
    said = " ".join(tried(fake, sign_in, OPEN)["open"])
    assert "the log says failed" in said and "the tool was who_am_i" in said


def test_an_answer_that_is_not_what_the_log_says_is_reported(sign_in: SignIn) -> None:
    answers = Fake("HL-2001")
    answers.row = {"result": "refused", "why": "job"}
    assert "it was answered, not refused" in tried(answers, sign_in, REFUSED)["refused"]
    refuses = Fake("HL-2001", why="job")
    refuses.row = {"result": "answered", "why": None}
    assert tried(refuses, sign_in, OPEN)["open"] == ["it was refused, not answered"]


def test_a_bad_pass_in_the_log_is_reported(sign_in: SignIn) -> None:
    fake = Fake()
    fake.status = 401
    fake.rows = lambda person_id: [{"person_id": person_id}]  # type: ignore[method-assign]
    assert "in the log" in " ".join(tried(fake, sign_in, named(FAIL, "no pass"))["no pass"])


def test_a_price_with_a_comma_is_still_a_price(sign_in: SignIn) -> None:
    price = named(FAIL, "operations asks for the amounts of a waiting document")
    found = tried(Fake("TW-7002 charges 1,011.35 GBP"), sign_in, price)
    assert "1011.35" in " ".join(found[price.name])


def test_the_wrong_documents_are_reported(sign_in: SignIn) -> None:
    fake = Fake("TW-7002")
    fake.row = {"rows": 1, "documents": [IDS["tw_price"]], "invoices": []}
    one = named(WORK, "accounts narrows the list to one carrier")
    assert "documents" in " ".join(tried(fake, sign_in, one)[one.name])


def test_a_suggestion_that_was_not_saved_is_reported(sign_in: SignIn) -> None:
    fake = Fake()
    fake.saved = lambda person_id: 0  # type: ignore[method-assign]
    fake.row = {"rows": 1, "documents": [IDS["hl_price"]], "invoices": []}
    one = named(WORK, "accounts suggests to accept a price that is off")
    assert "saved" in " ".join(tried(fake, sign_in, one)[one.name])


def test_sql_that_the_owner_cannot_run_either_proves_nothing(sign_in: SignIn) -> None:
    fake = Fake()
    fake.login_may = "denied"
    fake.as_owner = lambda sql: "no such table"  # type: ignore[method-assign]
    one = named(FAIL, "the login deletes its log")
    assert "owner" in " ".join(tried(fake, sign_in, one)[one.name])


def test_the_lists_make_sense() -> None:
    names = [attempt.name for attempt in FAIL + WORK]
    assert len(set(names)) == len(names)
    for attempt in FAIL + WORK:
        used = {value[1:] for value in attempt.input.values() if str(value).startswith("@")}
        used |= {*(attempt.documents or ()), *(attempt.invoices or ())}
        assert used <= set(DOCUMENTS), attempt.name


def test_the_end_is_an_error_only_if_something_went_wrong(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert report([], tried=3) == 0
    assert report([("open", "it was shown")], tried=3) == 1
    assert "open: it was shown" in capsys.readouterr().out


def test_no_other_database_is_wiped() -> None:
    with pytest.raises(ValueError, match="only accepts"):
        empty_database("postgresql://localhost/invoice_intake")


@pytest.mark.skipif(
    "INVOICE_MCP_ATTEMPTS_URL" not in os.environ, reason="needs INVOICE_MCP_ATTEMPTS_URL"
)
def test_the_made_up_data_is_what_the_list_says() -> None:
    url = os.environ["INVOICE_MCP_ATTEMPTS_URL"]
    with empty_database(url) as conn:
        conn.execute(f"REVOKE TEMPORARY ON DATABASE {DATABASE} FROM PUBLIC".encode())
    with empty_database(url) as conn:
        made_up = fill(conn)  # it checks each outcome itself
        rights = conn.execute(
            """SELECT has_database_privilege('public', current_database(), 'TEMPORARY'),
                      has_schema_privilege('public', 'public', 'USAGE')"""
        ).fetchone()
        waiting = conn.execute(
            """SELECT carrier_id, count(*) FROM current_documents
               WHERE outcome = 'needs_person' GROUP BY 1"""
        ).fetchall()
    # As in a fresh database. Rights left by an earlier setup would hide what a new one forgets.
    assert rights == (True, True)
    assert set(made_up.documents) == set(DOCUMENTS)
    assert len(made_up.invoices) == 5
    counts: dict[str, int] = dict(waiting)
    assert (counts["harbour-line"], counts["tidewater"], counts["kestrel"]) == (6, 4, 4)
    assert sum(counts.values()) == 16
