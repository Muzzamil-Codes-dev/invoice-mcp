"""What can be wrong when someone starts the demo for the first time. One plain sentence each."""

import subprocess
from typing import Any

import pytest

from demo import start
from invoice_mcp.passes import ISSUER


@pytest.fixture(autouse=True)
def nothing_is_started(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(start, "answers", lambda url: url == ISSUER)
    monkeypatch.setattr(subprocess, "run", lambda *args, **values: None)
    monkeypatch.setattr(start, "POSTGRES", "postgresql://127.0.0.1:9/postgres")


def said(capsys: pytest.CaptureFixture[str]) -> str:
    assert start.main() == 1
    return capsys.readouterr().err


def test_postgres_is_off(capsys: pytest.CaptureFixture[str]) -> None:
    assert said(capsys) == (
        "Postgres did not answer, or refused. Is it running, and are you its owner?\n"
    )


@pytest.mark.parametrize("error", [FileNotFoundError(), subprocess.CalledProcessError(1, "docker")])
def test_docker_is_off_and_the_database_is_left_alone(
    error: Exception, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(*args: Any, **values: Any) -> None:
        raise error

    monkeypatch.setattr(subprocess, "run", fail)
    monkeypatch.setattr(start, "new_database", lambda: pytest.fail("it was removed"))
    assert said(capsys) == "Could not start Keycloak. Is Docker Desktop open?\n"


def test_the_address_is_taken(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(start, "answers", lambda url: True)
    assert "Stop it first." in said(capsys)
