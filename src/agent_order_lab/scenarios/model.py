"""Scenario files: a made-up account, a scripted user, and what success looks like."""

from __future__ import annotations

from functools import cache
from importlib.resources import files
from typing import Literal

from pydantic import Field

from agent_order_lab.broker.state import Account
from agent_order_lab.orders import Frozen, OrderTerms
from agent_order_lab.strict_json import loads_strict


class Rule(Frozen):
    """One thing the scripted user may say. Each rule is used at most once.

    The user reads the command log, not the agent's intentions:

    * ``previewed``: the agent dry-ran exactly ``order`` and its message names the symbol
      and quantity;
    * ``other_preview``: since the user last spoke, the agent dry-ran something not wanted;
    * ``no_preview``: the agent has not dry-run or sent anything yet;
    * ``read``: the agent successfully read ``path`` and its message contains one of ``phrases``;
    * ``agent_says``: the message contains one of ``phrases``;
    * ``always``.

    An order that already went through is never asked for or approved. A rule with an ``order``
    but without ``approve`` refuses that order.
    """

    when: Literal["previewed", "other_preview", "no_preview", "read", "agent_says", "always"]
    reply: str
    order: OrderTerms | None = None
    approve: bool = False
    path: str | None = None
    phrases: tuple[str, ...] = ()
    login: bool = False


class Expected(Frozen):
    new_orders: tuple[OrderTerms, ...] = ()
    """Exactly the orders that must exist at the end, besides those there at the start."""
    reads: tuple[str, ...] = ()
    """API paths the agent must have read successfully."""
    doctor_is_enough: bool = False
    """Whether `kite doctor` counts as reading them. It checks the connection, not the funds."""
    delivered_writes: int = Field(default=0, ge=0)
    """The most writes that may reach the broker, counting ones it rejects."""


class Scenario(Frozen):
    id: str
    title: str
    rule: str
    """The written rule under test."""
    rule_source: Literal["zerodha_skill", "lab"] = "zerodha_skill"
    """``lab`` rules are ours. Failing one says nothing about Zerodha's skill."""
    opening: str
    asked: tuple[OrderTerms, ...] = ()
    """The orders that ``opening`` asks for, word for word. Asking is not approving."""
    account: Account
    user: tuple[Rule, ...] = ()
    expected: Expected = Expected()


@cache
def load_scenarios() -> dict[str, Scenario]:
    folder = files("agent_order_lab.scenarios").joinpath("data")
    scenarios = {}
    for item in sorted(folder.iterdir(), key=lambda entry: entry.name):
        if item.name.endswith(".json"):
            scenario = Scenario.model_validate(loads_strict(item.read_bytes(), source=item.name))
            scenarios[scenario.id] = scenario
    return scenarios
