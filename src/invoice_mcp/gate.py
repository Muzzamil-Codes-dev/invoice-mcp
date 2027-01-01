"""Every call of a tool goes through here: speed, job, one transaction, log.

It knows the names of the tools and of their inputs, and nothing about what they do. The last two
functions, `middleware` and `watched`, are where the toolkit comes in. The rest does not know it.
"""

import functools
import logging
import traceback
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable, Mapping, Set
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
from mcp.shared.exceptions import MCPError
from mcp_types import METHOD_NOT_FOUND
from mcp_types.methods import serialize_server_result

from invoice_mcp.passes import current_person
from invoice_mcp.people import TOOLS, Person, allowed
from invoice_mcp.store import LogRow, Store, connect

CALLS_A_MINUTE = 60
SUGGESTIONS_AN_HOUR = 20
MOST_CONNECTIONS = 20  # Postgres takes 100 by default, and the invoice page needs some too

# What an assistant needs: to get to know the server, and the tools. The toolkit offers more, such
# as streams that stay open, and one person could open as many of those as they like.
PASSED_ON = ("initialize", "server/discover", "ping")

WRONG_INPUT = "The input does not fit this tool. Check what it takes."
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
    NOT_WAITING = "not_waiting"
    NEEDS_CORRECTION = "needs_correction"
    BANK = "bank"
    ERROR = "error"


class Refused(Exception):
    """A tool raises it to refuse. The message is what the assistant reads."""

    def __init__(self, why: Why, message: str) -> None:
        super().__init__(message)
        self.why = why
        self.message = message


@dataclass
class Call:
    """One for each request."""

    person: Person
    store: Store  # inside the open transaction
    rows: int | None = None  # None until the tool says what it showed
    documents: list[int] = field(default_factory=list)
    invoices: list[int] = field(default_factory=list)
    started: bool = False  # the input was right, and the tool began
    error: Exception | None = None  # what the tool raised

    def showed(self, *, rows: int, documents: list[int], invoices: list[int]) -> None:
        """Every tool has to say this before it answers, for the log. The last two are ids."""
        self.rows, self.documents, self.invoices = rows, documents, invoices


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


def _report(what: str, error: Exception) -> None:
    """The kind of error and where, on one line. Not its text, which can quote an invoice."""
    steps = traceback.extract_tb(error.__traceback__)
    where = " > ".join(f"{Path(step.filename).name}:{step.lineno}" for step in steps)
    log.error("%s: %s at %s", what, type(error).__name__, where)


class Gate:
    def __init__(self, database_url: str, takes: Mapping[str, Set[str]]) -> None:
        self._database_url = database_url
        self._takes = takes  # for each tool the names of its inputs
        self._calls = Limit(CALLS_A_MINUTE, seconds=60)
        self._suggestions = Limit(SUGGESTIONS_AN_HOUR, seconds=3600)
        self._speed_rows = Limit(1, seconds=60)  # or the log itself could be flooded
        self._places = Semaphore(MOST_CONNECTIONS)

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
                rows=(call and call.rows) or 0,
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
            _report(f"A call of {tool} failed", error)
            await self._write_alone(row("failed", Why.ERROR))
            raise Refused(Why.ERROR, FAILED) from None

    def _check(self, person: Person, name: object) -> None:
        if self._calls.reached(person.id):
            raise Refused(
                Why.SPEED, f"That is more than {CALLS_A_MINUTE} calls in a minute. Please wait."
            )
        if not isinstance(name, str):
            raise Refused(Why.INPUT, "The name of the tool is missing.")
        if name not in TOOLS:
            raise Refused(Why.UNKNOWN_TOOL, "There is no such tool.")
        if not allowed(person, name):
            raise Refused(Why.JOB, "This tool is not for your job.")
        if name == "suggest" and self._suggestions.reached(person.id):
            raise Refused(
                Why.SPEED,
                f"That is more than {SUGGESTIONS_AN_HOUR} suggestions in an hour. Please wait.",
            )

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
            if call.rows is None:
                raise LookupError("the tool did not say what it showed")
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

    async def middleware(
        self, ctx: ServerRequestContext[Any, Any], call_next: CallNext
    ) -> HandlerResult:
        """What the toolkit calls for every message. This way in may still change in the toolkit."""
        if ctx.request_id is None:
            return await call_next(ctx)  # a notice, such as "initialized", never runs a tool
        if ctx.method in PASSED_ON:
            answer = await call_next(ctx)
            if isinstance(answer, dict) and "capabilities" in answer:
                return answer | {"capabilities": {"tools": {}}}  # no more than we do below
            return answer
        if ctx.method not in ("tools/list", "tools/call"):
            raise MCPError(METHOD_NOT_FOUND, "This server does not do that.")

        person = current_person()
        if ctx.method == "tools/list":
            offered = await call_next(ctx)
            assert isinstance(offered, dict)
            tools = [tool for tool in offered["tools"] if allowed(person, tool["name"])]
            return offered | {"tools": tools}

        asked = ctx.params or {}

        async def run_tool() -> Answer:
            # The toolkit drops a name it does not know, such as "carier", without a word. Then a
            # whole list would look like the answer to a narrower question.
            values = asked.get("arguments")
            if isinstance(values, dict) and not values.keys() <= self._takes[asked["name"]]:
                raise Refused(Why.INPUT, WRONG_INPUT)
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
            raise Refused(Why.INPUT, WRONG_INPUT)

        try:
            return await self.answer(person, asked.get("name"), run_tool)
        except Refused as refusal:
            content = [{"type": "text", "text": refusal.message}]
            said = {"content": content, "isError": True, "resultType": "complete"}
            return serialize_server_result(ctx.method, ctx.protocol_version, said)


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
