"""The gate over HTTP, with small made-up tools under the names of the real ones."""

import contextlib
import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from typing import Any

import anyio
import httpx2
import pytest
from invoice_intake.store import Connection
from invoice_intake.store import Store as Invoices
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from psycopg.rows import dict_row
from starlette.testclient import TestClient

from invoice_mcp import gate
from invoice_mcp.gate import Gate, Limit, Refused, Why, current_call
from invoice_mcp.passes import ADDRESS
from invoice_mcp.people import Job, Person
from invoice_mcp.server import create_app
from invoice_mcp.store import connect
from tests.conftest import NOBODY_HOME, signed
from tests.test_server import HEADERS

ADA = Person("1b2c", "Ada Lind", Job.ACCOUNTS, None, "demo")
OLU: dict[str, Any] = {"sub": "olu", "name": "Olu Hart", "jobs": ["operations"]}
MINA = {"sub": "mina", "jobs": ["carrier-manager"], "carriers": ["harbour-line"]}
TOM = {"sub": "tom", "jobs": ["carrier-manager"], "carriers": ["tidewater"]}


def list_waiting() -> list[str]:
    """Slow, so that calls at the same time really overlap."""
    call = current_call()
    call.store.conn.execute("SELECT pg_sleep(0.02)")
    found = call.store.conn.execute("SELECT ref FROM assistant.shipments ORDER BY ref")
    refs = [ref for (ref,) in found]
    call.showed(rows=len(refs), documents=[7], invoices=[8, 9])
    return refs


def get_document(document_id: int) -> str:
    raise Refused(Why.NOT_FOUND, "There is no such invoice, or you may not see it.")


def find_invoices(number: str) -> str:
    raise LookupError(f"planted {number}")


def check_shipment(shipment: str) -> str:
    """What the login may not do, or an answer that forgets to say what it showed."""
    if shipment == "forgotten":
        return "planted"
    current_call().store.conn.execute("SELECT 'planted' FROM public.carriers")
    return "unreachable"


def summarise() -> dict[str, int]:
    current_call().showed(rows=0, documents=[], invoices=[])
    return "planted"  # type: ignore[return-value]


def suggest(why: str) -> str:
    current_call().store.conn.execute(
        """INSERT INTO assistant.suggestions (document_id, action, why, person_id, person_name)
           SELECT id, 'reject', %s, '1b2c', 'Ada Lind' FROM assistant.documents""",
        (why,),
    )
    if why == "crash":
        raise RuntimeError
    current_call().showed(rows=0, documents=[], invoices=[])
    return "saved"


MADE_UP = (list_waiting, get_document, find_invoices, check_shipment, summarise, suggest)


@pytest.fixture
def client(keys_url: str, login_url: str, owner: Connection) -> Iterator[TestClient]:
    invoices = Invoices(owner)
    for carrier, ref in (("harbour-line", "NF-10049"), ("tidewater", "NF-10060")):
        invoices.save_carrier(carrier, carrier, None, None)
        invoices.save_shipment(ref, carrier, Decimal(1), "GBP")
    owner.execute("""
        INSERT INTO originals VALUES ('x', '');
        INSERT INTO files (name, carrier_id, fingerprint) VALUES ('a.csv', 'tidewater', 'x');
        INSERT INTO documents (file_id, position, outcome, reasons, was_read)
            SELECT id, 1, 'needs_person', '[]', '{}' FROM files;
    """)
    app = create_app(keys_url=keys_url, database_url=login_url, tools=MADE_UP)
    with TestClient(app, base_url="http://127.0.0.1:8020") as client:
        yield client


