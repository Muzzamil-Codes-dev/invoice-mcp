"""The real Keycloak, with our own made-up people. Skipped unless asked for:

docker compose up -d
uv run pytest -m keycloak
"""

import asyncio
import base64
import hashlib
import html
import json
import re
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timedelta, tzinfo
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import jwt
import pytest
import uvicorn
from invoice_intake.store import Connection

from demo.ask import ask, browser_sign_in
from demo.start import fill
from invoice_mcp.passes import ADDRESS, HOST, ISSUER, PORT, Pass, PassChecker
from invoice_mcp.server import create_app
from invoice_mcp.tools import NO_SHIPMENT

pytestmark = pytest.mark.keycloak

OPENID = f"{ISSUER}/protocol/openid-connect"
CLAUDE_CODE = {"client_id": "claude-code", "redirect_uri": "http://localhost:8765/callback"}
DEMO = {"client_id": "demo", "redirect_uri": "http://127.0.0.1:8766/callback"}
both_programs = pytest.mark.parametrize("program", [CLAUDE_CODE, DEMO], ids=["claude-code", "demo"])
VERIFIER = "a-long-random-text-that-only-the-program-knows"
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().strip("=")
PKCE = {"code_challenge": CHALLENGE, "code_challenge_method": "S256"}

REALM = json.loads((Path(__file__).parents[1] / "keycloak" / "northgate.json").read_text())
PASSWORDS = {user["username"]: user["credentials"][0]["value"] for user in REALM["users"]}


class Browser:
    """Fills in the sign-in form, the way a person would."""

    def __init__(self) -> None:
        # Keycloak marks its cookies as secure. Browsers trust localhost with them, Python does not.
        policy = DefaultCookiePolicy(secure_protocols=("http", "https"))
        self.http = httpx2.Client(timeout=20, cookies=CookieJar(policy))

    def open(self, url: str, person: str) -> str:
        """Signs in, and gives back the address that Keycloak sends the browser to."""
        page = self.http.get(url, follow_redirects=True)
        answer = self.submit(page, username=person, password=PASSWORDS[person])
        assert answer.is_redirect, f"{answer.status_code} instead of being signed in"
        return answer.headers["location"]

    def submit(self, page: httpx2.Response, **values: str) -> httpx2.Response:
        form = re.search(r'<form[^>]*action="([^"]+)"', page.text)
        assert form, f"{page.status_code} without a form at {page.url}"
        return self.http.post(html.unescape(form[1]), data=values)


def sign_in_address(**changes: str) -> str:
    asked = {"response_type": "code", "scope": "openid invoices", "state": "s", "resource": ADDRESS}
    return str(httpx2.URL(f"{OPENID}/auth", params=asked | CLAUDE_CODE | PKCE | changes))


def answer_in(address: str) -> dict[str, str]:
    return {name: values[0] for name, values in parse_qs(urlsplit(address).query).items()}


def passes_for(person: str, **changes: str) -> dict[str, Any]:
    """Signs in the way Claude Code does, and trades the code for passes."""
    address = Browser().open(sign_in_address(**changes), person)
    assert address.startswith(CLAUDE_CODE["redirect_uri"] + "?")
    return trade(grant_type="authorization_code", code=answer_in(address)["code"]).json()  # type: ignore[no-any-return]


def trade(**values: str) -> httpx2.Response:
    return httpx2.post(f"{OPENID}/token", data=CLAUDE_CODE | {"code_verifier": VERIFIER} | values)


def check(token: str) -> Pass | None:
    return asyncio.run(PassChecker(ISSUER, f"{OPENID}/certs").verify_token(token))


@pytest.fixture
def running_server(owner: Connection, login_url: str) -> Iterator[None]:
    fill(owner)
    app = create_app(database_url=login_url)
    server = uvicorn.Server(uvicorn.Config(app, HOST, PORT, log_level="warning"))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started and thread.is_alive():
        time.sleep(0.05)
    assert server.started, f"port {PORT} is taken"
    yield
    server.should_exit = True
    thread.join()


def test_the_demo_client_as_all_three_people(running_server: None) -> None:
    """One after the other in the same browser, which remembers who was there before."""
    browser = Browser()
    answers = []
    for person in ("olu", "mina", "ada"):

        async def open_url(url: str, person: str = person) -> None:
            def sign_in() -> None:
                browser.http.get(browser.open(url, person))

            await asyncio.to_thread(sign_in)

        answers.append(asyncio.run(ask(browser_sign_in(open_url))))
    everyone = "harbour-line, nordwind-spedition, one we do not know, prairie-haul"
    charged = "Line 1 charges 387.15 GBP, but the agreed price is 350.15 GBP."
    assert answers == [
        [
            f"14 invoices, from {everyone}.",
            "A line does not charge the price we agreed.",
            "Billed. Agreed price: not shown.",
            "Billed. Agreed price: not shown.",
        ],
        [
            "5 invoices, from harbour-line.",
            charged,
            "Billed. Agreed price: 1786.38 GBP.",
            NO_SHIPMENT,
        ],
        [
            f"14 invoices, from {everyone}.",
            charged,
            "Billed. Agreed price: 1786.38 GBP.",
            "Billed. Agreed price: 1178.74 USD.",
        ],
    ]


