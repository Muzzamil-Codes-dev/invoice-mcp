import socket
import time
from threading import Thread
from typing import Any

import pytest
import uvicorn
from invoice_intake.store import Connection

from invoice_mcp import cli
from invoice_mcp.people import Job, Person
from invoice_mcp.server import create_app
from invoice_mcp.store import LogRow, Store, connect
from tests.conftest import NOBODY_HOME, PASSWORD, TEST_URL

METADATA = "/.well-known/oauth-protected-resource/mcp"


@pytest.fixture
def as_login(login_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INVOICE_MCP_DATABASE_URL", login_url)


def test_serve_listens_on_this_computer_only(
    as_login: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: dict[str, object] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: started.update(options))
    assert cli.main(["serve"]) == 0
    assert (started["host"], started["port"]) == ("127.0.0.1", 8020)
    assert "http://127.0.0.1:8020/mcp" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("asked", "written"),
    [
        ("/mcp", "/mcp"),
        ("/mcp?access_token=planted", "/mcp"),
        (METADATA, METADATA),
        ("/mcp%3Faccess_token=planted", "other"),
        ("/mcp/planted", "other"),
        ("/mcp;planted", "other"),
        ("/%0Aplanted", "other"),
        ("http://user:planted@127.0.0.1/mcp", None),
        ("http://user:planted@127.0.0.1/planted", None),
    ],
)
def test_a_pass_in_the_address_does_not_reach_the_output(
    as_login: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    asked: str,
    written: str | None,
) -> None:
    def ask_once(app: Any, **options: Any) -> None:
        options["port"] = 0
        server = uvicorn.Server(uvicorn.Config(app, **options))
        thread = Thread(target=server.run)
        thread.start()
        while not server.started and thread.is_alive():
            time.sleep(0.01)
        # By hand, because a client would tidy up some of these addresses.
        with socket.create_connection(server.servers[0].sockets[0].getsockname()[:2], 5) as sent:
            sent.sendall(f"GET {asked} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode())
            while sent.recv(1000):
                pass
        server.should_exit = True
        thread.join()

    monkeypatch.setattr(uvicorn, "run", ask_once)
    assert cli.main(["serve"]) == 0
    output = "".join(capsys.readouterr())
    assert "planted" not in output
    if written:
        assert f'"GET {written} HTTP/1.1" ' in output


def test_websockets_are_off(as_login: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Their lines in the output do not go through our filter, and nothing here uses them."""
    started: dict[str, object] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: started.update(options))
    cli.main(["serve"])
    assert started["ws"] == "none"


def test_serve_uses_the_address_it_is_given(
    as_login: None, login_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: dict[str, object] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: None)
    monkeypatch.setattr(cli, "create_app", lambda **options: given.update(options) or create_app())
    assert cli.main(["serve"]) == 0
    assert given == {"database_url": login_url}


@pytest.mark.parametrize(
    ("url", "said"),
    [
        (TEST_URL, "INVOICE_MCP_DATABASE_URL has to sign in as invoice_assistant"),
        (NOBODY_HOME, "Is Postgres running"),
        ("planted words", "INVOICE_MCP_DATABASE_URL is not a Postgres URL"),
    ],
    ids=["another login", "Postgres is off", "no address"],
)
def test_serve_does_not_start_with_the_wrong_address(
    login_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    url: str,
    said: str,
) -> None:
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: pytest.fail("it started"))
    monkeypatch.setenv("INVOICE_MCP_DATABASE_URL", url)
    assert cli.main(["serve"]) == 1
    problem = capsys.readouterr().err
    assert said in problem and "planted" not in problem
    assert len(problem.splitlines()) == 1


@pytest.fixture
def as_owner(owner: Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INVOICE_MCP_OWNER_URL", TEST_URL)
    monkeypatch.setenv("INVOICE_MCP_DB_PASSWORD", PASSWORD)


def test_setup_and_an_empty_log(as_owner: None, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["setup"]) == 0
    assert cli.main(["log"]) == 0
    output = "".join(capsys.readouterr())
    assert "Ready." in output and "Nothing yet." in output
    assert PASSWORD not in output


def test_the_log_is_a_plain_table(
    as_owner: None, login_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    ada = Person("1b2c", "Ada\x1b[31m\nLind", Job.ACCOUNTS, None, "demo")
    with connect(login_url) as conn:
        Store(conn).finish(LogRow(ada, "get_document", "answered", None, 1, [7, 12], [], 3))
        Store(conn).finish(LogRow(ada, "unknown", "refused", "unknown_tool", 0, [], [], 0))
    assert cli.main(["log"]) == 0
    names, newest, older = capsys.readouterr().out.splitlines()
    assert names.split()[:4] == ["id", "at", "person_id", "person_name"]
    assert "Ada?[31m?Lind" in newest and "unknown_tool" in newest
    assert "7, 12" in older and "None" not in older
    assert names.index("tool") == newest.index("unknown ") == older.index("get_document")


@pytest.mark.parametrize(
    ("command", "change", "said"),
    [
        ("setup", {"INVOICE_MCP_DB_PASSWORD": ""}, "INVOICE_MCP_DB_PASSWORD"),
        ("setup", {"INVOICE_MCP_OWNER_URL": "postgresql://127.0.0.1:9/x"}, "Is Postgres running"),
        ("log", {"INVOICE_MCP_OWNER_URL": "planted words"}, "INVOICE_MCP_OWNER_URL"),
        ("log", {}, "Run setup first"),
    ],
)
def test_problems_are_said_in_one_sentence(
    as_owner: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
    change: dict[str, str],
    said: str,
) -> None:
    for name, value in change.items():
        monkeypatch.setenv(name, value)
    assert cli.main([command]) == 1
    problem = capsys.readouterr().err
    assert said in problem and "planted" not in problem
    assert len(problem.splitlines()) == 1


def test_the_login_itself_may_not_run_setup_or_read_the_log(
    as_owner: None,
    login_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("INVOICE_MCP_OWNER_URL", login_url)
    for command in ("setup", "log"):
        assert cli.main([command]) == 1
        assert "owner" in capsys.readouterr().err


def test_setup_needs_the_tables_of_invoice_intake(
    as_owner: None, owner: Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    owner.execute("DROP SCHEMA assistant CASCADE")
    assert cli.main(["setup"]) == 1
    assert "invoice-intake setup-demo" in capsys.readouterr().err


def test_any_other_error_of_postgres_is_one_sentence_too(
    as_owner: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(conn: Connection, password: str) -> None:
        conn.execute("SELECT 'planted'::int")

    monkeypatch.setattr(cli, "setup", broken)
    assert cli.main(["setup"]) == 1
    assert capsys.readouterr().err == "Postgres refused it (InvalidTextRepresentation).\n"
