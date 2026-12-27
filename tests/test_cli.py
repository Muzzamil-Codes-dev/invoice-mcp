import time
from threading import Thread
from typing import Any

import httpx2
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


def test_a_pass_in_the_address_does_not_reach_the_log(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def ask_once(app: Any, **options: Any) -> None:
        options["port"] = 0
        server = uvicorn.Server(uvicorn.Config(app, **options))
        thread = Thread(target=server.run)
        thread.start()
        while not server.started and thread.is_alive():
            time.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        httpx2.get(f"http://127.0.0.1:{port}/mcp?access_token=planted")
        server.should_exit = True
        thread.join()

    monkeypatch.setattr(uvicorn, "run", ask_once)
    assert cli.main(["serve"]) == 0
    output = "".join(capsys.readouterr())
    assert '"GET /mcp HTTP/1.1" 401' in output
    assert "planted" not in output