def test_what_a_pass_for_claude_code_says() -> None:
    claims = jwt.decode(passes_for("mina")["access_token"], options={"verify_signature": False})
    assert len(claims["sub"]) == 36
    assert claims["aud"] == ADDRESS
    assert claims["azp"] == "claude-code"
    assert claims["exp"] - claims["iat"] == 300
    assert claims["jobs"] == ["carrier-manager"]
    assert claims["carriers"] == ["harbour-line"]


def test_only_the_access_pass_is_accepted() -> None:
    passes = passes_for("ada")
    assert check(passes["access_token"]) is not None
    assert "aud" in jwt.decode(passes["id_token"], options={"verify_signature": False})
    assert check(passes["id_token"]) is None
    assert check(passes["refresh_token"]) is None


def test_a_pass_of_another_program_is_refused() -> None:
    """Keycloak has a page of its own where people see their details. Its pass is a real one,
    signed with the same key, but not meant for us."""
    program = {"client_id": "account-console", "redirect_uri": f"{ISSUER}/account/"}
    refused = httpx2.get(sign_in_address(**program), follow_redirects=False)
    assert answer_in(refused.headers["location"])["error"] == "invalid_scope"

    code = answer_in(Browser().open(sign_in_address(**program, scope="openid"), "ada"))["code"]
    passes = trade(grant_type="authorization_code", code=code, **program).json()
    assert check(passes["access_token"]) is None


def test_a_real_pass_stops_working(monkeypatch: pytest.MonkeyPatch) -> None:
    """The clock is moved here. That one really stops after 5 minutes was tried once by waiting."""
    token = passes_for("ada")["access_token"]
    assert check(token) is not None

    class Later(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> "Later":
            return super().now(tz) + timedelta(seconds=301)

    monkeypatch.setattr("jwt.api_jwt.datetime", Later)
    assert check(token) is None


def test_a_pass_is_renewed_without_signing_in_again() -> None:
    passes = passes_for("ada")
    first = check(passes["access_token"])
    renewed = trade(grant_type="refresh_token", refresh_token=passes["refresh_token"]).json()
    second = check(renewed["access_token"])
    assert first is not None and second is not None
    assert renewed["access_token"] != passes["access_token"]
    assert first.person == second.person


def test_staying_signed_in_for_weeks_is_not_offered() -> None:
    """MCP programs ask for `offline_access` as soon as it is offered, and are then refused."""
    offered = httpx2.get(f"{ISSUER}/.well-known/openid-configuration").json()["scopes_supported"]
    assert "invoices" in offered
    assert "offline_access" not in offered


@pytest.mark.parametrize(
    "without",
    [{"code_challenge": "", "code_challenge_method": ""}, {"code_challenge_method": "plain"}],
)
@both_programs
def test_signing_in_without_pkce_fails(program: dict[str, str], without: dict[str, str]) -> None:
    answer = httpx2.get(sign_in_address(**program | without))
    assert answer_in(answer.headers["location"])["error"] == "invalid_request"


@both_programs
def test_a_stolen_code_is_worth_nothing_without_the_programs_secret_text(
    program: dict[str, str],
) -> None:
    code = answer_in(Browser().open(sign_in_address(**program), "ada"))["code"]
    stolen = trade(grant_type="authorization_code", code=code, **program, code_verifier="w" * 43)
    assert stolen.json()["error"] == "invalid_grant"


@both_programs
@pytest.mark.parametrize(
    "address",
    [
        "http://localhost:9999/callback",
        "http://127.0.0.1:9999/callback",
        "http://localhost:8765/callback/more",
        "http://127.0.0.1:8766/callback/more",
        "https://evil.example/callback",
    ],
)
def test_no_other_return_address_is_allowed(program: dict[str, str], address: str) -> None:
    answer = httpx2.get(sign_in_address(**program | {"redirect_uri": address}))
    assert answer.status_code == 400


@both_programs
def test_a_password_cannot_be_traded_for_a_pass_directly(program: dict[str, str]) -> None:
    answer = trade(grant_type="password", username="ada", password=PASSWORDS["ada"], **program)
    assert answer.json()["error"] == "unauthorized_client"


@both_programs
@pytest.mark.parametrize(
    "action",
    [
        "UPDATE_PASSWORD",
        "CONFIGURE_TOTP",
        "CONFIGURE_RECOVERY_AUTHN_CODES",
        "webauthn-register",
        "webauthn-register-passwordless",
        "UPDATE_EMAIL",
        "delete_account",
    ],
)
def test_nobody_can_change_how_they_sign_in(program: dict[str, str], action: str) -> None:
    """Anyone can ask for these in the address. The demo passwords have to keep working."""
    browser = Browser()
    address = browser.open(sign_in_address(**program, kc_action=action), "olu")
    assert address.startswith(program["redirect_uri"] + "?"), address
    assert answer_in(address)["kc_action_status"] == "error"


@pytest.mark.parametrize(
    "change",
    [{"carriers": "acme"}, {"firstName": "Ada"}, {"email": "ada@northgate.example"}],
    ids=str,
)
def test_nobody_can_change_who_they_are(change: dict[str, str]) -> None:
    """Through the form where people edit their own details, which anyone can open."""
    browser = Browser()
    address = browser.open(sign_in_address(kc_action="UPDATE_PROFILE"), "mina")
    form = browser.http.get(address, follow_redirects=True)
    assert "This field is read only." in browser.submit(form, **change).text

    mina = check(passes_for("mina")["access_token"])
    assert mina is not None
    assert (mina.person.name, mina.person.carriers) == (
        "Mina Berg",
        frozenset({"harbour-line"}),
    )
