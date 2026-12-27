"""Three people ask the same four questions, and get different answers. No AI.

Each of them signs in through the browser. The questions are about the example files of
invoice-intake, so demo/start.sh loads those first.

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

from invoice_mcp.cli import printable
from invoice_mcp.passes import ADDRESS, ISSUER

RETURN_ADDRESS = "http://127.0.0.1:8766/callback"

# Made up, and only in the Keycloak of this demo. The passwords are in keycloak/northgate.json.
PEOPLE = {
    "olu": "Olu, operations",
    "mina": "Mina, looks after Harbour Line",
    "ada": "Ada, accounts",
}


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


async def _call(client: Client, tool: str, **values: Any) -> dict[str, Any] | str:
    """The answer, or the sentence that says why there is none."""
    result = await client.call_tool(tool, values)
    if result.is_error:
        return " ".join(part.text for part in result.content if part.type == "text")
    if result.structured_content is None:
        raise RuntimeError("The server sent an answer without anything in it.")
    answer: dict[str, Any] = result.structured_content
    return answer


async def what_waits(client: Client) -> str:
    answer = await _call(client, "list_waiting")
    if isinstance(answer, str):
        return answer
    carriers = {row["carrier"] or "one we do not know" for row in answer["rows"]}
    return f"{len(answer['rows'])} invoices, from {', '.join(sorted(carriers)) or 'nobody'}."


async def why_it_stopped(client: Client) -> str:
    waiting = await _call(client, "list_waiting", carrier="harbour-line", reason="price_differs")
    if isinstance(waiting, str):
        return waiting
    if not waiting["rows"]:
        return "No such invoice waits."
    found = await _call(client, "get_document", document_id=waiting["rows"][0]["document_id"])
    if isinstance(found, str):
        return found
    messages = [
        str(reason["written_by_the_carrier"]["message"])
        for reason in found["reasons"]["rows"]
        if reason["code"] == "price_differs"
    ]
    return messages[0]


async def _was_it_billed(client: Client, shipment: str) -> str:
    answer = await _call(client, "check_shipment", shipment=shipment)
    if isinstance(answer, str):
        return answer
    price = answer["agreed_price"]
    agreed = f"{price} {answer['currency']}" if price else "not shown"
    return f"{answer['billed'].capitalize()}. Agreed price: {agreed}."


async def shipment_of_harbour_line(client: Client) -> str:
    return await _was_it_billed(client, "NF-10007")


async def shipment_of_prairie_haul(client: Client) -> str:
    return await _was_it_billed(client, "NF-10032")


QUESTIONS = {
    "What is waiting for a person?": what_waits,
    "Why did the price of a Harbour Line invoice stop it?": why_it_stopped,
    "Was shipment NF-10007 of Harbour Line billed?": shipment_of_harbour_line,
    "Was shipment NF-10032 of Prairie Haul billed?": shipment_of_prairie_haul,
}


async def ask(sign_in: BrowserAuth) -> list[str]:
    """One person signs in, asks every question, and signs out."""
    async with httpx2.AsyncClient(auth=sign_in, timeout=30) as http:
        try:
            async with Client(streamable_http_client(ADDRESS, http_client=http)) as client:
                return [await question(client) for question in QUESTIONS.values()]
        finally:
            # Signs out again, so that the next questions can come from someone else.
            await sign_in.for_server(ADDRESS).delete_tokens()


async def ask_everyone() -> list[list[str]]:
    answers = []
    for username in PEOPLE:
        print(f"Your browser opens. Sign in as {username}, password {username}-demo-only.")
        answers.append(await ask(browser_sign_in()))
    return answers


def show(answers: list[list[str]]) -> None:
    """Each question once, with the three answers under each other."""
    widest = max(len(who) for who in PEOPLE.values())
    for number, question in enumerate(QUESTIONS):
        print(f"\n{question}")
        for who, theirs in zip(PEOPLE.values(), answers, strict=True):
            print(f"  {who.ljust(widest)}  {printable(theirs[number])}")


def main() -> int:
    try:
        answers = asyncio.run(ask_everyone())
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
        show(answers)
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
