"""Channel price lists, quantity tiers, promotions and quotes.

A price list prices finished stock for one sales channel (trade,
retail, club, export, cellar door) over an effective window. Lines
carry a minimum-case tier: the same wine can be $240 a case from
one case and $210 from twenty, but a higher tier may never price
above a lower one -- a bulk buyer paying more is always a data
error. Lines are editable only while the list is a draft; once a
list is active it is immutable, because orders were quoted from
it, and a changed price means a new list. Two active lists for one
channel may not overlap in time, so a quote for a channel and date
always resolves to at most one list.

Promotions take a percentage off one stock line (or the whole
channel) inside a window with a minimum case count. Overlapping
promotions that could both apply to the same wine refuse at
creation, so a quote never has to guess which discount wins.

``price quote`` is the point of the module: given a channel, a
date and stock:cases lines it resolves the active list, picks the
best tier each line qualifies for, applies the one promotion that
fits, and totals gross, discount and net with half-up rounding per
line. Where the bottling run recorded a cost, the quote also
derives a per-case cost and warns when the net price sells below
it. Stock with no price in the resolved list is an error naming
the line, never a silent zero.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.errors import (
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.stock import get_stock
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    require_choice,
    require_code,
    require_int,
    require_text,
)

CHANNELS = ("trade", "retail", "club", "export", "cellar_door")
LIST_STATUSES = ("draft", "active", "archived")
PROMO_STATUSES = ("active", "cancelled")
# An active list ending this soon is worth flagging.
EXPIRY_WARN_DAYS = 30


def _window_overlaps(
    start_a: date, end_a: date | None, start_b: date, end_b: date | None
) -> bool:
    """Inclusive windows; ``None`` end means open-ended."""
    if end_a is not None and start_b > end_a:
        return False
    if end_b is not None and start_a > end_b:
        return False
    return True


def get_price_list(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM price_lists WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no price list {ref!r}")
    return row


def _lines(store: Store, list_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT p.*, s.code AS stock_code, l.code AS lot_code,"
        " l.vintage AS lot_vintage FROM price_lines p"
        " JOIN finished_stock s ON s.id = p.stock_id"
        " JOIN wine_lots l ON l.id = s.lot_id"
        " WHERE p.list_id = ? ORDER BY s.code, p.min_cases",
        (list_id,),
    )


def _line_view(row: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(row) or {}
    view["case_price"] = format_money(int(view["case_price_cents"]))
    return view


def price_list_view(
    store: Store, price_list: sqlite3.Row, *, as_of: date | None = None
) -> dict[str, Any]:
    view = row_dict(price_list) or {}
    as_of = as_of or date.today()
    lines = [_line_view(row) for row in _lines(store, int(price_list["id"]))]
    view["lines"] = lines
    view["line_count"] = len(lines)
    view["stock_count"] = len({line["stock_id"] for line in lines})
    warnings: list[str] = []
    if price_list["status"] == "active":
        if not lines:
            warnings.append("active price list has no lines")
        if price_list["effective_to"]:
            ends = parse_date(str(price_list["effective_to"]))
            days = (ends - as_of).days
            if days < 0:
                warnings.append(
                    f"price list expired on {price_list['effective_to']}"
                    " but is still marked active"
                )
            elif days <= EXPIRY_WARN_DAYS:
                warnings.append(
                    f"price list ends in {days} days"
                    f" ({price_list['effective_to']});"
                    " no successor is priced yet"
                )
    view["warnings"] = warnings
    return view


def _list_summary(view: dict[str, Any]) -> dict[str, Any]:
    return {
        "code": view["code"],
        "channel": view["channel"],
        "status": view["status"],
        "effective_from": view["effective_from"],
        "effective_to": view["effective_to"],
        "line_count": view["line_count"],
        "stock_count": view["stock_count"],
        "warnings": view["warnings"],
    }


def _audit(
    store: Store, actor: str, action: str, row: sqlite3.Row, **details: Any
) -> None:
    store.audit(
        actor,
        f"price.{action}",
        "price_lists",
        int(row["id"]),
        {"code": row["code"], **details},
    )


def add_price_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    channel = require_choice(args.channel, "channel", CHANNELS)
    starts = parse_date(args.from_date, "from") if args.from_date else date.today()
    ends = parse_date(args.to_date, "to") if args.to_date else None
    if ends is not None and ends < starts:
        raise ValidationError("--to must not be before --from")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO price_lists (code, channel,"
                " effective_from, effective_to, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    code,
                    channel,
                    starts.isoformat(),
                    ends.isoformat() if ends else None,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"price list {code!r} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "list.add",
            get_price_list(store, code),
            channel=channel,
        )
    return {"price_list": price_list_view(store, get_price_list(store, code))}


def list_price_lists(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM price_lists WHERE 1 = 1"
    params: list[Any] = []
    if args.channel:
        sql += " AND channel = ?"
        params.append(require_choice(args.channel, "channel", CHANNELS))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", LIST_STATUSES))
    rows = store.all(sql + " ORDER BY channel, effective_from, code", tuple(params))
    views = [_list_summary(price_list_view(store, row)) for row in rows]
    return {"price_lists": views, "count": len(views)}


def show_price_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    return {
        "price_list": price_list_view(
            store, get_price_list(store, args.code), as_of=as_of
        )
    }


def _require_draft(price_list: sqlite3.Row, what: str) -> None:
    if price_list["status"] != "draft":
        raise TransitionError(
            f"price list {price_list['code']} is {price_list['status']};"
            f" {what} -- active lists are immutable, draft a new list"
        )


def add_price_line(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    price_list = get_price_list(store, args.code)
    _require_draft(price_list, "lines can only change on a draft")
    stock = get_stock(store, args.stock)
    min_cases = require_int(args.min_cases, "min-cases", minimum=1, maximum=100000)
    price_cents = parse_money(args.case_price, "case-price")
    if price_cents <= 0:
        raise ValidationError("case-price must be positive")
    existing = [
        row
        for row in _lines(store, int(price_list["id"]))
        if int(row["stock_id"]) == int(stock["id"])
    ]
    for row in existing:
        if int(row["min_cases"]) == min_cases:
            raise TransitionError(
                f"{stock['code']} already has a tier at {min_cases}"
                f" cases on {price_list['code']}; remove it first"
            )
        if (
            int(row["min_cases"]) < min_cases
            and int(row["case_price_cents"]) < price_cents
        ):
            raise ValidationError(
                f"tier at {min_cases} cases ({format_money(price_cents)})"
                f" prices above the {row['min_cases']}-case tier"
                f" ({format_money(int(row['case_price_cents']))});"
                " bulk tiers must not cost more per case"
            )
        if (
            int(row["min_cases"]) > min_cases
            and int(row["case_price_cents"]) > price_cents
        ):
            raise ValidationError(
                f"tier at {min_cases} cases ({format_money(price_cents)})"
                f" undercuts the {row['min_cases']}-case tier"
                f" ({format_money(int(row['case_price_cents']))});"
                " bulk tiers must not cost more per case"
            )
    with store.write(args.actor):
        store.conn.execute(
            "INSERT INTO price_lines (list_id, stock_id, min_cases,"
            " case_price_cents, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                int(price_list["id"]),
                int(stock["id"]),
                min_cases,
                price_cents,
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "line.add",
            price_list,
            stock=stock["code"],
            min_cases=min_cases,
            case_price_cents=price_cents,
        )
    return {"price_list": price_list_view(store, get_price_list(store, args.code))}


def remove_price_line(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    price_list = get_price_list(store, args.code)
    _require_draft(price_list, "lines can only change on a draft")
    stock = get_stock(store, args.stock)
    min_cases = require_int(args.min_cases, "min-cases", minimum=1, maximum=100000)
    with store.write(args.actor):
        cursor = store.conn.execute(
            "DELETE FROM price_lines WHERE list_id = ? AND stock_id = ?"
            " AND min_cases = ?",
            (int(price_list["id"]), int(stock["id"]), min_cases),
        )
        if cursor.rowcount == 0:
            raise NotFoundError(
                f"no {min_cases}-case tier for {stock['code']}"
                f" on {price_list['code']}"
            )
        _audit(
            store,
            args.actor,
            "line.remove",
            price_list,
            stock=stock["code"],
            min_cases=min_cases,
        )
    return {"price_list": price_list_view(store, get_price_list(store, args.code))}


def activate_price_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    price_list = get_price_list(store, args.code)
    if price_list["status"] != "draft":
        raise TransitionError(
            f"price list {price_list['code']} is {price_list['status']};"
            " only a draft activates"
        )
    if not _lines(store, int(price_list["id"])):
        raise TransitionError(
            f"price list {price_list['code']} has no lines;"
            " price something before activating"
        )
    starts = parse_date(str(price_list["effective_from"]))
    ends = (
        parse_date(str(price_list["effective_to"]))
        if price_list["effective_to"]
        else None
    )
    for other in store.all(
        "SELECT * FROM price_lists WHERE channel = ? AND status = 'active'"
        " AND id != ?",
        (price_list["channel"], int(price_list["id"])),
    ):
        other_starts = parse_date(str(other["effective_from"]))
        other_ends = (
            parse_date(str(other["effective_to"])) if other["effective_to"] else None
        )
        if _window_overlaps(starts, ends, other_starts, other_ends):
            raise TransitionError(
                f"active {price_list['channel']} list {other['code']}"
                f" ({other['effective_from']} to"
                f" {other['effective_to'] or 'open'}) overlaps"
                f" {price_list['code']}; archive it or move the window"
            )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE price_lists SET status = 'active' WHERE id = ?",
            (int(price_list["id"]),),
        )
        _audit(store, args.actor, "list.activate", price_list)
    return {"price_list": price_list_view(store, get_price_list(store, args.code))}


def archive_price_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    price_list = get_price_list(store, args.code)
    if price_list["status"] == "archived":
        raise TransitionError(f"price list {price_list['code']} is already archived")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE price_lists SET status = 'archived' WHERE id = ?",
            (int(price_list["id"]),),
        )
        _audit(store, args.actor, "list.archive", price_list)
    return {"price_list": price_list_view(store, get_price_list(store, args.code))}


def get_promotion(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT p.*, s.code AS stock_code FROM promotions p"
        " LEFT JOIN finished_stock s ON s.id = p.stock_id"
        " WHERE p.code = ? COLLATE NOCASE OR p.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no promotion {ref!r}")
    return row


def _promo_view(row: sqlite3.Row) -> dict[str, Any]:
    return row_dict(row) or {}


def add_promotion(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    channel = require_choice(args.channel, "channel", CHANNELS)
    percent_off = require_int(args.percent_off, "percent-off", minimum=1, maximum=90)
    starts = parse_date(args.from_date, "from") if args.from_date else date.today()
    ends = parse_date(args.to_date, "to") if args.to_date else None
    if ends is not None and ends < starts:
        raise ValidationError("--to must not be before --from")
    min_cases = require_int(args.min_cases, "min-cases", minimum=1, maximum=100000)
    stock = get_stock(store, args.stock) if args.stock else None
    for other in store.all(
        "SELECT p.*, s.code AS stock_code FROM promotions p"
        " LEFT JOIN finished_stock s ON s.id = p.stock_id"
        " WHERE p.channel = ? AND p.status = 'active'",
        (channel,),
    ):
        same_scope = (
            other["stock_id"] is None
            or stock is None
            or int(other["stock_id"]) == int(stock["id"])
        )
        if not same_scope:
            continue
        other_starts = parse_date(str(other["starts_on"]))
        other_ends = parse_date(str(other["ends_on"])) if other["ends_on"] else None
        if _window_overlaps(starts, ends, other_starts, other_ends):
            scope = other["stock_code"] or "the whole channel"
            raise TransitionError(
                f"promotion {other['code']} already covers {scope}"
                f" on {channel} from {other['starts_on']} to"
                f" {other['ends_on'] or 'open'}; overlapping promotions"
                " would make quotes ambiguous"
            )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO promotions (code, channel, stock_id,"
                " percent_off, min_cases, starts_on, ends_on, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    channel,
                    int(stock["id"]) if stock else None,
                    percent_off,
                    min_cases,
                    starts.isoformat(),
                    ends.isoformat() if ends else None,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"promotion {code!r} already exists"
            ) from exc
        promo = get_promotion(store, code)
        store.audit(
            args.actor,
            "price.promo.add",
            "promotions",
            int(promo["id"]),
            {"code": code, "channel": channel, "percent_off": percent_off},
        )
    return {"promotion": _promo_view(get_promotion(store, code))}


def cancel_promotion(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    promo = get_promotion(store, args.code)
    if promo["status"] != "active":
        raise TransitionError(f"promotion {promo['code']} is already cancelled")
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE promotions SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(promo["id"])),
        )
        store.audit(
            args.actor,
            "price.promo.cancel",
            "promotions",
            int(promo["id"]),
            {"code": promo["code"], "reason": reason},
        )
    return {"promotion": _promo_view(get_promotion(store, args.code))}


def list_promotions(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT p.*, s.code AS stock_code FROM promotions p"
        " LEFT JOIN finished_stock s ON s.id = p.stock_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.channel:
        sql += " AND p.channel = ?"
        params.append(require_choice(args.channel, "channel", CHANNELS))
    if args.status:
        sql += " AND p.status = ?"
        params.append(require_choice(args.status, "status", PROMO_STATUSES))
    rows = store.all(sql + " ORDER BY p.starts_on, p.code", tuple(params))
    views = [_promo_view(row) for row in rows]
    return {"promotions": views, "count": len(views)}


def _resolve_list(store: Store, channel: str, on: date) -> sqlite3.Row:
    rows = store.all(
        "SELECT * FROM price_lists WHERE channel = ? AND status = 'active'"
        " AND effective_from <= ?"
        " AND (effective_to IS NULL OR effective_to >= ?)"
        " ORDER BY effective_from DESC",
        (channel, on.isoformat(), on.isoformat()),
    )
    if not rows:
        raise TransitionError(f"no active {channel} price list covers {on.isoformat()}")
    return rows[0]


def _case_cost_cents(store: Store, stock: sqlite3.Row) -> int | None:
    """Per-case bottling cost derived from the run, when recorded."""
    run = store.one(
        "SELECT run_cost_cents, actual_bottles FROM bottling_runs" " WHERE id = ?",
        (int(stock["run_id"]),),
    )
    if run is None or not run["actual_bottles"] or not run["run_cost_cents"]:
        return None
    per_bottle = int(run["run_cost_cents"]) / int(run["actual_bottles"])
    return round(per_bottle * int(stock["bottles_per_case"]))


def quote(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    channel = require_choice(args.channel, "channel", CHANNELS)
    on = parse_date(args.on, "on") if args.on else date.today()
    if not args.line:
        raise ValidationError("quote needs at least one --line STOCK:CASES")
    price_list = _resolve_list(store, channel, on)
    lines = _lines(store, int(price_list["id"]))
    promos = store.all(
        "SELECT * FROM promotions WHERE channel = ? AND status = 'active'"
        " AND starts_on <= ? AND (ends_on IS NULL OR ends_on >= ?)",
        (channel, on.isoformat(), on.isoformat()),
    )
    quoted: list[dict[str, Any]] = []
    warnings: list[str] = []
    for spec in args.line:
        if ":" not in spec:
            raise ValidationError(f"--line {spec!r} must look like STOCK:CASES")
        stock_ref, _, cases_text = spec.rpartition(":")
        try:
            cases = int(cases_text)
        except ValueError:
            raise ValidationError(
                f"--line {spec!r} cases must be a whole number"
            ) from None
        if cases <= 0:
            raise ValidationError(f"--line {spec!r} cases must be positive")
        stock = get_stock(store, stock_ref)
        tiers = [row for row in lines if int(row["stock_id"]) == int(stock["id"])]
        if not tiers:
            raise TransitionError(
                f"stock {stock['code']} has no price on"
                f" {price_list['code']} ({channel})"
            )
        qualifying = [t for t in tiers if int(t["min_cases"]) <= cases]
        if not qualifying:
            smallest = min(int(t["min_cases"]) for t in tiers)
            raise TransitionError(
                f"stock {stock['code']} prices from {smallest} cases"
                f" on {price_list['code']}; {cases} cannot be quoted"
            )
        tier = max(qualifying, key=lambda t: int(t["min_cases"]))
        case_price = int(tier["case_price_cents"])
        gross = case_price * cases
        promo = next(
            (
                p
                for p in promos
                if (p["stock_id"] is None or int(p["stock_id"]) == int(stock["id"]))
                and cases >= int(p["min_cases"])
            ),
            None,
        )
        discount = 0
        if promo is not None:
            discount = (gross * int(promo["percent_off"]) + 50) // 100
        net = gross - discount
        cost = _case_cost_cents(store, stock)
        margin_pct = None
        if cost:
            net_per_case = net / cases
            margin_pct = (
                round((net_per_case - cost) * 100 / net_per_case, 1)
                if net_per_case
                else None
            )
            if net_per_case < cost:
                warnings.append(
                    f"{stock['code']} nets {format_money(round(net_per_case))}"
                    f" a case against a bottling cost of"
                    f" {format_money(cost)} a case; selling below cost"
                )
        quoted.append(
            {
                "stock_code": stock["code"],
                "cases": cases,
                "tier_min_cases": int(tier["min_cases"]),
                "case_price_cents": case_price,
                "case_price": format_money(case_price),
                "gross_cents": gross,
                "gross": format_money(gross),
                "promotion": promo["code"] if promo else None,
                "percent_off": int(promo["percent_off"]) if promo else 0,
                "discount_cents": discount,
                "discount": format_money(discount),
                "net_cents": net,
                "net": format_money(net),
                "net_case_price": format_money(round(net / cases)),
                "case_cost_cents": cost,
                "case_cost": format_money(cost) if cost else None,
                "margin_pct": margin_pct,
            }
        )
    gross_total = sum(int(line["gross_cents"]) for line in quoted)
    discount_total = sum(int(line["discount_cents"]) for line in quoted)
    net_total = gross_total - discount_total
    return {
        "channel": channel,
        "on": on.isoformat(),
        "price_list": price_list["code"],
        "lines": quoted,
        "cases": sum(int(line["cases"]) for line in quoted),
        "gross_cents": gross_total,
        "gross": format_money(gross_total),
        "discount_cents": discount_total,
        "discount": format_money(discount_total),
        "net_cents": net_total,
        "net": format_money(net_total),
        "warnings": warnings,
    }


def pricing_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    lists = [
        price_list_view(store, row, as_of=as_of)
        for row in store.all(
            "SELECT * FROM price_lists ORDER BY channel, effective_from"
        )
    ]
    promos = [
        _promo_view(row)
        for row in store.all(
            "SELECT p.*, s.code AS stock_code FROM promotions p"
            " LEFT JOIN finished_stock s ON s.id = p.stock_id"
            " ORDER BY p.starts_on, p.code"
        )
    ]
    live_promos = [
        p
        for p in promos
        if p["status"] == "active"
        and str(p["starts_on"]) <= as_of.isoformat()
        and (p["ends_on"] is None or str(p["ends_on"]) >= as_of.isoformat())
    ]
    priced_stock = {
        int(line["stock_id"])
        for view in lists
        if view["status"] == "active"
        for line in view["lines"]
    }
    unpriced = [
        str(row["code"])
        for row in store.all(
            "SELECT id, code FROM finished_stock"
            " WHERE cases_on_hand > 0 ORDER BY code"
        )
        if int(row["id"]) not in priced_stock
    ]
    return {
        "as_of": as_of.isoformat(),
        "price_lists": [_list_summary(view) for view in lists],
        "active_lists": sum(1 for v in lists if v["status"] == "active"),
        "channels_without_active_list": [
            channel
            for channel in CHANNELS
            if not any(
                v["channel"] == channel and v["status"] == "active" for v in lists
            )
        ],
        "promotions": promos,
        "live_promotions": [p["code"] for p in live_promos],
        "unpriced_stock": unpriced,
        "warnings": [
            f"{view['code']}: {warning}"
            for view in lists
            for warning in view["warnings"]
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    price = sub.add_parser(
        "price", help="channel price lists, promotions and quotes"
    ).add_subparsers(dest="price_command", required=True)
    p = price.add_parser("list-add", help="draft a channel price list")
    p.add_argument("code")
    p.add_argument("--channel", choices=CHANNELS, default="trade")
    p.add_argument("--from", dest="from_date")
    p.add_argument("--to", dest="to_date")
    p.add_argument("--notes")
    p.set_defaults(handler=add_price_list)
    p = price.add_parser("lists", help="list price lists")
    p.add_argument("--channel", choices=CHANNELS)
    p.add_argument("--status", choices=LIST_STATUSES)
    p.set_defaults(handler=list_price_lists)
    p = price.add_parser("show", help="show a price list and its tiers")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_price_list)
    p = price.add_parser("line", help="add a tier line to a draft list")
    p.add_argument("code")
    p.add_argument("--stock", required=True)
    p.add_argument("--min-cases", type=int, default=1)
    p.add_argument("--case-price", required=True)
    p.set_defaults(handler=add_price_line)
    p = price.add_parser("unline", help="remove a tier line from a draft")
    p.add_argument("code")
    p.add_argument("--stock", required=True)
    p.add_argument("--min-cases", type=int, default=1)
    p.set_defaults(handler=remove_price_line)
    p = price.add_parser("activate", help="activate a draft price list")
    p.add_argument("code")
    p.set_defaults(handler=activate_price_list)
    p = price.add_parser("archive", help="archive a price list")
    p.add_argument("code")
    p.set_defaults(handler=archive_price_list)
    p = price.add_parser("promo-add", help="add a percentage promotion")
    p.add_argument("code")
    p.add_argument("--channel", choices=CHANNELS, default="trade")
    p.add_argument("--stock", help="limit to one stock line")
    p.add_argument("--percent-off", type=int, required=True)
    p.add_argument("--min-cases", type=int, default=1)
    p.add_argument("--from", dest="from_date")
    p.add_argument("--to", dest="to_date")
    p.add_argument("--notes")
    p.set_defaults(handler=add_promotion)
    p = price.add_parser("promo-cancel", help="cancel a promotion")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_promotion)
    p = price.add_parser("promos", help="list promotions")
    p.add_argument("--channel", choices=CHANNELS)
    p.add_argument("--status", choices=PROMO_STATUSES)
    p.set_defaults(handler=list_promotions)
    p = price.add_parser("quote", help="quote cases on a channel and date")
    p.add_argument("--channel", choices=CHANNELS, default="trade")
    p.add_argument("--on", help="quote date (default today)")
    p.add_argument(
        "--line",
        action="append",
        required=True,
        help="STOCK:CASES, repeatable",
    )
    p.set_defaults(handler=quote)
    p = price.add_parser("report", help="lists, promotions, unpriced stock")
    p.add_argument("--as-of")
    p.set_defaults(handler=pricing_report)
