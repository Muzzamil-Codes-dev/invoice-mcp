from collections.abc import Iterator
from decimal import Decimal

import psycopg
import pytest
from invoice_intake.store import Connection
from invoice_intake.store import Store as Invoices

from invoice_mcp import store
from invoice_mcp.people import Job, Person
from invoice_mcp.store import LogRow, Store, connect, newest_log_rows

OLU = Person("0", "Olu Hart", Job.OPERATIONS, None, "demo")
MINA = Person("1", "Mina Berg", Job.MANAGER, frozenset({"harbour-line"}), "demo")
ADA = Person("2", "Ada Lind", Job.ACCOUNTS, None, "demo")

PRICES = "SELECT ref, agreed_price FROM assistant.shipments ORDER BY ref"
HARBOUR = ("NF-10049", Decimal("431.20"))
TIDEWATER = ("NF-10060", Decimal("987.65"))


@pytest.fixture
def conn(owner: Connection, login_url: str) -> Iterator[Connection]:
    invoices = Invoices(owner)
    for carrier, (ref, price) in (("harbour-line", HARBOUR), ("tidewater", TIDEWATER)):
        invoices.save_carrier(carrier, carrier, None, None)
        invoices.save_shipment(ref, carrier, price, "GBP")
    with connect(login_url) as conn:
        yield conn


def test_each_person_sees_what_their_job_allows(conn: Connection) -> None:
    seen = []
    for person in (OLU, MINA, ADA):
        Store(conn).see_as(person)
        seen.append(conn.execute(PRICES).fetchall())
        conn.rollback()
    assert seen == [
        [(HARBOUR[0], None), (TIDEWATER[0], None)],
        [HARBOUR],
        [HARBOUR, TIDEWATER],
    ]


SETTINGS = "SELECT current_setting('assistant.carriers'), current_setting('assistant.prices')"


def test_the_settings_are_gone_after_the_call(conn: Connection) -> None:
    Store(conn).see_as(ADA)
    assert conn.execute(SETTINGS).fetchone() == ("*", "yes")
    Store(conn).finish(row(ADA))
    assert conn.execute(SETTINGS).fetchone() == ("", "")
    assert conn.execute(PRICES).fetchall() == []


def test_the_settings_are_gone_after_an_error(conn: Connection) -> None:
    Store(conn).see_as(ADA)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT * FROM public.carriers")
    conn.rollback()
    assert conn.execute(PRICES).fetchall() == []


def test_a_carrier_called_star_is_not_all_of_them(conn: Connection) -> None:
    Store(conn).see_as(Person("3", "Star", Job.MANAGER, frozenset({"*"}), "demo"))
    assert conn.execute(PRICES).fetchall() == []


def row(person: Person, tool: str = "get_document") -> LogRow:
    return LogRow(person, tool, "answered", None, 1, [7], [8, 9], 12)


def test_the_log_keeps_the_whole_row(owner: Connection, conn: Connection) -> None:
    Store(conn).finish(row(MINA))
    names, rows = newest_log_rows(owner, 10)
    logged = dict(zip(names, rows[0], strict=True))
    del logged["id"], logged["at"]
    assert logged == {
        "person_id": "1",
        "person_name": "Mina Berg",
        "job": "carrier-manager",
        "client": "demo",
        "tool": "get_document",
        "result": "answered",
        "why": None,
        "rows": 1,
        "documents": [7],
        "invoices": [8, 9],
        "took_ms": 12,
    }


def test_the_newest_log_rows_come_first(owner: Connection, conn: Connection) -> None:
    for tool in ("list_waiting", "summarise", "suggest"):
        Store(conn).finish(row(ADA, tool))
    names, rows = newest_log_rows(owner, 2)
    assert [line[names.index("tool")] for line in rows] == ["suggest", "summarise"]


def test_a_question_that_takes_too_long_is_stopped(
    login_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "LONGEST_QUESTION", 0.05)
    with connect(login_url) as conn, pytest.raises(psycopg.errors.QueryCanceled):
        conn.execute("SELECT pg_sleep(5)")
