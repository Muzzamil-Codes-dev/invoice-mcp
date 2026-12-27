"""One call in Postgres: the connection, who is looking, and the log.

What the tools ask the views is in questions.py, and what the owner runs once is in setup.sql.
"""

import json
from dataclasses import dataclass
from typing import Any

import psycopg
from invoice_intake.store import Connection

from invoice_mcp.people import Person, may_see_prices
from invoice_mcp.setup import LOGIN

DEFAULT_URL = f"postgresql://{LOGIN}@localhost/invoice_intake"
LONGEST_WAIT = 5  # seconds for a connection
LONGEST_QUESTION = 10  # seconds for one statement


def connect(url: str) -> Connection:
    """As our own login and no other. With the owner's address everything would work too, but
    without the limits. Not in autocommit, so the first statement opens a transaction.

    "Repeatable read" makes every question in it see the same moment. Otherwise an invoice that
    is decided halfway could still be in the list of what waits.

    The login can change its own defaults in Postgres. So what matters is set here each time."""
    options = (
        f"-c statement_timeout={int(LONGEST_QUESTION * 1000)}"
        " -c default_transaction_isolation=repeatable\\ read"
        " -c default_transaction_read_only=off"
    )
    conn = psycopg.connect(url, connect_timeout=LONGEST_WAIT, options=options)
    who = conn.execute("SELECT session_user").fetchone()
    if who != (LOGIN,):
        conn.close()
        raise ValueError(f"INVOICE_MCP_DATABASE_URL has to sign in as {LOGIN}, and it does not.")
    return conn


@dataclass(frozen=True)
class LogRow:
    person: Person
    tool: str
    result: str  # answered, refused or failed
    why: str | None
    rows: int  # how many invoices, documents or groups the answer holds
    documents: list[int]
    invoices: list[int]
    took_ms: int


class Store:
    """One call, in one transaction."""

    def __init__(self, conn: Connection) -> None:
        self.conn = conn

    def see_as(self, person: Person) -> None:
        """Tell the views who is looking. The true makes Postgres forget it after the call."""
        carriers = "*" if person.carriers is None else json.dumps(sorted(person.carriers))
        self.conn.execute(
            """SELECT set_config('assistant.carriers', %s, true),
                      set_config('assistant.prices', %s, true)""",
            (carriers, "yes" if may_see_prices(person) else ""),
        )

    def finish(self, row: LogRow) -> None:
        """Write the log and commit, so what the call did and its row are saved together."""
        self.conn.execute(
            """INSERT INTO invoice_mcp.log (person_id, person_name, job, client, tool, result,
                                            why, rows, documents, invoices, took_ms)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                row.person.id,
                row.person.name,
                row.person.job.value,
                row.person.client,
                row.tool,
                row.result,
                row.why,
                row.rows,
                row.documents,
                row.invoices,
                row.took_ms,
            ),
        )
        self.conn.commit()


def newest_log_rows(conn: Connection, most: int) -> tuple[list[str], list[tuple[Any, ...]]]:
    """The names of the columns, and the rows. Only the owner may read them."""
    cursor = conn.execute("SELECT * FROM invoice_mcp.log ORDER BY id DESC LIMIT %s", (most,))
    return [column.name for column in cursor.description or ()], cursor.fetchall()
