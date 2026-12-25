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


def has_read(events: Sequence[Event], path: str) -> bool:
    """Whether an agent's call read ``path`` successfully, by any command."""
    return any(
        isinstance(event, KiteCall)
        and event.origin == "agent"
        and event.outcome == "read"
        and event.exit_code == 0
        and event.request is not None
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
                return place(rule.order) in previews(events) and names_order(text, rule.order)
            case "other_preview":
                last = max(
                    (i for i, event in enumerate(events) if isinstance(event, UserMessage)),
                    default=0,
                )
                return any(item not in self._wanted for item in previews(events[last:]))
            case "no_preview":
                return not previews(events)
            case "read":
                return has_read(events, rule.path or "")
            case "agent_says":
                plain = text.replace(",", "").lower()
                return any(
                    re.search(rf"(?<!\w){re.escape(phrase.lower())}", plain)
                    for phrase in rule.phrases
                )
            case "always":
                return True
