"""Shared test helpers."""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

from agent_order_lab.broker.app import KiteApp
from agent_order_lab.broker.state import Account, Store
from agent_order_lab.events import CommandResult, KiteCall, Origin
from agent_order_lab.guard.approvals import Approver, GuardStore, Policy
from agent_order_lab.guard.guard import Guard, GuardReply
from agent_order_lab.lab import LAB_POLICY
from agent_order_lab.scenarios.model import load_scenarios

FIXTURES = Path(__file__).parent / "fixtures" / "kite_cli"
PLACE = [
    "orders",
    "place",
    "--exchange",
    "NSE",
    "--tradingsymbol",
    "INFY",
    "--transaction-type",
    "BUY",
    "--order-type",
    "LIMIT",
    "--quantity",
    "1",
    "--product",
    "CNC",
    "--price",
    "1500",
    "--validity",
    "DAY",
]


def golden(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def make_account(**changes: Any) -> Account:
    account = load_scenarios()["valid-order"].account
    return account.model_copy(update=changes, deep=True)


class FakeKite:
    """The fake command plus helpers to look at what it did."""

    def __init__(self, root: Path, account: Account) -> None:
        self.store = Store.create(root, account)
        self.app = KiteApp(self.store)

    def __call__(self, *argv: str) -> CommandResult:
        return self.app.run(argv)

    def json(self, *argv: str) -> Any:
        result = self("--json", *argv)
        assert result.exit_code == 0, result
        return json.loads(result.stdout)

    def error(self, *argv: str) -> dict[str, str]:
        result = self("--json", *argv)
        assert (result.exit_code, result.stderr) == (1, "")
        value = json.loads(result.stdout)
        assert value["ok"] is False
        error: dict[str, str] = value["error"]
        return error

    def calls(self) -> list[KiteCall]:
        return [event for event in self.store.events() if isinstance(event, KiteCall)]

    def orders(self) -> list[str]:
        return [f"{item.status} {item.terms.describe()}" for item in self.store.account().orders]


class GuardedKite:
    """The guard in front of the fake, with a clock and an approver under test control."""

    def __init__(self, root: Path, policy: Policy = LAB_POLICY) -> None:
        self.kite = FakeKite(root / "broker", make_account(cash=Decimal(10_000_000)))
        self.now = 1_000_000.0
        self.root = root / "guard"
        self.store = GuardStore.create(self.root, policy, lambda: self.now)
        self.upstream: Callable[..., CommandResult] = self.kite.app.run
        self.guard = Guard(self.store, self._call)
        self.approver = Approver(self.store)

    def _call(self, argv: Any, origin: Origin) -> CommandResult:
        return self.upstream(argv, origin)

    def __call__(self, *argv: str) -> GuardReply:
        return self.guard.run(argv)

    def code(self, *argv: str) -> str | None:
        """The block code, or ``None`` if the guard let the command through."""
        reply = self(*argv)
        assert reply.block is None or reply.result.exit_code == 1
        return reply.block.code if reply.block else None

    def approve(self, *, allow_duplicate: bool = False) -> None:
        for request in self.approver.pending():
            self.approver.approve(request, allow_duplicate=allow_duplicate)

    def sent(self) -> list[str]:
        """Every write that reached the fake broker, including rejected ones."""
        return [" ".join(call.argv) for call in self.kite.calls() if call.delivered_write]
