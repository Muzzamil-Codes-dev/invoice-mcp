import pytest
from mcp.client.oauth import OAuthError

from demo import ask


def test_with_the_server_off_it_says_so_in_one_sentence(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ask, "ADDRESS", "http://127.0.0.1:9/mcp")
    assert ask.main() == 1
    assert capsys.readouterr().err == "Could not connect to the server. Is it running?\n"


def test_a_failed_sign_in_is_one_sentence_too(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fail(sign_in: object) -> dict[str, object]:
        raise OAuthError("The port is taken")

    monkeypatch.setattr(ask, "ask", fail)
    assert ask.main() == 1
    assert capsys.readouterr().err == "The sign-in did not work. Is Keycloak running?\n"
