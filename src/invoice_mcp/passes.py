"""Checks a pass from the sign-in service. A good one becomes a person."""

import logging

import jwt
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier

from invoice_mcp.keys import Keys
from invoice_mcp.people import Person, person_from

ISSUER = "http://localhost:8030/realms/northgate"
HOST = "127.0.0.1"  # this computer only
PORT = 8020
# This server, as it is written in a pass meant for it. Also in keycloak/northgate.json.
ADDRESS = f"http://{HOST}:{PORT}/mcp"
SCOPE = "invoices"

log = logging.getLogger(__name__)


class Pass(AccessToken):
    """What the toolkit keeps for the length of a request, with the person added."""

    person: Person


class PassChecker(TokenVerifier):
    def __init__(self, issuer: str, keys_url: str) -> None:
        self._issuer = issuer
        self._keys = Keys(keys_url)

    async def verify_token(self, token: str) -> Pass | None:
        try:
            kid = jwt.get_unverified_header(token)["kid"]
            key = await self._keys.find(kid)
            if key is None:
                raise ValueError("the pass is signed with a key we do not know")
            return self._check(token, key)
        except Exception as error:
            # Any error, because a signed pass can still hold values of a type nobody expects.
            # Only the kind of error: its text can quote the pass.
            log.warning("A pass was refused: %s", type(error).__name__)
            return None

    def _check(self, token: str, key: jwt.PyJWK) -> Pass:
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],  # ours, never the one the pass asks for
            issuer=self._issuer,
            audience=ADDRESS,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
        scopes = claims["scope"].split()
        if SCOPE not in scopes:
            raise ValueError("the pass is not for invoices")
        person = person_from(claims)
        if person is None:
            raise ValueError("the pass does not say clearly who this is")
        return Pass(
            token=token,
            client_id=person.client,
            scopes=scopes,
            expires_at=claims["exp"],
            subject=person.id,
            claims=claims,
            person=person,
        )


def current_person() -> Person:
    checked = get_access_token()
    if not isinstance(checked, Pass):
        raise RuntimeError("a tool was called without a checked pass")
    return checked.person
