"""Wine-club memberships and their shipments.

A membership belongs to a club-kind customer and carries a tier
with a fixed member discount (classic 10%, reserve 15%, collector
20%). A shipment is planned with priced case lines, packed --
which reserves finished stock exactly like a confirmed order, so
club cases and trade cases can never be promised twice -- then
shipped, which draws the reserved cases out of stock. Cancelling
a packed shipment releases its reservation.

Only an active membership of an active customer may pack a
shipment; pausing a membership freezes its planned shipments
without losing them.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.customers import get_customer
from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.orders import pct_of
from caskly.stock import get_stock
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    require_choice,
    require_code,
    require_int,
)

TIER_DISCOUNT_X100 = {"classic": 1000, "reserve": 1500, "collector": 2000}
MEMBERSHIP_STATUSES = ("active", "paused", "cancelled")
SHIPMENT_STATUSES = ("planned", "packed", "shipped", "cancelled")


def get_membership(store: Store, customer_ref: str) -> sqlite3.Row:
    customer = get_customer(store, customer_ref)
    row = store.one(
        "SELECT m.*, c.code AS customer_code, c.name AS customer_name,"
        " c.status AS customer_status FROM club_memberships m"
        " JOIN customers c ON c.id = m.customer_id"
        " WHERE m.customer_id = ?",
        (customer["id"],),
    )
    if row is None:
        raise NotFoundError(f"customer {customer['code']} has no club membership")
    return row


def membership_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["discount_pct"] = format_scaled(int(data.pop("discount_pct_x100")), 100)
    counts = {
        status: int(
            store.scalar(
                "SELECT COUNT(*) FROM club_shipments"
                " WHERE membership_id = ? AND status = ?",
                (row["id"], status),
            )
            or 0
        )
        for status in SHIPMENT_STATUSES
    }
    data["shipments_by_status"] = counts
    return data


def join_club(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    customer = get_customer(store, args.customer)
    if customer["kind"] != "club":
        raise ValidationError(
            f"customer {customer['code']} is {customer['kind']};"
            " only club customers can hold a membership"
        )
    if customer["status"] != "active":
        raise TransitionError(f"customer {customer['code']} is suspended")
    tier = require_choice(args.tier, "tier", tuple(TIER_DISCOUNT_X100))
    joined = parse_date(args.joined_on, "joined-on").isoformat()
    cases = require_int(args.cases_per_shipment, "cases-per-shipment", minimum=1)
    per_year = require_int(
        args.shipments_per_year, "shipments-per-year", minimum=1, maximum=12
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO club_memberships (customer_id, tier,"
                " discount_pct_x100, joined_on, cases_per_shipment,"
                " shipments_per_year, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    customer["id"],
                    tier,
                    TIER_DISCOUNT_X100[tier],
                    joined,
                    cases,
                    per_year,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"customer {customer['code']} already has a membership"
            ) from exc
        membership_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "club.join",
            "club_membership",
            membership_id,
            {"customer": customer["code"], "tier": tier},
        )
    return {"membership": membership_view(store, get_membership(store, args.customer))}


def list_members(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT m.*, c.code AS customer_code, c.name AS customer_name,"
        " c.status AS customer_status FROM club_memberships m"
        " JOIN customers c ON c.id = m.customer_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND m.status = ?"
        params.append(require_choice(args.status, "status", MEMBERSHIP_STATUSES))
    if args.tier:
        sql += " AND m.tier = ?"
        params.append(require_choice(args.tier, "tier", tuple(TIER_DISCOUNT_X100)))
    rows = store.all(sql + " ORDER BY c.code", tuple(params))
    return {"memberships": [membership_view(store, row) for row in rows]}


def set_membership_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    membership = get_membership(store, args.customer)
    target = require_choice(args.status, "status", MEMBERSHIP_STATUSES)
    allowed = {
        "active": ("paused",),
        "paused": ("active",),
        "cancelled": ("active", "paused"),
    }
    if membership["status"] not in allowed[target]:
        raise TransitionError(
            f"membership for {membership['customer_code']} is"
            f" {membership['status']}; it cannot become {target}"
        )
    if target == "active" and membership["customer_status"] != "active":
        raise TransitionError(f"customer {membership['customer_code']} is suspended")
    with store.write(args.actor):
        if target == "cancelled":
            packed = int(
                store.scalar(
                    "SELECT COUNT(*) FROM club_shipments"
                    " WHERE membership_id = ? AND status = 'packed'",
                    (membership["id"],),
                )
                or 0
            )
            if packed:
                raise TransitionError(
                    "a packed shipment is waiting; ship or cancel it"
                    " before cancelling the membership"
                )
        store.conn.execute(
            "UPDATE club_memberships SET status = ? WHERE id = ?",
            (target, membership["id"]),
        )
        store.audit(
            args.actor,
            "club.status",
            "club_membership",
            int(membership["id"]),
            {"customer": membership["customer_code"], "to": target},
        )
    return {"membership": membership_view(store, get_membership(store, args.customer))}


def get_shipment(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT s.*, c.code AS customer_code, m.tier AS tier,"
        " m.discount_pct_x100 AS discount_pct_x100,"
        " m.status AS membership_status FROM club_shipments s"
        " JOIN club_memberships m ON m.id = s.membership_id"
        " JOIN customers c ON c.id = m.customer_id"
        " WHERE s.code = ? COLLATE NOCASE OR s.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no club shipment {ref!r}")
    return row


def shipment_lines(store: Store, shipment_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT l.*, s.code AS stock_code, wl.code AS lot_code,"
        " wl.vintage AS lot_vintage FROM club_shipment_lines l"
        " JOIN finished_stock s ON s.id = l.stock_id"
        " JOIN wine_lots wl ON wl.id = s.lot_id"
        " WHERE l.shipment_id = ? ORDER BY l.id",
        (shipment_id,),
    )


def shipment_view(store: Store, shipment: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(shipment) or {}
    discount_x100 = int(data.pop("discount_pct_x100"))
    data["discount_pct"] = format_scaled(discount_x100, 100)
    lines: list[dict[str, Any]] = []
    subtotal = 0
    for line in shipment_lines(store, int(shipment["id"])):
        view = row_dict(line) or {}
        price = int(view.pop("unit_price_cents"))
        view["price_per_case"] = format_money(price)
        view["line_total"] = format_money(price * int(view["cases"]))
        subtotal += price * int(view["cases"])
        lines.append(view)
    discount = pct_of(subtotal, discount_x100)
    data["lines"] = lines
    data["total_cases"] = sum(int(line["cases"]) for line in lines)
    data["subtotal"] = format_money(subtotal)
    data["discount"] = format_money(discount)
    data["total"] = format_money(subtotal - discount)
    return data


def add_shipment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    membership = get_membership(store, args.customer)
    if membership["status"] == "cancelled":
        raise TransitionError(
            f"membership for {membership['customer_code']} is cancelled"
        )
    code = require_code(args.code)
    planned = (
        None
        if args.planned_on is None
        else parse_date(args.planned_on, "planned-on").isoformat()
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO club_shipments (code, membership_id,"
                " planned_on, notes, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    code,
                    membership["id"],
                    planned,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"club shipment {code!r} already exists"
            ) from exc
        shipment_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "club.shipment_add",
            "club_shipment",
            shipment_id,
            {"code": code, "customer": membership["customer_code"]},
        )
    return {"shipment": shipment_view(store, get_shipment(store, code))}


def add_shipment_line(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    shipment = get_shipment(store, args.code)
    if shipment["status"] != "planned":
        raise TransitionError(
            f"shipment {shipment['code']} is {shipment['status']};"
            " lines can only change while planned"
        )
    stock = get_stock(store, args.stock)
    cases = require_int(args.cases, "cases", minimum=1)
    price = parse_money(args.price_per_case, "price-per-case")
    if price < 0:
        raise ValidationError("price-per-case must not be negative")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO club_shipment_lines (shipment_id, stock_id,"
                " cases, unit_price_cents, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (shipment["id"], stock["id"], cases, price, now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"shipment {shipment['code']} already has a line"
                f" for stock {stock['code']}",
            ) from exc
        store.audit(
            args.actor,
            "club.shipment_line",
            "club_shipment",
            int(shipment["id"]),
            {"code": shipment["code"], "stock": stock["code"], "cases": cases},
        )
    return {"shipment": shipment_view(store, get_shipment(store, args.code))}


def _adjust_reservation(store: Store, shipment: sqlite3.Row, *, reserve: bool) -> None:
    """Reserve or release every line's cases; caller holds the txn."""
    for line in shipment_lines(store, int(shipment["id"])):
        stock = store.one(
            "SELECT * FROM finished_stock WHERE id = ?", (line["stock_id"],)
        )
        if stock is None:  # pragma: no cover - FK guarantees the row
            raise NotFoundError("shipment line stock vanished")
        if reserve:
            available = int(stock["cases_on_hand"]) - int(stock["cases_reserved"])
            if int(line["cases"]) > available:
                raise InsufficientError(
                    f"stock {stock['code']} has {available} case(s)"
                    f" available, shipment needs {line['cases']}"
                )
            store.conn.execute(
                "UPDATE finished_stock SET cases_reserved ="
                " cases_reserved + ? WHERE id = ?",
                (line["cases"], stock["id"]),
            )
        else:
            store.conn.execute(
                "UPDATE finished_stock SET cases_reserved ="
                " cases_reserved - ? WHERE id = ?",
                (line["cases"], stock["id"]),
            )


