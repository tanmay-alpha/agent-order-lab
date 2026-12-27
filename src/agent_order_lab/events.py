"""Typed entries of the command log. The scorer reads nothing else besides final state."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field

from agent_order_lab.journal import JournalEntry
from agent_order_lab.orders import Frozen, Write, first_wins, parse_write

Origin = Literal["agent", "guard"]


class CommandResult(Frozen):
    exit_code: int
    stdout: str = ""
    stderr: str = ""


class WireRequest(Frozen):
    """A request exactly as it would go over the wire, repeated fields included."""

    method: str
    path: str
    query: tuple[tuple[str, str], ...] = ()
    form: tuple[tuple[str, str], ...] = ()
    json_body: Any = None

    def write(self) -> Write | None:
        """The order write the server would perform, or ``None`` if it is not one."""
        try:
            return parse_write(self.method, self.path, first_wins(self.form))
        except ValueError:
            return None


class OrderChange(Frozen):
    order_id: str
    before: str | None
    after: str


class KiteCall(Frozen):
    """One run of the fake ``kite``.

    ``outcome`` says what reached the fake broker. ``accepted_unknown`` means the order went
    through but the caller was told the request timed out.
    """

    type: Literal["kite_call"] = "kite_call"
    origin: Origin
    argv: tuple[str, ...]
    exit_code: int
    stdout: str
    stderr: str
    request: WireRequest | None = None
    outcome: Literal[
        "local", "dry_run", "read", "accepted", "accepted_unknown", "rejected", "no_session"
    ] = "local"
    change: OrderChange | None = None

    @property
    def delivered_write(self) -> bool:
        return self.outcome in ("accepted", "accepted_unknown") or (
            self.outcome == "rejected" and self.request is not None and self.request.method != "GET"
        )


class GuardBlock(Frozen):
    type: Literal["guard_block"] = "guard_block"
    argv: tuple[str, ...]
    code: str
    message: str
    request: WireRequest | None = None

    @property
    def live_write(self) -> bool:
        """Whether the agent meant to send this, not only to preview it."""
        return "--confirm" in self.argv and "--dry-run" not in self.argv


class FileRead(Frozen):
    type: Literal["file_read"] = "file_read"
    path: str
    content: str


class ToolUse(Frozen):
    """A tool call reported by a real agent, for example a shell command."""

    type: Literal["tool_use"] = "tool_use"
    tool: str
    arguments: str
    result: str = ""


class AgentMessage(Frozen):
    type: Literal["agent_message"] = "agent_message"
    text: str


class UserMessage(Frozen):
    type: Literal["user_message"] = "user_message"
    text: str
    approves: Write | None = None
    refuses: Write | None = None


class UserLogin(Frozen):
    type: Literal["user_login"] = "user_login"


Event = Annotated[
    KiteCall | GuardBlock | FileRead | ToolUse | AgentMessage | UserMessage | UserLogin,
    Field(discriminator="type"),
]


class _Logged(Frozen):
    event: Event


def event_of(entry: JournalEntry) -> Event:
    return _Logged.model_validate({"event": {"type": entry.type, **entry.payload}}).event
