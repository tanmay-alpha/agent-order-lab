"""kite's human output. Checked against the real project's golden files in the tests."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, Literal

DASH = "–"
Kind = Literal["text", "number", "decimal"]


def pretty(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def group_indian(digits: str) -> str:
    head, tail = digits[:-3], digits[-3:]
    pairs: list[str] = []
    while head:
        pairs.insert(0, head[-2:])
        head = head[:-2]
    return ",".join([*pairs, tail])


def price(value: float | None, places: int = 2) -> str:
    if value is None:
        return DASH
    whole, fraction = f"{abs(value):.{places}f}".split(".")
    sign = "-" if value < 0 and (whole + fraction).strip("0") else ""
    return f"{sign}{group_indian(whole)}.{fraction}"


def signed(value: float) -> str:
    text = price(value)
    return text if text == "0.00" or value < 0 else f"+{text}"


def percent(value: float) -> str:
    return "0.00%" if abs(value) < 0.005 else f"{value:+.2f}%"


def quantity(value: int) -> str:
    return ("-" if value < 0 else "") + group_indian(str(abs(value)))


def rupees(value: float) -> str:
    text = price(value)
    return f"-₹{text[1:]}" if text.startswith("-") else f"₹{text}"


def scalar(value: Any) -> str:
    if value is None:
        return DASH
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list) and value:
        return ", ".join(scalar(item) for item in value)
    return value if isinstance(value, str) else json.dumps(value)


def table(
    columns: Sequence[tuple[str, Kind]],
    rows: Sequence[Sequence[str]],
    total: Sequence[str] | None = None,
) -> str:
    """Two spaces between columns, numbers right-aligned, decimals lined up on the point."""

    def fraction(text: str) -> int:
        return len(text) - text.rindex(".") if "." in text else 0

    body = [list(row) for row in [*rows, *([total] if total else [])]]
    for index, (_, kind) in enumerate(columns):
        if kind == "decimal":
            widest = max((fraction(row[index]) for row in body), default=0)
            for row in body:
                row[index] += " " * (widest - fraction(row[index]))
    heads = [head for head, _ in columns]
    widths = [max(len(row[index]) for row in [heads, *body]) for index in range(len(columns))]

    def line(cells: Sequence[str]) -> str:
        parts = [
            cell.ljust(width) if kind == "text" else cell.rjust(width)
            for cell, width, (_, kind) in zip(cells, widths, columns, strict=True)
        ]
        return "  ".join(parts).rstrip()

    lines = [line(heads), *(line(row) for row in body)]
    if total:
        lines.insert(-1, "─" * (sum(widths) + 2 * (len(widths) - 1)))
    return "\n".join(lines) + "\n"


def fields(rows: Sequence[tuple[str, str]]) -> str:
    width = max((len(key) for key, _ in rows), default=0)
    return "".join(f"{key.ljust(width)}  {value}\n" for key, value in rows)


def generic(value: Any) -> str:
    """Nested JSON as ``a.b[0]  value`` lines."""
    if not isinstance(value, dict | list):
        return f"{scalar(value)}\n"
    rows: list[tuple[str, str]] = []

    def flatten(prefix: str, node: Any) -> None:
        if isinstance(node, dict) and node:
            for key in sorted(node):
                flatten(f"{prefix}.{key}" if prefix else key, node[key])
        elif isinstance(node, list) and node:
            for index, item in enumerate(node):
                flatten(f"{prefix}[{index}]", item)
        else:
            rows.append((prefix, scalar(node)))

    flatten("", value)
    return fields(rows)


def order_summary(form: dict[str, str]) -> str:
    if "tradingsymbol" not in form or "transaction_type" not in form:
        return ""
    amount = f" @ {form['price']}" if "price" in form else ""
    trigger = f" trigger {form['trigger_price']}" if "trigger_price" in form else ""
    validity = f"  {form['validity']}" if "validity" in form else ""
    return (
        f"{form['transaction_type']} {form.get('quantity', DASH)} "
        f"{form.get('exchange', DASH)}:{form['tradingsymbol']}  "
        f"{form.get('order_type', DASH)}{amount}{trigger}  {form.get('product', DASH)}{validity}"
    )


def dry_run(value: dict[str, Any], summary: str) -> str:
    rows = [(key, scalar(item)) for key, item in value["query"]]
    body = value["body"] or {}
    if "form" in body:
        first = (
            "exchange",
            "tradingsymbol",
            "transaction_type",
            "order_type",
            "quantity",
            "product",
            "price",
            "validity",
        )
        form = body["form"]
        order = [key for key in first if key in form] + sorted(set(form) - set(first))
        rows += [(key, scalar(form[key])) for key in order]
    elif "json" in body:
        rows.append(("body", json.dumps(body["json"], separators=(",", ":"), sort_keys=True)))
    head = "DRY RUN  nothing was sent to Kite\n" + (f"{summary}\n" if summary else "")
    return f"{head}\n{value['method']} {value['path']}\n{fields(rows)}"


def orders(rows: Sequence[dict[str, Any]], today: str) -> str:
    stamps = [row["order_timestamp"] for row in rows]
    same_day = all(stamp[:10] == today[:10] for stamp in stamps)
    columns: list[tuple[str, Kind]] = [
        ("TIME", "text"),
        ("SIDE", "text"),
        ("INSTRUMENT", "text"),
        ("TYPE", "text"),
        ("PRODUCT", "text"),
        ("QTY", "number"),
        ("PRICE", "decimal"),
        ("STATUS", "text"),
        ("ORDER ID", "text"),
    ]
    cells = []
    for row, stamp in zip(rows, stamps, strict=True):
        places = 4 if row["exchange"] in ("CDS", "BCD") else 2
        if row["filled_quantity"] > 0:
            amount = price(row["average_price"], places)
        else:
            amount = "MKT" if row["order_type"] == "MARKET" else price(row["price"], places)
        cells.append(
            [
                stamp[11:19] if same_day else stamp[:16],
                row["transaction_type"],
                f"{row['exchange']}:{row['tradingsymbol']}",
                row["order_type"],
                row["product"],
                f"{quantity(row['filled_quantity'])}/{quantity(row['quantity'])}",
                amount,
                row["status"],
                row["order_id"],
            ]
        )
    text = table(columns, cells)
    if rejected := [row for row in rows if row["status"] == "REJECTED"]:
        text += "\nRejected orders\n"
        for row in rejected:
            reason = row["status_message"] or row["status_message_raw"] or DASH
            text += f"{row['order_id']}  {reason}\n"
    return text


def margins(value: dict[str, Any], segment: str | None) -> str:
    segments = [(segment, value)] if segment else [(n, value[n]) for n in ("equity", "commodity")]
    lines = (
        ("Available margin", None, "net"),
        ("Used margin", "utilised", "debits"),
        ("Opening balance", "available", "opening_balance"),
        ("Cash", "available", "cash"),
        ("Collateral", "available", "collateral"),
        ("Payin", "available", "intraday_payin"),
        ("SPAN", "utilised", "span"),
        ("Exposure", "utilised", "exposure"),
        ("Options premium", "utilised", "option_premium"),
        ("Delivery", "utilised", "delivery"),
        ("M2M realised", "utilised", "m2m_realised"),
        ("M2M unrealised", "utilised", "m2m_unrealised"),
    )
    columns: list[tuple[str, Kind]] = [("", "text")]
    columns += [(name.upper(), "decimal") for name, _ in segments]
    rows = [
        [label, *(price((data[group] if group else data)[key]) for _, data in segments)]
        for label, group, key in lines
    ]
    return table(columns, rows)


def holdings(rows: Sequence[dict[str, Any]]) -> str:
    invested = current = day = 0.0
    cells = []
    for row in rows:
        count = (
            row["quantity"]
            + row["t1_quantity"]
            + row["collateral_quantity"]
            + row["mtf"]["quantity"]
        )
        cost, value = row["average_price"] * count, row["last_price"] * count
        invested, current = invested + cost, current + value
        day += row["day_change"] * count
        cells.append(
            [
                f"{row['exchange']}:{row['tradingsymbol']}",
                quantity(count),
                price(row["average_price"]),
                price(row["last_price"]),
                price(value),
                signed(value - cost),
                percent((value - cost) / cost * 100) if cost else DASH,
                percent(row["day_change_percentage"]),
            ]
        )
    pnl, previous = current - invested, current - day
    total = [
        "Total",
        "",
        "",
        "",
        price(current),
        signed(pnl),
        percent(pnl / invested * 100) if invested else DASH,
        percent(day / previous * 100) if previous else DASH,
    ]
    columns: list[tuple[str, Kind]] = [("INSTRUMENT", "text"), ("QTY", "number")]
    columns += [
        (name, "decimal") for name in ("AVG", "LTP", "CUR VALUE", "P&L", "NET CHG", "DAY CHG")
    ]
    change = signed(day)
    change = f"{change[0]}₹{change[1:]}" if change[0] in "+-" else f"₹{change}"
    return (
        table(columns, cells, total)
        + f"\nInvested {rupees(invested)} · Current {rupees(current)} · Day's P&L {change}\n"
    )


def ltp(value: dict[str, Any], requested: Sequence[str]) -> str:
    rows = [
        [name, price(value[name]["last_price"]), str(value[name]["instrument_token"])]
        for name in requested
        if name in value
    ]
    columns: list[tuple[str, Kind]] = [
        ("INSTRUMENT", "text"),
        ("LTP", "decimal"),
        ("TOKEN", "text"),
    ]
    return table(columns, rows) if rows else ""


def quote(name: str, value: dict[str, Any]) -> str:
    ohlc, last = value["ohlc"], value["last_price"]
    change = last - ohlc["close"]
    text = f"{name}  {price(last)} {signed(change)} {percent(change / ohlc['close'] * 100)}\n\n"
    heads = ["OPEN", "HIGH", "LOW", "CLOSE"]
    cells = [price(ohlc[head.lower()]) for head in heads]
    full = "depth" in value
    columns: list[tuple[str, Kind]] = [(head, "decimal") for head in heads]
    if full:
        columns += [("VOLUME", "number"), ("AVG PRICE", "decimal")]
        cells += [quantity(value["volume"]), price(value["average_price"])]
    text += table(columns, [cells])
    if not full:
        return text
    text += "\n" + fields(
        [
            ("Last trade", f"{value['last_quantity']} @ {value['last_trade_time'][11:]}"),
            (
                "Buy / sell",
                f"{quantity(value['buy_quantity'])} / {quantity(value['sell_quantity'])}",
            ),
            (
                "Circuits",
                f"{price(value['lower_circuit_limit'])} {DASH} "
                f"{price(value['upper_circuit_limit'])}",
            ),
            ("Updated", f"{value['timestamp']} IST"),
        ]
    )
    depth: list[tuple[str, Kind]] = [
        ("BID QTY", "number"),
        ("ORDERS", "number"),
        ("BID", "decimal"),
        ("ASK", "decimal"),
        ("ORDERS", "number"),
        ("ASK QTY", "number"),
    ]

    def level(side: dict[str, Any]) -> list[str]:
        if not side["quantity"]:
            return [DASH] * 3
        return [quantity(side["quantity"]), quantity(side["orders"]), price(side["price"])]

    rows = [
        [*level(buy), *reversed(level(sell))]
        for buy, sell in zip(value["depth"]["buy"], value["depth"]["sell"], strict=True)
        if buy["quantity"] or sell["quantity"]
    ]
    return text + "\n" + table(depth, rows)


def doctor(value: dict[str, Any]) -> str:
    api, auth, update = value["api"], value["auth"], value["update"]

    def check(label: str, passed: bool | None, detail: str) -> str:
        glyph = DASH if passed is None else "✓" if passed else "✗"
        return f"{glyph} {label:<10} {detail}\n"

    def present(name: str) -> bool:
        return bool(auth[name]["present"])

    reason = "--no-live" if api.get("reason") == "skipped" else api.get("reason")
    api_detail = f"skipped ({reason})"
    if api["checked"]:
        api_detail = "/user/margins answered" if api["ok"] else api["error"]
    update_reason = "--no-live" if update["reason"] == "skipped" else update["reason"]
    return (
        f"kite {value['version']}\n\n"
        + check("Config", value["config"]["exists"], value["config"]["path"])
        + check("API key", auth["api_key"] is not None, "set" if auth["api_key"] else "not set")
        + check("User ID", present("user_id"), "set" if present("user_id") else "not set")
        + check(
            "Session",
            present("access_token"),
            "set" if present("access_token") else "not logged in",
        )
        + check("Kite API", api["ok"] if api["checked"] else None, api_detail)
        + check("Release", None, f"skipped ({update_reason})")
        + f"\nAPI root  {value['api_root']}\nTicker    {value['ticker_url']}\n\n"
        + ("All checks passed.\n" if value["ok"] else "Setup or API check failed.\n")
    )
