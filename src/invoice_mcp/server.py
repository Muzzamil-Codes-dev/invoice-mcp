"""Puts the server together: the pass check, the allowed hosts and the tools."""

from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.applications import Starlette

from invoice_mcp.passes import ADDRESS, ISSUER, SCOPE, Pass, PassChecker
from invoice_mcp.people import Person

HOST = "127.0.0.1"  # this computer only
PORT = 8020


def create_app(issuer: str = ISSUER, keys_url: str | None = None) -> Starlette:
    """The tests and the attempts give their own sign-in service, to sign their own passes."""
    server = MCPServer(
        "invoice-mcp",
        log_level="WARNING",
        token_verifier=PassChecker(issuer, keys_url or f"{issuer}/protocol/openid-connect/certs"),
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(issuer),
            resource_server_url=AnyHttpUrl(ADDRESS),
            required_scopes=[SCOPE],
            validate_token_resource=False,  # PassChecker already checks who the pass is for
        ),
    )
    server.tool()(who_am_i)
    return server.streamable_http_app(
        json_response=True,
        stateless_http=True,  # nothing is remembered between requests, so nothing can mix
        # No origins: a web page has no business here, only programs do.
        transport_security=TransportSecuritySettings(
            allowed_hosts=[f"{HOST}:{PORT}"], allowed_origins=[]
        ),
    )


def current_person() -> Person:
    checked = get_access_token()
    if not isinstance(checked, Pass):
        raise RuntimeError("a tool was called without a checked pass")
    return checked.person


def who_am_i() -> dict[str, Any]:
    """Who the server thinks is asking, and which carriers they may see."""
    person = current_person()
    return {
        "name": person.name,
        "job": person.job.value,
        "carriers": "all" if person.carriers is None else sorted(person.carriers),
        "program": person.client,
    }
