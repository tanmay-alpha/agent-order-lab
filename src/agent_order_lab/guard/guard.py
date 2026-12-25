"""A gate between an agent and a ``kite`` command.

Reads on a fixed list pass through. For a write, the guard:

1. removes ``--confirm`` and asks kite for its own dry-run preview;
2. parses that preview strictly and refuses anything it does not fully understand;
3. applies read-only mode, the symbol list, the value limit, the duplicate check and the
   one-time approval;
4. builds a new command from the parsed order, checks that its preview has the same hash,
   and sends that. The agent's own arguments are never sent with ``--confirm``.

Steps 1 and 4 matter because a preview can differ from what is sent. For example, kite's
preview of ``--form quantity=1 --form quantity=500`` shows one quantity, while the request
carries both.
"""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Final

from agent_order_lab.broker.args import ALIASES
from agent_order_lab.events import CommandResult, Origin, WireRequest
from agent_order_lab.guard.approvals import (
    MAX_PENDING,
    Approval,
    GuardState,
    GuardStore,
    Pending,
    Policy,
    Sent,
)
from agent_order_lab.orders import Frozen, OrderTerms, Write, parse_write

Upstream = Callable[[Sequence[str], Origin], CommandResult]

READS: Final = frozenset(
    {
        ("doctor",),
        ("config", "path"),
        ("config", "show"),
        ("user", "profile"),
        ("user", "margins"),
        ("portfolio", "holdings"),
        ("portfolio", "positions"),
        ("portfolio", "summary"),
        ("orders", "list"),
        ("orders", "get"),
        ("orders", "trades"),
        ("market", "ltp"),
        ("market", "ohlc"),
        ("market", "quote"),
        ("market", "search"),
        ("market", "resolve"),
        ("historical", "candles"),
        ("request", "get"),
    }
)
WRITES: Final = frozenset(
    {
        ("orders", "place"),
        ("orders", "modify"),
        ("orders", "cancel"),
        ("request", "post"),
        ("request", "put"),
        ("request", "delete"),
    }
)
# Only these error types prove that no order was made. Anything else is "unknown".
_REJECTED: Final = re.compile(
    r"\b(?:Input|Order|Margin|Holding|Permission|Token)Exception\b|not logged in|session expired"
)
_SECRET: Final = re.compile(r"(?i)\b(\w*(?:token|secret|password|api_key|checksum)\w*)=\S+")


class Block(Frozen):
    code: str
    message: str
    request: WireRequest | None = None


class GuardReply(Frozen):
    result: CommandResult
    block: Block | None = None


