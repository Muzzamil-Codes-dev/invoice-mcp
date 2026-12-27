"""Every call of a tool goes through here: speed, job, one transaction, log.

It knows the names of the tools, and nothing about what they do.
"""

import functools
import logging
import traceback
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from time import monotonic
from typing import Any

from anyio import CancelScope, Semaphore
from anyio.to_thread import run_sync as in_thread
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types.methods import serialize_server_result

from invoice_mcp.passes import current_person
from invoice_mcp.people import TOOLS, Person, allowed
from invoice_mcp.store import LogRow, Store, connect

FAILED = "The server could not answer. Please try again later."

type Answer = dict[str, Any]

log = logging.getLogger(__name__)


class Why(StrEnum):
    """The only words for it in the log, so nothing that someone typed can get in."""

    SPEED = "speed"
    UNKNOWN_TOOL = "unknown_tool"
    JOB = "job"
    INPUT = "input"
    NOT_FOUND = "not_found"
    ERROR = "error"


class Refused(Exception):
    """A tool raises it to refuse. The message is what the assistant reads."""

    def __init__(self, why: Why, message: str) -> None:
        super().__init__(message)
        self.why = why
        self.message = message


@dataclass
class Call:
    """One for each request. The tool fills in what it showed, for the log."""

    person: Person
    store: Store  # inside the open transaction
    rows: int = 0
    documents: list[int] = field(default_factory=list)
    invoices: list[int] = field(default_factory=list)
    started: bool = False  # the input was right, and the tool began
    error: Exception | None = None  # what the tool raised


_call: ContextVar[Call] = ContextVar("call")


def current_call() -> Call:
    """How a tool gets its store."""
    return _call.get()


class Limit:
    """So many calls in so many seconds for each person. In memory, so a restart resets it.

    Only used on the event loop and without an await inside, so two calls cannot mix here.
    """

    def __init__(self, most: int, seconds: float) -> None:
        self.most, self.seconds = most, seconds
        self._times: defaultdict[str, deque[float]] = defaultdict(deque)

    def reached(self, person_id: str) -> bool:
        """Counts the call, unless there is no room for it."""
        now = monotonic()
        times = self._times[person_id]
        while times and now - times[0] >= self.seconds:
            times.popleft()
        if len(times) >= self.most:
            return True
        times.append(now)
        return False


