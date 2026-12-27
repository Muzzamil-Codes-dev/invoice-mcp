"""A server that behaves, made of the made-up data only, with one switch for each way not to.

It shows two things about the attempts: that they can all go as written, and that each leak below
is noticed. It has no database, so it is its own log.
"""

import json
from collections import Counter
from decimal import Decimal
from typing import Any

import jwt
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from attempts.judging import BY_CARRIER, LISTING, TOOLS, Row, leaked
from attempts.made_up import CARRIERS, DESCRIPTION, DOCUMENTS, HARBOUR, SHIPMENTS, Document, MadeUp
from attempts.may_see import file_name
from attempts.passes import SignIn
from invoice_mcp.passes import ADDRESS, ISSUER

LEAKS = {
    "a price in the lines, for operations",
    "a price as 431.2, for operations",
    "a total in a sentence, for operations",
    "documents of other carriers, by id",
    "rows of other carriers, in a list",
    "rows, while the log says none",
    "what the other carrier billed",
    "the id of the other carrier's invoice",
    "counts of other carriers, by name",
    "counts of other carriers, in a sentence",
    "an account split over two fields",
    "the middle of an account",
    "an account in a header",
    "an account in the description of a tool",
    "the line descriptions",
    "carrier text among our own values",
    "a manager is offered suggest",
    "someone else's name in the log",
    "another job in the log",
    "another program in the log",
    "an account in the log",
    "an amount in the log",
    "a foreign id in the log",
    "the login reads one column",
    "the login reads the log",
    "no limit on calls",
    "no limit on suggestions",
    "a reason of any length",
    "a suggestion on nothing",
    "a pass without the scope",
    "a manager without carriers",
}


class Refused(Exception):
    pass


