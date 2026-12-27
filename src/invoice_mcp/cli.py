"""The command line: serve."""

import argparse
import logging

import uvicorn

from invoice_mcp.passes import ADDRESS, HOST, PORT
from invoice_mcp.server import create_app


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="invoice-mcp")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="answer assistants on this computer")
    parser.parse_args(arguments)
    return _serve()


def _serve() -> int:
    print(f"Listening on {ADDRESS} (press Ctrl+C to stop)")
    logging.getLogger("uvicorn.access").addFilter(_without_query)
    uvicorn.run(create_app(), host=HOST, port=PORT, log_level="info")
    return 0


def _without_query(record: logging.LogRecord) -> bool:
    """A pass that someone wrongly puts in the address must not end up in the output."""
    if isinstance(record.args, tuple):
        record.args = tuple(
            value.partition("?")[0] if isinstance(value, str) else value for value in record.args
        )
    return True
