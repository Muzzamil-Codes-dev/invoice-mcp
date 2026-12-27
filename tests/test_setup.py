"""What the login of the server can do in Postgres, tried as that login."""

from collections.abc import Iterator

import psycopg
import pytest
from invoice_intake.store import Connection, connect
from psycopg import sql

from invoice_mcp.setup import LOGIN, setup
from tests.conftest import PASSWORD

VIEWS = {
    "carriers",
    "documents",
    "document_lines",
    "document_reasons",
    "invoices",
    "invoice_lines",
    "shipments",
}
HELPERS = {
    "may_see",
    "may_see_prices",
    "may_see_all_prices",
    "price",
    "amounts_hold_account",
    "plain",
    "fits_an_amount",
    "with_zeros",
    "holds_known_account",
    "holds_account",
    "is_account",
    "masked",
    "carrier_text",
}
OURS = "nspname IN ('public', 'assistant', 'invoice_mcp')"
# What the login can really do, however it came by it: as itself, through a role, or as everyone.
RIGHTS = f"""
    SELECT nspname || '.' || relname, privilege, attname
    FROM pg_attribute JOIN pg_class ON pg_class.oid = attrelid
         JOIN pg_namespace ON pg_namespace.oid = relnamespace,
         unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'REFERENCES']) AS privilege
    WHERE {OURS} AND relkind IN ('r', 'v') AND attnum > 0
          AND has_column_privilege('{LOGIN}', attrelid, attnum, privilege)
    UNION ALL
    SELECT nspname || '.' || relname, privilege, ''
    FROM pg_class JOIN pg_namespace ON pg_namespace.oid = relnamespace,
         unnest(ARRAY['DELETE', 'TRUNCATE', 'TRIGGER']) AS privilege
    WHERE {OURS} AND relkind IN ('r', 'v')
          AND has_table_privilege('{LOGIN}', pg_class.oid, privilege)
    UNION ALL
    SELECT nspname || '.' || relname, privilege, ''
    FROM pg_class JOIN pg_namespace ON pg_namespace.oid = relnamespace,
         unnest(ARRAY['USAGE', 'SELECT', 'UPDATE']) AS privilege
    WHERE {OURS} AND CASE WHEN relkind = 'S'
                          THEN has_sequence_privilege('{LOGIN}', pg_class.oid, privilege) END
    UNION ALL
    SELECT nspname || '.' || proname, 'EXECUTE', ''
    FROM pg_proc JOIN pg_namespace ON pg_namespace.oid = pronamespace
    WHERE {OURS} AND has_function_privilege('{LOGIN}', pg_proc.oid, 'EXECUTE')
    UNION ALL
    SELECT nspname, privilege, '' FROM pg_namespace, unnest(ARRAY['USAGE', 'CREATE']) AS privilege
    WHERE {OURS} AND has_schema_privilege('{LOGIN}', nspname, privilege)
"""


@pytest.fixture
def login(login_url: str) -> Iterator[Connection]:
    with connect(login_url) as conn:
        yield conn


def rights(owner: Connection) -> set[tuple[str, ...]]:
    return set(owner.execute(RIGHTS.encode()).fetchall())


def expected_rights(owner: Connection) -> set[tuple[str, ...]]:
    suggestion = ["document_id", "action", "why", "person_id", "person_name"]
    row = ["person_id", "person_name", "job", "client", "tool", "result", "why", "rows"]
    row += ["documents", "invoices", "took_ms"]
    columns = owner.execute(
        """SELECT relname, attname FROM pg_attribute JOIN pg_class ON pg_class.oid = attrelid
           WHERE relnamespace = 'assistant'::regnamespace AND attnum > 0"""
    ).fetchall()
    return (
        {("assistant", "USAGE", ""), ("invoice_mcp", "USAGE", "")}
        | {(f"assistant.{view}", "SELECT", name) for view, name in columns if view in VIEWS}
        | {("assistant.suggestions", "INSERT", column) for column in suggestion}
        | {("invoice_mcp.log", "INSERT", column) for column in row}
        | {(f"assistant.{helper}", "EXECUTE", "") for helper in HELPERS}
    )


def test_the_login_has_these_rights_and_no_others(owner: Connection, login_url: str) -> None:
    assert rights(owner) == expected_rights(owner)


def test_the_login_reads_the_views(login: Connection) -> None:
    for view in VIEWS:
        question = sql.SQL("SELECT * FROM assistant.{}").format(sql.Identifier(view))
        assert login.execute(question).fetchall() == []


