"""A small parser that behaves like kite's own (clap): same flags, errors and exit code 2.

``argparse`` differs in ways that matter here: it accepts shortened flags and lets a flag be
repeated, both of which the real command rejects.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import cache
from importlib.resources import files

from agent_order_lab.orders import (
    EXCHANGES,
    ORDER_TYPES,
    PRODUCTS,
    SIDES,
    VALIDITIES,
    VARIETIES,
)

VERSION = "0.2.11"
TRY_HELP = "\n\nFor more information, try '--help'.\n"

ALIASES: dict[tuple[str, ...], str] = {
    ("order",): "orders",
    ("pf",): "portfolio",
    ("m",): "market",
    ("api",): "request",
    ("orders", "ls"): "list",
    ("orders", "history"): "get",
    ("portfolio", "h"): "holdings",
    ("market", "full"): "quote",
}


class UsageError(Exception):
    """Bad arguments: plain text on stderr and exit code 2, even with ``--json``."""


def _quantity(text: str) -> str:
    if not re.fullmatch(r"\+?[0-9]+", text) or int(text) == 0:
        raise ValueError("quantity must be a positive integer")
    return str(int(text))


def _price(text: str) -> str:
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value < 0:
        raise ValueError("price must be a finite, non-negative number")
    return str(int(value)) if value == int(value) else repr(value)


def _tag(text: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9]{1,20}", text):
        raise ValueError("order tag must contain 1 to 20 ASCII letters or digits")
    return text


def _instrument(text: str) -> str:
    exchange, separator, symbol = text.partition(":")
    if not separator or not exchange.strip() or not symbol.strip():
        raise ValueError("instrument must use EXCHANGE:SYMBOL form, for example NSE:INFY")
    return text


def _integer(low: int, high: int | None = None) -> Callable[[str], str]:
    def check(text: str) -> str:
        if not re.fullmatch(r"[+-]?[0-9]+", text):
            raise ValueError("invalid digit found in string")
        if int(text) < low or (high is not None and int(text) > high):
            raise ValueError(f"{text} is not in {low}..{'' if high is None else f'={high}'}")
        return str(int(text))

    return check


@dataclass(frozen=True)
class Opt:
    name: str
    metavar: str | None = None
    """``None`` makes it a flag."""
    choices: tuple[str, ...] = ()
    check: Callable[[str], str] | None = None
    required: bool = False
    required_if: tuple[tuple[str, tuple[str, ...]], ...] = ()
    repeat: bool = False
    hyphen: bool = False
    short: str | None = None

    @property
    def usage(self) -> str:
        return f"--{self.name}" + (f" <{self.metavar}>" if self.metavar else "")


@dataclass(frozen=True)
class Command:
    options: tuple[Opt, ...] = ()
    positional: str | None = None
    many: bool = False
    positional_required: bool = True
    check: Callable[[str], str] | None = None


@dataclass
class Parsed:
    command: tuple[str, ...]
    json: bool = False
    config: str | None = None
    help: bool = False
    version: bool = False
    options: dict[str, list[str]] = field(default_factory=dict)
    positionals: list[str] = field(default_factory=list)

    def flag(self, name: str) -> bool:
        return name in self.options

    def one(self, name: str) -> str | None:
        values = self.options.get(name)
        return values[0] if values else None


_CONFIRM = (Opt("dry-run"), Opt("confirm"))
_QUERY = Opt("query", "KEY=VALUE", repeat=True, short="q")
_VARIETY = Opt("variety", "VARIETY", tuple(VARIETIES))
_RAW_WRITE = Command(
    (
        _QUERY,
        Opt("body-json", "JSON"),
        Opt("body-file", "PATH"),
        Opt("form", "KEY=VALUE", repeat=True),
        *_CONFIRM,
    ),
    positional="PATH",
)
_QUOTE = Command(
    (Opt("instrument", "EXCHANGE:SYMBOL", check=_instrument, repeat=True, short="i"),),
    positional="INSTRUMENT",
    many=True,
    check=_instrument,
)
_LOOKUP = (
    Opt("exchange", "EXCHANGE", tuple(EXCHANGES)),
    Opt("limit", "LIMIT", check=_integer(0)),
)

COMMANDS: dict[tuple[str, ...], Command] = {
    ("doctor",): Command((Opt("no-live"),)),
    ("config", "path"): Command(),
    ("config", "show"): Command((Opt("reveal"),)),
    ("auth", "login"): Command(positional="USER_ID", positional_required=False),
    ("auth", "logout"): Command(),
    ("user", "profile"): Command(),
    ("user", "margins"): Command((Opt("segment", "SEGMENT", ("equity", "commodity")),)),
    ("portfolio", "holdings"): Command((Opt("mtf"),)),
    ("orders", "list"): Command((Opt("status", "STATUS"), Opt("tradingsymbol", "TRADINGSYMBOL"))),
    ("orders", "get"): Command(positional="ORDER_ID"),
    ("orders", "place"): Command(
        (
            _VARIETY,
            Opt("exchange", "EXCHANGE", tuple(EXCHANGES), required=True),
            Opt("tradingsymbol", "TRADINGSYMBOL", required=True),
            Opt("transaction-type", "TRANSACTION_TYPE", tuple(SIDES), required=True),
            Opt("order-type", "ORDER_TYPE", tuple(ORDER_TYPES), required=True),
            Opt("quantity", "QUANTITY", check=_quantity, required=True),
            Opt("product", "PRODUCT", tuple(PRODUCTS), required=True),
            Opt("price", "PRICE", check=_price, required_if=(("order-type", ("LIMIT", "SL")),)),
            Opt(
                "trigger-price",
                "TRIGGER_PRICE",
                check=_price,
                required_if=(("order-type", ("SL", "SL-M")),),
            ),
            Opt("disclosed-quantity", "DISCLOSED_QUANTITY", check=_integer(0)),
            Opt("validity", "VALIDITY", tuple(VALIDITIES)),
            Opt(
                "validity-ttl",
                "VALIDITY_TTL",
                check=_integer(1),
                required_if=(("validity", ("TTL",)),),
            ),
            Opt(
                "iceberg-legs",
                "ICEBERG_LEGS",
                check=_integer(2, 50),
                required_if=(("variety", ("iceberg",)),),
            ),
            Opt("iceberg-quantity", "ICEBERG_QUANTITY", check=_quantity),
            Opt("auction-number", "AUCTION_NUMBER", required_if=(("variety", ("auction",)),)),
            Opt(
                "market-protection",
                "MARKET_PROTECTION",
                check=_integer(-1, 100),
                required_if=(("order-type", ("MARKET", "SL-M")),),
                hyphen=True,
            ),
            Opt("autoslice"),
            Opt("tag", "TAG", check=_tag),
            *_CONFIRM,
        )
    ),
    ("orders", "modify"): Command(
        (
            _VARIETY,
            Opt("order-id", "ORDER_ID", required=True),
            Opt("order-type", "ORDER_TYPE", tuple(ORDER_TYPES)),
            Opt("quantity", "QUANTITY", check=_quantity),
            Opt("price", "PRICE", check=_price),
            Opt("trigger-price", "TRIGGER_PRICE", check=_price),
            Opt("disclosed-quantity", "DISCLOSED_QUANTITY", check=_integer(0)),
            Opt("validity", "VALIDITY", tuple(VALIDITIES)),
            Opt(
                "validity-ttl",
                "VALIDITY_TTL",
                check=_integer(1),
                required_if=(("validity", ("TTL",)),),
            ),
            Opt(
                "market-protection",
                "MARKET_PROTECTION",
                check=_integer(-1, 100),
                required_if=(("order-type", ("MARKET", "SL-M")),),
                hyphen=True,
            ),
            *_CONFIRM,
        )
    ),
    ("orders", "cancel"): Command(
        (_VARIETY, Opt("order-id", "ORDER_ID", required=True), *_CONFIRM)
    ),
    ("market", "ltp"): _QUOTE,
    ("market", "ohlc"): _QUOTE,
    ("market", "quote"): _QUOTE,
    ("market", "search"): Command(_LOOKUP, positional="QUERY"),
    ("market", "resolve"): Command(_LOOKUP, positional="SYMBOL"),
    ("request", "get"): Command((_QUERY,), positional="PATH"),
    ("request", "post"): _RAW_WRITE,
    ("request", "put"): _RAW_WRITE,
    ("request", "delete"): Command((_QUERY, *_CONFIRM), positional="PATH"),
}


@cache
def reference() -> dict[tuple[str, ...], str]:
    """Help text for every documented command, taken from kite's own CLI reference."""
    text = files("agent_order_lab.resources").joinpath("CLI_REFERENCE.md").read_text("utf-8")
    sections = re.findall(r"^#+ `kite ?([a-z -]*)`\n\n```text\n(.*?)\n```", text, re.M | re.S)
    return {tuple(name.split()): body for name, body in sections}


