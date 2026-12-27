"""What the tools ask the views, and the one thing they save. Every question is fixed text, and
values are passed separately.

Nothing here looks at who is asking: the views show only what this person may see. A question for
a list fetches one row more than is shown, so that the tool can say whether there are more.

The two long lists first choose their ids, and only then read those rows. The views look for bank
accounts in every text they show, so reading thousands of rows to show 50 is five times as slow.
"""

from datetime import datetime
from typing import Any

from invoice_intake.store import Connection
from psycopg.rows import dict_row

from invoice_mcp.people import Person

MOST = 50  # rows in one list

type Row = dict[str, Any]


def _rows(conn: Connection, question: Any, values: dict[str, Any]) -> list[Row]:
    cursor = conn.cursor(row_factory=dict_row)
    return cursor.execute(question, values | {"most": MOST + 1}).fetchall()


# Documents


def waiting(conn: Connection, carrier: str | None, reason: str | None) -> list[int]:
    """The ids, oldest first."""
    rows = _rows(
        conn,
        """SELECT id FROM assistant.documents
           WHERE outcome = 'needs_person'
             AND (%(carrier)s::text IS NULL OR carrier_id = %(carrier)s)
             AND (%(reason)s::text IS NULL OR id IN (
                     SELECT document_id FROM assistant.document_reasons WHERE code = %(reason)s))
           ORDER BY received_at, id LIMIT %(most)s""",
        {"carrier": carrier, "reason": reason},
    )
    return [row["id"] for row in rows]


def documents(conn: Connection, ids: list[int]) -> list[Row]:
    """In the order of `waiting`."""
    return _rows(
        conn,
        """SELECT id, outcome, carrier_id, carrier_known, number, issued_on, currency,
                  subtotal, tax, total, file_name, received_at, invoice_id, duplicate_of,
                  was_corrected, values_hidden
           FROM assistant.documents WHERE id = ANY(%(ids)s) ORDER BY received_at, id""",
        {"ids": ids},
    )


def reason_codes(conn: Connection, ids: list[int]) -> dict[int, list[str]]:
    """For each document that has any, each code once."""
    rows = _rows(
        conn,
        """SELECT document_id, array_agg(DISTINCT code ORDER BY code) AS codes
           FROM assistant.document_reasons WHERE document_id = ANY(%(ids)s)
           GROUP BY document_id""",
        {"ids": ids},
    )
    return {row["document_id"]: row["codes"] for row in rows}


def lines(conn: Connection, document_id: int) -> list[Row]:
    return _rows(
        conn,
        """SELECT position, shipment, amount FROM assistant.document_lines
           WHERE document_id = %(id)s ORDER BY position LIMIT %(most)s""",
        {"id": document_id},
    )


def reasons(conn: Connection, document_id: int) -> list[Row]:
    """The first of each kind comes first. A long invoice can have a reason for every line, and
    changed bank details must not be the one that falls off the end."""
    return _rows(
        conn,
        """SELECT code, message, field, may_accept FROM assistant.document_reasons
           WHERE document_id = %(id)s
           ORDER BY row_number() OVER (PARTITION BY code ORDER BY position) > 1, position
           LIMIT %(most)s""",
        {"id": document_id},
    )


# Invoices and shipments


def matching_invoices(conn: Connection, **filters: Any) -> list[int]:
    """The ids, newest first. A filter that is None does not count.

    `shown_number` is for a number so long that the view cuts it. What people can copy from an
    answer is then only the part that was shown."""
    rows = _rows(
        conn,
        """SELECT id FROM assistant.invoices
           WHERE (%(number_key)s::text IS NULL OR number_key = %(number_key)s
                  OR number = %(shown_number)s::text)
             AND (%(carrier)s::text IS NULL OR carrier_id = %(carrier)s)
             AND (%(shipment_key)s::text IS NULL OR id IN (
                     SELECT invoice_id FROM assistant.invoice_lines
                     WHERE shipment_key = %(shipment_key)s))
             AND (%(issued_from)s::date IS NULL OR issued_on >= %(issued_from)s)
             AND (%(issued_to)s::date IS NULL OR issued_on <= %(issued_to)s)
           ORDER BY issued_on DESC, id DESC LIMIT %(most)s""",
        filters,
    )
    return [row["id"] for row in rows]


