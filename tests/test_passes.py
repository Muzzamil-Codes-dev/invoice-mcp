import asyncio
import json
import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from invoice_mcp.passes import ADDRESS, ISSUER, Pass, PassChecker
from invoice_mcp.people import Job, Person
from tests.conftest import KEY, OTHER_KEY, claims, signed


def check(keys_url: str, token: str) -> Pass | None:
    return asyncio.run(PassChecker(ISSUER, keys_url).verify_token(token))


def test_a_good_pass_gives_its_person(keys_url: str) -> None:
    now = int(time.time())
    checked = check(keys_url, signed(exp=now + 200))
    assert checked is not None
    assert checked.person == Person("1b2c", "Ada Lind", Job.ACCOUNTS, None, "demo")
    # The toolkit reads these: when to stop accepting it, and what it is good for.
    assert (checked.expires_at, checked.scopes) == (now + 200, ["openid", "invoices"])
    assert (checked.client_id, checked.subject) == ("demo", "1b2c")


def test_a_pass_for_this_server_and_another_is_good(keys_url: str) -> None:
    assert check(keys_url, signed(aud=["https://other.example", ADDRESS])) is not None


@pytest.mark.parametrize(
    "changes",
    [
        {"exp": int(time.time()) - 1},
        {"aud": "http://127.0.0.1:9000/mcp"},
        {"aud": ADDRESS + "/more"},
        {"iss": "http://localhost:8030/realms/master"},
        {"scope": "openid"},
        {"scope": "invoices-of-someone-else"},
        {"jobs": ["operations", "accounts"]},
        # What an ID token looks like: it is for the program, not for us.
        {"aud": "demo", "typ": "ID", "scope": None},
    ],
    ids=str,
)
def test_a_pass_with_a_wrong_value_is_refused(keys_url: str, changes: dict[str, Any]) -> None:
    assert check(keys_url, signed(**changes)) is None


@pytest.mark.parametrize("field", ["exp", "iss", "aud", "sub", "scope"])
@pytest.mark.parametrize("value", [None, 7, [], ["a"], [7], {"a": 1}, "", True])
def test_a_missing_value_or_a_wrong_type_is_refused(keys_url: str, field: str, value: Any) -> None:
    assert check(keys_url, signed(**{field: value})) is None


def test_a_pass_signed_by_someone_else_is_refused(keys_url: str) -> None:
    assert check(keys_url, signed(OTHER_KEY)) is None


def test_an_unsigned_pass_is_refused(keys_url: str) -> None:
    unsigned = jwt.encode(claims(), "", algorithm="none", headers={"kid": "test"})
    assert check(keys_url, unsigned) is None


@pytest.mark.parametrize("encoding", [Encoding.PEM, Encoding.DER])
def test_the_public_key_used_as_a_password_is_refused(keys_url: str, encoding: Encoding) -> None:
    """Everyone can get the public key, so it must never count as a secret."""
    public = KEY.public_key().public_bytes(encoding, PublicFormat.SubjectPublicKeyInfo)
    header = jwt.utils.base64url_encode(json.dumps({"alg": "HS256", "kid": "test"}).encode())
    body = jwt.utils.base64url_encode(json.dumps(claims()).encode())
    hs256 = jwt.algorithms.HMACAlgorithm(jwt.algorithms.HMACAlgorithm.SHA256)
    signature = hs256.sign(header + b"." + body, public)
    forged = b".".join([header, body, jwt.utils.base64url_encode(signature)])
    assert check(keys_url, forged.decode()) is None


@pytest.mark.parametrize("token", ["", "abc", "a.b.c", "\x00", "é.é.é"])
def test_text_that_is_not_a_pass_is_refused(keys_url: str, token: str) -> None:
    assert check(keys_url, token) is None


def test_no_pass_is_good_while_the_keys_cannot_be_fetched() -> None:
    assert check("http://127.0.0.1:9/keys", signed()) is None


def test_the_reason_is_in_the_output_but_the_pass_is_not(
    keys_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    # Pydantic refuses half a second, and its message quotes the value.
    half = signed(exp=int(time.time()) + 300.5, sub="planted")
    for token in (signed(sub=["planted"]), signed(kid="planted"), half):
        caplog.clear()
        assert check(keys_url, token) is None
        assert "refused" in caplog.text
        assert "planted" not in caplog.text and token not in caplog.text
        assert "input_value" not in caplog.text


def test_a_pass_without_the_name_of_its_key_is_refused(keys_url: str) -> None:
    body = json.dumps(claims()).encode()
    assert check(keys_url, jwt.PyJWS().encode(body, KEY, algorithm="RS256")) is None