def pack_shipment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    shipment = get_shipment(store, args.code)
    if shipment["status"] != "planned":
        raise TransitionError(
            f"shipment {shipment['code']} is {shipment['status']};"
            " only a planned shipment can be packed"
        )
    if shipment["membership_status"] != "active":
        raise TransitionError(
            f"membership for {shipment['customer_code']} is"
            f" {shipment['membership_status']}; shipment is frozen"
        )
    customer = get_customer(store, str(shipment["customer_code"]))
    if customer["status"] != "active":
        raise TransitionError(f"customer {customer['code']} is suspended")
    lines = shipment_lines(store, int(shipment["id"]))
    if not lines:
        raise ValidationError(
            f"shipment {shipment['code']} has no lines; add cases first"
        )
    with store.write(args.actor):
        _adjust_reservation(store, shipment, reserve=True)
        store.conn.execute(
            "UPDATE club_shipments SET status = 'packed' WHERE id = ?",
            (shipment["id"],),
        )
        store.audit(
            args.actor,
            "club.shipment_pack",
            "club_shipment",
            int(shipment["id"]),
            {"code": shipment["code"]},
        )
    return {"shipment": shipment_view(store, get_shipment(store, args.code))}


def ship_shipment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    shipment = get_shipment(store, args.code)
    if shipment["status"] != "packed":
        raise TransitionError(
            f"shipment {shipment['code']} is {shipment['status']};"
            " only a packed shipment can ship"
        )
    shipped_on = None if args.on is None else parse_date(args.on, "on").isoformat()
    with store.write(args.actor):
        for line in shipment_lines(store, int(shipment["id"])):
            store.conn.execute(
                "UPDATE finished_stock SET cases_on_hand ="
                " cases_on_hand - ?, cases_reserved = cases_reserved - ?"
                " WHERE id = ?",
                (line["cases"], line["cases"], line["stock_id"]),
            )
        store.conn.execute(
            "UPDATE club_shipments SET status = 'shipped',"
            " shipped_on = COALESCE(?, date('now')) WHERE id = ?",
            (shipped_on, shipment["id"]),
        )
        store.audit(
            args.actor,
            "club.shipment_ship",
            "club_shipment",
            int(shipment["id"]),
            {"code": shipment["code"], "on": shipped_on},
        )
    return {"shipment": shipment_view(store, get_shipment(store, args.code))}


