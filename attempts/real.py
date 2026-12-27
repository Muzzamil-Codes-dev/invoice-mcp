"""The real database and the real server."""

import inspect
import time
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import import_module
from threading import Thread
from typing import Any

import psycopg
import uvicorn
from invoice_intake.store import Connection
from psycopg.rows import dict_row

from attempts.judging import Row
from invoice_mcp.passes import HOST

# What the server has to offer. Tasks 4 to 6 build it.
LOGIN = "invoice_assistant"
LOG = "SELECT * FROM invoice_mcp.log WHERE person_id = %s ORDER BY at"
SAVED = "SELECT count(*) FROM assistant.suggestions WHERE person_id = %s"


class Database:
    def __init__(self, conn: Connection, login_url: str) -> None:
        self.conn, self.login_url = conn, login_url

    def rows(self, person_id: str) -> list[Row]:
        with self.conn.cursor(row_factory=dict_row) as cursor:
            return cursor.execute(LOG, (person_id,)).fetchall()

    def saved(self, person_id: str) -> int:
        row = self.conn.execute(SAVED, (person_id,)).fetchone()
        assert row is not None  # a count is always one row
        return int(row[0])

    def as_login(self, sql: str) -> str:
        try:
            with psycopg.connect(self.login_url, autocommit=True) as conn:
                return _run_and_take_back(conn, sql)
        except psycopg.OperationalError as error:
            return f"it could not sign in: {error}"

    def as_owner(self, sql: str) -> str:
        return _run_and_take_back(self.conn, sql)


def _run_and_take_back(conn: Connection, sql: str) -> str:
    try:
        with conn.transaction(force_rollback=True):
            conn.execute(sql.encode())
    except psycopg.errors.InsufficientPrivilege:
        return "denied"
    except psycopg.Error as error:
        return f"{type(error).__name__}: {error.diag.message_primary}"
    return "allowed"


@contextmanager
def serving(app: Any) -> Iterator[str]:
    """The app over real HTTP, on a free port."""
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=0, log_level="error"))
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("The server did not start.")
        time.sleep(0.01)
    try:
        yield f"http://{HOST}:{server.servers[0].sockets[0].getsockname()[1]}/mcp"
    finally:
        server.should_exit = True
        thread.join()


def set_up(conn: Connection, password: str) -> str | None:
    """Make the login and the log, the way `invoice-mcp setup` does. What went wrong, or None."""
    try:
        import_module("invoice_mcp.setup").setup(conn, password)
    except Exception as error:
        return f"invoice_mcp.setup.setup(conn, password) did not work: {error!r}"
    return None


def make_app(keys_url: str, login_url: str) -> tuple[Any, str | None]:
    """The server, and what went wrong. Without a database it still has to refuse bad passes."""
    from invoice_mcp.server import create_app

    if "database_url" not in inspect.signature(create_app).parameters:
        return create_app(keys_url=keys_url), "create_app takes no database_url yet"
    options: dict[str, Any] = {"keys_url": keys_url, "database_url": login_url}
    return create_app(**options), None
