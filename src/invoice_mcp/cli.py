"""The command line: setup, serve and log."""

import argparse
import logging
import os
import sys
from typing import Any

import psycopg
import uvicorn
from invoice_intake.store import connect

from invoice_mcp.passes import ADDRESS, HOST, PORT
from invoice_mcp.server import create_app
from invoice_mcp.setup import setup
from invoice_mcp.store import DEFAULT_URL, newest_log_rows
from invoice_mcp.store import connect as connect_as_login

DEFAULT_OWNER_URL = "postgresql://localhost/invoice_intake"
SHOWN = 50  # rows of the log


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="invoice-mcp")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup", help="make the login and the log, as the owner of the database")
    commands.add_parser("serve", help="answer assistants on this computer")
    commands.add_parser("log", help=f"show the newest {SHOWN} calls, as the owner of the database")
    command = parser.parse_args(arguments).command
    try:
        return {"setup": _setup, "serve": _serve, "log": _log}[command]()
    except psycopg.Error as error:
        problem = _problem(error, command)
    except ValueError as error:
        problem = str(error)
    print(printable(problem), file=sys.stderr)
    return 1


def _problem(error: psycopg.Error, command: str) -> str:
    """One sentence, without the text of the error, which can quote what it was about."""
    address = "INVOICE_MCP_DATABASE_URL" if command == "serve" else "INVOICE_MCP_OWNER_URL"
    # Without a state, the error comes from psycopg itself and not from Postgres.
    if error.sqlstate is None and isinstance(error, psycopg.OperationalError):
        hint = "Is Postgres running, and is the password right?"
        return f"Could not open the database in {address}. {hint}"
    if error.sqlstate is None and isinstance(error, psycopg.ProgrammingError):
        return f"{address} is not a Postgres URL we can read."
    if isinstance(error, psycopg.errors.InsufficientPrivilege):
        return f"{address} has to be the owner of the database and an administrator."
    missing = (
        psycopg.errors.UndefinedTable,
        psycopg.errors.UndefinedFunction,
        psycopg.errors.InvalidSchemaName,
    )
    if isinstance(error, missing):
        if command == "setup":
            return "The invoice database is not up to date. Run invoice-intake setup-demo first."
        return "There is no log yet. Run setup first."
    return f"Postgres refused it ({type(error).__name__})."


def _owner_url() -> str:
    return os.environ.get("INVOICE_MCP_OWNER_URL", DEFAULT_OWNER_URL)


def _setup() -> int:
    with connect(_owner_url()) as conn:
        setup(conn, os.environ.get("INVOICE_MCP_DB_PASSWORD", ""))
    print("Ready.")
    return 0


def _log() -> int:
    with connect(_owner_url()) as conn:
        names, rows = newest_log_rows(conn, SHOWN)
    if not rows:
        print("Nothing yet.")
        return 0
    table = [names, *([_cell(value) for value in row] for row in rows)]
    widths = [max(len(cell) for cell in column) for column in zip(*table, strict=True)]
    for line in table:
        cells = (cell.ljust(width) for cell, width in zip(line, widths, strict=True))
        print("  ".join(cells).rstrip())
    return 0


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    return printable(str(value))


def printable(text: str) -> str:
    """A name could hold codes that control the terminal."""
    return "".join(letter if letter.isprintable() else "?" for letter in text)


def _serve() -> int:
    url = os.environ.get("INVOICE_MCP_DATABASE_URL", DEFAULT_URL)
    connect_as_login(url).close()  # says now what is wrong with it, not at the first call
    app = create_app(database_url=url)
    our_paths = {getattr(route, "path", None) for route in app.routes}

    def without_passes(record: logging.LogRecord) -> bool:
        """A pass that someone wrongly puts in the address must not end up in the output."""
        assert isinstance(record.args, tuple)
        who, method, address, version, status = record.args
        path = str(address).partition("?")[0]
        shown = path if path in our_paths else "other"
        record.args = (who, method, shown, version, status)
        return True

    print(f"Listening on {ADDRESS} (press Ctrl+C to stop)")
    logging.getLogger("uvicorn.access").addFilter(without_passes)
    # No websockets: nothing uses them, and their lines in the output go round the filter.
    uvicorn.run(app, host=HOST, port=PORT, log_level="info", ws="none")
    return 0