def send(client: TestClient, params: Any, who: dict[str, Any], method: str = "tools/call") -> Any:
    sent = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    headers = HEADERS | {"Authorization": f"Bearer {signed(**who)}"}
    response = client.post("/mcp", json=sent, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["result"]


def call(client: TestClient, tool: str, who: dict[str, Any] | None = None, **values: Any) -> Any:
    return send(client, {"name": tool, "arguments": values}, who or {})


def refusal(result: Any) -> str:
    assert result["isError"] is True
    [content] = result["content"]
    assert "structuredContent" not in result
    return str(content["text"])


def log(owner: Connection) -> list[dict[str, Any]]:
    with owner.cursor(row_factory=dict_row) as cursor:
        return cursor.execute("SELECT * FROM invoice_mcp.log ORDER BY id").fetchall()


def outcomes(owner: Connection) -> list[tuple[str, str, str | None]]:
    return [(row["tool"], row["result"], row["why"]) for row in log(owner)]


def saved(owner: Connection) -> int:
    row = owner.execute("SELECT count(*) FROM assistant.suggestions").fetchone()
    assert row is not None
    return int(row[0])


def test_an_answer_and_its_row(client: TestClient, owner: Connection) -> None:
    result = call(client, "list_waiting", MINA)
    assert result["structuredContent"] == {"result": ["NF-10049"]}
    [row] = log(owner)
    assert 20 <= row.pop("took_ms") < 5000
    del row["id"], row["at"]
    assert row == {
        "person_id": "mina",
        "person_name": "Ada Lind",
        "job": "carrier-manager",
        "client": "demo",
        "tool": "list_waiting",
        "result": "answered",
        "why": None,
        "rows": 1,
        "documents": [7],
        "invoices": [8, 9],
    }


def test_a_tool_that_refuses(client: TestClient, owner: Connection) -> None:
    said = refusal(call(client, "get_document", document_id=3))
    assert said == "There is no such invoice, or you may not see it."
    assert outcomes(owner) == [("get_document", "refused", "not_found")]


def test_the_wrong_job_never_reaches_the_tool(client: TestClient, owner: Connection) -> None:
    refusal(call(client, "suggest", OLU, why="It looks fine."))
    assert saved(owner) == 0
    assert outcomes(owner) == [("suggest", "refused", "job")]


@pytest.mark.parametrize(
    ("params", "tool", "why"),
    [
        ({"name": "planted", "arguments": {}}, "unknown", "unknown_tool"),
        ({"arguments": {}}, "unknown", "input"),
        ({"name": ["planted"], "arguments": {}}, "unknown", "input"),
        ({"name": None}, "unknown", "input"),
        ({"name": "get_document", "arguments": "planted"}, "get_document", "input"),
        ({"name": "get_document", "arguments": ["planted"]}, "get_document", "input"),
        (
            {"name": "get_document", "arguments": {"document_id": "planted"}},
            "get_document",
            "input",
        ),
        ({"name": "get_document", "arguments": {}}, "get_document", "input"),
        ({"name": "get_document"}, "get_document", "input"),
        # The toolkit has a check of its own for these, and it must not come before the gate.
        ({"name": "list_waiting", "requestState": "planted"}, "list_waiting", "input"),
        ({"name": "list_waiting", "requestState": 7}, "list_waiting", "input"),
        ({"name": "list_waiting", "_meta": "planted"}, "list_waiting", "input"),
    ],
    ids=str,
)
def test_broken_calls_have_a_row_and_a_plain_message(
    client: TestClient, owner: Connection, params: Any, tool: str, why: str
) -> None:
    said = refusal(send(client, params, {}))
    for internal in ("planted", "Arguments", "pydantic", "http", "validation", "_"):
        assert internal not in said
    assert outcomes(owner) == [(tool, "refused", why)]
    assert "planted" not in str(log(owner))


@pytest.mark.parametrize(
    ("tool", "values"),
    [
        ("find_invoices", {"number": "7"}),
        ("check_shipment", {"shipment": "7"}),
        ("summarise", {}),
        ("check_shipment", {"shipment": "forgotten"}),
    ],
    ids=["a crash", "what Postgres refuses", "an answer of the wrong shape", "nothing reported"],
)
def test_a_call_that_fails_leaves_its_row(
    client: TestClient,
    owner: Connection,
    caplog: pytest.LogCaptureFixture,
    tool: str,
    values: dict[str, Any],
) -> None:
    assert refusal(call(client, tool, **values)) == gate.FAILED
    assert outcomes(owner) == [(tool, "failed", "error")]
    ours = [record.getMessage() for record in caplog.records if record.name == gate.__name__]
    assert len(ours) == 1 and "\n" not in ours[0]
    assert tool in ours[0] and "planted" not in caplog.text


def test_what_a_failed_call_did_is_taken_back(client: TestClient, owner: Connection) -> None:
    refusal(call(client, "suggest", why="crash"))
    assert saved(owner) == 0
    call(client, "suggest", why="Billed before.")
    assert saved(owner) == 1


def test_without_its_row_there_is_no_answer(client: TestClient, owner: Connection) -> None:
    owner.execute("REVOKE INSERT ON invoice_mcp.log FROM invoice_assistant")
    assert refusal(call(client, "suggest", why="Billed before.")) == gate.FAILED
    assert refusal(call(client, "list_waiting")) == gate.FAILED
    assert saved(owner) == 0


def test_with_postgres_down_there_is_a_plain_message(
    keys_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(keys_url=keys_url, database_url=NOBODY_HOME, tools=MADE_UP)
    with TestClient(app, base_url="http://127.0.0.1:8020") as client:
        assert refusal(call(client, "list_waiting")) == gate.FAILED
    assert "OperationalError" in caplog.text


def test_each_person_is_offered_their_own_tools(client: TestClient, owner: Connection) -> None:
    def offered(who: dict[str, Any]) -> set[str]:
        return {tool["name"] for tool in send(client, {}, who, "tools/list")["tools"]}

    everything = {tool.__name__ for tool in MADE_UP}
    assert offered({}) == everything
    assert offered(OLU) == offered(MINA) == everything - {"suggest"}
    assert log(owner) == []


def test_a_call_without_an_id_does_nothing(client: TestClient, owner: Connection) -> None:
    """In this protocol that is a message that wants no answer, and it must not run a tool."""
    message = {
        "jsonrpc": "2.0",
        "method": "tools/call",
        "params": {"name": "suggest", "arguments": {"why": "Billed before."}},
    }
    headers = HEADERS | {"Authorization": f"Bearer {signed()}"}
    client.post("/mcp", json=message, headers=headers)
    call(client, "list_waiting")  # by now the first one would have run
    assert saved(owner) == 0
    assert outcomes(owner) == [("list_waiting", "answered", None)]


# Speed


def test_call_61_is_refused_and_logged_once(client: TestClient, owner: Connection) -> None:
    started = time.monotonic()
    for _ in range(60):
        call(client, "get_document", document_id=1)
    print(f"60 calls took {time.monotonic() - started:.2f} s")
    assert time.monotonic() - started < 10
    for _ in range(3):
        assert "minute" in refusal(call(client, "list_waiting"))
    assert Counter(why for _, _, why in outcomes(owner)) == {"not_found": 60, "speed": 1}
    assert call(client, "list_waiting", MINA)["isError"] is False


def test_calls_that_the_job_refuses_count_too(client: TestClient, owner: Connection) -> None:
    for _ in range(62):
        call(client, "suggest", OLU, why="x")
    assert Counter(why for _, _, why in outcomes(owner)) == {"job": 60, "speed": 1}


def test_calls_at_the_same_time_are_all_counted(client: TestClient, owner: Connection) -> None:
    with ThreadPoolExecutor(20) as threads:
        list(threads.map(lambda _: call(client, "get_document", document_id=1), range(70)))
    assert Counter(why for _, _, why in outcomes(owner)) == {"not_found": 60, "speed": 1}


def test_suggestion_21_in_an_hour_is_refused(client: TestClient, owner: Connection) -> None:
    for _ in range(20):
        call(client, "suggest", why="Billed before.")
    assert "hour" in refusal(call(client, "suggest", why="Billed before."))
    assert saved(owner) == 20
    assert outcomes(owner)[-1] == ("suggest", "refused", "speed")
    assert call(client, "list_waiting")["isError"] is False


def test_a_limit_ends_when_the_time_is_over(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    monkeypatch.setattr(gate, "monotonic", lambda: now)
    limit = Limit(2, seconds=60)
    assert [limit.reached("ada") for _ in range(3)] == [False, False, True]
    assert not limit.reached("olu")
    now = 59.9
    assert limit.reached("ada")
    now = 60.0
    assert not limit.reached("ada")


# Two people at once


def test_people_at_the_same_time_only_get_their_own(client: TestClient, owner: Connection) -> None:
    people = [MINA, TOM] * 25
    with ThreadPoolExecutor(20) as threads:
        results = list(threads.map(lambda who: call(client, "list_waiting", who), people))
    seen = [(result["structuredContent"]["result"]) for result in results]
    assert seen == [["NF-10049"], ["NF-10060"]] * 25
    assert Counter(row["person_id"] for row in log(owner)) == {"mina": 25, "tom": 25}


async def test_someone_who_hangs_up_still_has_a_row(login_url: str, owner: Connection) -> None:
    async def slow() -> dict[str, Any]:
        await anyio.sleep(0.05)
        current_call().showed(rows=0, documents=[], invoices=[])
        return {}

    with anyio.move_on_after(0.01):
        await Gate(login_url).answer(ADA, "list_waiting", slow)
    assert outcomes(owner) == [("list_waiting", "answered", None)]


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Connection, int]]:
    """Every connection the gate opens, and how many were open just then."""
    opened: list[tuple[Connection, int]] = []

    def counted(url: str) -> Connection:
        conn = connect(url)
        opened.append((conn, 1 + sum(not earlier.closed for earlier, _ in opened)))
        return conn

    monkeypatch.setattr(gate, "connect", counted)
    return opened


@pytest.mark.parametrize("tool", ["list_waiting", "get_document", "find_invoices", "planted"])
async def test_a_crowd_does_not_use_up_the_connections(
    login_url: str, opened: list[tuple[Connection, int]], tool: str
) -> None:
    async def run() -> dict[str, Any]:
        await anyio.sleep(0.02)
        if tool == "get_document":
            raise Refused(Why.NOT_FOUND, "")
        if tool == "find_invoices":
            raise LookupError
        current_call().showed(rows=0, documents=[], invoices=[])
        return {}

    async def ask() -> None:
        with contextlib.suppress(Refused):
            await crowded.answer(ADA, tool, run)

    crowded = Gate(login_url)
    async with anyio.create_task_group() as crowd:
        for _ in range(50):
            crowd.start_soon(ask)
    assert len(opened) >= 50
    assert 1 < max(count for _, count in opened) <= 20
    assert all(conn.closed for conn, _ in opened)


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_the_client_of_the_toolkit_understands_it(
    keys_url: str, login_url: str, mode: Any
) -> None:
    """The gate writes some answers itself, and they look different in the two protocols."""
    app = create_app(keys_url=keys_url, database_url=login_url, tools=MADE_UP)
    headers = {"Authorization": f"Bearer {signed(**OLU)}", "Host": "127.0.0.1:8020"}
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(headers=headers, transport=httpx2.ASGITransport(app)) as http,
        Client(streamable_http_client(ADDRESS, http_client=http), mode=mode) as real,
    ):
        assert "suggest" not in {tool.name for tool in (await real.list_tools()).tools}
        assert (await real.call_tool("suggest", {"why": "x"})).is_error
        assert not (await real.call_tool("list_waiting", {})).is_error
        assert real.server_capabilities.tools is not None
        assert real.server_capabilities.prompts is None
        assert real.server_capabilities.resources is None


async def test_nobody_can_keep_a_stream_open(keys_url: str, login_url: str) -> None:
    app = create_app(keys_url=keys_url, database_url=login_url, tools=MADE_UP)
    headers = {"Authorization": f"Bearer {signed()}", "Host": "127.0.0.1:8020"}
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(headers=headers, transport=httpx2.ASGITransport(app)) as http,
        Client(streamable_http_client(ADDRESS, http_client=http), mode="auto") as real,
    ):
        with anyio.fail_after(5), pytest.raises(MCPError, match="does not do that"):
            async with real.listen(tools_list_changed=True):
                pass


@pytest.mark.parametrize("method", ["prompts/list", "resources/list", "resources/read", "planted"])
def test_what_we_do_not_need_is_refused(client: TestClient, method: str) -> None:
    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": {}}
    headers = HEADERS | {"Authorization": f"Bearer {signed()}"}
    answer = client.post("/mcp", json=message, headers=headers).json()
    assert answer["error"] == {"code": -32601, "message": "This server does not do that."}
