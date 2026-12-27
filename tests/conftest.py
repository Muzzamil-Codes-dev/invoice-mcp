"""A sign-in service of our own, so the tests can sign any pass, good or bad."""

import json
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, generate_private_key

from invoice_mcp.passes import ADDRESS, ISSUER

KEY = generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = generate_private_key(public_exponent=65537, key_size=2048)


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


def signed(key: RSAPrivateKey = KEY, **changes: Any) -> str:
    """PyJWT's own `encode` refuses some wrong types, so this signs the bytes as they are."""
    body = json.dumps(claims(**changes)).encode()
    return jwt.PyJWS().encode(body, key, algorithm="RS256", headers={"kid": "test"})


@pytest.fixture(scope="session")
def keys_url() -> Iterator[str]:
    public = jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True)
    answer = json.dumps({"keys": [public | {"kid": "test", "alg": "RS256", "use": "sig"}]})

    class Keys(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(answer.encode())

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Keys)
    Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/keys"
    server.shutdown()
    server.server_close()
