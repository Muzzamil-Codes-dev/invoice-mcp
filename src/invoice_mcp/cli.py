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

DEFAULT_OWNER_URL = "postgresql://localhost/invoice_intake"
SHOWN = 50  # rows of the log


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="invoice-mcp")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup", help="make the login and the log, as the owner of the database")
    commands.add_parser("serve", help="answer assistants on this computer")
    commands.add_parser("log", help=f"show the newest {SHOWN} calls, as the owner of the database")
    options = parser.parse_args(arguments)
    if options.command == "serve":
        return _serve()

    # The most precise ones first, because each of them is also a ProgrammingError.
    try:
        return _setup() if options.command == "setup" else _log()
    except psycopg.errors.InsufficientPrivilege:
        problem = "INVOICE_MCP_OWNER_URL has to be the owner of the database and an administrator."
    except (psycopg.errors.UndefinedTable, psycopg.errors.InvalidSchemaName):
        problem = (
            "The invoice database is not up to date. Run invoice-intake setup-demo first."
            if options.command == "setup"
            else "There is no log yet. Run setup first."
        )
    except psycopg.OperationalError:
        problem = "Could not open the Postgres database. Is Postgres running?"
    except psycopg.ProgrammingError:
        problem = "INVOICE_MCP_OWNER_URL is not a Postgres URL we can read."
    except ValueError as error:
        problem = str(error)
    print(problem, file=sys.stderr)
    return 1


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
    # A name could hold codes that control the terminal.
    return "".join(letter if letter.isprintable() else "?" for letter in str(value))


def _serve() -> int:
    app = create_app(database_url=os.environ.get("INVOICE_MCP_DATABASE_URL", DEFAULT_URL))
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