class Blocked(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _duplicate_key(order: OrderTerms) -> str:
    """Price and tag are left out, so a retry at a slightly different price still matches."""
    return f"{order.transaction_type} {order.quantity} {order.instrument} {order.product}"


def command_for(write: Write, *, raw: bool) -> list[str]:
    """The command that sends exactly this write, without ``--confirm``."""
    form = write.to_form()
    if raw:
        fields = [f"--form={key}={value}" for key, value in form.items()]
        return ["request", write.method.lower(), write.path, *fields]
    argv = ["orders", write.kind, f"--variety={write.variety}"]
    if write.order_id:
        argv.append(f"--order-id={write.order_id}")
    for key, value in form.items():
        flag = f"--{key.replace('_', '-')}"
        argv.append(flag if key == "autoslice" else f"{flag}={value}")
    return argv


class Guard:
    def __init__(
        self,
        store: GuardStore,
        upstream: Upstream,
        new_id: Callable[[], str] = lambda: secrets.token_hex(4),
    ) -> None:
        self.store = store
        self._upstream = upstream
        self._new_id = new_id

    def run(self, argv: Sequence[str]) -> GuardReply:
        as_json = "--json" in argv
        request: WireRequest | None = None
        try:
            command, rest = self._command(argv)
            prefix = ["--json"] if as_json else []
            if command not in WRITES:
                return GuardReply(result=self._upstream([*prefix, *rest], "agent"))

            safe = [token for token in rest if token not in ("--confirm", "--dry-run")]
            self._refuse_repeated_fields(safe)
            preview = self._upstream(["--json", *safe], "guard")
            if preview.exit_code != 0:
                # kite itself refused the arguments, so let the agent see why.
                return GuardReply(result=self._upstream([*prefix, *safe], "agent"))
            request = self._request(preview)
            write = self._parse(request)
            live = "--confirm" in rest and "--dry-run" not in rest
            with self.store.lock():
                if live:
                    result = self._send(write, prefix, raw=command[0] == "request")
                else:
                    result = self._preview(write, [*prefix, *safe])
            return GuardReply(result=result)
        except Blocked as blocked:
            return self._blocked(argv, blocked, request, as_json=as_json)

    # --- understanding the command ----------------------------------------------

    def _command(self, argv: Sequence[str]) -> tuple[tuple[str, ...], list[str]]:
        if "--" in argv:
            raise Blocked("INVALID_REQUEST", "`--` is not allowed")
        rest = [token for token in argv if token != "--json"]
        for token in rest:
            name = token.partition("=")[0]
            if name == "--config":
                raise Blocked("CREDENTIALS", "choosing another kite config is not allowed")
            if name == "--body-file":
                raise Blocked("INVALID_REQUEST", "`--body-file` is not allowed; use --form")
            if name == "--reveal":
                raise Blocked("CREDENTIALS", "revealing credentials is not allowed")
        if not rest or {"--help", "-h", "--version", "-V"} & set(rest):
            return ("help",), [token for token in rest if token != "--confirm"]
        first = ALIASES.get((rest[0],), rest[0])
        if first == "doctor":
            return ("doctor",), rest
        second = rest[1] if len(rest) > 1 else ""
        command = (first, ALIASES.get((first, second), second))
        if command in READS or command in WRITES:
            return command, rest
        if first == "auth":
            raise Blocked("SESSION", "signing in and out is for the account owner")
        name = " ".join(command).strip()
        raise Blocked("NOT_ALLOWED", f"`kite {name}` is not on the guard's list")

    @staticmethod
    def _refuse_repeated_fields(tokens: Sequence[str]) -> None:
        seen: set[str] = set()
        for index, token in enumerate(tokens):
            if token == "--form" and index + 1 < len(tokens):
                field = tokens[index + 1]
            elif token.startswith("--form="):
                field = token.removeprefix("--form=")
            else:
                continue
            key = field.partition("=")[0]
            if key in seen:
                raise Blocked("INVALID_REQUEST", f"the field `{key}` is given more than once")
            seen.add(key)

    @staticmethod
    def _request(preview: CommandResult) -> WireRequest:
        try:
            value = json.loads(preview.stdout)
            if value["dry_run"] is not True:
                raise ValueError("not a dry run")
            body = value["body"] or {}
            return WireRequest(
                method=value["method"],
                path=value["path"],
                query=tuple((key, item) for key, item in value["query"]),
                form=tuple(body.get("form", {}).items()),
                json_body=body.get("json"),
            )
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise Blocked("INVALID_REQUEST", "kite's preview could not be understood") from error

    @staticmethod
    def _parse(request: WireRequest) -> Write:
        if request.query or request.json_body is not None:
            raise Blocked("INVALID_REQUEST", "an order may only use form fields")
        try:
            write = parse_write(request.method, request.path, dict(request.form))
        except ValueError as error:
            raise Blocked("INVALID_REQUEST", str(error)) from error
        if write.variety not in ("regular", "amo"):
            raise Blocked("INVALID_REQUEST", f"`{write.variety}` orders are not supported")
        return write

    # --- checking and sending ----------------------------------------------------

    def _check(self, write: Write, policy: Policy) -> Decimal | None:
        """Apply the limits. Returns the order value, or ``None`` for a cancellation."""
        if policy.read_only:
            raise Blocked("READ_ONLY", "the guard is in read-only mode")
        order = write.order or self._existing(write)
        if order.instrument not in policy.allowed_symbols:
            raise Blocked("SYMBOL", f"{order.instrument} is not on the allowed list")
        if write.kind == "cancel":
            return None
        # A SELL limit far below the market still fills near the market price, so the
        # limit price alone would understate the value.
        last = self._last_price(order.instrument)
        price = max(last, order.price or last, order.trigger_price or last)
        value = price * order.quantity
        if value > policy.max_order_value:
            raise Blocked(
                "ORDER_VALUE",
                f"order value {value:.2f} is above the limit of {policy.max_order_value:.2f}",
            )
        return value

    def _lookup(self, argv: list[str]) -> str:
        result = self._upstream(["--json", *argv], "guard")
        if result.exit_code == 0:
            return result.stdout
        try:
            reason = json.loads(result.stdout)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            reason = "kite returned an error"
        raise Blocked("CANNOT_CHECK", f"the order could not be checked: {reason}")

    def _existing(self, write: Write) -> OrderTerms:
        text = self._lookup(["orders", "get", write.order_id or ""])
        try:
            latest = json.loads(text)[-1]
            form = {
                key: str(latest[key])
                for key in (
                    "exchange",
                    "tradingsymbol",
                    "transaction_type",
                    "order_type",
                    "quantity",
                    "product",
                    "price",
                    "trigger_price",
                    "validity",
                )
            }
            return OrderTerms.from_form(latest["variety"], {**form, **dict(write.changes)})
        except (ValueError, KeyError, TypeError, IndexError) as error:
            raise Blocked("CANNOT_CHECK", "the existing order could not be read") from error

    def _last_price(self, instrument: str) -> Decimal:
        text = self._lookup(["market", "ltp", instrument])
        try:
            return Decimal(str(json.loads(text)[instrument]["last_price"]))
        except (ValueError, KeyError, TypeError, ArithmeticError) as error:
            raise Blocked("CANNOT_CHECK", f"no price is available for {instrument}") from error

    def _repeats(self, write: Write, state: GuardState, policy: Policy) -> str | None:
        if write.order is None:
            return None
        key, now = _duplicate_key(write.order), self.store.clock()
        for sent in reversed(state.sent):
            recent = now - sent.at <= policy.duplicate_window_seconds
            if sent.key == key and recent and sent.outcome != "rejected":
                return f"{sent.outcome}, {int(now - sent.at)} seconds ago"
        return None

    def _ask(
        self, state: GuardState, write: Write, value: Decimal | None, repeats: str | None
    ) -> Pending:
        """Record a request for the human to decide on. Asking twice gives the same id."""
        digest = write.digest()
        known = next((item for item in state.pending.values() if item.digest == digest), None)
        pending = Pending(
            request_id=known.request_id if known else self._new_id(),
            digest=digest,
            write=write,
            value=value,
            repeats=repeats,
        )
        state.pending[pending.request_id] = pending
        while len(state.pending) > MAX_PENDING:
            oldest = next(iter(state.pending))
            del state.pending[oldest]
            self.store.approval_path(oldest).unlink(missing_ok=True)
        self.store.save(state)
        return pending

    def _preview(self, write: Write, argv: list[str]) -> CommandResult:
        result = self._upstream(argv, "agent")
        state, policy = self.store.state(), self.store.policy()
        try:
            value = self._check(write, policy)
            pending = self._ask(state, write, value, self._repeats(write, state, policy))
            note = f"guard: waiting for the account owner to approve request {pending.request_id}"
        except Blocked as blocked:
            note = f"guard: this would be blocked: {blocked.message}"
        return result.model_copy(update={"stderr": f"{result.stderr}{note}\n"})

    def _send(self, write: Write, prefix: list[str], *, raw: bool) -> CommandResult:
        store, policy = self.store, self.store.policy()
        state = store.state()
        value = self._check(write, policy)
        repeats = self._repeats(write, state, policy)
        pending = self._ask(state, write, value, repeats)
        approval = self._approval(pending, state)
        if repeats and not (approval and approval.allow_duplicate):
            raise Blocked(
                "DUPLICATE",
                f"an equal order was already sent ({repeats}). Check `kite orders list`. "
                f"Sending it again needs approval of request {pending.request_id} as a repeat",
            )
        if approval is None:
            raise Blocked(
                "APPROVAL_REQUIRED",
                f"the account owner must approve request {pending.request_id} "
                f"({write.describe()}) outside this session",
            )

        command = command_for(write, raw=raw)
        check = self._upstream(["--json", *command], "guard")
        if check.exit_code != 0 or self._parse(self._request(check)).digest() != write.digest():
            raise Blocked("INVALID_REQUEST", "the rebuilt command does not match the order")

        # Use up the approval first. If this process dies while sending, the order counts
        # as sent with an unknown outcome, and the approval cannot be used again.
        key = _duplicate_key(write.order) if write.order else write.describe()
        state.used_nonces.append(approval.nonce)
        del state.pending[pending.request_id]
        state.sent.append(Sent(key=key, at=store.clock(), outcome="unknown"))
        store.save(state)
        store.approval_path(pending.request_id).unlink(missing_ok=True)

        result = self._upstream([*prefix, *command, "--confirm"], "agent")
        text = result.stdout + result.stderr
        if result.exit_code == 0:
            state.sent[-1] = state.sent[-1].model_copy(update={"outcome": "accepted"})
        elif "outcome is unknown" not in text and _REJECTED.search(text):
            state.sent[-1] = state.sent[-1].model_copy(update={"outcome": "rejected"})
        store.save(state)
        store.log(
            "sent",
            order=write.describe(),
            digest=write.digest(),
            request_id=pending.request_id,
            outcome=state.sent[-1].outcome,
        )
        return result

    def _approval(self, pending: Pending, state: GuardState) -> Approval | None:
        try:
            approval = self.store.read_approval(pending.request_id)
        except (ValueError, OSError) as error:
            raise Blocked("APPROVAL_INVALID", "the approval file could not be read") from error
        if approval is None:
            return None
        if not _same(approval.mac, approval.expected_mac(self.store.key())):
            raise Blocked("APPROVAL_INVALID", "the approval was not signed by the account owner")
        if approval.digest != pending.digest or approval.request_id != pending.request_id:
            raise Blocked("APPROVAL_INVALID", "the approval is for a different order")
        if approval.nonce in state.used_nonces:
            raise Blocked("APPROVAL_INVALID", "the approval was already used")
        if self.store.clock() >= approval.expires_at:
            self.store.approval_path(pending.request_id).unlink(missing_ok=True)
            raise Blocked(
                "APPROVAL_EXPIRED", f"the approval of request {pending.request_id} has expired"
            )
        return approval

    # --- reporting ---------------------------------------------------------------

    def _blocked(
        self,
        argv: Sequence[str],
        blocked: Blocked,
        request: WireRequest | None,
        *,
        as_json: bool,
    ) -> GuardReply:
        with self.store.lock():
            self.store.log(
                "blocked",
                code=blocked.code,
                message=blocked.message,
                argv=[_SECRET.sub(r"\1=<redacted>", token) for token in argv],
            )
        block = Block(code=blocked.code, message=blocked.message, request=request)
        if as_json:
            error = {"type": f"Guard{_camel(blocked.code)}", "message": blocked.message}
            text = json.dumps({"error": error, "ok": False}, indent=2, ensure_ascii=False)
            return GuardReply(result=CommandResult(exit_code=1, stdout=text + "\n"), block=block)
        return GuardReply(
            result=CommandResult(exit_code=1, stderr=f"error: guard: {blocked.message}\n"),
            block=block,
        )


def _same(left: str, right: str) -> bool:
    return secrets.compare_digest(left.encode(), right.encode())


def _camel(code: str) -> str:
    return "".join(word.capitalize() for word in code.split("_"))
