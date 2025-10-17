"""Customer register: trade, retail and wine-club accounts.

A customer may carry a credit limit (omit it for no limit); the
limit is enforced when an order is confirmed, against the exposure
defined in :mod:`caskly.orders`. Suspended customers keep their
history but cannot confirm new orders.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.common import resolve_ref
from caskly.errors import (
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.orders import customer_exposure, customer_exposures, order_views
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    now_iso,
    optional_text,
    parse_money,
    require_choice,
    require_code,
    require_text,
)

CUSTOMER_KINDS = ("trade", "retail", "club")
CUSTOMER_STATUSES = ("active", "suspended")


def get_customer(store: Store, ref: str) -> sqlite3.Row:
    """Resolve a customer by code (case-insensitive) or numeric id."""
    return resolve_ref(store, "SELECT * FROM customers", ref, "customer")


def customer_view(
    store: Store, row: sqlite3.Row, exposure_cents: int | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    limit = data.pop("credit_limit_cents")
    data["credit_limit"] = None if limit is None else format_money(int(limit))
    if exposure_cents is None:
        exposure_cents = customer_exposure(store, int(row["id"]))
    data["exposure"] = format_money(exposure_cents)
    return data


def add_customer(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    limit_cents: int | None = None
    if args.credit_limit is not None:
        limit_cents = parse_money(args.credit_limit, "credit-limit")
        if limit_cents < 0:
            raise ValidationError("credit-limit must not be negative")
    email = optional_text(args.email)
    if email and "@" not in email:
        raise ValidationError(f"email {email!r} does not look like an address")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO customers (code, name, kind, email, phone,"
                " address, credit_limit_cents, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.name, "name"),
                    require_choice(args.kind, "kind", CUSTOMER_KINDS),
                    email,
                    optional_text(args.phone),
                    optional_text(args.address),
                    limit_cents,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"customer {code!r} already exists"
            ) from exc
        customer_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "sales.customer_add",
            "customer",
            customer_id,
            {"code": code, "kind": args.kind},
        )
    return {"customer": customer_view(store, get_customer(store, code))}


def list_customers(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM customers WHERE 1 = 1"
    params: list[Any] = []
    if args.kind:
        sql += " AND kind = ?"
        params.append(require_choice(args.kind, "kind", CUSTOMER_KINDS))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", CUSTOMER_STATUSES))
    rows = store.all(sql + " ORDER BY code", tuple(params))
    exposures = customer_exposures(store, [int(row["id"]) for row in rows])
    return {
        "customers": [
            customer_view(store, row, exposures[int(row["id"])]) for row in rows
        ]
    }


def show_customer(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    customer = get_customer(store, args.code)
    orders = store.all(
        "SELECT o.*, c.code AS customer_code, c.name AS customer_name,"
        " c.kind AS customer_kind FROM orders o"
        " JOIN customers c ON c.id = o.customer_id"
        " WHERE o.customer_id = ? ORDER BY o.id DESC",
        (customer["id"],),
    )
    return {
        "customer": customer_view(store, customer),
        "orders": order_views(store, orders),
    }


def set_customer_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    customer = get_customer(store, args.code)
    target = require_choice(args.status, "status", CUSTOMER_STATUSES)
    if target == customer["status"]:
        raise TransitionError(f"customer {customer['code']} is already {target}")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE customers SET status = ? WHERE id = ?", (target, customer["id"])
        )
        store.audit(
            args.actor,
            "sales.customer_status",
            "customer",
            int(customer["id"]),
            {"code": customer["code"], "to": target},
        )
    return {"customer": customer_view(store, get_customer(store, args.code))}


def register(sub: argparse._SubParsersAction[Any]) -> None:
    customer = sub.add_parser("customer", help="customers").add_subparsers(
        dest="customer_command", required=True
    )
    p = customer.add_parser("add", help="register a customer")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", choices=CUSTOMER_KINDS, default="trade")
    p.add_argument("--email")
    p.add_argument("--phone")
    p.add_argument("--address")
    p.add_argument("--credit-limit", help="e.g. 5000.00; omit for no limit")
    p.add_argument("--notes")
    p.set_defaults(handler=add_customer)
    p = customer.add_parser("list", help="list customers")
    p.add_argument("--kind", choices=CUSTOMER_KINDS)
    p.add_argument("--status", choices=CUSTOMER_STATUSES)
    p.set_defaults(handler=list_customers)
    p = customer.add_parser("show", help="show a customer and their orders")
    p.add_argument("code")
    p.set_defaults(handler=show_customer)
    p = customer.add_parser("status", help="activate or suspend a customer")
    p.add_argument("code")
    p.add_argument("status", choices=CUSTOMER_STATUSES)
    p.set_defaults(handler=set_customer_status)