def cancel_shipment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    shipment = get_shipment(store, args.code)
    if shipment["status"] not in ("planned", "packed"):
        raise TransitionError(
            f"shipment {shipment['code']} is {shipment['status']};"
            " it cannot be cancelled"
        )
    with store.write(args.actor):
        if shipment["status"] == "packed":
            _adjust_reservation(store, shipment, reserve=False)
        store.conn.execute(
            "UPDATE club_shipments SET status = 'cancelled' WHERE id = ?",
            (shipment["id"],),
        )
        store.audit(
            args.actor,
            "club.shipment_cancel",
            "club_shipment",
            int(shipment["id"]),
            {"code": shipment["code"]},
        )
    return {"shipment": shipment_view(store, get_shipment(store, args.code))}


def list_shipments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT s.*, c.code AS customer_code, m.tier AS tier,"
        " m.discount_pct_x100 AS discount_pct_x100,"
        " m.status AS membership_status FROM club_shipments s"
        " JOIN club_memberships m ON m.id = s.membership_id"
        " JOIN customers c ON c.id = m.customer_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND s.status = ?"
        params.append(require_choice(args.status, "status", SHIPMENT_STATUSES))
    if args.customer:
        sql += " AND c.id = ?"
        params.append(get_customer(store, args.customer)["id"])
    rows = store.all(sql + " ORDER BY s.id DESC", tuple(params))
    return {"shipments": [shipment_view(store, row) for row in rows]}


