from collections.abc import Iterator
from typing import Any

import pytest
from httpx2 import Response
from starlette.testclient import TestClient

from invoice_mcp.passes import ADDRESS, ISSUER
from invoice_mcp.people import TOOLS
from invoice_mcp.server import create_app
from invoice_mcp.tools import ONLY_YOURS
from tests.conftest import signed

SIGN_IN_INFORMATION = "http://127.0.0.1:8020/.well-known/oauth-protected-resource/mcp"
HEADERS = {"Accept": "application/json, text/event-stream"}


@pytest.fixture
def client(keys_url: str, login_url: str) -> Iterator[TestClient]:
    app = create_app(keys_url=keys_url, database_url=login_url)
    with TestClient(app, base_url="http://127.0.0.1:8020") as client:
        yield client


def ask(client: TestClient, token: str | None, **headers: str) -> Response:
    sent = HEADERS | headers
    if token is not None:
        sent["Authorization"] = f"Bearer {token}"
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "list_waiting", "arguments": {}},
    }
    return client.post("/mcp", json=call, headers=sent)


def answer(response: Response) -> Any:
    assert response.status_code == 200, response.text
    return response.json()["result"]["structuredContent"]


def test_it_has_a_tool_for_every_name_that_a_job_may_use(client: TestClient) -> None:
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    headers = HEADERS | {"Authorization": f"Bearer {signed()}"}
    offered = client.post("/mcp", json=call, headers=headers).json()["result"]["tools"]
    # Accounts may use every tool. The one to suggest comes with task 6.
    assert {tool["name"] for tool in offered} == TOOLS - {"suggest"}


def test_the_next_pass_counts_at_once(client: TestClient) -> None:
    """A changed job must not wait until someone connects again."""
    assert ONLY_YOURS not in answer(ask(client, signed()))["notes"]
    manager = signed(jobs=["carrier-manager"], carriers=["harbour-line", "acme"])
    assert ONLY_YOURS in answer(ask(client, manager))["notes"]


def test_without_a_pass_the_answer_says_where_to_sign_in(client: TestClient) -> None:
    response = ask(client, None)
    assert response.status_code == 401
    assert f'resource_metadata="{SIGN_IN_INFORMATION}"' in response.headers["WWW-Authenticate"]

    information = client.get(SIGN_IN_INFORMATION).json()
    assert information["resource"] == ADDRESS
    assert information["authorization_servers"] == [ISSUER]
    assert information["scopes_supported"] == ["invoices"]


@pytest.mark.parametrize(
    "changes",
    [{"exp": 1}, {"scope": "openid"}, {"iss": [ISSUER]}, {"sub": 7}, {"jobs": 7}],
    ids=str,
)
def test_a_bad_pass_is_401(client: TestClient, changes: dict[str, Any]) -> None:
    assert ask(client, signed(**changes)).status_code == 401


def test_a_pass_is_401_while_the_sign_in_service_is_off() -> None:
    app = create_app(keys_url="http://127.0.0.1:9/keys")
    with TestClient(app, base_url="http://127.0.0.1:8020") as client:
        assert ask(client, signed()).status_code == 401


# With a good pass, because the pass is checked first and would hide the answer.
@pytest.mark.parametrize("host", ["evil.example", "evil.example:8020", "127.0.0.1:9000"])
def test_a_strange_host_is_refused(client: TestClient, host: str) -> None:
    assert ask(client, signed(), Host=host).status_code == 421


@pytest.mark.parametrize("origin", ["http://evil.example", "null", "http://localhost:8010"])
def test_a_web_page_is_refused(client: TestClient, origin: str) -> None:
    assert ask(client, signed(), Origin=origin).status_code == 403


def test_a_pass_from_another_sign_in_service_needs_its_own_setting(keys_url: str) -> None:
    app = create_app(issuer="http://localhost:9999/realms/test", keys_url=keys_url)
    with TestClient(app, base_url="http://127.0.0.1:8020") as client:
        assert ask(client, signed()).status_code == 401
        theirs = signed(iss="http://localhost:9999/realms/test")
        assert ask(client, theirs).status_code == 200