def invoices(conn: Connection, ids: list[int]) -> list[Row]:
    """In the order of `matching_invoices`, each with the document it came from."""
    return _rows(
        conn,
        """SELECT invoices.id, documents.id AS document_id, invoices.carrier_id, invoices.number,
                  invoices.issued_on, invoices.currency, invoices.subtotal, invoices.tax,
                  invoices.total, replaced_by, loaded_at
           FROM assistant.invoices
                LEFT JOIN assistant.documents ON documents.invoice_id = invoices.id
           WHERE invoices.id = ANY(%(ids)s)
           ORDER BY invoices.issued_on DESC, invoices.id DESC LIMIT %(most)s""",
        {"ids": ids},
    )


def shipment(conn: Connection, key: str) -> Row | None:
    rows = _rows(
        conn,
        """SELECT ref, known, carrier_id, agreed_price, currency, billed_on, billed_by_another
           FROM assistant.shipments WHERE ref = %(key)s""",
        {"key": key},
    )
    return rows[0] if rows else None


def carrier_exists(conn: Connection, carrier: str) -> bool:
    question = "SELECT id FROM assistant.carriers WHERE id = %(carrier)s"
    return bool(_rows(conn, question, {"carrier": carrier}))


def looks_like_an_account(conn: Connection, typed: str) -> bool:
    """Whether the views would hide it for its shape alone. Never whether it is one we know."""
    question = "SELECT assistant.holds_account(%(typed)s, '{}') AS it_does"
    [row] = _rows(conn, question, {"typed": typed})
    return bool(row["it_does"])


# Suggestions


def save_suggestion(
    conn: Connection, document_id: int, action: str, why: str, person: Person
) -> None:
    conn.execute(
        """INSERT INTO assistant.suggestions (document_id, action, why, person_id, person_name)
           VALUES (%s, %s, %s, %s, %s)""",
        (document_id, action, why, person.id, person.name),
    )


# Counts, of the documents that arrived from the first moment up to the second


def outcomes(conn: Connection, start: datetime, end: datetime) -> list[Row]:
    return _rows(
        conn,
        """SELECT outcome, count(*) AS documents FROM assistant.documents
           WHERE received_at >= %(start)s AND received_at < %(end)s
           GROUP BY outcome ORDER BY count(*) DESC, outcome""",
        {"start": start, "end": end},
    )


def carriers(conn: Connection, start: datetime, end: datetime) -> list[Row]:
    """Those we do not know are one row, because a sender can make up as many as it likes."""
    return _rows(
        conn,
        """WITH counted AS (
               SELECT CASE WHEN carrier_known THEN carrier_id END AS carrier,
                      count(*) AS documents,
                      count(*) FILTER (WHERE outcome = 'needs_person') AS waiting
               FROM assistant.documents
               WHERE received_at >= %(start)s AND received_at < %(end)s
               GROUP BY 1
           )
           SELECT carrier, name, documents, waiting
           FROM counted LEFT JOIN assistant.carriers ON carriers.id = carrier
           ORDER BY documents DESC, carrier LIMIT %(most)s""",
        {"start": start, "end": end},
    )


def reason_counts(conn: Connection, start: datetime, end: datetime) -> list[Row]:
    """How many documents have it, however often each of them does."""
    return _rows(
        conn,
        """SELECT code AS reason, count(DISTINCT document_id) AS documents
           FROM assistant.document_reasons
                JOIN assistant.documents ON documents.id = document_id
           WHERE received_at >= %(start)s AND received_at < %(end)s
           GROUP BY code ORDER BY count(DISTINCT document_id) DESC, code""",
        {"start": start, "end": end},
    )