class Gate:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url
        self._calls = Limit(60, seconds=60)
        self._suggestions = Limit(20, seconds=3600)
        self._speed_rows = Limit(1, seconds=60)  # or the log itself could be flooded
        # Postgres takes 100 connections by default, and the invoice page needs some too.
        self._places = Semaphore(20)

    async def middleware(
        self, ctx: ServerRequestContext[Any, Any], call_next: CallNext
    ) -> HandlerResult:
        """The only function that knows this part of the toolkit, which may still change."""
        if ctx.request_id is None or ctx.method not in ("tools/call", "tools/list"):
            return await call_next(ctx)

        person = current_person()
        if ctx.method == "tools/list":
            offered = await call_next(ctx)
            assert isinstance(offered, dict)
            tools = [tool for tool in offered["tools"] if allowed(person, tool["name"])]
            return offered | {"tools": tools}

        async def run_tool() -> Answer:
            call = current_call()
            result: HandlerResult = None
            try:
                result = await call_next(ctx)
            except Exception:
                pass  # an error, like an answer that says so, is sorted out below
            if call.error:
                raise call.error
            if isinstance(result, dict) and not result.get("isError"):
                return result
            if call.started:
                raise TypeError("the tool answered in a shape the toolkit cannot send")
            # Not the toolkit's own message, because that shows names from inside.
            raise Refused(Why.INPUT, "The input does not fit this tool. Check what it takes.")

        try:
            return await self.answer(person, (ctx.params or {}).get("name"), run_tool)
        except Refused as refusal:
            content = [{"type": "text", "text": refusal.message}]
            answer = {"content": content, "isError": True, "resultType": "complete"}
            return serialize_server_result(ctx.method, ctx.protocol_version, answer)

    async def answer(
        self, person: Person, name: object, run_tool: Callable[[], Awaitable[Answer]]
    ) -> Answer:
        """What the tool answers, or Refused. Either way there is a row in the log."""
        # Shielded, so that someone who hangs up halfway still has a row.
        with CancelScope(shield=True):
            answer = await self._answer(person, name, run_tool)
        return answer

    async def _answer(
        self, person: Person, name: object, run_tool: Callable[[], Awaitable[Answer]]
    ) -> Answer:
        started = monotonic()
        # An unknown name is input too, so it is not written down.
        tool = name if isinstance(name, str) and name in TOOLS else "unknown"

        def row(result: str, why: Why | None = None, call: Call | None = None) -> LogRow:
            return LogRow(
                person=person,
                tool=tool,
                result=result,
                why=why,
                rows=call.rows if call else 0,
                documents=call.documents if call else [],
                invoices=call.invoices if call else [],
                took_ms=int((monotonic() - started) * 1000),
            )

        try:
            self._check(person, name)
            async with self._places:
                return await self._in_a_transaction(
                    person, run_tool, lambda call: row("answered", call=call)
                )
        except Refused as refusal:
            if refusal.why is not Why.SPEED or not self._speed_rows.reached(person.id):
                await self._write_alone(row("refused", refusal.why))
            raise
        except Exception as error:
            _report("A call failed", error)
            await self._write_alone(row("failed", Why.ERROR))
            raise Refused(Why.ERROR, FAILED) from None

    def _check(self, person: Person, name: object) -> None:
        if self._calls.reached(person.id):
            raise Refused(Why.SPEED, "That is more than 60 calls in a minute. Please wait.")
        if not isinstance(name, str):
            raise Refused(Why.INPUT, "The name of the tool is missing.")
        if name not in TOOLS:
            raise Refused(Why.UNKNOWN_TOOL, "There is no such tool.")
        if not allowed(person, name):
            raise Refused(Why.JOB, "This tool is not for your job.")
        if name == "suggest" and self._suggestions.reached(person.id):
            raise Refused(Why.SPEED, "That is more than 20 suggestions in an hour. Please wait.")

    async def _in_a_transaction(
        self,
        person: Person,
        run_tool: Callable[[], Awaitable[Answer]],
        row: Callable[[Call], LogRow],
    ) -> Answer:
        # A new connection for each call takes a few milliseconds here. In return nothing of one
        # person can be left for the next, and there is no pool to run and explain.
        conn = await in_thread(connect, self._database_url)
        try:
            store = Store(conn)
            await in_thread(store.see_as, person)
            call = Call(person, store)
            _call.set(call)
            answer = await run_tool()
            await in_thread(store.finish, row(call))
            return answer
        finally:
            await in_thread(conn.close)  # what was not committed is taken back

    async def _write_alone(self, row: LogRow) -> None:
        """In a transaction of its own, because the one of the call was taken back."""

        def write() -> None:
            conn = connect(self._database_url)
            try:
                Store(conn).finish(row)
            finally:
                conn.close()

        try:
            async with self._places:
                await in_thread(write)
        except Exception as error:
            _report("The log could not be written", error)


def watched(tool: Callable[..., Any]) -> Callable[..., Any]:
    """The toolkit turns every error into text. This keeps the error itself for the gate."""

    @functools.wraps(tool)
    def run(*args: Any, **values: Any) -> Any:
        call = current_call()
        call.started = True
        try:
            return tool(*args, **values)
        except Exception as error:
            call.error = error
            raise ToolError from None  # anything else the toolkit prints, with its text

    return run


def _report(what: str, error: Exception) -> None:
    """The kind of error and where, on one line. Not its text, which can quote an invoice."""
    steps = traceback.extract_tb(error.__traceback__)
    where = " > ".join(f"{Path(step.filename).name}:{step.lineno}" for step in steps)
    log.error("%s: %s at %s", what, type(error).__name__, where)
