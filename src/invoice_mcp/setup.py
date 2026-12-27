"""Makes the login and the log, over a connection of the owner of the invoice database."""

from importlib.resources import files

from invoice_intake.store import Connection
from psycopg import sql

LOGIN = "invoice_assistant"  # also written out in setup.sql

# In this database, or shared by all of them, such as a database itself.
OWNED = """
    SELECT pg_describe_object(classid, objid, objsubid) FROM pg_shdepend
    WHERE refclassid = 'pg_authid'::regclass AND refobjid = to_regrole(%s) AND deptype = 'o'
          AND dbid IN (0, (SELECT oid FROM pg_database WHERE datname = current_database()))
    ORDER BY 1
"""


def setup(conn: Connection, password: str) -> None:
    """Can run again at any time. It brings the login back to exactly the rights in setup.sql."""
    if not password.strip():
        raise ValueError("Set INVOICE_MCP_DB_PASSWORD to the password the login should get.")
    # Scrambled here, so that Postgres cannot write the password itself in its own log.
    scrambled = conn.pgconn.encrypt_password(password.encode(), LOGIN.encode(), b"scram-sha-256")
    with conn.transaction():
        # Not handed to the owner: a function can run with the rights of whoever owns it.
        owned = [thing for (thing,) in conn.execute(OWNED, (LOGIN,))]
        if owned:
            raise ValueError(
                f"The login {LOGIN} owns {', '.join(owned)}. It should own nothing, so nothing was"
                " changed. Delete that or give it another owner, and run setup again."
            )
        conn.execute(files("invoice_mcp").joinpath("setup.sql").read_bytes())
        conn.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(LOGIN), sql.Literal(scrambled.decode())
            )
        )