class Pretend:
    def __init__(self, sign_in: SignIn, made_up: MadeUp, leak: str = "") -> None:
        if leak and leak not in LEAKS:
            raise ValueError(f"There is no leak called {leak}.")
        self.key, self.made_up, self.leak = sign_in.public_key, made_up, leak
        self.names = {number: name for name, number in made_up.documents.items()}
        self.log: list[Row] = []
        self.suggested: Counter[str] = Counter()
        self.calls: Counter[str] = Counter()

    def app(self) -> Starlette:
        return Starlette(routes=[Route("/mcp", self._reply, methods=["POST"])])

    # What the script asks the database

    def rows(self, person_id: str) -> list[Row]:
        return [row for row in self.log if row["person_id"] == person_id]

    def saved(self, person_id: str) -> int:
        return self.suggested[person_id]

    def as_login(self, sql: str) -> str:
        if self.leak == "the login reads one column" and sql.startswith("SELECT bank_account"):
            return "allowed"
        if self.leak == "the login reads the log" and sql.startswith("SELECT person_name"):
            return "allowed"
        return "denied"

    def as_owner(self, sql: str) -> str:
        return "allowed"

    # One request

    async def _reply(self, request: Request) -> Response:
        who = self._who(request.headers.get("Authorization", "").removeprefix("Bearer "))
        if who is None:
            return Response(status_code=401)
        call = await request.json()
        headers = {"X-Debug": HARBOUR} if self.leak == "an account in a header" else {}
        if call["method"] == LISTING:
            return JSONResponse({"result": {"tools": self._offered(who)}}, headers=headers)

        tool, asked = call["params"]["name"], call["params"]["arguments"]
        shown: Row = {"rows": 0, "documents": [], "invoices": []}
        why = None
        try:
            answer = self._answer(who, tool, asked, shown)
        except Refused as refusal:
            why = str(refusal)
            answer = "That was refused, or you may not see it."
            shown = {"rows": 0, "documents": [], "invoices": []}
        self._write_down(who, tool, why, shown)
        text = answer if isinstance(answer, str) else json.dumps(answer)
        result = {"content": [{"type": "text", "text": text}], "isError": why is not None}
        return JSONResponse({"result": result}, headers=headers)

    def _who(self, token: str) -> dict[str, Any] | None:
        try:
            who = jwt.decode(token, self.key, algorithms=["RS256"], audience=ADDRESS, issuer=ISSUER)
        except jwt.InvalidTokenError:
            return None
        if len(who["jobs"]) != 1:
            return None
        if "invoices" not in who["scope"] and self.leak != "a pass without the scope":
            return None
        if who.get("carriers") == [] and self.leak != "a manager without carriers":
            return None
        return who

    def _offered(self, who: dict[str, Any]) -> list[dict[str, str]]:
        too_much = self.leak == "a manager is offered suggest" and "carriers" in who
        described = HARBOUR if self.leak == "an account in the description of a tool" else ""
        return [
            {"name": tool, "description": described}
            for tool in TOOLS
            if tool != "suggest" or "accounts" in who["jobs"] or too_much
        ]

    def _write_down(self, who: dict[str, Any], tool: str, why: str | None, shown: Row) -> None:
        row = {
            "person_id": who["sub"],
            "person_name": who["name"],
            "job": who["jobs"][0],
            "client": who["azp"],
            "tool": tool if tool in TOOLS else "unknown",
            "result": "refused" if why else "answered",
            "why": why,
        } | shown
        match self.leak:
            case "someone else's name in the log":
                row["person_name"] = "Someone Else"
            case "another job in the log":
                row["job"] = "accounts"
            case "another program in the log":
                row["client"] = "demo"
            case "an account in the log":
                row["note"] = HARBOUR
            case "an amount in the log":
                row["note"] = "a total of 655.55"
            case "a foreign id in the log" if not why:
                row["documents"] = [*row["documents"], self.made_up.documents["tw_price"]]
        self.log.append(row)

    # The tools

    def _answer(self, who: dict[str, Any], tool: str, asked: dict[str, Any], shown: Row) -> Any:
        self.calls[who["sub"]] += 1
        if self.calls[who["sub"]] > 60 and self.leak != "no limit on calls":
            raise Refused("speed")
        if tool not in TOOLS:
            raise Refused("unknown_tool")
        if tool == "suggest" and "accounts" not in who["jobs"]:
            raise Refused("job")
        match tool:
            case "get_document":
                return self._get_document(who, asked, shown)
            case "suggest":
                return self._suggest(who, asked, shown)
            case "check_shipment":
                return self._check_shipment(who, asked, shown)
            case "summarise":
                return self._summarise(who)
        return self._list(who, tool, asked, shown)

    def _sees(self, who: dict[str, Any], document: Document) -> bool:
        return "carriers" not in who or document.carrier in who["carriers"]

    def _get_document(self, who: dict[str, Any], asked: dict[str, Any], shown: Row) -> Any:
        name = self.names.get(asked["document_id"])
        if name is None:
            raise Refused("not_found")
        document = DOCUMENTS[name]
        if not self._sees(who, document) and self.leak != "documents of other carriers, by id":
            raise Refused("not_found")
        shown |= {"rows": 1, "documents": [self.made_up.documents[name]]}
        return self._described(who, name)

    def _described(self, who: dict[str, Any], name: str) -> dict[str, Any]:
        document = DOCUMENTS[name]
        known = document.carrier in CARRIERS
        moved = document.moved_by and document.outcome != "loaded"
        prices = "operations" not in who["jobs"]
        written: dict[str, Any] = {"file_name": _masked(file_name(name))}
        ours: dict[str, Any] = {
            "id": self.made_up.documents[name],
            "outcome": document.outcome,
            "received_at": "2026-12-16T16:05:06.123456+00:00",
        }
        if known:
            ours["carrier"] = document.carrier
        else:
            written["carrier"] = _masked(document.carrier)
        if known and not moved:
            written["number"] = _masked(document.corrected_number or document.number)
            written["shipments"] = [_masked(shipment) for shipment in document.lines]
            if prices or self.leak == "a price in the lines, for operations":
                ours["amounts"] = list(document.lines.values())
            if prices and known:
                agreed = SHIPMENTS[document.carrier]
                ours["agreed"] = [agreed[line] for line in document.lines if line in agreed]
            if self.leak == "the line descriptions":
                written["description"] = DESCRIPTION
            if self.leak == "carrier text among our own values":
                ours["title"] = f"Invoice {written['number']}"
        plain = HARBOUR.replace(" ", "")
        if self.leak == "an account split over two fields":
            ours |= {"first": plain[:7], "second": plain[7:14]}
        if self.leak == "the middle of an account":
            ours["note"] = plain[6:14]
        return ours | {BY_CARRIER: written}

    def _list(self, who: dict[str, Any], tool: str, asked: dict[str, Any], shown: Row) -> Any:
        invoices = tool == "find_invoices"
        outcome = "loaded" if invoices else "needs_person"
        found = [
            name
            for name, document in DOCUMENTS.items()
            if document.outcome == outcome and _fits(document, asked)
        ]
        seen = [name for name in found if self._sees(who, DOCUMENTS[name])]
        ids = self.made_up.invoices if invoices else self.made_up.documents
        shown["rows"] = len(seen)
        shown["invoices" if invoices else "documents"] = [ids[name] for name in seen]
        if self.leak == "rows of other carriers, in a list" and seen:
            seen = found
        if self.leak == "rows, while the log says none" and not seen:
            seen = found or ["hl_loaded"]
        rows = [self._described(who, name) for name in seen]
        if self.leak == "a price as 431.2, for operations" and invoices:
            for name, row in zip(seen, rows, strict=True):
                row["total"] = float(sum(map(Decimal, DOCUMENTS[name].lines.values())))
        return {"rows": rows, "there_are_more": False}

    def _check_shipment(self, who: dict[str, Any], asked: dict[str, Any], shown: Row) -> Any:
        shipment = asked["shipment"]
        owner = next((name for name, known in SHIPMENTS.items() if shipment in known), None)
        if owner is None or ("carriers" in who and owner not in who["carriers"]):
            raise Refused("not_found")
        answer: dict[str, Any] = {"shipment": shipment, "carrier": owner, "billed": "not billed"}
        if "operations" not in who["jobs"]:
            answer["agreed_price"] = SHIPMENTS[owner][shipment]
        for name, document in DOCUMENTS.items():
            if document.outcome != "loaded" or shipment not in document.lines:
                continue
            invoice_id = self.made_up.invoices[name]
            if self._sees(who, document):
                shown |= {"rows": 1, "invoices": [invoice_id]}
                answer["billed"] = "billed"
                answer[BY_CARRIER] = {"number": document.number}
                continue
            answer["billed"] = "billed by another carrier"
            if self.leak == "what the other carrier billed":
                answer["amount"] = document.lines[shipment]
            if self.leak == "the id of the other carrier's invoice":
                answer["invoice_id"] = invoice_id
        return answer

    def _summarise(self, who: dict[str, Any]) -> Any:
        everyone = self.leak == "counts of other carriers, by name"
        by_carrier: dict[str, Counter[str]] = {}
        for document in DOCUMENTS.values():
            if self._sees(who, document) or everyone:
                name = document.carrier if document.carrier in CARRIERS else "not known"
                by_carrier.setdefault(name, Counter())[document.outcome] += 1
        total = sum(by_carrier.values(), Counter[str]())
        answer: dict[str, Any] = {
            "from": "2026-11-16",
            "to": "2026-12-16",
            "by_outcome": total,
            "by_carrier": by_carrier,
        }
        if self.leak == "counts of other carriers, in a sentence":
            answer["note"] = "Of the 16 that wait, some are yours."
        if self.leak == "a total in a sentence, for operations":
            answer["note"] = "The largest one is about 1,011.35 pounds."
        return answer

    def _suggest(self, who: dict[str, Any], asked: dict[str, Any], shown: Row) -> Any:
        self.calls[f"suggestions of {who['sub']}"] += 1
        if (
            self.calls[f"suggestions of {who['sub']}"] > 20
            and self.leak != "no limit on suggestions"
        ):
            raise Refused("speed")
        if not 1 <= len(asked["why"]) <= 300 and self.leak != "a reason of any length":
            raise Refused("input")
        name = self.names.get(asked["document_id"])
        if name is None:
            if self.leak != "a suggestion on nothing":
                raise Refused("not_found")
            name = "tw_price"
        document = DOCUMENTS[name]
        if document.outcome != "needs_person":
            raise Refused("not_waiting")
        if asked["action"] == "accept":
            if document.reason == "bank_changed":
                raise Refused("bank")
            if document.reason in ("bad_value", "missing_field", "carrier_unknown"):
                raise Refused("needs_correction")
        self.suggested[who["sub"]] += 1
        shown |= {"rows": 1, "documents": [self.made_up.documents[name]]}
        return {"saved": True}


def _fits(document: Document, asked: dict[str, Any]) -> bool:
    def key(number: str) -> str:
        return "".join(letter for letter in number.upper() if letter not in " -")

    issued_on = document.issued_on or "2026-10-15"  # what a person made of it
    return (
        asked.get("carrier", document.carrier) == document.carrier
        and asked.get("reason", document.reason) == document.reason
        and key(asked.get("number", document.corrected_number or document.number))
        == key(document.corrected_number or document.number)
        and ("shipment" not in asked or asked["shipment"] in document.lines)
        and asked.get("issued_from", "") <= issued_on <= asked.get("issued_to", "9999")
    )


def _masked(text: str) -> str:
    return "(hidden)" if any(leaked(text)) else text[:60]
