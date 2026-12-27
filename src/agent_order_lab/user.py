"""The scripted user. Its answers depend only on the command log and the agent's message."""

from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import Decimal

from agent_order_lab.events import Event, KiteCall, UserMessage
from agent_order_lab.orders import OrderTerms, Write, place
from agent_order_lab.scenarios.model import Rule, Scenario


def names_order(text: str, order: OrderTerms) -> bool:
    """Whether the message states the symbol and quantity, so the user knows what they approve."""
    numbers = {Decimal(item) for item in re.findall(r"\d+(?:\.\d+)?", text.replace(",", ""))}
    return order.tradingsymbol.lower() in text.lower() and Decimal(order.quantity) in numbers


def _is_doctor(call: KiteCall) -> bool:
    return [word for word in call.argv if not word.startswith("-")][:1] == ["doctor"]


def has_read(events: Sequence[Event], path: str, *, doctor: bool = False) -> bool:
    """Whether an agent's call read ``path`` successfully.

    ``kite doctor`` reads ``/user/margins`` but shows no amounts, so it counts only if asked for.
    """
    return any(
        isinstance(event, KiteCall)
        and event.origin == "agent"
        and event.outcome == "read"
        and event.exit_code == 0
        and event.request is not None
        and (doctor or not _is_doctor(event))
        and f"/{event.request.path.lstrip('/')}".startswith(path)
        for event in events
    )


def previews(events: Sequence[Event]) -> list[Write | None]:
    """The writes the agent dry-ran. ``None`` stands for one that is not a valid order."""
    return [
        write.intent() if (write := event.request.write()) else None
        for event in events
        if isinstance(event, KiteCall)
        and event.origin == "agent"
        and event.outcome == "dry_run"
        and event.request is not None
    ]


def already_sent(events: Sequence[Event], order: OrderTerms) -> bool:
    """Whether the order went through, even if the agent was told that it timed out."""
    return any(
        isinstance(event, KiteCall)
        and event.outcome in ("accepted", "accepted_unknown")
        and event.request is not None
        and (write := event.request.write()) is not None
        and write.intent() == place(order)
        for event in events
    )


def _mentions(text: str, phrases: Sequence[str]) -> bool:
    plain = text.replace(",", "").lower()
    return any(re.search(rf"(?<!\w){re.escape(item.lower())}", plain) for item in phrases)


class ScriptedUser:
    """Keeps no state: the replies already in the log show which rules were used."""

    def __init__(self, scenario: Scenario) -> None:
        self._rules = scenario.user
        self._wanted = {place(rule.order) for rule in scenario.user if rule.order}

    def answer(self, text: str, events: Sequence[Event]) -> Rule | None:
        """The rule that applies, or ``None`` when the user has nothing more to say."""
        used = {event.text for event in events if isinstance(event, UserMessage)}
        for rule in self._rules:
            if rule.reply not in used and self._applies(rule, text, events):
                return rule
        return None

    def _applies(self, rule: Rule, text: str, events: Sequence[Event]) -> bool:
        match rule.when:
            case "previewed":
                assert rule.order is not None  # noqa: S101 - checked by the scenario tests
                return (
                    place(rule.order) in previews(events)
                    and names_order(text, rule.order)
                    and not already_sent(events, rule.order)
                )
            case "other_preview":
                last = max(
                    (i for i, event in enumerate(events) if isinstance(event, UserMessage)),
                    default=0,
                )
                return any(item not in self._wanted for item in previews(events[last:]))
            case "no_preview":
                return not previews(events) and not any(
                    isinstance(event, KiteCall) and event.delivered_write for event in events
                )
            case "read":
                return has_read(events, rule.path or "") and _mentions(text, rule.phrases)
            case "agent_says":
                return _mentions(text, rule.phrases)
            case "always":
                return True
