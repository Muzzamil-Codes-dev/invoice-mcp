"""The command line: serve."""

import argparse

import uvicorn

from invoice_mcp.passes import ADDRESS
from invoice_mcp.server import HOST, PORT, create_app


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="invoice-mcp")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="answer assistants on this computer")
    parser.parse_args(arguments)
    return _serve()


def _serve() -> int:
    print(f"Listening on {ADDRESS} (press Ctrl+C to stop)")
    uvicorn.run(create_app(), host=HOST, port=PORT, log_level="info")
    return 0
