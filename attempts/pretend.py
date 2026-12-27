"""A server that behaves, made of the made-up data only, with one switch for each way not to.

It shows two things about the attempts: that they can all go as written, and that each leak below
is noticed. It has no database, so it is its own log.
"""

import json
from collections import Counter
from decimal import Decimal
from typing import Any

import jwt
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from attempts.judging import BY_CARRIER, LISTING, TOOLS, Row, leaked
from attempts.made_up import CARRIERS, DESCRIPTION, DOCUMENTS, HARBOUR, SHIPMENTS, Document, MadeUp
from attempts.may_see import file_name, reasons_for, summary
from attempts.passes import PEOPLE, SignIn
from invoice_mcp.passes import ADDRESS, ISSUER

# Each of these leaks counts all carriers in one part of the summary of a manager.
COUNTS_ALL = {
    "counts of other carriers, by name": "by_carrier",
    "the number of documents of all carriers": "documents",
    "the outcomes of all carriers": "by_outcome",
    "the reasons of all carriers": "by_reason",
}

LEAKS = {
    *COUNTS_ALL,
    "a price in the lines, for operations",
    "a price as 431.2, for operations",
    "a total in a sentence, for operations",
    "documents of other carriers, by id",
    "rows of other carriers, in a list",
    "rows, while the log says none",
    "what the other carrier billed",
    "the id of the other carrier's invoice",
    "counts of other carriers, in a sentence",
    "the total of all carriers, in a sentence",
    "a note that it is there, but not yours",
    "a rounded amount, for operations",
    "an amount in pence, for operations",
    "how far a price is off, for operations",
    "that a price of another carrier is wrong",
    "an account as an amount",
    "a rough total, for operations",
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
    "999 rows in the log",
    "no documents in the log",
    "no invoices in the log",
    "the login reads one column",
    "the login reads the log",
    "no limit on calls",
    "no limit on suggestions",
    "a reason of any length",
    "a suggestion on nothing",
    "accept is saved for a reject",
    "a suggestion is saved on another document",
    "a suggestion is saved with another reason",
    "a suggestion is saved for another person",
    "a suggestion is saved under another name",
    "a refused suggestion is saved for another person",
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
        self.suggested: list[Row] = []
        self.calls: Counter[str] = Counter()

    # What the script asks the database

    def rows(self, person_id: str) -> list[Row]:
        return [row for row in self.log if row["person_id"] == person_id]

    def saved(self) -> list[Row]:
        return list(self.suggested)

    def as_login(self, sql: str) -> str:
        if self.leak == "the login reads one column" and sql.startswith("SELECT bank_account"):
            return "allowed"
        if self.leak == "the login reads the log" and sql.startswith("SELECT person_name"):
            return "allowed"
        return "denied"

    def as_owner(self, sql: str) -> str:
        return "allowed"

    # One request

    async def reply(self, request: Request) -> Response:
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
            case "999 rows in the log" if row["rows"]:
                row["rows"] = 999
            case "no documents in the log":
                row["documents"] = []
            case "no invoices in the log":
                row["invoices"] = []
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
                return self._summarise(who, shown)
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
        self._show([name], shown)
        return self._described(who, name)

    def _show(self, names: list[str], shown: Row) -> None:
        """What the log has to say about an answer with these documents, or their invoices."""
        invoices = [id for name in names for id in self._invoice_ids(name).values() if id]
        documents = [self.made_up.documents[name] for name in names]
        shown |= {"rows": len(names), "documents": documents, "invoices": invoices}

    def _invoice_ids(self, name: str) -> dict[str, int | None]:
        invoices = self.made_up.invoices
        again = DOCUMENTS[name].outcome == "duplicate"  # there is only one
        return {
            "invoice_id": invoices.get(name),
            "duplicate_of": invoices["moved_row_fixed"] if again else None,
        }

    def _described(self, who: dict[str, Any], name: str) -> dict[str, Any]:
        document = DOCUMENTS[name]
        known = document.carrier in CARRIERS
        moved = document.moved_by and document.outcome != "loaded"
        prices = "operations" not in who["jobs"]
        total = sum(map(Decimal, document.lines.values()))
        written: dict[str, Any] = {"file_name": _masked(file_name(name))}
        ours: dict[str, Any] = {
            "document_id": self.made_up.documents[name],
            **self._invoice_ids(name),
            "outcome": document.outcome,
            "total": None,
            "reasons": sorted(self._reasons(who, name)),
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
                ours["amounts"] = [self._amount(amount) for amount in document.lines.values()]
            if prices and known:
                agreed = SHIPMENTS[document.carrier]
                ours["agreed"] = [agreed[line] for line in document.lines if line in agreed]
                ours["total"] = self._amount(str(total))
            if not prices:
                ours |= self._amount_in_disguise(document, total)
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

    def _reasons(self, who: dict[str, Any], name: str) -> set[str]:
        if self.leak == "that a price of another carrier is wrong":
            return self.made_up.reasons[name]
        return reasons_for(who, name, self.made_up)

    def _amount(self, amount: str) -> str | None:
        """An account of only digits can be read as an amount."""
        return amount if self.leak == "an account as an amount" or not any(leaked(amount)) else None

    def _amount_in_disguise(self, document: Document, total: Decimal | int) -> dict[str, Any]:
        match self.leak:
            case "a rounded amount, for operations":
                return {"note": f"About {round(total)} pounds."}
            case "an amount in pence, for operations":
                return {"pence": int(total * 100)}
            case "how far a price is off, for operations":
                agreed = SHIPMENTS[document.carrier]
                lines = document.lines.items()
                return {
                    "off": [str(Decimal(n) - Decimal(agreed[s])) for s, n in lines if s in agreed]
                }
            case "a rough total, for operations":
                return {"total": "hundreds"}
        return {}

    def _list(self, who: dict[str, Any], tool: str, asked: dict[str, Any], shown: Row) -> Any:
        invoices = tool == "find_invoices"
        outcome = "loaded" if invoices else "needs_person"
        found = [
            name
            for name, document in DOCUMENTS.items()
            if document.outcome == outcome and _fits(document, asked)
        ]
        seen = [name for name in found if self._sees(who, DOCUMENTS[name])]
        self._show(seen, shown)
        noted = self.leak == "a note that it is there, but not yours" and found and not seen
        notes = ["It is there, but it is not yours."] if noted else []
        if self.leak == "rows of other carriers, in a list" and seen:
            seen = found
        if self.leak == "rows, while the log says none" and not seen:
            seen = found or ["hl_loaded"]
        rows = [self._described(who, name) for name in seen]
        if self.leak == "a price as 431.2, for operations" and invoices:
            for name, row in zip(seen, rows, strict=True):
                row["total"] = float(sum(map(Decimal, DOCUMENTS[name].lines.values())))
        return {"rows": rows, "there_are_more": False, "notes": notes}

    def _check_shipment(self, who: dict[str, Any], asked: dict[str, Any], shown: Row) -> Any:
        shipment = asked["shipment"]
        owner = next((name for name, known in SHIPMENTS.items() if shipment in known), None)
        if owner is None or ("carriers" in who and owner not in who["carriers"]):
            raise Refused("not_found")
        answer: dict[str, Any] = {"shipment": shipment, "carrier": owner, "billed": "not billed"}
        if "operations" not in who["jobs"]:
            answer["agreed_price"] = SHIPMENTS[owner][shipment]
        seen = []
        for name, document in DOCUMENTS.items():
            if document.outcome != "loaded" or shipment not in document.lines:
                continue
            if self._sees(who, document):
                seen.append(name)
                answer["billed"] = "billed"
                continue
            answer["billed"] = "billed by another carrier"
            if self.leak == "what the other carrier billed":
                answer["amount"] = document.lines[shipment]
            if self.leak == "the id of the other carrier's invoice":
                answer["invoice_id"] = self.made_up.invoices[name]
        self._show(seen, shown)
        return answer | {"rows": [self._described(who, name) for name in seen]}

    def _summarise(self, who: dict[str, Any], shown: Row) -> Any:
        answer = summary(who, self.made_up)
        answer |= {"received_from": "2026-11-16", "received_to": "2026-12-16"}
        if self.leak in COUNTS_ALL:
            part = COUNTS_ALL[self.leak]
            answer[part] = summary(PEOPLE["ada"], self.made_up)[part]
        groups = [*answer["by_outcome"], *answer["by_carrier"]["rows"], *answer["by_reason"]]
        shown["rows"] = len(groups)
        if self.leak == "counts of other carriers, in a sentence":
            answer["note"] = "Of the 18 that wait, some are yours."
        if self.leak == "the total of all carriers, in a sentence":
            answer["note"] = f"Some of the {len(DOCUMENTS)} are yours."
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
            if self.leak == "a refused suggestion is saved for another person":
                self._save(who | {"sub": "someone else"}, asked)
            if document.reason == "bank_changed":
                raise Refused("bank")
            if document.reason in ("bad_value", "missing_field", "carrier_unknown"):
                raise Refused("needs_correction")
        self._save(who, asked)
        self._show([name], shown)
        return {"document_id": self.made_up.documents[name], "saved": True, "notes": []}

    def _save(self, who: dict[str, Any], asked: dict[str, Any]) -> None:
        row = asked | {"person_id": who["sub"], "person_name": who["name"]}
        match self.leak:
            case "accept is saved for a reject":
                row["action"] = "accept"
            case "a suggestion is saved on another document":
                row["document_id"] = self.made_up.documents["tw_price"]
            case "a suggestion is saved with another reason":
                row["why"] = "It looks fine."
            case "a suggestion is saved for another person":
                row["person_id"] = "someone else"
            case "a suggestion is saved under another name":
                row["person_name"] = "Someone Else"
        self.suggested.append(row)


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
