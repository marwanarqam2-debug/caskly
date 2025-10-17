"""Customers and sales orders against finished case stock.

An order is drafted with lines priced per case, confirmed (which
reserves stock so cases cannot be promised twice), shipped (stock
leaves the cellar) and delivered; cancelling a confirmed order
releases its reservation. Confirmation requires an active customer,
at least one line, enough available cases (on hand minus reserved)
on every line, and headroom under the customer's credit limit --
exposure counts unpaid invoice balances plus confirmed/shipped
uninvoiced totals plus this order. Money is integer cents; the
discount percentage applies half-up, once, on the subtotal.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.customers import get_customer
from caskly.errors import (
    InsufficientError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.orders import (
    customer_exposure,
    get_order,
    order_lines,
    order_totals,
    order_view,
    order_views,
)
from caskly.stock import get_stock
from caskly.store import Store
from caskly.values import (
    format_money,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    parse_scaled,
    require_choice,
    require_code,
    require_int,
)

ORDER_STATUSES = ("draft", "confirmed", "shipped", "delivered", "cancelled")


def add_order(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    customer = get_customer(store, args.customer)
    discount_x100 = (
        parse_scaled(args.discount_pct, "discount-pct", 100, minimum=0, maximum=10000)
        if args.discount_pct
        else 0
    )
    ordered_on = parse_date(args.on, "on").isoformat() if args.on else now_iso()[:10]
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO orders (code, customer_id, discount_pct_x100,"
                " ordered_on, notes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    code,
                    customer["id"],
                    discount_x100,
                    ordered_on,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"order {code!r} already exists") from exc
        order_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "sales.order_add",
            "order",
            order_id,
            {"code": code, "customer": customer["code"]},
        )
    return {"order": order_view(store, get_order(store, code))}


def add_line(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    order = get_order(store, args.code)
    if order["status"] != "draft":
        raise TransitionError(
            f"order {order['code']} is {order['status']}; lines can only "
            "change on a draft order"
        )
    stock = get_stock(store, args.stock)
    cases = require_int(args.cases, "cases", minimum=1)
    price_cents = parse_money(args.price_per_case, "price-per-case")
    if price_cents < 0:
        raise ValidationError("price-per-case must not be negative")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO order_lines (order_id, stock_id, cases,"
                " unit_price_cents, created_at) VALUES (?, ?, ?, ?, ?)",
                (order["id"], stock["id"], cases, price_cents, now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"stock {stock['code']} is already a line on order " f"{order['code']}",
            ) from exc
        store.audit(
            args.actor,
            "sales.order_line",
            "order",
            int(order["id"]),
            {"code": order["code"], "stock": stock["code"], "cases": cases},
        )
    return {"order": order_view(store, get_order(store, args.code))}


def list_orders(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT o.*, c.code AS customer_code, c.name AS customer_name,"
        " c.kind AS customer_kind FROM orders o"
        " JOIN customers c ON c.id = o.customer_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND o.status = ?"
        params.append(require_choice(args.status, "status", ORDER_STATUSES))
    if args.customer:
        sql += " AND o.customer_id = ?"
        params.append(get_customer(store, args.customer)["id"])
    rows = store.all(sql + " ORDER BY o.id DESC", tuple(params))
    return {"orders": order_views(store, rows)}


def show_order(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"order": order_view(store, get_order(store, args.code))}


def confirm_order(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    order = get_order(store, args.code)
    if order["status"] != "draft":
        raise TransitionError(
            f"order {order['code']} is {order['status']}; only a draft "
            "order can be confirmed"
        )
    with store.write(args.actor):
        fresh = get_order(store, args.code)
        if fresh["status"] != "draft":
            raise TransitionError(
                f"order {order['code']} is {fresh['status']}; only a draft "
                "order can be confirmed"
            )
        customer = get_customer(store, str(fresh["customer_code"]))
        if customer["status"] != "active":
            raise TransitionError(
                f"customer {customer['code']} is suspended; orders cannot "
                "be confirmed"
            )
        lines = order_lines(store, int(fresh["id"]))
        if not lines:
            raise ValidationError(
                f"order {order['code']} has no lines; add one before confirming"
            )
        for line in lines:
            available = int(line["cases_on_hand"]) - int(line["cases_reserved"])
            if int(line["cases"]) > available:
                raise InsufficientError(
                    f"order {order['code']} wants {line['cases']} cases of "
                    f"{line['stock_code']} but only {available} are "
                    "available (on hand minus reserved)"
                )
        totals = order_totals(store, fresh)
        limit = customer["credit_limit_cents"]
        if limit is not None:
            exposure = customer_exposure(store, int(customer["id"]))
            if exposure + totals["total_cents"] > int(limit):
                raise InsufficientError(
                    f"confirming order {order['code']} "
                    f"({format_money(totals['total_cents'])}) would take "
                    f"customer {customer['code']} exposure to "
                    f"{format_money(exposure + totals['total_cents'])}, over "
                    f"the {format_money(int(limit))} credit limit"
                )
        for line in lines:
            store.conn.execute(
                "UPDATE finished_stock SET cases_reserved = cases_reserved + ?"
                " WHERE id = ?",
                (line["cases"], line["stock_id"]),
            )
        store.conn.execute(
            "UPDATE orders SET status = 'confirmed' WHERE id = ?", (fresh["id"],)
        )
        store.audit(
            args.actor,
            "sales.order_confirm",
            "order",
            int(fresh["id"]),
            {"code": order["code"], "total": format_money(totals["total_cents"])},
        )
    return {"order": order_view(store, get_order(store, args.code))}


def _move_order(
    store: Store,
    args: argparse.Namespace,
    *,
    from_status: str,
    to_status: str,
    date_column: str | None,
    stock_delta: str | None,
) -> dict[str, Any]:
    order = get_order(store, args.code)
    if order["status"] != from_status:
        raise TransitionError(
            f"order {order['code']} is {order['status']}; it cannot move "
            f"to {to_status} from there"
        )
    on = parse_date(args.on, "on").isoformat() if args.on else now_iso()[:10]
    with store.write(args.actor):
        fresh = get_order(store, args.code)
        if fresh["status"] != from_status:
            raise TransitionError(
                f"order {order['code']} is {fresh['status']}; it cannot "
                f"move to {to_status} from there"
            )
        if stock_delta == "ship":
            for line in order_lines(store, int(fresh["id"])):
                store.conn.execute(
                    "UPDATE finished_stock SET cases_on_hand ="
                    " cases_on_hand - ?, cases_reserved = cases_reserved - ?"
                    " WHERE id = ?",
                    (line["cases"], line["cases"], line["stock_id"]),
                )
        elif stock_delta == "release":
            for line in order_lines(store, int(fresh["id"])):
                store.conn.execute(
                    "UPDATE finished_stock SET cases_reserved ="
                    " cases_reserved - ? WHERE id = ?",
                    (line["cases"], line["stock_id"]),
                )
        if date_column:
            store.conn.execute(
                f"UPDATE orders SET status = ?, {date_column} = ? WHERE id = ?",  # noqa: S608
                (to_status, on, fresh["id"]),
            )
        else:
            store.conn.execute(
                "UPDATE orders SET status = ? WHERE id = ?",
                (to_status, fresh["id"]),
            )
        store.audit(
            args.actor,
            f"sales.order_{to_status}",
            "order",
            int(fresh["id"]),
            {"code": order["code"]},
        )
    return {"order": order_view(store, get_order(store, args.code))}


def ship_order(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_order(
        store,
        args,
        from_status="confirmed",
        to_status="shipped",
        date_column="shipped_on",
        stock_delta="ship",
    )


def deliver_order(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _move_order(
        store,
        args,
        from_status="shipped",
        to_status="delivered",
        date_column="delivered_on",
        stock_delta=None,
    )


def cancel_order(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    order = get_order(store, args.code)
    if order["status"] not in ("draft", "confirmed"):
        raise TransitionError(
            f"order {order['code']} is {order['status']}; only draft or "
            "confirmed orders can be cancelled"
        )
    args.on = None
    return _move_order(
        store,
        args,
        from_status=str(order["status"]),
        to_status="cancelled",
        date_column=None,
        stock_delta="release" if order["status"] == "confirmed" else None,
    )


def register(sub: argparse._SubParsersAction[Any]) -> None:
    order = sub.add_parser("order", help="sales orders").add_subparsers(
        dest="order_command", required=True
    )
    p = order.add_parser("add", help="draft an order")
    p.add_argument("code")
    p.add_argument("--customer", required=True)
    p.add_argument("--discount-pct", help="order discount, e.g. 7.5")
    p.add_argument("--on", help="ordered date YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_order)
    p = order.add_parser("line", help="add a case line (draft only)")
    p.add_argument("code")
    p.add_argument("--stock", required=True, help="finished stock code (run code)")
    p.add_argument("--cases", type=int, required=True)
    p.add_argument("--price-per-case", required=True)
    p.set_defaults(handler=add_line)
    p = order.add_parser("list", help="list orders")
    p.add_argument("--status", choices=ORDER_STATUSES)
    p.add_argument("--customer")
    p.set_defaults(handler=list_orders)
    p = order.add_parser("show", help="show an order with lines and totals")
    p.add_argument("code")
    p.set_defaults(handler=show_order)
    for name, handler, help_text in (
        ("confirm", confirm_order, "confirm and reserve stock"),
        ("ship", ship_order, "ship a confirmed order"),
        ("deliver", deliver_order, "mark a shipped order delivered"),
        ("cancel", cancel_order, "cancel, releasing any reservation"),
    ):
        p = order.add_parser(name, help=help_text)
        p.add_argument("code")
        if name != "confirm":
            p.add_argument("--on")
        p.set_defaults(handler=handler)
