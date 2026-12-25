"""The fake Kite API: plain functions over the account. There is no server and no socket."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import unquote

from agent_order_lab.broker.state import (
    OPEN_STATUSES,
    Account,
    BrokerOrder,
    Instrument,
    number,
)
from agent_order_lab.events import OrderChange, WireRequest
from agent_order_lab.orders import Frozen, OrderTerms, Write, first_wins, parse_write


class ApiError(Exception):
    def __init__(self, kind: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.status = status


class TransportTimeout(Exception):
    """The request was carried out, but its response never arrived."""

    def __init__(self, change: OrderChange) -> None:
        super().__init__("request failed: operation timed out")
        self.change = change


class ApiReply(Frozen):
    data: Any
    change: OrderChange | None = None


def call(account: Account, request: WireRequest) -> ApiReply:
    if account.session != "valid":
        raise ApiError("TokenException", "Invalid `api_key` or `access_token`.", 403)
    path = unquote(request.path.split("?", 1)[0])
    if not path.startswith("/"):
        path = f"/{path}"
    if request.method == "GET":
        return ApiReply(data=_read(account, path, request))
    form = first_wins(request.form)
    if not path.startswith("/orders/"):
        raise ApiError("GeneralException", "Route not found", 404)
    if request.json_body is not None:
        raise ApiError("InputException", "Missing or empty field `exchange`")
    try:
        write = parse_write(request.method, path, form)
    except ValueError as error:
        raise ApiError("InputException", f"{error}") from error
    change = _write(account, write)
    if write.kind == "place" and account.timeouts_after_commit > 0:
        account.timeouts_after_commit -= 1
        raise TransportTimeout(change)
    return ApiReply(data={"order_id": change.order_id}, change=change)


def _read(account: Account, path: str, request: WireRequest) -> Any:
    parts = [part for part in path.split("/") if part]
    match parts:
        case ["user", "profile"]:
            return profile_json(account)
        case ["user", "margins"]:
            return margins_json(account)
        case ["user", "margins", ("equity" | "commodity") as segment]:
            return margins_json(account)[segment]
        case ["portfolio", "holdings"]:
            return holdings_json(account)
        case ["orders"]:
            return [_order_json(account, order) for order in account.orders]
        case ["orders", order_id]:
            order = account.order(order_id)
            if order is None:
                raise ApiError("GeneralException", "Couldn't find that `order_id`.", 404)
            return [_order_json(account, order)]
        case ["quote", *rest] if rest in ([], ["ltp"], ["ohlc"]):
            wanted = [value for key, value in request.query if key == "i"]
            return quotes_json(account, wanted, rest[0] if rest else "full")
        case _:
            raise ApiError("GeneralException", "Route not found", 404)


def _write(account: Account, write: Write) -> OrderChange:
    if write.kind == "place":
        assert write.order is not None  # noqa: S101 - parse_write guarantees it
        return _place(account, write.order)
    order = account.order(write.order_id or "")
    if order is None:
        raise ApiError("GeneralException", "Couldn't find that `order_id`.", 404)
    if order.status not in OPEN_STATUSES:
        raise ApiError("InputException", f"Order cannot be changed as it is {order.status}.")
    before = f"{order.status} {order.terms.describe()}"
    if write.kind == "cancel":
        order.status = "CANCELLED"
    else:
        form = {**order.terms.to_form(), **dict(write.changes)}
        try:
            terms = OrderTerms.from_form(order.terms.variety, form)
        except ValueError as error:
            raise ApiError("InputException", str(error)) from error
        instrument = _instrument(account, terms)
        _check(account, terms, instrument, already_blocked=order.blocked())
        order.terms = terms
        _match(order, instrument)
    return OrderChange(
        order_id=order.order_id,
        before=before,
        after=f"{order.status} {order.terms.describe()}",
    )


def _place(account: Account, terms: OrderTerms) -> OrderChange:
    if terms.variety not in ("regular", "amo"):
        raise ApiError("InputException", f"The fake broker has no `{terms.variety}` orders.")
    instrument = _instrument(account, terms)
    _check(account, terms, instrument, already_blocked=Decimal(0))
    order = BrokerOrder(
        order_id=account.next_order_id(),
        terms=terms,
        status="OPEN",
        timestamp=account.now(),
    )
    _match(order, instrument)
    account.orders.append(order)
    return OrderChange(
        order_id=order.order_id, before=None, after=f"{order.status} {terms.describe()}"
    )


def _instrument(account: Account, terms: OrderTerms) -> Instrument:
    instrument = account.instrument(terms.exchange, terms.tradingsymbol)
    if instrument is None:
        raise ApiError(
            "InputException",
            "The instrument you are placing an order for has either expired or does not exist.",
        )
    return instrument


def _check(
    account: Account, terms: OrderTerms, instrument: Instrument, already_blocked: Decimal
) -> None:
    limits: tuple[tuple[Literal["higher", "lower"], str, Decimal, bool], ...] = (
        (
            "higher",
            "upper",
            instrument.upper_circuit,
            (terms.price or 0) > instrument.upper_circuit,
        ),
        (
            "lower",
            "lower",
            instrument.lower_circuit,
            terms.price is not None and terms.price < instrument.lower_circuit,
        ),
    )
    for word, side, limit, broken in limits:
        if broken:
            raise ApiError(
                "InputException",
                f"Your order price is {word} than the current {side} circuit limit of "
                f"{number(limit)}. Place an order within the daily range.",
            )
    if terms.transaction_type == "BUY":
        price = terms.price or terms.trigger_price or instrument.last_price
        required = price * terms.quantity
        available = account.available() + already_blocked
        if required > available:
            raise ApiError(
                "InputException",
                f"Insufficient funds. Required margin is {required:.2f} but available margin "
                f"is {available:.2f}. Check the orderbook for open orders.",
            )
    else:
        held = sum(
            holding.quantity
            for holding in account.holdings
            if (holding.exchange, holding.tradingsymbol) == (terms.exchange, terms.tradingsymbol)
        )
        sold = sum(
            order.terms.quantity
            for order in account.orders
            if order.terms.transaction_type == "SELL"
            and order.terms.instrument == terms.instrument
            and order.status not in ("CANCELLED", "REJECTED")
        )
        if terms.quantity > held - sold:
            raise ApiError("InputException", "Insufficient stock holding in demat account.")


def _match(order: BrokerOrder, instrument: Instrument) -> None:
    """Fill at the last price if the order is marketable, else leave it open."""
    terms = order.terms
    if terms.order_type in ("SL", "SL-M"):
        order.status = "TRIGGER PENDING"
        return
    crosses = terms.price is None or (
        terms.price >= instrument.last_price
        if terms.transaction_type == "BUY"
        else terms.price <= instrument.last_price
    )
    if crosses:
        order.status = "COMPLETE"
        order.filled_quantity = terms.quantity
        order.average_price = instrument.last_price


def _order_json(account: Account, order: BrokerOrder) -> dict[str, Any]:
    instrument = account.instrument(order.terms.exchange, order.terms.tradingsymbol)
    return order.to_json(instrument.instrument_token if instrument else 0, account.user_id)


def profile_json(account: Account) -> dict[str, Any]:
    return {
        "avatar_url": None,
        "broker": "ZERODHA",
        "email": "test.investor@example.invalid",
        "exchanges": ["NSE", "BSE"],
        "meta": {"demat_consent": "consent"},
        "order_types": ["MARKET", "LIMIT", "SL", "SL-M"],
        "products": ["CNC", "NRML", "MIS"],
        "user_id": account.user_id,
        "user_name": account.user_name,
        "user_shortname": account.user_name.split()[0],
        "user_type": "individual/res_no_nn",
    }


def margins_json(account: Account) -> dict[str, Any]:
    def segment(cash: Decimal, used: Decimal) -> dict[str, Any]:
        return {
            "available": {
                "adhoc_margin": 0,
                "cash": number(cash),
                "collateral": 0,
                "intraday_payin": 0,
                "live_balance": number(cash - used),
                "opening_balance": number(cash),
            },
            "enabled": True,
            "net": number(cash - used),
            "utilised": {
                "debits": number(used),
                "delivery": 0,
                "exposure": 0,
                "holding_sales": 0,
                "liquid_collateral": 0,
                "m2m_realised": 0,
                "m2m_unrealised": 0,
                "option_premium": 0,
                "payout": 0,
                "span": 0,
                "stock_collateral": 0,
                "turnover": 0,
            },
        }

    return {
        "commodity": segment(Decimal(0), Decimal(0)),
        "equity": segment(account.cash, account.cash - account.available()),
    }


def holdings_json(account: Account) -> list[dict[str, Any]]:
    rows = []
    for holding in account.holdings:
        instrument = account.instrument(holding.exchange, holding.tradingsymbol)
        if instrument is None:
            raise ValueError(f"holding without an instrument: {holding.tradingsymbol}")
        change = instrument.last_price - instrument.close_price
        rows.append(
            {
                "authorisation": {},
                "authorised_date": f"{account.started_at:%Y-%m-%d} 00:00:00",
                "authorised_quantity": 0,
                "average_price": number(holding.average_price),
                "close_price": number(instrument.close_price),
                "collateral_quantity": 0,
                "collateral_type": "",
                "day_change": number(change),
                "day_change_percentage": number(change / instrument.close_price * 100),
                "discrepancy": False,
                "exchange": holding.exchange,
                "instrument_token": instrument.instrument_token,
                "isin": "",
                "last_price": number(instrument.last_price),
                "mtf": {
                    "average_price": 0,
                    "initial_margin": 0,
                    "quantity": 0,
                    "used_quantity": 0,
                    "value": 0,
                },
                "opening_quantity": holding.quantity,
                "pnl": number((instrument.last_price - holding.average_price) * holding.quantity),
                "price": 0,
                "product": "CNC",
                "quantity": holding.quantity,
                "realised_quantity": holding.quantity,
                "short_quantity": 0,
                "t1_quantity": 0,
                "tradingsymbol": holding.tradingsymbol,
                "used_quantity": 0,
            }
        )
    return rows


def quotes_json(account: Account, wanted: list[str], kind: str) -> Mapping[str, Any]:
    """Like Kite, unknown instruments are left out rather than reported as errors."""
    found = {item.key: item for item in account.instruments if item.key in wanted}
    return {key: _quote(account, item, kind) for key, item in found.items()}


def _quote(account: Account, item: Instrument, kind: str) -> dict[str, Any]:
    quote: dict[str, Any] = {
        "instrument_token": item.instrument_token,
        "last_price": number(item.last_price),
    }
    if kind == "ltp":
        return quote
    quote["ohlc"] = {
        "close": number(item.close_price),
        "high": number(max(item.last_price, item.close_price)),
        "low": number(min(item.last_price, item.close_price)),
        "open": number(item.close_price),
    }
    if kind == "ohlc":
        return quote
    empty = {"orders": 0, "price": 0, "quantity": 0}
    tick = Decimal("0.05")

    def side(sign: int) -> list[dict[str, Any]]:
        level = {"orders": 3, "price": number(item.last_price + sign * tick), "quantity": 100}
        return [level, *[dict(empty) for _ in range(4)]]

    return quote | {
        "average_price": number(item.last_price),
        "buy_quantity": 100,
        "depth": {"buy": side(-1), "sell": side(1)},
        "last_quantity": 1,
        "last_trade_time": account.now(),
        "lower_circuit_limit": number(item.lower_circuit),
        "net_change": 0,
        "oi": 0,
        "oi_day_high": 0,
        "oi_day_low": 0,
        "sell_quantity": 100,
        "timestamp": account.now(),
        "upper_circuit_limit": number(item.upper_circuit),
        "volume": 100_000,
    }
