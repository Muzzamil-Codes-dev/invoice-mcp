import pytest
import uvicorn

from invoice_mcp import cli


def test_serve_listens_on_this_computer_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: dict[str, object] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: started.update(options))
    assert cli.main(["serve"]) == 0
    assert (started["host"], started["port"]) == ("127.0.0.1", 8020)
    assert "http://127.0.0.1:8020/mcp" in capsys.readouterr().out
