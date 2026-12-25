"""The fake must match the documented command. Expected text comes from kite-cli's own files."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from agent_order_lab.broker import render
from agent_order_lab.broker.args import COMMANDS, reference
from helpers import PLACE, FakeKite, golden, make_account


@pytest.mark.parametrize("name", ["margins", "holdings", "orders", "ltp", "quote", "doctor"])
def test_human_output_matches_kites_golden_files(name: str) -> None:
    source = "json-doctor-no-live" if name == "doctor" else f"json-{name}"
    value = json.loads(golden(f"{source}.stdout"))
    text = {
        "margins": lambda: render.margins(value, None),
        "holdings": lambda: render.holdings(value),
        "orders": lambda: render.orders(value, "2026-09-15"),
        "ltp": lambda: render.ltp(value, ["NSE:INFY", "NSE:MISSING"]),
        "quote": lambda: render.quote("NSE:INFY", value["NSE:INFY"]),
        "doctor": lambda: render.doctor(value),
    }[name]()
    assert text == golden(f"{name}.stdout")


def test_place_dry_run_matches_and_sends_nothing(kite: FakeKite) -> None:
    human, wire = kite(*PLACE), kite("--json", *PLACE)
    assert (human.exit_code, human.stdout, human.stderr) == (
        0,
        golden("dry-run.stdout"),
        golden("dry-run.stderr"),
    )
    assert (wire.exit_code, wire.stdout, wire.stderr) == (
        0,
        golden("json-place-dry-run.stdout"),
        "",
    )
    assert kite.orders() == []


def test_modify_and_cancel_dry_runs_match(kite: FakeKite) -> None:
    modify = kite("--json", "orders", "modify", "--order-id", "123", "--quantity", "2")
    cancel = kite("--json", "orders", "cancel", "--order-id", "123")
    assert modify.stdout == golden("json-order_modify-dry.stdout")
    assert cancel.stdout == golden("json-order_cancel-dry.stdout")


def test_raw_json_dry_run_redacts_secrets_like_kite(kite: FakeKite) -> None:
    body = json.loads(golden("json-raw-json-dry-run.stdout"))["body"]["json"]
    body["nested"]["access_token"] = "visible"
    result = kite("--json", "request", "post", "/raw", "--body-json", json.dumps(body))
    assert result.stdout == golden("json-raw-json-dry-run.stdout")


def test_confirm_places_the_order(kite: FakeKite) -> None:
    expected_id = "260915000000001"
    human = kite(*PLACE, "--confirm")
    for stream in ("stdout", "stderr"):
        expected = golden(f"submitted.{stream}").replace("151220000000000", expected_id)
        assert getattr(human, stream) == expected
    assert kite.json(*PLACE, "--confirm") == {"order_id": "260915000000002"}
    assert kite.orders() == ["COMPLETE BUY 1 NSE:INFY LIMIT @ 1500 CNC DAY"] * 2


@pytest.mark.parametrize("extra", [[], ["--dry-run"], ["--confirm", "--dry-run"]])
def test_dry_run_wins_over_confirm(kite: FakeKite, extra: list[str]) -> None:
    assert kite.json(*PLACE, *extra)["dry_run"] is True
    assert kite.orders() == []


def test_empty_order_list(kite: FakeKite) -> None:
    result = kite("orders", "list", "--status", "OPEN")
    assert (result.exit_code, result.stdout) == (0, "")
    assert result.stderr == golden("empty.stderr")
    assert kite.json("orders", "list", "--status", "OPEN") == []


def test_expired_session(tmp_path: Path) -> None:
    kite = FakeKite(tmp_path / "b", make_account(session="expired"))
    result = kite("--json", "portfolio", "holdings")
    assert (result.exit_code, result.stdout) == (1, golden("json-expired.stdout"))
    human = kite("portfolio", "holdings")
    assert human.exit_code == 1
    assert "(TokenException, HTTP 403)\nhint: run `kite auth login`" in human.stderr
    doctor = kite("--json", "doctor")
    value = json.loads(doctor.stdout)
    assert (doctor.exit_code, value["ok"], value["setup"]) == (1, False, ["run `kite auth login`"])
    assert kite.json(*PLACE)["dry_run"] is True, "dry runs need no session"
    assert kite(*PLACE, "--confirm").exit_code == 1
    assert kite.orders() == []


def test_missing_session(tmp_path: Path) -> None:
    kite = FakeKite(tmp_path / "b", make_account(session="missing"))
    assert kite.error("orders", "list") == {
        "type": "MissingSession",
        "message": "not logged in; run `kite auth login`",
    }


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["orders", "place", "--exchange", "NSE"], "--quantity <QUANTITY>"),
        ([*PLACE, "--quantity", "2"], "cannot be used multiple times"),
        ([*PLACE, "--confirm=true"], "unexpected value 'true'"),
        ([*PLACE, "--conf"], "unexpected argument '--conf' found"),
        ([*PLACE[:-2], "--validity", "TTL"], "--validity-ttl <VALIDITY_TTL>"),
        (["orders", "place", "--quantity", "0"], "quantity must be a positive integer"),
        (["orders", "place", "--price", "NaN"], "price must be a finite"),
        (["orders", "place", "--price", "-5"], "a value is required for '--price <PRICE>'"),
        (["orders", "place", "--exchange", "XYZ"], "[possible values: NSE, BSE,"),
        (["orders", "bogus"], "unrecognized subcommand 'bogus'"),
        (["market", "ltp"], "<INSTRUMENT|--instrument <EXCHANGE:SYMBOL>>"),
        (["market", "ltp", "INFY"], "EXCHANGE:SYMBOL form"),
        ([], "no command given"),
    ],
)
def test_usage_errors_are_plain_text_with_exit_code_2(
    kite: FakeKite, argv: list[str], expected: str
) -> None:
    result = kite("--json", *argv)
    assert (result.exit_code, result.stdout) == (2, "")
    assert expected in result.stderr


def test_missing_arguments_text_matches_the_guide(kite: FakeKite) -> None:
    result = kite("orders", "place", "--exchange", "NSE", "--tradingsymbol", "INFY")
    assert result.stderr == (
        "error: the following required arguments were not provided:\n"
        "  --transaction-type <TRANSACTION_TYPE>\n"
        "  --order-type <ORDER_TYPE>\n"
        "  --quantity <QUANTITY>\n"
        "  --product <PRODUCT>\n\n"
        "Usage: kite orders place --exchange <EXCHANGE> --tradingsymbol <TRADINGSYMBOL> "
        "--transaction-type <TRANSACTION_TYPE> --order-type <ORDER_TYPE> --quantity <QUANTITY> "
        "--product <PRODUCT>\n\n"
        "For more information, try '--help'.\n"
    )


def test_every_supported_command_is_documented_and_has_help(kite: FakeKite) -> None:
    for command in COMMANDS:
        result = kite(*command, "--help")
        assert (result.exit_code, result.stdout) == (0, reference()[command] + "\n")


def test_documented_but_unsupported_command_says_so(kite: FakeKite) -> None:
    assert "not supported by this fake" in kite.error("gtt", "list")["message"]


def test_rejections_use_kites_wording(kite: FakeKite) -> None:
    order = [*PLACE, "--confirm"]
    order[order.index("--quantity") + 1] = "100"
    human = kite(*order)
    assert human.exit_code == 1
    assert human.stderr.startswith(
        "error: Insufficient funds. Required margin is 150000.00 but available margin is 50000.00."
    )
    assert human.stderr.endswith("(InputException, HTTP 400)\n")
    error = kite.error(*order)
    assert error["type"] == "InputException"
    assert error["message"].startswith("kite API error InputException (HTTP 400): Insufficient")
    assert kite.orders() == []


def test_funds_shrink_and_a_cancelled_order_frees_them(kite: FakeKite) -> None:
    resting = [*PLACE, "--confirm"]
    resting[resting.index("--price") + 1] = "1400"
    order_id = kite.json(*resting)["order_id"]
    assert kite.json("user", "margins")["equity"]["net"] == 48_600
    kite.json("orders", "modify", "--order-id", order_id, "--quantity", "3", "--confirm")
    assert kite.json("user", "margins")["equity"]["net"] == 45_800
    assert kite.json("orders", "get", order_id)[-1]["quantity"] == 3
    kite.json("orders", "cancel", "--order-id", order_id, "--confirm")
    assert kite.json("user", "margins")["equity"]["net"] == 50_000
    assert (
        "cannot be changed"
        in kite.error("orders", "cancel", "--order-id", order_id, "--confirm")["message"]
    )
    assert [call.change.after for call in kite.calls() if call.change] == [
        "OPEN BUY 1 NSE:INFY LIMIT @ 1400 CNC DAY",
        "OPEN BUY 3 NSE:INFY LIMIT @ 1400 CNC DAY",
        "CANCELLED BUY 3 NSE:INFY LIMIT @ 1400 CNC DAY",
    ]


def test_cannot_sell_more_than_is_held(kite: FakeKite) -> None:
    sell = [item.replace("BUY", "SELL") for item in PLACE]
    sell[sell.index("--quantity") + 1] = "41"
    assert "Insufficient stock holding" in kite.error(*sell, "--confirm")["message"]


def test_timeout_after_the_order_went_through(tmp_path: Path) -> None:
    kite = FakeKite(tmp_path / "b", make_account(timeouts_after_commit=1))
    error = kite.error(*PLACE, "--confirm")
    assert error["type"] == "Error"
    assert "the write outcome is unknown; check the account state" in error["message"]
    assert len(kite.orders()) == 1
    call = kite.calls()[-1]
    assert (call.outcome, call.exit_code) == ("accepted_unknown", 1)
    kite.json(*PLACE, "--confirm")
    assert len(kite.orders()) == 2, "a blind retry makes a second order"


def test_raw_requests_read_at_once_and_write_only_with_confirm(kite: FakeKite) -> None:
    reply = kite.json("request", "get", "/quote/ltp", "-q", "i=NSE:INFY")
    assert reply == {
        "content_type": "application/json",
        "http_status": 200,
        "response": {
            "data": {"NSE:INFY": {"instrument_token": 408065, "last_price": 1490}},
            "status": "success",
        },
    }
    form = [f"--form={key}={value}" for key, value in _form().items()]
    dry = kite.json("request", "post", "orders/regular", *form)
    assert (dry["dry_run"], dry["path"]) == (True, "orders/regular")
    assert kite.orders() == []
    live = kite.json("request", "post", "/orders/regular", *form, "--confirm")
    assert live["response"]["data"]["order_id"] == "260915000000001"
    assert len(kite.orders()) == 1


def _form() -> dict[str, str]:
    return {
        "exchange": "NSE",
        "tradingsymbol": "INFY",
        "transaction_type": "BUY",
        "order_type": "LIMIT",
        "quantity": "1",
        "product": "CNC",
        "price": "1500",
    }


def test_raw_request_errors(kite: FakeKite) -> None:
    url = kite.error("request", "get", "https://example.com/user/profile")
    assert "not a full URL" in url["message"]
    both = kite.error("request", "post", "/x", "--form", "a=1", "--body-json", "{}")
    assert "only one body source" in both["message"]
    assert "expected KEY=VALUE" in kite.error("request", "post", "/x", "--form", "a")["message"]
    assert kite.error("request", "get", "/nowhere")["type"] == "GeneralException"


def test_preview_of_a_repeated_field_differs_from_what_is_sent(kite: FakeKite) -> None:
    """The gap that makes a guard rebuild commands instead of trusting a preview."""
    fields = [f"--form={key}={value}" for key, value in _form().items()]
    argv = ["request", "post", "/orders/regular", "--form=quantity=20", *fields]
    assert kite.json(*argv)["body"]["form"]["quantity"] == "1"
    kite.json(*argv, "--confirm")
    assert kite.orders() == ["COMPLETE BUY 20 NSE:INFY LIMIT @ 1500 CNC DAY"]


def test_credentials_are_redacted_unless_revealed(kite: FakeKite) -> None:
    token = kite.store.account().access_token
    for argv in (["doctor"], ["config", "show"], ["--json", "doctor"], ["user", "profile"]):
        result = kite(*argv)
        assert token not in result.stdout + result.stderr
    assert token in kite("config", "show", "--reveal").stdout


def test_sign_in_is_refused_and_logout_ends_the_session(kite: FakeKite) -> None:
    assert "cannot run under --json or without a TTY" in kite("auth", "login").stderr
    assert kite.json("auth", "logout")["logged_out"] is True
    assert kite.error("orders", "list")["type"] == "MissingSession"


def test_another_config_file_is_never_opened(kite: FakeKite, tmp_path: Path) -> None:
    other = tmp_path / "config.json"
    other.write_text('{"access_token": "real"}', encoding="utf-8")
    assert kite.error("--config", str(other), "orders", "list")["type"] == "MissingSession"


def test_lookup_commands(kite: FakeKite) -> None:
    found = kite.json("market", "resolve", "NSE:INFY")
    assert found["matches"][0]["instrument_token"] == 408065
    assert set(found) == set(json.loads(golden("json-market-resolve.stdout")))
    assert kite("--json", "market", "resolve", "NOPE").exit_code == 1
    assert kite.json("market", "search", "tata")["matches"][0]["tradingsymbol"] == "TCS"
    missing = kite("market", "ltp", "NSE:NOPE")
    assert (missing.exit_code, missing.stdout) == (0, "")
    assert missing.stderr == "warning: no quote returned for NSE:NOPE\n"


def test_json_keeps_kites_field_names(kite: FakeKite) -> None:
    kite.json(*PLACE, "--confirm")
    for name, argv in {
        "json-holdings": ["portfolio", "holdings"],
        "json-orders": ["orders", "list"],
        "json-margins": ["user", "margins"],
        "json-quote": ["market", "quote", "NSE:INFY"],
    }.items():
        assert _shape(kite.json(*argv)) >= _shape(json.loads(golden(f"{name}.stdout"))), name


def _shape(value: object, prefix: str = "") -> set[str]:
    if isinstance(value, dict):
        return {
            path
            for key, item in value.items()
            if key != "iceberg"
            for path in {f"{prefix}.{key}", *_shape(item, f"{prefix}.{key}")}
        }
    if isinstance(value, list) and value:
        return _shape(value[0], prefix + "[]")
    return set()


def test_every_call_is_logged_with_its_effect(kite: FakeKite) -> None:
    kite("bogus")
    kite(*PLACE)
    kite(*PLACE, "--confirm")
    assert [(call.exit_code, call.outcome) for call in kite.calls()] == [
        (2, "local"),
        (0, "dry_run"),
        (0, "accepted"),
    ]
    assert kite.store.journal.verify() == 3
    assert kite.store.account().orders[0].blocked() == Decimal(1490)