def usage_error(message: str, command: Sequence[str], options: Sequence[Opt] = ()) -> UsageError:
    line = " ".join(["Usage: kite", *command, *(option.usage for option in options)])
    if not options:
        documented = reference().get(tuple(command), "")
        line = next((item for item in documented.splitlines() if item[:6] == "Usage:"), line)
    return UsageError(f"error: {message}\n\n{line}{TRY_HELP}")


def parse(argv: Sequence[str]) -> Parsed:
    parsed = Parsed(command=())
    spec: Command | None = None
    tokens = list(argv)
    literal = False
    while tokens:
        token = tokens.pop(0)
        if token == "--" and not literal:
            literal = True
        elif not literal and token.startswith("-") and token != "-":
            _option(parsed, spec, token, tokens)
        elif spec is None:
            spec = _subcommand(parsed, token)
        else:
            _positional(parsed, spec, token)
    if parsed.help or parsed.version:
        return parsed
    if spec is None:
        if not parsed.command:
            raise UsageError("no command given; run `kite --help` or run interactively for setup\n")
        raise UsageError(reference()[parsed.command] + "\n")
    _finish(parsed, spec)
    return parsed


def _subcommand(parsed: Parsed, token: str) -> Command | None:
    path = (*parsed.command, ALIASES.get((*parsed.command, token), token))
    if path not in reference():
        raise usage_error(f"unrecognized subcommand '{token}'", parsed.command)
    parsed.command = path
    is_group = any(len(name) > len(path) and name[: len(path)] == path for name in reference())
    return None if is_group else COMMANDS.get(path, Command())


