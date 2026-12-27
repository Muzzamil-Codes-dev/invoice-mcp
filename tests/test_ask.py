"""The errors that a person can meet. Each has to be one plain sentence, without a traceback."""

import socket
from collections.abc import Iterator
from threading import Thread
from typing import Any

import pytest
import uvicorn
from mcp import MCPError
from mcp.client.oauth import AuthorizationFailedError, BrowserAuth

from demo import ask
from invoice_mcp.passes import ADDRESS
from invoice_mcp.server import create_app


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Our server on a free port. Its sign-in service is an address where nothing answers."""
    listening = socket.create_server(("127.0.0.1", 0))
    address = f"http://127.0.0.1:{listening.getsockname()[1]}/mcp"
    monkeypatch.setattr("invoice_mcp.server.ADDRESS", address)
    monkeypatch.setattr(ask, "ADDRESS", address)
    monkeypatch.setattr(ask, "ISSUER", "http://127.0.0.1:9/realms/none")
    app = create_app(issuer="http://127.0.0.1:9/realms/none")
    running = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = Thread(target=running.run, args=([listening],))
    thread.start()
    yield
    running.should_exit = True
    thread.join()


def said(capsys: pytest.CaptureFixture[str]) -> str:
    assert ask.main() == 1
    return capsys.readouterr().err


def test_the_server_is_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ask, "ADDRESS", "http://127.0.0.1:9/mcp")
    assert said(capsys) == "Could not connect to the server. Is it running?\n"


def test_keycloak_is_off(server: None, capsys: pytest.CaptureFixture[str]) -> None:
    assert said(capsys) == "Could not sign in. Is Keycloak running?\n"


def test_the_return_port_is_taken(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
        monkeypatch.setattr(ask, "RETURN_ADDRESS", f"http://127.0.0.1:{port}/callback")

        async def sign_in(auth: BrowserAuth) -> Any:
            await auth.for_server(ADDRESS).authorize()

        monkeypatch.setattr(ask, "ask", sign_in)
        assert said(capsys) == (
            f"Port {port} is in use, and the sign-in needs it. Is another demo still waiting?\n"
        )


@pytest.mark.parametrize(
    ("error", "sentence"),
    [
        (
            AuthorizationFailedError("Timed out waiting", reason="expired"),
            "The sign-in was not finished. Please try again.\n",
        ),
        (
            MCPError(-32603, "internal"),
            "The server could not answer. Its own output may say why.\n",
        ),
        (KeyboardInterrupt(), "Stopped.\n"),
    ],
    ids=["not finished", "server error", "Ctrl+C"],
)
def test_other_problems(
    error: BaseException,
    sentence: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def fail(sign_in: object) -> dict[str, object]:
        raise error

    monkeypatch.setattr(ask, "ask", fail)
    assert said(capsys) == sentence


async def test_it_signs_out_also_after_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    signed_out = []

    class SignIn(BrowserAuth):
        def for_server(self, server_url: str) -> Any:
            class Tokens:
                async def delete_tokens(self) -> None:
                    signed_out.append(server_url)

            return Tokens()

    monkeypatch.setattr(ask, "ADDRESS", "http://127.0.0.1:9/mcp")
    with pytest.raises(BaseException):  # noqa: B017 - which one is tested above
        await ask.ask(SignIn("test"))
    assert signed_out == ["http://127.0.0.1:9/mcp"]
