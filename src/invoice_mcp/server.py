"""Puts the server together: the pass check, the allowed hosts, the gate and the tools."""

import logging
from collections.abc import Callable, Sequence
from typing import Any

from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.applications import Starlette

from invoice_mcp.gate import Gate, current_call, watched
from invoice_mcp.passes import ADDRESS, HOST, ISSUER, PORT, SCOPE, PassChecker, current_person
from invoice_mcp.store import DEFAULT_URL


def create_app(
    issuer: str = ISSUER,
    keys_url: str | None = None,
    database_url: str = DEFAULT_URL,
    tools: Sequence[Callable[..., Any]] | None = None,
) -> Starlette:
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
    # In front of what the toolkit puts there itself, which can refuse a call before we log it.
    server.middleware.insert(0, Gate(database_url).middleware)
    # It prints errors with their text, which can quote an invoice. The gate says what went wrong.
    logging.getLogger("mcp.server.mcpserver.server").disabled = True
    for tool in tools or (who_am_i,):
        server.add_tool(watched(tool))
    return server.streamable_http_app(
        json_response=True,
        stateless_http=True,  # nothing is remembered between requests, so nothing can mix
        # No origins: a web page has no business here, only programs do.
        transport_security=TransportSecuritySettings(
            allowed_hosts=[f"{HOST}:{PORT}"], allowed_origins=[]
        ),
    )


def who_am_i() -> dict[str, Any]:
    """Who the server thinks is asking, and which carriers they may see."""
    person = current_person()
    current_call().showed(rows=0, documents=[], invoices=[])
    return {
        "name": person.name,
        "job": person.job.value,
        "carriers": "all" if person.carriers is None else sorted(person.carriers),
        "program": person.client,
    }