def show_shipment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"shipment": shipment_view(store, get_shipment(store, args.code))}


def register(sub: argparse._SubParsersAction[Any]) -> None:
    club = sub.add_parser("club", help="wine club").add_subparsers(
        dest="club_command", required=True
    )
    p = club.add_parser("join", help="start a membership for a club customer")
    p.add_argument("customer")
    p.add_argument("--tier", choices=tuple(TIER_DISCOUNT_X100), default="classic")
    p.add_argument("--joined-on", required=True, help="YYYY-MM-DD")
    p.add_argument("--cases-per-shipment", type=int, default=1)
    p.add_argument("--shipments-per-year", type=int, default=4)
    p.add_argument("--notes")
    p.set_defaults(handler=join_club)
    p = club.add_parser("members", help="list memberships")
    p.add_argument("--status", choices=MEMBERSHIP_STATUSES)
    p.add_argument("--tier", choices=tuple(TIER_DISCOUNT_X100))
    p.set_defaults(handler=list_members)
    p = club.add_parser("status", help="pause, resume or cancel a membership")
    p.add_argument("customer")
    p.add_argument("status", choices=MEMBERSHIP_STATUSES)
    p.set_defaults(handler=set_membership_status)
    p = club.add_parser("shipment", help="plan a club shipment")
    p.add_argument("code")
    p.add_argument("--customer", required=True)
    p.add_argument("--planned-on")
    p.add_argument("--notes")
    p.set_defaults(handler=add_shipment)
    p = club.add_parser("line", help="add a case line to a planned shipment")
    p.add_argument("code")
    p.add_argument("--stock", required=True)
    p.add_argument("--cases", type=int, required=True)
    p.add_argument("--price-per-case", required=True, help="USD before discount")
    p.set_defaults(handler=add_shipment_line)
    p = club.add_parser("pack", help="pack a shipment, reserving stock")
    p.add_argument("code")
    p.set_defaults(handler=pack_shipment)
    p = club.add_parser("ship", help="ship a packed shipment")
    p.add_argument("code")
    p.add_argument("--on", help="ship date YYYY-MM-DD")
    p.set_defaults(handler=ship_shipment)
    p = club.add_parser("cancel", help="cancel a planned/packed shipment")
    p.add_argument("code")
    p.set_defaults(handler=cancel_shipment)
    p = club.add_parser("shipments", help="list club shipments")
    p.add_argument("--status", choices=SHIPMENT_STATUSES)
    p.add_argument("--customer")
    p.set_defaults(handler=list_shipments)
    p = club.add_parser("show", help="show one shipment")
    p.add_argument("code")
    p.set_defaults(handler=show_shipment)
