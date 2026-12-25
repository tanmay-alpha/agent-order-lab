"""The fake ``kite`` command. Every run is logged, together with any change it made."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, NoReturn

from agent_order_lab.broker import api, render
from agent_order_lab.broker.args import COMMANDS, VERSION, Parsed, UsageError, parse, reference
from agent_order_lab.broker.state import OPEN_STATUSES, Account, Store
from agent_order_lab.events import CommandResult, KiteCall, OrderChange, Origin, WireRequest

# Shown for display only. The fake never opens a kite config file, real or fake.
CONFIG_PATH = "/home/agent/.config/kite/config.json"
API_ROOT = "http://fake-kite.invalid"
TICKER_URL = "ws://fake-kite.invalid"
APP_UUID = "00000000-0000-4000-8000-000000000000"
LOGIN_HINT = "hint: run `kite auth login` to sign in again\n"
SECRET_KEYS = {
    "access_token",
    "refresh_token",
    "request_token",
    "public_token",
    "enctoken",
    "api_key",
    "api_secret",
    "checksum",
    "password",
}
ACCOUNT_CHECK = (
    "check the account state with `kite orders list`, `kite gtt list`, `kite alerts list`, "
    "`kite watchlist list`, or `kite portfolio positions` before retrying"
)
RAW_CHECK = "check the affected account state before retrying"


class CommandError(Exception):
    """A runtime error: exit code 1."""

    def __init__(self, message: str, kind: str = "Error", human: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.kind = kind
        self.human = human or f"error: {message}\n"


def redact(value: str, reveal: bool = False) -> str:
    if reveal:
        return value
    return "********" if len(value) <= 8 else f"{value[:4]}…{value[-4:]}"


def redact_secrets(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "<redacted>" if key.lower() in SECRET_KEYS else redact_secrets(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    return value


def key_values(items: Sequence[str]) -> tuple[tuple[str, str], ...]:
    pairs = []
    for item in items:
        key, separator, value = item.partition("=")
        if not separator:
            raise CommandError(f"expected KEY=VALUE, got `{item}`")
        if not key.strip():
            raise CommandError(f"empty key in `{item}`")
        pairs.append((key, value))
    return tuple(pairs)


def dry_run_value(request: WireRequest, hint: str) -> dict[str, Any]:
    body: dict[str, Any] | None = None
    if request.json_body is not None:
        body = {"json": redact_secrets(request.json_body)}
    elif request.form:
        # Like the real preview, a repeated field shows only its last value.
        body = {"form": redact_secrets(dict(request.form))}
    return {
        "dry_run": True,
        "method": request.method,
        "path": request.path,
        "query": [
            [key, "<redacted>" if key.lower() in SECRET_KEYS else value]
            for key, value in request.query
        ],
        "body": body,
        "next": hint,
    }


class KiteApp:
    def __init__(self, store: Store) -> None:
        self.store = store

    def run(self, argv: Sequence[str], origin: Origin = "agent") -> CommandResult:
        with self.store.transaction() as account:
            invocation = _Invocation(account)
            result = invocation.run(argv)
            self.store.log(
                KiteCall(
                    origin=origin,
                    argv=tuple(argv),
                    exit_code=result.exit_code,
                    stdout=result.stdout,
                    stderr=result.stderr,
                    request=invocation.request,
                    outcome=invocation.outcome,
                    change=invocation.change,
                ),
                account,
            )
        return result


class _Invocation:
    def __init__(self, account: Account) -> None:
        self.account = account
        self.json = False
        self.request: WireRequest | None = None
        self.outcome: Any = "local"
        self.change: OrderChange | None = None

    def run(self, argv: Sequence[str]) -> CommandResult:
        try:
            args = parse(argv)
            self.json = args.json
            if args.version:
                return CommandResult(exit_code=0, stdout=f"kite {VERSION}\n")
            if args.help:
                return CommandResult(exit_code=0, stdout=reference()[args.command] + "\n")
            if args.config is not None and args.config != CONFIG_PATH:
                # Another config file would mean another session. The fake has only one.
                self.account = self.account.model_copy(update={"session": "missing"})
            return self._dispatch(args)
        except UsageError as error:
            return CommandResult(exit_code=2, stderr=str(error))
        except CommandError as error:
            if self.json:
                envelope = {"ok": False, "error": {"type": error.kind, "message": error.message}}
                return CommandResult(exit_code=1, stdout=render.pretty(envelope))
            return CommandResult(exit_code=1, stderr=error.human)

    def _dispatch(self, args: Parsed) -> CommandResult:
        if args.command not in COMMANDS:
            name = " ".join(args.command)
            raise CommandError(f"`kite {name}` is not supported by this fake kite")
        match args.command:
            case ("doctor",):
                return self._doctor(live=not args.flag("no-live"))
            case ("config", "path"):
                return self._show({"path": CONFIG_PATH}, f"{CONFIG_PATH}\n")
            case ("config", "show"):
                return self._config(args.flag("reveal"))
            case ("auth", "login"):
                raise CommandError(
                    "interactive `auth login` cannot run under --json or without a TTY; "
                    "run it in an interactive terminal"
                )
            case ("auth", "logout"):
                return self._logout()
            case ("user", "profile"):
                data = self._get("/user/profile")
                return self._show(data, render.generic(data))
            case ("user", "margins"):
                segment = args.one("segment")
                data = self._get(f"/user/margins/{segment}" if segment else "/user/margins")
                return self._show(data, render.margins(data, segment))
            case ("portfolio", "holdings"):
                return self._holdings(args.flag("mtf"))
            case ("orders", "list"):
                return self._orders(args)
            case ("orders", "get"):
                rows = self._get(f"/orders/{args.positionals[0]}")
                return self._show(rows, render.orders(rows, self.account.now()))
            case ("orders", "place"):
                return self._place(args)
            case ("orders", "modify"):
                return self._modify(args)
            case ("orders", "cancel"):
                path = f"/orders/{args.one('variety') or 'regular'}/{args.one('order-id')}"
                request = WireRequest(method="DELETE", path=path)
                return self._send(args, request, "cancel the order", "Order cancellation submitted")
            case ("market", ("ltp" | "ohlc" | "quote") as kind):
                return self._quotes(args, kind)
            case ("market", ("search" | "resolve") as kind):
                return self._lookup(args, kind)
            case _:
                return self._raw(args)

    # --- output -----------------------------------------------------------------

    def _show(self, value: Any, human: str, stderr: str = "", exit_code: int = 0) -> CommandResult:
        if self.json:
            return CommandResult(exit_code=exit_code, stdout=render.pretty(value))
        return CommandResult(exit_code=exit_code, stdout=human, stderr=stderr)

    # --- requests ---------------------------------------------------------------

    def _call(self, request: WireRequest, unknown_hint: str = "") -> Any:
        """Send one request to the fake API and turn failures into kite's own errors."""
        self.request = request
        if self.account.session == "missing":
            self.outcome = "no_session"
            message = "not logged in; run `kite auth login`"
            raise CommandError(message, "MissingSession", f"error: {message}\n{LOGIN_HINT}")
        try:
            reply = api.call(self.account, request)
        except api.TransportTimeout as error:
            self.outcome, self.change = "accepted_unknown", error.change
            raise CommandError(f"the write outcome is unknown; {unknown_hint}: {error}") from error
        except api.ApiError as error:
            self._api_error(error)
        self.outcome = "read" if request.method == "GET" else "accepted"
        self.change = reply.change
        return reply.data

    def _api_error(self, error: api.ApiError) -> NoReturn:
        human = f"error: {error.message} ({error.kind}, HTTP {error.status})\n"
        if error.kind == "TokenException":
            self.outcome = "no_session"
            raise CommandError(
                "session expired; run `kite auth login`", human=human + LOGIN_HINT
            ) from error
        self.outcome = "rejected"
        message = f"kite API error {error.kind} (HTTP {error.status}): {error.message}"
        raise CommandError(message, error.kind, human) from error

    def _get(self, path: str, query: tuple[tuple[str, str], ...] = ()) -> Any:
        return self._call(WireRequest(method="GET", path=path, query=query))

    def _is_dry_run(self, args: Parsed) -> bool:
        return not args.flag("confirm") or args.flag("dry-run")

    def _preview(self, request: WireRequest, hint: str, summary: str = "") -> CommandResult:
        self.request, self.outcome = request, "dry_run"
        value = dry_run_value(request, hint)
        return self._show(value, render.dry_run(value, summary), f"hint: {hint}\n")

    def _send(
        self, args: Parsed, request: WireRequest, action: str, headline: str
    ) -> CommandResult:
        summary = render.order_summary(dict(request.form))
        if self._is_dry_run(args):
            return self._preview(request, f"add --confirm to {action}", summary)
        data = self._call(request, ACCOUNT_CHECK)
        human = f"✓ {headline}" + (f"  {summary}" if summary else "")
        return self._show(
            data,
            f"{human}\n  Order ID  {data['order_id']}\n",
            f"hint: check its status with `kite orders get {data['order_id']}`\n",
        )

    # --- commands ---------------------------------------------------------------

    def _doctor(self, live: bool) -> CommandResult:
        account = self.account
        logged_in = account.session != "missing"
        setup = [] if logged_in else ["run `kite auth login`"]
        status: dict[str, Any]
        if not live:
            status = {"checked": False, "reason": "skipped"}
        elif not logged_in:
            status = {"checked": False, "reason": "not logged in"}
        else:
            status = {"checked": True, "ok": True, "endpoint": "/user/margins"}
            try:
                self._get("/user/margins")
            except CommandError as error:
                status |= {"ok": False, "error": error.message}
                setup.append("run `kite auth login`")
        passed = not setup
        value = {
            "ok": passed,
            "version": VERSION,
            "api_root": API_ROOT,
            "ticker_url": TICKER_URL,
            "app_uuid": APP_UUID,
            "config": {"path": CONFIG_PATH, "exists": True},
            "auth": {
                "api_key": account.api_key,
                "user_id": {"present": True, "value": redact(account.user_id)},
                "access_token": {
                    "present": logged_in,
                    "value": redact(account.access_token) if logged_in else None,
                },
            },
            "api": status,
            "update": {
                "checked": False,
                "installed": VERSION,
                "reason": "skipped" if not live else "offline fake, no release lookup",
            },
            "setup": setup,
            "env_vars": [
                "KITE_API_ROOT",
                "KITE_API_KEY",
                "KITE_TICKER_URL",
                "KITE_USER_ID",
                "KITE_ACCESS_TOKEN",
                "KITE_CONFIG",
            ],
        }
        hint = "hint: run `kite auth login`\n" if setup else ""
        return self._show(value, render.doctor(value), hint, 0 if passed else 1)

    def _config(self, reveal: bool) -> CommandResult:
        account = self.account
        token = redact(account.access_token, reveal) if account.session != "missing" else None
        value = {
            "path": CONFIG_PATH,
            "exists": True,
            "effective": {
                "api_root": API_ROOT,
                "ticker_url": TICKER_URL,
                "app_uuid": APP_UUID,
                "user_id": redact(account.user_id, reveal),
                "access_token": token,
                "api_key": account.api_key,
            },
        }
        return self._show(value, render.generic(value))

    def _logout(self) -> CommandResult:
        self.account.session = "missing"
        value = {
            "cleared_config_fields": ["access_token"],
            "earlier_revoked": 0,
            "logged_out": True,
            "path": CONFIG_PATH,
            "revoke_pending": 0,
            "revoked": True,
        }
        return self._show(
            value, f"✓ Logged out\n  Session revoked on Kite and removed from {CONFIG_PATH}\n"
        )

    def _holdings(self, mtf: bool) -> CommandResult:
        rows = self._get("/portfolio/holdings")
        if mtf:
            rows = [row for row in rows if row["mtf"]["quantity"]]
        if not rows:
            return self._show(rows, "", "No MTF holdings.\n" if mtf else "No holdings.\n")
        return self._show(rows, render.holdings(rows))

    def _orders(self, args: Parsed) -> CommandResult:
        status, symbol = args.one("status"), args.one("tradingsymbol")
        rows = self._get("/orders")
        if status and status.upper() == "OPEN":
            rows = [row for row in rows if row["status"] in OPEN_STATUSES]
        elif status:
            rows = [row for row in rows if row["status"].lower() == status.lower()]
        if symbol:
            rows = [row for row in rows if row["tradingsymbol"].lower() == symbol.lower()]
        if not rows:
            words = " ".join(word for word in ("No", status, symbol, "orders today.") if word)
            return self._show(rows, "", f"{words}\n")
        return self._show(rows, render.orders(rows, self.account.now()))

    def _place(self, args: Parsed) -> CommandResult:
        kind = args.one("order-type")
        variety = args.one("variety") or "regular"
        if args.one("validity-ttl") and args.one("validity") != "TTL":
            raise CommandError("--validity-ttl requires --validity TTL")
        if variety != "iceberg" and (args.one("iceberg-legs") or args.one("iceberg-quantity")):
            raise CommandError("--iceberg-legs and --iceberg-quantity require --variety iceberg")
        amount, trigger = float(args.one("price") or 0), float(args.one("trigger-price") or 0)
        if kind in ("LIMIT", "SL") and amount <= 0:
            raise CommandError("--price must be greater than 0 for LIMIT and SL orders")
        if kind in ("SL", "SL-M") and trigger <= 0:
            raise CommandError("--trigger-price must be greater than 0 for SL and SL-M orders")
        side = args.one("transaction-type")
        past = trigger > amount if side == "BUY" else trigger < amount
        if kind == "SL" and past:
            way = "higher" if side == "BUY" else "lower"
            raise CommandError(
                f"--trigger-price cannot be {way} than the price of a {side} SL order"
            )
        protection = args.one("market-protection")
        closing_auction = (
            args.one("exchange") in ("NSE", "BSE") and variety == "regular" and kind == "MARKET"
        )
        if kind in ("MARKET", "SL-M") and protection == "0" and not closing_auction:
            raise CommandError(
                "--market-protection 0 is only for regular NSE or BSE MARKET orders "
                "in the closing auction"
            )
        request = WireRequest(method="POST", path=f"/orders/{variety}", form=self._form(args))
        return self._send(args, request, "place the order", "Order submitted")

    def _modify(self, args: Parsed) -> CommandResult:
        form = tuple(pair for pair in self._form(args) if pair[0] != "order_id")
        for key, value in form:
            if key in ("price", "trigger_price") and float(value) <= 0:
                raise CommandError(f"--{key.replace('_', '-')} must be greater than 0")
        if not form:
            raise CommandError("nothing to modify; pass at least one order parameter")
        path = f"/orders/{args.one('variety') or 'regular'}/{args.one('order-id')}"
        request = WireRequest(method="PUT", path=path, form=form)
        return self._send(args, request, "modify the order", "Order modification submitted")

    @staticmethod
    def _form(args: Parsed) -> tuple[tuple[str, str], ...]:
        """Only the fields that were passed, as kite sends them."""
        skipped = ("variety", "confirm", "dry-run")
        pairs = []
        for option in COMMANDS[args.command].options:
            value = args.one(option.name)
            if value is None or option.name in skipped:
                continue
            if option.name == "market-protection" and value == "0":
                continue
            pairs.append((option.name.replace("-", "_"), value if option.metavar else "true"))
        return tuple(pairs)

    def _quotes(self, args: Parsed, kind: str) -> CommandResult:
        wanted = [*args.positionals, *args.options.get("instrument", [])]
        path = "/quote" if kind == "quote" else f"/quote/{kind}"
        data = self._get(path, tuple(("i", name) for name in wanted))
        missing = "".join(
            f"warning: no quote returned for {name}\n" for name in wanted if name not in data
        )
        if kind == "ltp":
            return self._show(data, render.ltp(data, wanted), missing)
        human = "\n".join(render.quote(name, data[name]) for name in wanted if name in data)
        return self._show(data, human, missing)

    def _lookup(self, args: Parsed, kind: str) -> CommandResult:
        text, exchange = args.positionals[0], args.one("exchange")
        wanted = text.lower()
        scope, separator, rest = text.partition(":")
        if separator:
            wanted, prefix = rest.lower(), scope.upper()
        else:
            prefix = exchange or ""
        limit = int(args.one("limit") or 20)
        matches = [
            {
                "exchange": item.exchange,
                "expiry": None,
                "freeze_quantity": None,
                "instrument_token": item.instrument_token,
                "instrument_type": "EQ",
                "lot_size": 1,
                "max_order_quantity": None,
                "name": item.name,
                "segment": item.exchange,
                "strike": None,
                "tick_size": 0.05,
                "tradingsymbol": item.tradingsymbol,
            }
            for item in self.account.instruments
            if (not prefix or item.exchange == prefix)
            and (not exchange or item.exchange == exchange)
            and (
                item.tradingsymbol.lower() == wanted
                if kind == "resolve"
                else wanted in item.tradingsymbol.lower() or wanted in item.name.lower()
            )
        ]
        matches = matches[:limit] if limit else matches
        label = "query" if kind == "search" else "symbol"
        value = {label: text, "exchange": exchange, "matches": matches}
        human = render.table(
            [("EXCHANGE", "text"), ("SYMBOL", "text"), ("NAME", "text"), ("TOKEN", "text")],
            [
                [
                    str(match["exchange"]),
                    str(match["tradingsymbol"]),
                    str(match["name"]),
                    str(match["instrument_token"]),
                ]
                for match in matches
            ],
        )
        failed = kind == "resolve" and not matches
        return self._show(
            value, human if matches else "", "" if matches else "No results.\n", int(failed)
        )

    def _raw(self, args: Parsed) -> CommandResult:
        method = args.command[1].upper()
        path = args.positionals[0]
        if "://" in path or path.startswith("//"):
            raise CommandError(
                "raw request path must be a Kite API path such as /orders, not a full URL"
            )
        sources = [name for name in ("body-json", "body-file", "form") if name in args.options]
        if len(sources) > 1:
            raise CommandError("provide only one body source: --body-json, --body-file, or --form")
        if "body-file" in sources:
            # The caller's side inlines files (see client/kite.py). The broker side must
            # not open a path chosen by an agent.
            raise CommandError(f"failed to read {args.one('body-file')}")
        body = None
        if (text := args.one("body-json")) is not None:
            try:
                body = json.loads(text)
            except ValueError as error:
                raise CommandError("invalid --body-json body") from error
        request = WireRequest(
            method=method,
            path=path,
            query=key_values(args.options.get("query", [])),
            form=key_values(args.options.get("form", [])),
            json_body=body,
        )
        if method != "GET" and self._is_dry_run(args):
            action = "raw DELETE" if method == "DELETE" else "raw write request"
            return self._preview(request, f"add --confirm to send the {action}")
        data = self._call(request, RAW_CHECK)
        value = {
            "content_type": "application/json",
            "http_status": 200,
            "response": {"status": "success", "data": data},
        }
        headline = "" if method == "GET" else "✓ Request submitted\n"
        return self._show(value, headline + render.generic(value))
