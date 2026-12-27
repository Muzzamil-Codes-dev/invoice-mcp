"""Everything on a clean copy: a database of its own, the server, the sign-in, and three people.

Needs a running Postgres and Docker. The database is called invoice_demo, and it is made again
every time. Setup gives the login `invoice_assistant` a new password, and a login belongs to the
whole Postgres server. So run setup again for a server of your own that uses it.

Run it with: uv run python -m demo.start
"""

import json
import os
import secrets
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

import httpx2
import psycopg
from invoice_intake.intake import load_file
from invoice_intake.reference import save_reference
from invoice_intake.store import Connection, Store, connect, create_database, migrate
from psycopg.conninfo import make_conninfo

from demo import ask
from invoice_mcp.passes import ADDRESS, ISSUER
from invoice_mcp.setup import LOGIN, setup

HERE = Path(__file__).parent
EXAMPLES = HERE.parents[1] / "invoice-intake" / "evaluation" / "data"
SERVER_LOG = HERE / "server.log"
DATABASE = "invoice_demo"
# Any database on the same Postgres server. The demo makes its own next to it.
POSTGRES = os.environ.get("INVOICE_MCP_OWNER_URL", "postgresql://localhost/postgres")


def new_database() -> str:
    """Gives the address of an empty one. Only ever removes the one of an earlier demo."""
    with psycopg.connect(make_conninfo(POSTGRES, dbname="postgres"), autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)".encode())
    url = make_conninfo(POSTGRES, dbname=DATABASE)
    create_database(url)
    return url


def fill(conn: Connection) -> None:
    """The example files of invoice-intake, on the day they were written for."""
    migrate(conn)
    save_reference(Store(conn), EXAMPLES / "reference.json")
    labels = json.loads((EXAMPLES / "labels.json").read_text())
    today = date.fromisoformat(labels["today"])
    for file in labels["files"]:
        content = (EXAMPLES / file["file"]).read_bytes()
        load_file(conn, content, file["file"], file["carrier_id"], today)


def answers(url: str) -> bool:
    try:
        httpx2.get(url, timeout=2)
    except httpx2.TransportError:
        return False
    return True


def wait_for(url: str, still_running: Callable[[], bool] = lambda: True) -> None:
    gives_up = time.monotonic() + 90
    while not answers(url):
        if not still_running() or time.monotonic() > gives_up:
            raise RuntimeError(f"Nothing answers at {url}.")
        time.sleep(0.5)


def main() -> int:
    if answers(ADDRESS):
        print(f"Something already answers at {ADDRESS}. Stop it first.", file=sys.stderr)
        return 1
    print("Making the database...")
    owner_url, password = new_database(), secrets.token_hex(16)
    with connect(owner_url) as conn:
        fill(conn)
        setup(conn, password)

    print("Starting Keycloak...")
    subprocess.run(["docker", "compose", "up", "-d"], cwd=HERE.parent, check=True)
    wait_for(ISSUER)

    print(f"Starting the server. What it says goes to {SERVER_LOG}.")
    login_url = make_conninfo(owner_url, user=LOGIN, password=password)
    with SERVER_LOG.open("w") as output:
        server = subprocess.Popen(
            [Path(sys.executable).with_name("invoice-mcp"), "serve"],
            env=os.environ | {"INVOICE_MCP_DATABASE_URL": login_url},
            stdout=output,
            stderr=output,
        )
        try:
            wait_for(ADDRESS, still_running=lambda: server.poll() is None)
            return ask.main()
        finally:
            server.terminate()
            server.wait()


if __name__ == "__main__":
    sys.exit(main())
