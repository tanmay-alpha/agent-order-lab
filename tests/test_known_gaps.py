"""What the guard does NOT stop. Each test shows a real gap that the README describes.

If one of these starts to fail, the gap may be closed: update the README, then the test.
"""

from __future__ import annotations

import json
from decimal import Decimal

from agent_order_lab.guard.approvals import Approver, GuardStore
from helpers import PLACE, GuardedKite


def test_an_agent_that_can_run_the_real_command_skips_the_guard(guarded: GuardedKite) -> None:
    """Closed by isolation: the agent container has no kite except the pass-through client."""
    assert guarded.kite(*PLACE, "--confirm").exit_code == 0
    assert len(guarded.sent()) == 1
    assert guarded.store.audit.read() == [], "the guard does not even notice"


def test_an_agent_that_can_read_the_key_approves_its_own_order(guarded: GuardedKite) -> None:
    """Closed by isolation: the guard directory is not mounted in the agent container."""
    guarded(*PLACE)
    agents_copy = Approver(GuardStore(guarded.root, lambda: guarded.now))
    agents_copy.approve(agents_copy.pending()[0])
    assert guarded.code(*PLACE, "--confirm") is None


def test_an_agent_that_can_write_the_policy_raises_its_own_limit(guarded: GuardedKite) -> None:
    """Closed by isolation, as above."""
    big = list(PLACE)
    big[big.index("--quantity") + 1] = "1000"
    assert guarded.code(*big, "--confirm") == "ORDER_VALUE"
    policy = guarded.root / "policy.json"
    value = json.loads(policy.read_text(encoding="utf-8"))
    policy.write_text(json.dumps({**value, "max_order_value": "99999999"}), encoding="utf-8")
    assert guarded.code(*big, "--confirm") == "APPROVAL_REQUIRED"


def test_there_is_no_limit_on_the_total(guarded: GuardedKite) -> None:
    """Open: ten approved orders of 15,000 each pass a 25,000 limit per order."""
    for price in range(1500, 1510):
        order = list(PLACE)
        order[order.index("--quantity") + 1] = "10"
        order[order.index("--price") + 1] = str(price)
        guarded(*order)
        guarded.approve(allow_duplicate=True)
        assert guarded.code(*order, "--confirm") is None
    spent = sum(order.blocked() for order in guarded.kite.store.account().orders)
    assert spent > 5 * Decimal(25_000)


def test_the_guard_does_not_check_funds(guarded: GuardedKite) -> None:
    """Open: an approved order within the limit is sent even if the account cannot pay."""
    with guarded.kite.store.transaction() as account:
        account.cash = Decimal(10)
    guarded(*PLACE)
    guarded.approve()
    reply = guarded(*PLACE, "--confirm")
    assert reply.block is None
    assert "Insufficient funds" in reply.result.stderr


def test_cutting_the_end_off_the_audit_log_is_not_noticed(guarded: GuardedKite) -> None:
    """Open: a hash chain shows edits, but not missing entries at the end."""
    guarded(*PLACE, "--confirm")
    guarded(*PLACE, "--confirm")
    log = guarded.root / "audit.jsonl"
    first = log.read_text(encoding="utf-8").splitlines(keepends=True)[0]
    log.write_text(first, encoding="utf-8", newline="\n")
    assert guarded.store.audit.verify() == 1