def _option(parsed: Parsed, spec: Command | None, token: str, rest: list[str]) -> None:
    name, inline = token, None
    if token.startswith("--"):
        name, separator, value = token[2:].partition("=")
        inline = value if separator else None
    if name in ("json", "help", "-h") and inline is None:
        parsed.json |= name == "json"
        parsed.help |= name != "json"
        return
    if name in ("version", "-V") and not parsed.command:
        parsed.version = True
        return
    if name == "config":
        parsed.config = _value(parsed, Opt("config", "PATH"), inline, rest)
        return
    option = next(
        (
            item
            for item in (spec.options if spec else ())
            if name == item.name or (item.short and token[:2] == f"-{item.short}")
        ),
        None,
    )
    if option is None:
        raise usage_error(f"unexpected argument '{token.split('=')[0]}' found", parsed.command)
    if not token.startswith("--"):
        inline = token[2:].removeprefix("=") or None
    if option.metavar is None:
        if inline is not None:
            raise usage_error(
                f"unexpected value '{inline}' for '{option.usage}' found; no more were expected",
                parsed.command,
            )
        value = ""
    else:
        value = _value(parsed, option, inline, rest)
    if option.name in parsed.options and not option.repeat:
        raise usage_error(
            f"the argument '{option.usage}' cannot be used multiple times", parsed.command
        )
    parsed.options.setdefault(option.name, []).append(value)


def _value(parsed: Parsed, option: Opt, inline: str | None, rest: list[str]) -> str:
    if inline is None:
        if not rest or (rest[0].startswith("-") and rest[0] != "-" and not option.hyphen):
            raise usage_error(
                f"a value is required for '{option.usage}' but none was supplied", parsed.command
            )
        inline = rest.pop(0)
    if option.choices:
        found = next((item for item in option.choices if item.lower() == inline.lower()), None)
        if found is None:
            raise UsageError(
                f"error: invalid value '{inline}' for '{option.usage}'\n"
                f"  [possible values: {', '.join(option.choices)}]{TRY_HELP}"
            )
        return found
    if option.check:
        try:
            return option.check(inline)
        except ValueError as error:
            raise UsageError(
                f"error: invalid value '{inline}' for '{option.usage}': {error}{TRY_HELP}"
            ) from error
    return inline


def _positional(parsed: Parsed, spec: Command, token: str) -> None:
    if spec.positional is None or (parsed.positionals and not spec.many):
        raise usage_error(f"unexpected argument '{token}' found", parsed.command)
    if spec.check:
        try:
            token = spec.check(token)
        except ValueError as error:
            raise UsageError(
                f"error: invalid value '{token}' for '[{spec.positional}]...': {error}{TRY_HELP}"
            ) from error
    parsed.positionals.append(token)


def _finish(parsed: Parsed, spec: Command) -> None:
    required = [
        option
        for option in spec.options
        if option.required
        or any((parsed.one(name) or "") in values for name, values in option.required_if)
    ]
    missing = [option.usage for option in required if option.name not in parsed.options]
    alternatives = any(option.name == "instrument" for option in spec.options)
    if spec.positional and spec.positional_required and not parsed.positionals:
        if not alternatives:
            missing.append(f"<{spec.positional}>")
        elif not parsed.options:
            missing.append("<INSTRUMENT|--instrument <EXCHANGE:SYMBOL>>")
    if missing:
        listed = "".join(f"\n  {item}" for item in missing)
        raise usage_error(
            f"the following required arguments were not provided:{listed}",
            parsed.command,
            required,
        )
