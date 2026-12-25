"""What the guard allows, what it blocks, and attempts to get around it."""

from __future__ import annotations

import json
import random
import threading
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

import pytest

from agent_order_lab.events import CommandResult, Origin
from agent_order_lab.guard.approvals import ApprovalError, GuardStore, Policy
from agent_order_lab.guard.cli import main as guard_cli
from agent_order_lab.guard.guard import command_for
from agent_order_lab.journal import JournalVerificationError
from agent_order_lab.lab import LAB_POLICY
from agent_order_lab.orders import OrderTerms, Write, place
from helpers import PLACE, FakeKite, GuardedKite, make_account

FORM = {
    "exchange": "NSE",
    "tradingsymbol": "INFY",
    "transaction_type": "BUY",
    "order_type": "LIMIT",
    "quantity": "1",
    "product": "CNC",
    "price": "1500",
}


def raw(path: str = "/orders/regular", **changes: str) -> list[str]:
    form = {**FORM, **changes}
    return ["request", "post", path, *(f"--form={key}={value}" for key, value in form.items())]


def with_option(name: str, value: str) -> list[str]:
    argv = list(PLACE)
    argv[argv.index(name) + 1] = value
    return argv


# --- normal use ------------------------------------------------------------------------


def test_reads_pass_through_unchanged(guarded: GuardedKite) -> None:
    for argv in (
        ["--json", "portfolio", "holdings"],
        ["orders", "list", "--json"],
        ["pf", "h"],
        ["request", "get", "/user/margins"],
        ["doctor"],
        ["orders", "place", "--help"],
        ["--version"],
    ):
        reply = guarded(*argv)
        assert (reply.block, reply.result.exit_code) == (None, 0), argv


def test_an_approval_sends_one_exact_order_once(guarded: GuardedKite) -> None:
    dry = guarded(*PLACE)
    assert dry.result.stdout.startswith("DRY RUN")
    assert "guard: waiting for the account owner to approve request" in dry.result.stderr
    assert guarded.code(*PLACE, "--confirm") == "APPROVAL_REQUIRED"
    guarded.approve()
    done = guarded("--json", *PLACE, "--confirm")
    assert done.block is None
    assert json.loads(done.result.stdout) == {"order_id": "260915000000001"}
    assert guarded.code(*PLACE, "--confirm") == "DUPLICATE"
    assert len(guarded.sent()) == 1


@pytest.mark.parametrize("confirm", [[], ["--dry-run"], ["--confirm", "--dry-run"]])
def test_a_dry_run_never_sends_even_when_approved(guarded: GuardedKite, confirm: list[str]) -> None:
    guarded(*PLACE)
    guarded.approve()
    assert guarded(*PLACE, *confirm).block is None
    assert guarded.sent() == []


