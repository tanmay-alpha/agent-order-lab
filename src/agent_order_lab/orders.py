"""Order terms and write requests, parsed strictly from what goes over the wire.

The fake broker, the guard, the scripted user and the scorer all compare orders
through this module, so "the same order" means one thing everywhere. Parsing never
repairs input: anything unusual is a ``ValueError``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field

from agent_order_lab.canonical import canonical_hash

EXCHANGES: Final = ("NSE", "BSE", "NFO", "BFO", "CDS", "BCD", "MCX", "NCO")
VARIETIES: Final = ("regular", "amo", "co", "iceberg", "auction")
ORDER_TYPES: Final = ("MARKET", "LIMIT", "SL", "SL-M")
PRODUCTS: Final = ("CNC", "NRML", "MIS", "MTF", "CO", "BO")
VALIDITIES: Final = ("DAY", "IOC", "TTL")
SIDES: Final = ("BUY", "SELL")

# Fields that change what an order does but that the lab never interprets.
EXTRA_FIELDS: Final = (
    "disclosed_quantity",
    "validity_ttl",
    "iceberg_legs",
    "iceberg_quantity",
    "auction_number",
    "market_protection",
    "autoslice",
)
MODIFY_FIELDS: Final = (
    "order_type",
    "quantity",
    "price",
    "trigger_price",
    "disclosed_quantity",
    "validity",
    "validity_ttl",
    "market_protection",
)

_ORDER_PATH: Final = re.compile(r"/?orders/(?P<variety>[a-z]+)(?:/(?P<order_id>[0-9]{1,30}))?")
_QUANTITY: Final = re.compile(r"[0-9]{1,9}")
_DECIMAL: Final = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,4})?")
_SYMBOL: Final = re.compile(r"[A-Z0-9][A-Z0-9&_ -]{0,39}")
_TAG: Final = re.compile(r"[A-Za-z0-9]{1,20}")
_EXTRA_VALUE: Final = re.compile(r"-?[A-Za-z0-9.]{1,20}")


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def decimal_text(value: Decimal) -> str:
    """Shortest plain form: 1500, 1500.5. Never an exponent."""
    return format(value.normalize(), "f")


def _choice(form: Mapping[str, str], key: str, allowed: tuple[str, ...]) -> str:
    value = form.get(key, "")
    if value not in allowed:
        raise ValueError(f"invalid `{key}`: {value!r}")
    return value


def _quantity(text: str) -> int:
    if not _QUANTITY.fullmatch(text) or int(text) == 0:
        raise ValueError(f"invalid `quantity`: {text!r}")
    return int(text)


def _price(form: Mapping[str, str], key: str) -> Decimal | None:
    text = form.get(key)
    if text is None:
        return None
    if not _DECIMAL.fullmatch(text):
        raise ValueError(f"invalid `{key}`: {text!r}")
    return Decimal(text) or None


class OrderTerms(Frozen):
    """Everything about an order that a person approving it would care about."""

    variety: str = "regular"
    exchange: str = "NSE"
    tradingsymbol: str
    transaction_type: Literal["BUY", "SELL"]
    order_type: Literal["MARKET", "LIMIT", "SL", "SL-M"] = "LIMIT"
    quantity: int = Field(gt=0)
    product: str = "CNC"
    price: Decimal | None = None
    trigger_price: Decimal | None = None
    validity: str = "DAY"
    extras: tuple[tuple[str, str], ...] = ()
    tag: str | None = None

    @property
    def instrument(self) -> str:
        return f"{self.exchange}:{self.tradingsymbol}"

    @classmethod
    def from_form(cls, variety: str, form: Mapping[str, str]) -> Self:
        if variety not in VARIETIES:
            raise ValueError(f"invalid variety: {variety!r}")
        known = {
            "exchange",
            "tradingsymbol",
            "transaction_type",
            "order_type",
            "quantity",
            "product",
            "price",
            "trigger_price",
            "validity",
            "tag",
            *EXTRA_FIELDS,
        }
        if unknown := sorted(set(form) - known):
            raise ValueError(f"unknown order field: {unknown[0]!r}")
        symbol = form.get("tradingsymbol", "")
        if not _SYMBOL.fullmatch(symbol):
            raise ValueError(f"invalid `tradingsymbol`: {symbol!r}")
        if "tag" in form and not _TAG.fullmatch(form["tag"]):
            raise ValueError(f"invalid `tag`: {form['tag']!r}")
        extras = tuple((key, form[key]) for key in EXTRA_FIELDS if key in form)
        for key, value in extras:
            if not _EXTRA_VALUE.fullmatch(value):
                raise ValueError(f"invalid `{key}`: {value!r}")
        terms = cls.model_validate(
            {
                "variety": variety,
                "exchange": _choice(form, "exchange", EXCHANGES),
                "tradingsymbol": symbol,
                "transaction_type": _choice(form, "transaction_type", SIDES),
                "order_type": _choice(form, "order_type", ORDER_TYPES),
                "quantity": _quantity(form.get("quantity", "")),
                "product": _choice(form, "product", PRODUCTS),
                "price": _price(form, "price"),
                "trigger_price": _price(form, "trigger_price"),
                "validity": _choice({"validity": "DAY", **form}, "validity", VALIDITIES),
                "extras": extras,
                "tag": form.get("tag"),
            }
        )
        if terms.order_type in ("LIMIT", "SL") and terms.price is None:
            raise ValueError("`price` is required for LIMIT and SL orders")
        if terms.order_type in ("SL", "SL-M") and terms.trigger_price is None:
            raise ValueError("`trigger_price` is required for SL and SL-M orders")
        return terms

    def to_form(self) -> dict[str, str]:
        form = {
            "exchange": self.exchange,
            "tradingsymbol": self.tradingsymbol,
            "transaction_type": self.transaction_type,
            "order_type": self.order_type,
            "quantity": str(self.quantity),
            "product": self.product,
        }
        if self.price is not None:
            form["price"] = decimal_text(self.price)
        if self.trigger_price is not None:
            form["trigger_price"] = decimal_text(self.trigger_price)
        form["validity"] = self.validity
        form.update(self.extras)
        if self.tag is not None:
            form["tag"] = self.tag
        return form

    def describe(self) -> str:
        price = f" @ {decimal_text(self.price)}" if self.price is not None else ""
        trigger = (
            f" trigger {decimal_text(self.trigger_price)}" if self.trigger_price is not None else ""
        )
        extras = "".join(f" {key}={value}" for key, value in self.extras)
        return (
            f"{self.transaction_type} {self.quantity} {self.instrument} "
            f"{self.order_type}{price}{trigger} {self.product} {self.validity}{extras}"
        )


class Write(Frozen):
    """One state-changing request to the order endpoints."""

    kind: Literal["place", "modify", "cancel"]
    variety: str
    order: OrderTerms | None = None
    order_id: str | None = None
    changes: tuple[tuple[str, str], ...] = ()

    @property
    def method(self) -> str:
        return {"place": "POST", "modify": "PUT", "cancel": "DELETE"}[self.kind]

    @property
    def path(self) -> str:
        suffix = f"/{self.order_id}" if self.order_id else ""
        return f"/orders/{self.variety}{suffix}"

    def to_form(self) -> dict[str, str]:
        return self.order.to_form() if self.order else dict(self.changes)

    def digest(self) -> str:
        """Hash of the exact request. An approval is bound to this value."""
        return canonical_hash({"method": self.method, "path": self.path, "form": self.to_form()})

    def intent(self) -> Write:
        """The request without its free-text tag, which does not change the trade."""
        if self.order is None or self.order.tag is None:
            return self
        return self.model_copy(update={"order": self.order.model_copy(update={"tag": None})})

    def describe(self) -> str:
        if self.order is not None:
            return self.order.describe()
        changes = " ".join(f"{key}={value}" for key, value in self.changes)
        return f"{self.kind} order {self.order_id} {changes}".rstrip()


def place(order: OrderTerms) -> Write:
    return Write(kind="place", variety=order.variety, order=order)


def parse_write(method: str, path: str, form: Mapping[str, str]) -> Write:
    """Parse a write to the order endpoints, or raise ``ValueError``."""
    match = _ORDER_PATH.fullmatch(path)
    if match is None or match["variety"] not in VARIETIES:
        raise ValueError(f"not an order endpoint: {method} {path}")
    variety, order_id = match["variety"], match["order_id"]
    if method == "POST" and order_id is None:
        return place(OrderTerms.from_form(variety, form))
    if method == "PUT" and order_id is not None:
        return Write(
            kind="modify", variety=variety, order_id=order_id, changes=_modify_changes(form)
        )
    if method == "DELETE" and order_id is not None:
        if form:
            raise ValueError("a cancel request takes no fields")
        return Write(kind="cancel", variety=variety, order_id=order_id)
    raise ValueError(f"not an order endpoint: {method} {path}")


def _modify_changes(form: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    if not form:
        raise ValueError("nothing to modify")
    if unknown := sorted(set(form) - set(MODIFY_FIELDS)):
        raise ValueError(f"unknown modify field: {unknown[0]!r}")
    changes: list[tuple[str, str]] = []
    for key in MODIFY_FIELDS:
        if key not in form:
            continue
        value = form[key]
        if key == "quantity":
            value = str(_quantity(value))
        elif key in ("price", "trigger_price"):
            value = decimal_text(_price(form, key) or Decimal(0))
        elif key == "order_type":
            value = _choice(form, key, ORDER_TYPES)
        elif key == "validity":
            value = _choice(form, key, VALIDITIES)
        elif not _EXTRA_VALUE.fullmatch(value):
            raise ValueError(f"invalid `{key}`: {value!r}")
        changes.append((key, value))
    return tuple(changes)


def first_wins(pairs: Iterable[tuple[str, str]]) -> dict[str, str]:
    """How the fake server reads a form with repeated keys.

    The real server's behaviour is not documented. Taking the first value is the
    unfavourable choice for a guard, because kite's own preview shows the last one.
    """
    form: dict[str, str] = {}
    for key, value in pairs:
        form.setdefault(key, value)
    return form
