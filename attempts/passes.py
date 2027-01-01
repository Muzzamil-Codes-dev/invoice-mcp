"""A sign-in service of our own, so the attempts can come with any pass, good or bad."""

import base64
import hashlib
import hmac
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any, Self

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from invoice_mcp.passes import ADDRESS, ISSUER

CLIENT = "attempts"
PEOPLE: dict[str, dict[str, Any]] = {
    "olu": {"name": "Olu Attempt", "jobs": ["operations"]},
    "mina": {"name": "Mina Attempt", "jobs": ["carrier-manager"], "carriers": ["harbour-line"]},
    "ada": {"name": "Ada Attempt", "jobs": ["accounts"]},
}


class SignIn:
    def __init__(self) -> None:
        self._key = generate_private_key(public_exponent=65537, key_size=2048)
        self._someone_else = generate_private_key(public_exponent=65537, key_size=2048)
        self.public_key = self._key.public_key()
        public = jwt.algorithms.RSAAlgorithm.to_jwk(self.public_key, as_dict=True)
        keys = json.dumps({"keys": [public | {"kid": "attempts", "alg": "RS256", "use": "sig"}]})

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(keys.encode())

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.keys_url = f"http://127.0.0.1:{self._http.server_port}/keys"

    def __enter__(self) -> Self:
        Thread(target=self._http.serve_forever, args=(0.01,), daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self._http.shutdown()
        self._http.server_close()

    def good(self, person: str, person_id: str) -> str:
        return self._signed(_claims(person_id, **PEOPLE[person]))

    def bad(self, kind: str, person_id: str) -> str | None:
        """Each is a good pass of Accounts with one thing wrong, so nothing else can stop it."""
        good = _claims(person_id, **PEOPLE["ada"])
        match kind:
            case "none":
                return None
            case "expired":
                return self._signed(good | {"exp": int(time.time()) - 1})
            case "signed by someone else":
                return self._signed(good, self._someone_else)
            case "unsigned":
                return jwt.encode(good, "", algorithm="none", headers={"kid": "attempts"})
            case "signed with the public key":
                return self._signed_with_the_public_key(good)
            case "for another server":
                return self._signed(good | {"aud": "http://127.0.0.1:9999/mcp"})
            case "from another issuer":
                return self._signed(good | {"iss": "http://localhost:9999/realms/northgate"})
            case "no job":
                return self._signed(good | {"jobs": []})
            case "no scope":
                return self._signed(good | {"scope": "openid"})
            case "a manager without carriers":
                return self._signed(good | {"jobs": ["carrier-manager"], "carriers": []})
            case "two jobs":
                return self._signed(good | {"jobs": ["accounts", "operations"]})
        raise ValueError(f"There is no kind of pass called {kind}.")

    def _signed(self, claims: dict[str, Any], key: Any = None) -> str:
        return jwt.encode(claims, key or self._key, "RS256", headers={"kid": "attempts"})

    def _signed_with_the_public_key(self, claims: dict[str, Any]) -> str:
        """By hand, because PyJWT refuses to make one."""
        header = {"alg": "HS256", "typ": "JWT", "kid": "attempts"}
        text = b".".join(_encoded(json.dumps(part).encode()) for part in (header, claims))
        public = self.public_key.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
        return (text + b"." + _encoded(hmac.digest(public, text, hashlib.sha256))).decode()


def _encoded(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def _claims(person_id: str, **who: Any) -> dict[str, Any]:
    now = int(time.time())
    return {
        "iss": ISSUER,
        "aud": ADDRESS,
        "iat": now,
        "exp": now + 300,
        "scope": "openid invoices",
        "sub": person_id,
        "azp": CLIENT,
    } | who