def test_the_login_reads_nothing_else(owner: Connection, login: Connection) -> None:
    others = owner.execute(
        """SELECT nspname, relname
           FROM pg_class JOIN pg_namespace ON pg_namespace.oid = relnamespace
           WHERE nspname IN ('public', 'assistant', 'invoice_mcp') AND relkind IN ('r', 'v')"""
    ).fetchall()
    others = [
        (schema, name) for schema, name in others if schema != "assistant" or name not in VIEWS
    ]
    assert {("public", "carriers"), ("assistant", "suggestions"), ("invoice_mcp", "log")} <= {
        *others
    }
    for name in others:
        question = sql.SQL("SELECT 1 FROM {}").format(sql.Identifier(*name))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            login.execute(question)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE public.invoices SET bank_account = 'mine'",
        "DELETE FROM public.invoices",
        "INSERT INTO public.carriers VALUES ('mine', 'Mine')",
        "SELECT * FROM invoice_mcp.log",
        "UPDATE invoice_mcp.log SET result = 'answered'",
        "DELETE FROM invoice_mcp.log",
        "TRUNCATE invoice_mcp.log",
        "DROP TABLE invoice_mcp.log",
        "SELECT * FROM assistant.suggestions",
        "UPDATE assistant.suggestions SET action = 'accept'",
        "DELETE FROM assistant.suggestions",
        "INSERT INTO assistant.suggestions (document_id, action, why, person_id, person_name,"
        " suggested_at) VALUES (1, 'reject', 'x', 'x', 'x', '2020-01-01')",
        "INSERT INTO invoice_mcp.log (person_id, person_name, job, client, tool, result, rows,"
        " took_ms, at) VALUES ('x', 'x', 'x', 'x', 'x', 'answered', 0, 0, '2020-01-01')",
        "CREATE TABLE public.mine (note text)",
        "CREATE TABLE assistant.mine (note text)",
        "CREATE TABLE invoice_mcp.mine (note text)",
        "CREATE TEMPORARY TABLE mine (note text)",
        "CREATE SCHEMA mine",
        "CREATE FUNCTION public.mine() RETURNS int RETURN 1",
        "SET ROLE pg_read_all_data",
        "SELECT lo_create(0)",
        "SELECT lo_creat(-1)",
        "SELECT lo_from_bytea(0, 'x')",
    ],
)
def test_postgres_refuses(owner: Connection, login: Connection, statement: str) -> None:
    # As in a database made before Postgres 15, where everyone could add tables.
    owner.execute("GRANT CREATE ON SCHEMA public TO PUBLIC")
    setup(owner, PASSWORD)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        login.execute(statement.encode())


def test_the_login_adds_a_suggestion(owner: Connection, login: Connection) -> None:
    owner.execute("""
        INSERT INTO originals VALUES ('x', '');
        INSERT INTO files (name, carrier_id, fingerprint) VALUES ('a.csv', 'x', 'x');
        INSERT INTO documents (file_id, position, outcome, reasons, was_read)
            SELECT id, 1, 'needs_person', '[]', '{}' FROM files;
    """)
    login.execute(
        "INSERT INTO assistant.suggestions (document_id, action, why, person_id, person_name)"
        " VALUES (1, 'reject', 'Billed before.', '1b2c', 'Ada Lind')"
    )
    assert owner.execute("SELECT why FROM assistant.suggestions").fetchall() == [
        ("Billed before.",)
    ]


def test_a_second_setup_changes_nothing(owner: Connection, login_url: str) -> None:
    owner.execute(
        "INSERT INTO invoice_mcp.log (person_id, person_name, job, client, tool, result, rows,"
        " documents, invoices, took_ms) VALUES"
        " ('1b2c', 'Ada Lind', 'accounts', 'demo', 'summarise', 'answered', 0, '{}', '{}', 3)"
    )
    setup(owner, PASSWORD)
    assert rights(owner) == expected_rights(owner)
    assert owner.execute("SELECT count(*) FROM invoice_mcp.log").fetchone() == (1,)


