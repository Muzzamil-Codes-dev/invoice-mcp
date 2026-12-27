"""Signs in through the browser and asks the server what is waiting. No AI.

Run it with: uv run python -m demo.ask
"""

import asyncio
import sys
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

import httpx2
from mcp import Client, MCPError
from mcp.client.oauth import (
    BrowserAuth,
    OAuthError,
    OAuthUnavailableError,
    RegisteredClient,
    ServerSettings,
)
from mcp.client.streamable_http import streamable_http_client

from invoice_mcp.passes import ADDRESS, ISSUER

RETURN_ADDRESS = "http://127.0.0.1:8766/callback"


def browser_sign_in(open_url: Callable[[str], Awaitable[object]] | None = None) -> BrowserAuth:
    """The toolkit does the sign-in itself, with PKCE, when the server first answers 401."""
    settings = ServerSettings(
        client=RegisteredClient(issuer=ISSUER, client_id="demo"),
        redirect_uri=RETURN_ADDRESS,
        allow_fixed_redirect_uri=True,  # Keycloak only sends people back to this one address
        authorization_params={"prompt": "login"},  # ask who it is, also if someone is signed in
    )
    return BrowserAuth(
        "Northgate demo",
        server_settings={ADDRESS: settings},
        open_url=open_url,
    )


async def ask(sign_in: BrowserAuth) -> dict[str, Any]:
    async with httpx2.AsyncClient(auth=sign_in, timeout=30) as http:
        try:
            async with Client(streamable_http_client(ADDRESS, http_client=http)) as client:
                result = await client.call_tool("list_waiting", {})
        finally:
            # Signs out again, so that the next question can come from someone else.
            await sign_in.for_server(ADDRESS).delete_tokens()
    if result.is_error or result.structured_content is None:
        raise RuntimeError("The server did not say what is waiting.")
    answer: dict[str, Any] = result.structured_content
    return answer


def main() -> int:
    try:
        answer = asyncio.run(ask(browser_sign_in()))
    # With a star, because the toolkit can put an error in a group.
    except* httpx2.TransportError:
        problem = "Could not connect to the server. Is it running?"
    except* OAuthError as errors:
        problem = _sign_in_problem(errors)
    except* (MCPError, RuntimeError):
        problem = "The server could not answer. Its own output may say why."
    except* KeyboardInterrupt:
        problem = "Stopped."
    else:
        for name, value in answer.items():
            print(f"{name}: {value}")
        return 0
    print(problem, file=sys.stderr)
    return 1


def _sign_in_problem(errors: ExceptionGroup[OAuthError]) -> str:
    if errors.subgroup(lambda error: getattr(error, "reason", "") == "port_unavailable"):
        port = urlsplit(RETURN_ADDRESS).port
        return f"Port {port} is in use, and the sign-in needs it. Is another demo still waiting?"
    if errors.subgroup(OAuthUnavailableError):
        return "Could not sign in. Is Keycloak running?"
    return "The sign-in was not finished. Please try again."


if __name__ == "__main__":
    sys.exit(main())