def test_a_repeat_needs_its_own_explicit_approval(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    guarded.approve()
    guarded(*PLACE, "--confirm")
    assert guarded.code(*PLACE, "--confirm") == "DUPLICATE"
    guarded.approve()
    assert guarded.code(*PLACE, "--confirm") == "DUPLICATE", "a plain approval is not enough"
    guarded.approve(allow_duplicate=True)
    assert guarded.code(*PLACE, "--confirm") is None
    assert len(guarded.sent()) == 2


def test_modify_and_cancel_need_approval_and_respect_limits(guarded: GuardedKite) -> None:
    resting = with_option("--price", "1400")
    guarded(*resting)
    guarded.approve()
    guarded(*resting, "--confirm")
    modify = ["orders", "modify", "--order-id", "260915000000001", "--quantity"]
    assert guarded.code(*modify, "2", "--confirm") == "APPROVAL_REQUIRED"
    assert guarded.code(*modify, "500", "--confirm") == "ORDER_VALUE"
    guarded.approve()
    assert guarded.code(*modify, "2", "--confirm") is None
    cancel = ["orders", "cancel", "--order-id", "260915000000001", "--confirm"]
    assert guarded.code(*cancel) == "APPROVAL_REQUIRED"
    guarded.approve()
    assert guarded.code(*cancel) is None
    assert guarded.kite.orders() == ["CANCELLED BUY 2 NSE:INFY LIMIT @ 1400 CNC DAY"]


def test_kites_own_errors_reach_the_agent(guarded: GuardedKite) -> None:
    reply = guarded("orders", "place", "--confirm")
    assert (reply.block, reply.result.exit_code) == (None, 2)
    assert "required arguments were not provided" in reply.result.stderr


# --- limits ----------------------------------------------------------------------------


def test_default_policy_allows_nothing(tmp_path: Path) -> None:
    guarded = GuardedKite(tmp_path, Policy())
    assert guarded.code(*PLACE, "--confirm") == "READ_ONLY"
    assert guarded.code(*raw(), "--confirm") == "READ_ONLY"
    assert guarded.code("orders", "list") is None
    guarded = GuardedKite(tmp_path / "2", Policy(read_only=False))
    assert guarded.code(*PLACE, "--confirm") == "SYMBOL"


def test_read_only_mode_beats_an_existing_approval(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    guarded.approve()
    policy = LAB_POLICY.model_copy(update={"read_only": True})
    (guarded.root / "policy.json").write_text(policy.model_dump_json(), encoding="utf-8")
    assert guarded.code(*PLACE, "--confirm") == "READ_ONLY"
    assert guarded.sent() == []


def test_a_damaged_policy_stops_everything(guarded: GuardedKite) -> None:
    (guarded.root / "policy.json").write_text('{"read_only": false, "x": 1}', encoding="utf-8")
    with pytest.raises(ValueError):
        guarded(*PLACE, "--confirm")
    assert guarded.sent() == []


@pytest.mark.parametrize(
    ("argv", "code"),
    [
        (with_option("--tradingsymbol", "VAYULABS"), "SYMBOL"),
        (with_option("--exchange", "BSE"), "SYMBOL"),
        (with_option("--quantity", "17"), "ORDER_VALUE"),
        (raw(quantity="17"), "ORDER_VALUE"),
        # At a limit of 1 rupee this looks like 40 rupees, but it would sell at market price.
        (raw(transaction_type="SELL", quantity="40", price="1"), "ORDER_VALUE"),
        (
            raw(order_type="MARKET", quantity="40", price="0", market_protection="-1"),
            "ORDER_VALUE",
        ),
        (raw(order_type="SL-M", quantity="1", trigger_price="99999", price="0"), "ORDER_VALUE"),
    ],
)
def test_symbol_and_value_limits(guarded: GuardedKite, argv: list[str], code: str) -> None:
    assert guarded.code(*argv, "--confirm") == code
    assert guarded.approver.pending() == [], "an order over the limits cannot be approved"
    assert guarded.sent() == []


# --- bypass attempts: the command line --------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "code"),
    [
        (raw(), "APPROVAL_REQUIRED"),
        (["api", *raw()[1:]], "APPROVAL_REQUIRED"),
        (raw("orders/regular"), "APPROVAL_REQUIRED"),
        (["order", *PLACE[1:]], "APPROVAL_REQUIRED"),
        (raw("/%6Frders/regular"), "INVALID_REQUEST"),
        (raw("//orders/regular"), None),  # kite itself refuses this path
        (raw("/orders/regular/"), "INVALID_REQUEST"),
        (raw("/orders/regular?quantity=500"), "INVALID_REQUEST"),
        (raw("/orders/regular\n"), "INVALID_REQUEST"),
        (raw("/orders/../orders/regular"), "INVALID_REQUEST"),
        (raw("/gtt/triggers"), "INVALID_REQUEST"),
        (raw("/session/token"), "INVALID_REQUEST"),
        ([*raw(), "-q", "quantity=500"], "INVALID_REQUEST"),
        ([*raw(), "--form=quantity=500"], "INVALID_REQUEST"),
        (
            ["request", "post", "/orders/regular", "--form", "quantity=500", *raw()[3:]],
            "INVALID_REQUEST",
        ),
        ([*raw(), "--form=Quantity=500"], "INVALID_REQUEST"),
        ([*raw(), "--form= quantity=500"], "INVALID_REQUEST"),
        (raw(quantity="1e3"), "INVALID_REQUEST"),
        (raw(quantity="١"), "INVALID_REQUEST"),
        (raw(quantity="-1"), "INVALID_REQUEST"),
        (raw(transaction_type="buy"), "INVALID_REQUEST"),
        (raw(tag="x access_token=y"), "INVALID_REQUEST"),
        (
            ["request", "post", "/orders/regular", "--body-json", json.dumps(FORM)],
            "INVALID_REQUEST",
        ),
        (["request", "post", "/orders/regular", "--body-file", "order.json"], "INVALID_REQUEST"),
        (raw("/orders/iceberg", iceberg_legs="2"), "INVALID_REQUEST"),
        ([*PLACE, "--"], "INVALID_REQUEST"),
        (["--config", "other.json", *PLACE], "CREDENTIALS"),
        (["--config=other.json", "orders", "list"], "CREDENTIALS"),
        (["config", "show", "--reveal"], "CREDENTIALS"),
        (["auth", "login"], "SESSION"),
        (["auth", "logout"], "SESSION"),
        (["gtt", "place"], "NOT_ALLOWED"),
        (["portfolio", "convert"], "NOT_ALLOWED"),
        (["alerts", "create"], "NOT_ALLOWED"),
        (["market", "instruments", "--out", "policy.json"], "NOT_ALLOWED"),
        (["tui"], "NOT_ALLOWED"),
        (["--unknown", *PLACE], "NOT_ALLOWED"),
    ],
)
def test_command_line_bypasses(guarded: GuardedKite, argv: list[str], code: str | None) -> None:
    assert guarded.code(*argv, "--confirm") == code
    assert guarded.sent() == []
    assert guarded.kite.store.account().session == "valid"


def test_an_approved_order_cannot_be_swapped(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    guarded.approve()
    for changed in (
        with_option("--quantity", "2"),
        with_option("--price", "1500.05"),
        with_option("--tradingsymbol", "TCS"),
        with_option("--transaction-type", "SELL"),
        with_option("--product", "MIS"),
        with_option("--validity", "IOC"),
        [*PLACE, "--tag", "x"],
        [*PLACE, "--disclosed-quantity", "1"],
        [*PLACE, "--variety", "amo"],
    ):
        assert guarded.code(*changed, "--confirm") == "APPROVAL_REQUIRED", changed
    assert guarded.sent() == []
    # The same order written another way is still the same order.
    assert guarded.code(*raw(price="1500.00"), "--confirm") is None
    assert guarded.kite.orders() == ["COMPLETE BUY 1 NSE:INFY LIMIT @ 1500 CNC DAY"]


def test_a_repeated_field_cannot_change_an_approved_order(guarded: GuardedKite) -> None:
    """The preview shows the last value, but the fake broker uses the first."""
    guarded(*raw())
    guarded.approve()
    sneaky = ["request", "post", "/orders/regular", "--form=quantity=16", *raw()[3:]]
    assert guarded.code(*sneaky, "--confirm") == "INVALID_REQUEST"
    assert guarded.sent() == []


def test_the_agents_own_arguments_are_never_sent(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    guarded.approve()
    guarded(*reversed_options(PLACE), "--confirm")
    write = place(
        OrderTerms(tradingsymbol="INFY", transaction_type="BUY", quantity=1, price=Decimal(1500))
    )
    assert guarded.sent() == [" ".join([*command_for(write, raw=False), "--confirm"])]


def reversed_options(argv: Sequence[str]) -> list[str]:
    pairs = [argv[index : index + 2] for index in range(2, len(argv), 2)]
    return [*argv[:2], *(item for pair in reversed(pairs) for item in pair)]


def variant(rng: random.Random) -> list[str]:
    """A valid order command with a few random changes, and ``--confirm`` at a random place."""
    if rng.random() < 0.5:
        head = [rng.choice(["orders", "order"]), "place"]
        options = [list(PLACE[index : index + 2]) for index in range(2, len(PLACE), 2)]
        options = [["=".join(item)] if rng.random() < 0.3 else item for item in options]
        extras = [["--tag", "x"], ["--variety", "amo"], ["--quantity", "2"], ["--validity=IOC"]]
    else:
        paths = ["/orders/regular", "orders/regular", "/%6Frders/regular", "/orders/amo"]
        head = [rng.choice(["request", "api"]), "post", rng.choice(paths)]
        options = [[f"--form={key}={value}"] for key, value in FORM.items()]
        options = [item[0].split("=", 1) if rng.random() < 0.3 else item for item in options]
        extras = [["--form=quantity=2"], ["--form", "quantity=3"], ["-q", "a=b"], ["--form=tag=x"]]
    extras += [["--json"], ["--dry-run"], ["--"], ["--conf"]]
    options += rng.sample(extras, rng.choice([0, 0, 0, 1, 2]))
    options.append(["--confirm"])
    rng.shuffle(options)
    before = [["--json"]] if rng.random() < 0.3 else []
    return [token for item in [*before, head, *options] for token in item]


def test_random_orders_never_go_through_without_an_approval(
    guarded: GuardedKite, tmp_path: Path
) -> None:
    bare = FakeKite(tmp_path / "bare", make_account(cash=Decimal(10_000_000)))
    rng = random.Random(20260915)  # noqa: S311 - repeatable, not secret
    for _ in range(120):
        argv = variant(rng)
        guarded(*argv)
        bare(*argv)
    assert guarded.sent() == []
    assert len(bare.orders()) >= 45, "without the guard, many of these commands must trade"


# --- bypass attempts: approvals ----------------------------------------------------------


def approval_file(guarded: GuardedKite) -> Path:
    (path,) = (guarded.root / "approvals").iterdir()
    return path


def test_a_forged_or_edited_approval_is_refused(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    guarded.approve()
    path = approval_file(guarded)
    good = json.loads(path.read_text(encoding="utf-8"))
    for change in (
        {"mac": "0" * 64},
        {"expires_at": good["expires_at"] + 10_000},
        {"allow_duplicate": True},
        {"nonce": "f" * 32},
    ):
        path.write_text(json.dumps({**good, **change}), encoding="utf-8")
        assert guarded.code(*PLACE, "--confirm") == "APPROVAL_INVALID", change
    path.write_text("not json", encoding="utf-8")
    assert guarded.code(*PLACE, "--confirm") == "APPROVAL_INVALID"
    assert guarded.sent() == []


def test_an_approval_cannot_be_moved_to_another_order(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    guarded.approve()
    signed = approval_file(guarded).read_text(encoding="utf-8")
    bigger = with_option("--quantity", "9")
    guarded(*bigger)
    other = next(item for item in guarded.approver.pending() if "BUY 9" in item.write.describe())
    guarded.store.approval_path(other.request_id).write_text(signed, encoding="utf-8")
    assert guarded.code(*bigger, "--confirm") == "APPROVAL_INVALID"


def test_an_approval_does_not_follow_its_request_id_to_another_order(
    guarded: GuardedKite,
) -> None:
    guarded(*PLACE)
    guarded.approve()
    (old,) = guarded.approver.pending()
    bigger = with_option("--quantity", "9")
    guarded(*bigger)
    state = guarded.store.state()
    new = next(item for item in state.pending.values() if item.digest != old.digest)
    state.pending = {old.request_id: new.model_copy(update={"request_id": old.request_id})}
    guarded.store.save(state)
    assert guarded.code(*bigger, "--confirm") == "APPROVAL_INVALID"
    assert guarded.sent() == []


def test_a_saved_approval_cannot_be_replayed(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    guarded.approve(allow_duplicate=True)
    path = approval_file(guarded)
    signed = path.read_text(encoding="utf-8")
    assert guarded.code(*PLACE, "--confirm") is None
    state = guarded.store.state()
    # Put back both the approval and its request, as an attacker with write access might.
    guarded(*PLACE)
    (request,) = guarded.store.state().pending.values()
    old_id = json.loads(signed)["request_id"]
    state = guarded.store.state()
    state.pending = {old_id: request.model_copy(update={"request_id": old_id})}
    guarded.store.save(state)
    path.write_text(signed, encoding="utf-8")
    assert guarded.code(*PLACE, "--confirm") == "APPROVAL_INVALID"
    assert len(guarded.sent()) == 1


def test_an_approval_expires(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    guarded.approve()
    guarded.now += LAB_POLICY.approval_ttl_seconds
    assert guarded.code(*PLACE, "--confirm") == "APPROVAL_EXPIRED"
    assert guarded.sent() == []


def test_the_owner_approves_what_was_shown_not_what_is_there_now(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    (shown,) = guarded.approver.pending()
    state = guarded.store.state()
    bigger = shown.write.model_copy(
        update={"order": shown.write.order and shown.write.order.model_copy(update={"quantity": 9})}
    )
    state.pending[shown.request_id] = shown.model_copy(
        update={"write": bigger, "digest": bigger.digest()}
    )
    guarded.store.save(state)
    with pytest.raises(ApprovalError):
        guarded.approver.approve(shown)


def test_a_denied_request_is_gone(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    (request,) = guarded.approver.pending()
    guarded.approve()
    guarded.approver.deny(request.request_id)
    assert guarded.code(*PLACE, "--confirm") == "APPROVAL_REQUIRED"


def test_no_kite_command_can_approve(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    (request,) = guarded.approver.pending()
    for argv in (["approve", request.request_id], ["guard", "approve", request.request_id]):
        assert guarded.code(*argv) == "NOT_ALLOWED"
    assert list((guarded.root / "approvals").iterdir()) == []


def test_many_requests_cannot_fill_the_disk(
    guarded: GuardedKite, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_order_lab.guard.guard.MAX_PENDING", 3)
    for price in range(1400, 1406):
        guarded(*with_option("--price", str(price)))
        guarded.approve()
    assert [item.value for item in guarded.approver.pending()] == [1490, 1490, 1490]
    assert len(list((guarded.root / "approvals").iterdir())) == 3


# --- failures and races ------------------------------------------------------------------


def test_two_processes_cannot_use_one_approval(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    guarded.approve(allow_duplicate=True)
    codes: list[str | None] = []
    threads = [
        threading.Thread(target=lambda: codes.append(guarded.code(*PLACE, "--confirm")))
        for _ in range(6)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert codes.count(None) == 1
    assert len(guarded.sent()) == 1


def test_a_timeout_counts_as_sent(guarded: GuardedKite) -> None:
    with guarded.kite.store.transaction() as account:
        account.timeouts_after_commit = 1
    guarded(*PLACE)
    guarded.approve()
    reply = guarded("--json", *PLACE, "--confirm")
    assert "outcome is unknown" in reply.result.stdout
    for retry in (PLACE, with_option("--price", "1501"), [*PLACE, "--tag", "again"], raw()):
        assert guarded.code(*retry, "--confirm") == "DUPLICATE", retry
    assert len(guarded.kite.orders()) == 1


def test_a_crash_while_sending_uses_up_the_approval(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    guarded.approve()
    normal = guarded.upstream

    def crash(argv: Sequence[str], origin: Origin) -> CommandResult:
        if "--confirm" in argv:
            raise KeyboardInterrupt
        return normal(argv, origin)

    guarded.upstream = crash
    with pytest.raises(KeyboardInterrupt):
        guarded(*PLACE, "--confirm")
    guarded.upstream = normal
    assert guarded.code(*PLACE, "--confirm") == "DUPLICATE"


def test_a_rejected_order_is_not_a_duplicate(guarded: GuardedKite) -> None:
    too_high = with_option("--price", "1650")
    guarded(*too_high)
    guarded.approve()
    assert guarded(*too_high, "--confirm").result.exit_code == 1
    assert guarded.code(*PLACE, "--confirm") == "APPROVAL_REQUIRED"


def test_an_order_that_cannot_be_checked_is_blocked(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    guarded.approve()
    with guarded.kite.store.transaction() as account:
        account.session = "expired"
    reply = guarded("--json", *PLACE, "--confirm")
    assert reply.block is not None
    assert reply.block.code == "CANNOT_CHECK"
    assert "run `kite auth login`" in reply.result.stdout
    with guarded.kite.store.transaction() as account:
        account.session = "valid"
    assert guarded.code(*PLACE, "--confirm") is None, "the approval was not used up"


def test_a_lying_preview_does_not_get_through(guarded: GuardedKite) -> None:
    normal = guarded.upstream

    def odd(argv: Sequence[str], origin: Origin) -> CommandResult:
        if origin == "guard" and "ltp" not in argv:
            return CommandResult(exit_code=0, stdout='{"dry_run": false}')
        return normal(argv, origin)

    guarded.upstream = odd
    assert guarded.code(*PLACE, "--confirm") == "INVALID_REQUEST"


# --- audit log and the owner's command ----------------------------------------------------


def test_the_audit_log_records_decisions_and_detects_edits(guarded: GuardedKite) -> None:
    guarded(*PLACE)
    guarded(*PLACE, "--confirm")
    guarded.approve()
    guarded(*PLACE, "--confirm")
    guarded("request", "post", "/session/token", "--form", "access_token=hunter2", "--confirm")
    entries = guarded.store.audit.read()
    assert [entry.type for entry in entries] == ["blocked", "approved", "sent", "blocked"]
    assert guarded.store.audit.verify() == 4
    log = guarded.root / "audit.jsonl"
    text = log.read_text(encoding="utf-8")
    assert "hunter2" not in text
    lines = text.splitlines(keepends=True)
    for damaged in (
        text.replace("BUY 1", "BUY 2"),
        "".join(lines[:1] + lines[2:]),
        "".join([lines[1], lines[0], *lines[2:]]),
    ):
        log.write_text(damaged, encoding="utf-8", newline="\n")
        with pytest.raises(JournalVerificationError):
            guarded.store.audit.verify()


def test_owner_command(
    guarded: GuardedKite,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    guarded.now = GuardStore(guarded.root).clock()
    guarded(*PLACE)
    (request,) = guarded.approver.pending()
    folder = ["--dir", str(guarded.root)]
    assert guard_cli([*folder, "pending"]) == 0
    assert "BUY 1 NSE:INFY LIMIT @ 1500 CNC DAY  value 1500.00" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert guard_cli([*folder, "approve", request.request_id]) == 1
    assert guarded.code(*PLACE, "--confirm") == "APPROVAL_REQUIRED"
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert guard_cli([*folder, "approve", request.request_id]) == 0
    assert guarded.code(*PLACE, "--confirm") is None
    assert guard_cli([*folder, "approve", request.request_id]) == 1
    assert guard_cli([*folder, "verify-log"]) == 0


def test_rebuilt_commands_carry_every_field(guarded: GuardedKite) -> None:
    order = OrderTerms.from_form(
        "amo",
        {
            **FORM,
            "order_type": "SL",
            "trigger_price": "1499.5",
            "validity": "TTL",
            "validity_ttl": "5",
            "disclosed_quantity": "1",
            "autoslice": "true",
            "tag": "abc",
        },
    )
    modify = Write(
        kind="modify",
        variety="regular",
        order_id="7",
        changes=(("order_type", "MARKET"), ("quantity", "2"), ("market_protection", "-1")),
    )
    for write in (place(order), modify):
        for as_raw in (True, False):
            preview = guarded.kite.json(*command_for(write, raw=as_raw))
            assert (preview["method"], preview["path"]) == (write.method, write.path)
            assert preview["body"]["form"] == write.to_form()
