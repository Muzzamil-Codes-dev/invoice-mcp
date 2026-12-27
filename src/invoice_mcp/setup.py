"""Makes the login and the log, over a connection of the owner of the invoice database."""

from importlib.resources import files

from invoice_intake.store import Connection
from psycopg import sql

LOGIN = "invoice_assistant"  # also written out in setup.sql


def setup(conn: Connection, password: str) -> None:
    """Can run again at any time. It brings the login back to exactly the rights in setup.sql."""
    if not password.strip():
        raise ValueError("Set INVOICE_MCP_DB_PASSWORD to the password the login should get.")
    # Scrambled here, so that Postgres cannot write the password itself in its own log.
    scrambled = conn.pgconn.encrypt_password(password.encode(), LOGIN.encode(), b"scram-sha-256")
    with conn.transaction():
        conn.execute(files("invoice_mcp").joinpath("setup.sql").read_bytes())
        conn.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(LOGIN), sql.Literal(scrambled.decode())
            )
        )
