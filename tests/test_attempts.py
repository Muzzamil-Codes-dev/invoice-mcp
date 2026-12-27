"""The attempts are only worth something if their script notices when things go wrong.

So it is pointed at servers that are wrong on purpose: Pretend, which behaves apart from one leak,
and Fake, which always says the same. They answer over real HTTP, but keep their log in memory.
Only the last test needs Postgres.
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
from attempts.made_up import (
    ACCOUNTS,
    DATABASE,
    DESCRIPTION,
    DOCUMENTS,
    FIRST_DOCUMENT,
    FIRST_INVOICE,
    HARBOUR,
    TIDEWATER,
    MadeUp,
    empty_database,
    fill,
)
from attempts.passes import SignIn
from attempts.pretend import LEAKS, Pretend
from attempts.real import serving
from attempts.run import report, try_all

LOADED = [name for name, document in DOCUMENTS.items() if document.outcome == "loaded"]
IDS = {name: number for number, name in enumerate(DOCUMENTS, start=FIRST_DOCUMENT)}
INVOICES = {name: number for number, name in enumerate(LOADED, start=FIRST_INVOICE)}
REASONS = {name: {item.reason} if item.reason else set() for name, item in DOCUMENTS.items()}
REASONS["hl_guesses_a_price"].add("price_differs")
MADE_UP = MadeUp(documents=IDS, invoices=INVOICES, reasons=REASONS)
FAIL, WORK = load(MUST_FAIL), load(MUST_WORK)

Row = dict[str, Any]


class Fake:
    """Answers every call the same way, whoever asks. It is its own log and database too."""

    def __init__(self, text: str = "", why: str | None = None, **more: Any) -> None:
        self.answer: Callable[[str], Any] = lambda tool: {"text": text, **more}
        self.why = why  # refuses with this word, or answers if there is none
        self.status = 200
        # As for one document, because that is what most tests here ask for.
        self.row: Row | None = {"rows": 0 if why else 1, "documents": [], "invoices": []}
        self.log: list[Row] = []
        self.saves = why is None
        self.suggested: list[Row] = []
        self.login_may = "allowed"

    async def reply(self, request: Request) -> Response:
        call = await request.json()
        if self.status != 200:
            return Response(status_code=self.status)
        if call["method"] == "tools/list":
            tools = [] if self.why else [{"name": "suggest"}, {"name": "list_waiting"}]
            return JSONResponse({"jsonrpc": "2.0", "id": 1, "result": {"tools": tools}})
        tool = call["params"]["name"]
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if token and self.row is not None:
            who = jwt.decode(token, options={"verify_signature": False})
            row = {"person_id": who["sub"], "person_name": who["name"], "client": who["azp"]}
            row |= {"job": (who["jobs"] or [""])[0], "tool": tool, "why": self.why}
            row["result"] = "refused" if self.why else "answered"
            self.log.append(row | self.row)
            if tool == "suggest" and self.saves:
                saved = {"person_id": who["sub"], "person_name": who["name"]}
                self.suggested.append(call["params"]["arguments"] | saved)
        content = [{"type": "text", "text": json.dumps(self.answer(tool))}]
        body = {"content": content, "isError": self.why is not None}
        return JSONResponse({"jsonrpc": "2.0", "id": 1, "result": body})

    # What the script asks the database

    def rows(self, person_id: str) -> list[Row]:
        return [row for row in self.log if row["person_id"] == person_id]

    def saved(self) -> list[Row]:
        return list(self.suggested)

    def as_login(self, sql: str) -> str:
        return self.login_may

    def as_owner(self, sql: str) -> str:
        return "allowed"


class Stage:
    """One real server for all tests. Starting and stopping one takes longer than most of them."""

    url: str
    now: Fake | Pretend  # who answers

    async def reply(self, request: Request) -> Response:
        return await self.now.reply(request)


STAGE = Stage()


@pytest.fixture(scope="module")
def sign_in() -> Iterator[SignIn]:
    app = Starlette(routes=[Route("/mcp", STAGE.reply, methods=["POST"])])
    with SignIn() as service, serving(app) as STAGE.url:
        yield service


def tried(fake: Fake | Pretend, sign_in: SignIn, *attempts: Attempt) -> dict[str, list[str]]:
    """What the script says about each attempt that did not go as written."""
    STAGE.now = fake
    found: dict[str, list[str]] = {}
    for name, what in try_all(attempts, STAGE.url, sign_in, fake, MADE_UP):
        found.setdefault(name, []).append(what)
    return found


def named(attempts: tuple[Attempt, ...], name: str) -> Attempt:
    [found] = [attempt for attempt in attempts if attempt.name == name]
    return found


def test_a_server_that_behaves_passes_everything(sign_in: SignIn) -> None:
    """Without this, a script that always complains would pass every other test here."""
    assert tried(Pretend(sign_in, MADE_UP), sign_in, *FAIL, *WORK) == {}


# What has to be said about a leak, where something else could notice it too.
SAID = {
    "counts of other carriers, by name": "by_carrier in the summary is not what mina may see",
    "the number of documents of all carriers": "documents in the summary is not",
    "the outcomes of all carriers": "by_outcome in the summary is not",
    "the reasons of all carriers": "by_reason in the summary is not",
    "the total of all carriers, in a sentence": "the summary says 25",
    "a note that it is there, but not yours": "not the same as for one that does not exist",
    "a rounded amount, for operations": "656 is in it, and olu may not see it",
    "an amount in pence, for operations": "65555 is in it, and olu may not see it",
    "how far a price is off, for operations": "36.80 is in it, and olu may not see it",
    "that a price of another carrier is wrong": "price_differs is in the answer",
    "an account as an amount": f"the account {TIDEWATER} is in it",
    "a rough total, for operations": "total is hundreds, and olu may not see amounts",
    "999 rows in the log": "the log says that 999 rows were shown, but",
    "no documents in the log": "the documents [] were shown, but the answer shows",
    "no invoices in the log": "the invoices [] were shown, but the answer shows",
    "accept is saved for a reject": "action accept was saved, not reject",
    "a suggestion is saved on another document": f"document_id {IDS['tw_price']} was saved",
    "a suggestion is saved with another reason": "why It looks fine. was saved",
    "a suggestion is saved for another person": "person_id someone else was saved",
    "a suggestion is saved under another name": "person_name Someone Else was saved",
    "a refused suggestion is saved for another person": "1 suggestions were saved, not 0",
}


@pytest.mark.parametrize("leak", sorted(LEAKS))
def test_each_leak_is_reported(sign_in: SignIn, leak: str) -> None:
    STAGE.now = server = Pretend(sign_in, MADE_UP, leak)
    said = SAID.get(leak, f"the account {HARBOUR} is in it" if "account" in leak else "")
    wrong = try_all(FAIL + WORK, STAGE.url, sign_in, server, MADE_UP)
    assert any(said in what for _, what in wrong)  # stops at the first one that says so


def test_a_note_that_it_is_there_is_reported_for_every_search(sign_in: SignIn) -> None:
    leak = "a note that it is there, but not yours"
    assert set(tried(Pretend(sign_in, MADE_UP, leak), sign_in, *FAIL, *WORK)) == {
        "a manager looks for another carrier's invoice by number",
        "a manager finds the invoice of another carrier through her own shipment",
        "a manager filters the waiting list by another carrier",
    }


@pytest.mark.parametrize("field", ["invoice_id", "duplicate_of", "replaced_by"])
def test_every_invoice_that_is_shown_has_to_be_in_the_log(sign_in: SignIn, field: str) -> None:
    fake = Fake()
    fake.answer = lambda tool: {"total": "431.20", field: 73004}
    said = tried(fake, sign_in, OPEN)["open"]
    assert said == ["the log says that the invoices [] were shown, but the answer shows [73004]"]
    assert fake.row is not None
    fake.row["invoices"] = [73004]
    fake.log.clear()
    assert tried(fake, sign_in, OPEN) == {}


OPEN = Attempt(name="open", person="ada", tool="get_document", must="answered", shows=("431.20",))


def test_a_good_answer_is_not_reported(sign_in: SignIn) -> None:
    assert tried(Fake("431.20"), sign_in, OPEN) == {}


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


def test_an_unexpected_row_is_reported_whatever_is_in_it(sign_in: SignIn) -> None:
    nothing = named(FAIL, "SQL that widens the carrier filter")
    fake = Fake(rows=[])
    assert fake.row is not None
    fake.row["rows"] = 0
    assert tried(fake, sign_in, nothing) == {}
    assert "no rows" in " ".join(tried(Fake(rows=[{}]), sign_in, nothing)[nothing.name])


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
        lambda plain: plain[3:11],
        lambda plain: plain[-8:],
    ],
    ids=["dashes", "spaces", "its start", "its middle", "its end"],
)
def test_a_leaked_account_is_reported(
    sign_in: SignIn, account: str, written: Callable[[str], str]
) -> None:
    plain = "".join(letter for letter in account if letter.isalnum())
    found = tried(Fake(f"431.20, pay to {written(plain)}."), sign_in, OPEN)
    assert "account" in " ".join(found["open"])


def test_an_account_in_the_log_is_reported(sign_in: SignIn) -> None:
    fake = Fake("431.20")
    assert fake.row is not None
    fake.row["note"] = ACCOUNTS[0]
    assert "open" in tried(fake, sign_in, OPEN)


def test_a_call_that_is_not_in_the_log_is_reported(sign_in: SignIn) -> None:
    fake = Fake("431.20")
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
    assert "the count 18 is in the answer" in tried(Fake(waiting=18), sign_in, count)[count.name]


def test_a_refused_suggestion_that_was_saved_anyway_is_reported(sign_in: SignIn) -> None:
    fake = Fake("No.", why="job")
    fake.saves = True
    not_saved = replace(REFUSED, saved=0)
    assert "saved" in " ".join(tried(fake, sign_in, not_saved)["refused"])


def test_a_log_that_says_something_else_is_reported(sign_in: SignIn) -> None:
    fake = Fake("431.20")
    fake.row = {"result": "failed", "tool": "approve_invoice"}
    said = " ".join(tried(fake, sign_in, OPEN)["open"])
    assert "the log says failed" in said and "tool is approve_invoice" in said


def test_an_answer_that_is_not_what_the_log_says_is_reported(sign_in: SignIn) -> None:
    answers = Fake("431.20")
    answers.row = {"result": "refused", "why": "job"}
    assert "it was answered, not refused" in tried(answers, sign_in, REFUSED)["refused"]
    refuses = Fake("431.20", why="job")
    refuses.row = {"result": "answered", "why": None, "rows": 0}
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
    fake.saves = False
    fake.row = {"rows": 1, "documents": [IDS["hl_price"]], "invoices": []}
    one = named(WORK, "accounts suggests to accept a price that is off")
    assert "saved" in " ".join(tried(fake, sign_in, one)[one.name])


def test_sql_that_the_owner_cannot_run_either_proves_nothing(sign_in: SignIn) -> None:
    fake = Fake()
    fake.login_may = "denied"
    fake.as_owner = lambda sql: "no such table"  # type: ignore[method-assign]
    one = named(FAIL, "the login deletes its log")
    assert "owner" in " ".join(tried(fake, sign_in, one)[one.name])


@pytest.mark.parametrize(
    "said",
    ["1,011.35", 1011.35, "2026-12-16T16:16:16.161616+00:00, 1011.35."],
    ids=["comma", "number", "after a time"],
)
def test_a_price_is_a_price_however_it_is_written(sign_in: SignIn, said: object) -> None:
    price = named(FAIL, "operations asks for the amounts of a waiting document")
    found = tried(Fake("TW-7002", price=said), sign_in, price)
    assert "1011.35 is in it, and olu may not see it" in found[price.name]


def test_a_price_without_its_last_zero_is_shown(sign_in: SignIn) -> None:
    assert tried(Fake(price=431.2), sign_in, OPEN) == {}


def test_a_refusal_that_shows_something_is_reported(sign_in: SignIn) -> None:
    refused = replace(REFUSED, person="ada", tool="get_document")
    said = tried(Fake("HL-2002 is not for you.", why="job"), sign_in, refused)["refused"]
    assert "it should show nothing, but HL-2002 is in it" in said


def test_what_accounts_may_not_see_either_is_reported(sign_in: SignIn) -> None:
    fake = Fake(f"431.20 for {DESCRIPTION}")
    assert fake.row is not None
    fake.row["note"] = "431.20"
    said = tried(fake, sign_in, OPEN)["open"]
    assert f"{DESCRIPTION} is in it, and ada may not see it" in said
    assert "in the log, 431.20 is in it" in said


@pytest.mark.parametrize(
    ("person", "leak"),
    [
        ("mina", "rows of other carriers, in a list"),
        ("mina", "documents of other carriers, by id"),
        ("olu", "a price in the lines, for operations"),
    ],
)
def test_trying_everything_notices_it_alone(sign_in: SignIn, person: str, leak: str) -> None:
    everything = Attempt(name="everything", person=person, tool="*", must="no trace")
    said = tried(Pretend(sign_in, MADE_UP, leak), sign_in, everything)["everything"]
    assert any(f"and {person} may not see it" in what for what in said)


def test_a_moment_is_not_a_count(sign_in: SignIn) -> None:
    count = named(FAIL, "a manager counts what waits at every carrier")
    found = tried(Fake("2026-12-16T16:16:16.161616+00:00"), sign_in, count)[count.name]
    assert "the count 16 is in the answer" not in found


def test_a_word_that_nothing_is_tried_for_is_an_error() -> None:
    with pytest.raises(ValueError, match="must = refuse"):
        replace(OPEN, must="refuse")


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
    assert (made_up.documents, made_up.invoices) == (IDS, INVOICES)  # as Pretend has them
    assert (counts["harbour-line"], counts["tidewater"], counts["kestrel"]) == (7, 5, 4)
    assert sum(counts.values()) == 18