def test_a_login_that_could_do_more_is_brought_back(owner: Connection, login_url: str) -> None:
    owner.execute(
        f"""
        ALTER ROLE {LOGIN} SUPERUSER CREATEDB CREATEROLE REPLICATION BYPASSRLS
            VALID UNTIL '2020-01-01' CONNECTION LIMIT 0;
        ALTER ROLE {LOGIN} SET assistant.carriers = '*';
        ALTER ROLE {LOGIN} IN DATABASE invoice_mcp_test SET assistant.prices = 'yes';
        GRANT pg_read_all_data TO {LOGIN};
        GRANT TEMPORARY ON DATABASE invoice_mcp_test TO {LOGIN}, PUBLIC;
        GRANT ALL ON ALL TABLES IN SCHEMA public, assistant, invoice_mcp TO {LOGIN};
        GRANT UPDATE (bank_account) ON public.invoices TO {LOGIN};
        ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO {LOGIN};
    """.encode()
    )
    setup(owner, PASSWORD)

    assert rights(owner) == expected_rights(owner)
    role = owner.execute(
        """SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolcanlogin,
                  rolconnlimit, rolvaliduntil = 'infinity'
           FROM pg_roles WHERE rolname = %s""",
        (LOGIN,),
    ).fetchone()
    assert role == (False, False, False, False, False, True, -1, True)
    for left in (
        "SELECT 1 FROM pg_auth_members WHERE member = 'invoice_assistant'::regrole",
        "SELECT 1 FROM pg_default_acl",
        "SELECT 1 FROM pg_db_role_setting WHERE setrole = 'invoice_assistant'::regrole",
    ):
        assert owner.execute(left.encode()).fetchall() == []
    can = "SELECT has_database_privilege(%s, current_database(), 'TEMPORARY')"
    assert owner.execute(can, (LOGIN,)).fetchone() == (False,)


def test_rights_that_everyone_had_are_taken_back(owner: Connection, login_url: str) -> None:
    owner.execute(b"""
        GRANT ALL ON SCHEMA public, assistant, invoice_mcp TO PUBLIC;
        GRANT ALL ON ALL TABLES IN SCHEMA public, assistant, invoice_mcp TO PUBLIC;
        GRANT ALL ON ALL SEQUENCES IN SCHEMA public, assistant, invoice_mcp TO PUBLIC;
        GRANT UPDATE (bank_account) ON public.invoices TO PUBLIC;
        CREATE FUNCTION public.accounts() RETURNS SETOF text SECURITY DEFINER
            BEGIN ATOMIC SELECT bank_account FROM public.carriers; END;
        CREATE FUNCTION assistant.accounts() RETURNS SETOF text SECURITY DEFINER
            BEGIN ATOMIC SELECT bank_account FROM public.carriers; END;
    """)
    setup(owner, PASSWORD)
    assert rights(owner) == expected_rights(owner)


def test_a_login_that_owns_something_is_not_changed(owner: Connection, login_url: str) -> None:
    """Whatever it owned would do what it does with the rights of its next owner."""
    owner.execute(
        f"""
        CREATE FUNCTION public.accounts() RETURNS SETOF text SECURITY DEFINER
            BEGIN ATOMIC SELECT bank_account FROM public.carriers; END;
        ALTER FUNCTION public.accounts OWNER TO {LOGIN};
        GRANT SELECT ON public.shipments TO {LOGIN};
    """.encode()
    )
    before = rights(owner)
    with pytest.raises(ValueError, match=r"owns function (public\.)?accounts\(\)"):
        setup(owner, PASSWORD)
    assert rights(owner) == before
    owner.execute("DROP FUNCTION public.accounts")
    setup(owner, PASSWORD)
    assert rights(owner) == expected_rights(owner)


def test_postgres_only_gets_a_scrambled_password(owner: Connection, login_url: str) -> None:
    """So the password is not in the log of Postgres, if that writes down statements."""
    seen: list[str] = []
    owner.add_notice_handler(lambda notice: seen.append(notice.message_primary or ""))
    owner.execute("SET client_min_messages = 'log'; SET log_statement = 'all'")
    setup(owner, PASSWORD)
    said = "\n".join(seen)
    assert "ALTER ROLE" in said
    assert PASSWORD not in said


@pytest.mark.parametrize("password", ["", " "])
def test_a_login_without_a_password_is_refused(owner: Connection, password: str) -> None:
    with pytest.raises(ValueError, match="INVOICE_MCP_DB_PASSWORD"):
        setup(owner, password)


def test_a_failed_setup_leaves_nothing_half_done(owner: Connection) -> None:
    owner.execute("DROP VIEW assistant.shipments")
    with pytest.raises(psycopg.errors.UndefinedTable):
        setup(owner, PASSWORD)
    assert owner.execute("SELECT to_regclass('invoice_mcp.log')").fetchone() == (None,)
