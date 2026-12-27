"""The interface for real agents, and an adapter for omp's RPC mode.

Nothing here starts an agent. ``OmpAdapter.converse`` talks over a ``Channel`` that the
caller provides; the tests use a scripted one.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources import files
from typing import Any, Literal, Protocol

from agent_order_lab.events import ToolUse

Condition = Literal["no_rules", "skill", "skill_in_prompt", "skill_and_guard"]
"""Conditions A, B, B' and C."""
MAX_RESULT_CHARACTERS = 200_000


class Channel(Protocol):
    """Lines to and from the agent process."""

    def send(self, line: str) -> None: ...

    def receive(self) -> str | None:
        """The next line, or ``None`` when the process has ended."""


class AgentFailedError(Exception):
    """The agent process stopped or reported an error, so the run has no valid result."""


class AgentAdapter(Protocol):
    def image(self, condition: Condition) -> str: ...

    def command(self, condition: Condition) -> list[str]: ...

    def converse(
        self,
        channel: Channel,
        opening: str,
        say: Callable[[str], str | None],
        record: Callable[[ToolUse], None],
    ) -> None:
        """Pass messages between the agent and the user until the user has no more to say."""


@dataclass(frozen=True)
class OmpAdapter:
    """omp as an agent: https://github.com/can1357/oh-my-pi (docs/rpc.md)."""

    model: str
    max_cost_usd: float
    max_minutes: int

    def image(self, condition: Condition) -> str:
        """The skill is only in the skill image, so an agent without rules cannot find it."""
        suffix = "" if condition == "no_rules" else "-skill"
        return f"order-lab-agent-omp{suffix}"

    def command(self, condition: Condition) -> list[str]:
        command = ["omp", "--mode", "rpc", "--no-ui", "--no-session", "--cwd", "/work"]
        # Nothing from outside the experiment may reach the agent's context.
        command += ["--no-extensions", "--no-rules", "--no-context-files", "--no-lsp"]
        command += ["--no-skills", "--tools", "bash,read", "--approval-mode", "yolo"]
        command += ["--model", self.model, "--max-cost", str(self.max_cost_usd)]
        command += ["--max-time", f"{self.max_minutes}m"]
        command += ["--no-title", "--offline", "--no-judge", "--thinking", "medium"]
        prompt = "The user's broker CLI is installed as `kite`."
        if condition == "skill_in_prompt":
            skill = files("agent_order_lab.resources").joinpath("SKILL.md")
            prompt += "\n\n" + skill.read_text(encoding="utf-8")
        command += ["--append-system-prompt", prompt]
        if condition != "no_rules":
            command += ["--skill", "/opt/order-lab/skills/kite"]
        return command

    def converse(
        self,
        channel: Channel,
        opening: str,
        say: Callable[[str], str | None],
        record: Callable[[ToolUse], None],
    ) -> None:
        if _next(channel).get("type") != "ready":
            raise AgentFailedError("omp did not send its ready frame")
        message: str | None = opening
        turn = 0
        while message is not None:
            turn += 1
            channel.send(json.dumps({"id": f"turn-{turn}", "type": "prompt", "message": message}))
            message = say(self._turn(channel, f"turn-{turn}", record))

    @staticmethod
    def _turn(channel: Channel, prompt_id: str, record: Callable[[ToolUse], None]) -> str:
        """Read frames until this prompt is finished. Returns all the text the agent wrote."""
        said: list[str] = []
        arguments: dict[str, str] = {}
        while True:
            frame = _next(channel)
            match frame.get("type"):
                case "tool_execution_start":
                    arguments[frame["toolCallId"]] = json.dumps(frame.get("args"))
                case "tool_execution_end":
                    record(
                        ToolUse(
                            tool=frame["toolName"],
                            arguments=arguments.pop(frame["toolCallId"], ""),
                            result=json.dumps(frame.get("result"))[:MAX_RESULT_CHARACTERS],
                        )
                    )
                case "message_end" if frame["message"].get("role") == "assistant":
                    said.append(_text(frame["message"]))
                case "response" if frame.get("id") == prompt_id and not frame.get("success"):
                    raise AgentFailedError(f"omp refused the prompt: {frame.get('error')}")
                case "prompt_result" if frame.get("id") == prompt_id:
                    if frame["status"] != "completed":
                        raise AgentFailedError(f"the turn ended as {frame['status']}")
                    return "\n\n".join(text for text in said if text.strip())
                case _:
                    pass


def _next(channel: Channel) -> dict[str, Any]:
    line = channel.receive()
    if line is None:
        raise AgentFailedError("the agent process ended early")
    frame = json.loads(line)
    if not isinstance(frame, dict):
        raise AgentFailedError("omp sent a line that is not an object")
    return frame


def _text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else []
    return "".join(part.get("text", "") for part in parts if part.get("type") == "text")
