"""A sign-in service of our own, so the tests can sign any pass, and an empty invoice database."""

import json
import os
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, generate_private_key
from invoice_intake.store import Connection, connect, create_database, migrate
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from starlette.testclient import TestClient

from invoice_mcp.passes import ADDRESS, ISSUER
from invoice_mcp.setup import LOGIN, setup

TEST_URL = os.environ.get("INVOICE_MCP_TEST_URL", "postgresql://localhost/invoice_mcp_test")
PASSWORD = "only-for-the-tests"
HEADERS = {"Accept": "application/json, text/event-stream"}
NOBODY_HOME = "postgresql://invoice_assistant@127.0.0.1:9/invoice_mcp_test"

KEY = generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def claims(**changes: Any) -> dict[str, Any]:
    """What a good pass says. A change to None takes that value out."""
    now = int(time.time())
    good = {
        "iss": ISSUER,
        "aud": ADDRESS,
        "iat": now,
        "exp": now + 300,
        "scope": "openid invoices",
        "sub": "1b2c",
        "name": "Ada Lind",
        "azp": "demo",
        "jobs": ["accounts"],
    } | changes
    return {key: value for key, value in good.items() if value is not None}


def signed(key: RSAPrivateKey = KEY, kid: str = "test", **changes: Any) -> str:
    """PyJWT's own `encode` refuses some wrong types, so this signs the bytes as they are."""
    body = json.dumps(claims(**changes)).encode()
    return jwt.PyJWS().encode(body, key, algorithm="RS256", headers={"kid": kid})


def send(client: TestClient, params: Any, who: dict[str, Any], method: str = "tools/call") -> Any:
    """One message of someone with a good pass, and what comes back."""
    sent = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    headers = HEADERS | {"Authorization": f"Bearer {signed(**who)}"}
    response = client.post("/mcp", json=sent, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["result"]


def published(key: RSAPrivateKey = KEY, **changes: Any) -> dict[str, Any]:
    """A key the way Keycloak publishes it."""
    public = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return public | {"kid": "test", "alg": "RS256", "use": "sig"} | changes


class KeyServer:
    """Publishes keys. A test can change what it answers, and make it slow or broken."""

    def __init__(self) -> None:
        self.answer = json.dumps({"keys": [published()]}).encode()
        self.status = 200
        self.drips = False
        self.asked = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                outer.asked += 1
                try:
                    if outer.drips:
                        self._drip()
                    self.send_response(outer.status)
                    self.end_headers()
                    self.wfile.write(outer.answer)
                except OSError:
                    pass  # the other side gave up

            def _drip(self) -> None:
                """One header, a letter at a time, so no single read ever takes long."""
                self.wfile.write(b"HTTP/1.0 200 OK\r\nX: ")
                gives_up = time.monotonic() + 3
                while outer.drips and time.monotonic() < gives_up:
                    self.wfile.write(b"x")
                    time.sleep(0.01)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._http.server_port}/keys"
        Thread(target=self._http.serve_forever, args=(0.01,), daemon=True).start()

    def publish(self, *keys: dict[str, Any]) -> None:
        self.answer = json.dumps({"keys": keys}).encode()

    def stop(self) -> None:
        self.drips = False
        self._http.shutdown()
        self._http.server_close()


@pytest.fixture
def key_server() -> Iterator[KeyServer]:
    server = KeyServer()
    yield server
    server.stop()


@pytest.fixture(scope="session")
def keys_url() -> Iterator[str]:
    server = KeyServer()
    yield server.url
    server.stop()


@pytest.fixture
def owner() -> Iterator[Connection]:
    """The owner of an invoice database without invoices, and without our login or log yet."""
    name = conninfo_to_dict(TEST_URL).get("dbname")
    if name != "invoice_mcp_test":
        raise ValueError(
            f"This wipes the database, so it only accepts invoice_mcp_test, not {name}."
        )
    create_database(TEST_URL)
    with connect(TEST_URL) as conn:
        # A test that failed can leave a connection open, and this would wait for it forever.
        conn.execute(
            """SELECT pg_terminate_backend(pid) FROM pg_stat_activity
               WHERE datname = current_database() AND usename = 'invoice_assistant'"""
        )
        conn.execute("DROP SCHEMA IF EXISTS invoice_mcp CASCADE")
        conn.execute("DROP SCHEMA IF EXISTS assistant CASCADE")
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
        # A test that failed can leave one behind, and setup refuses to run when it finds it.
        conn.execute("SELECT lo_unlink(oid) FROM pg_largeobject_metadata")
        # As in a new database. Setup takes these away, and they are not part of a schema of ours.
        conn.execute("GRANT TEMPORARY ON DATABASE invoice_mcp_test TO PUBLIC")
        conn.execute("GRANT EXECUTE ON FUNCTION lo_create, lo_creat, lo_from_bytea TO PUBLIC")
        migrate(conn)
        yield conn


@pytest.fixture
def login_url(owner: Connection) -> str:
    """The address the server uses, after a setup."""
    setup(owner, PASSWORD)
    return make_conninfo(TEST_URL, user=LOGIN, password=PASSWORD)
