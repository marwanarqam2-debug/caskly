"""Invoicing shipped orders and recording payments.

One invoice per order, raised only once the order has shipped (or
been delivered). The invoice freezes the order's subtotal and
discount and adds tax on the discounted amount, all in integer
cents with half-up rounding. Payments cannot exceed the balance;
status moves issued -> partially_paid -> paid, and ``overdue`` is
derived from the due date (against ``--as-of``, default today)
whenever a balance remains, so it can never go stale.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import resolve_ref
from caskly.errors import (
    InsufficientError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.orders import get_order, order_totals, pct_of
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    parse_scaled,
    require_choice,
    require_code,
)

PAYMENT_METHODS = ("bank", "card", "cash", "cheque", "other")
INVOICE_STATUSES = ("issued", "partially_paid", "paid", "overdue")
DEFAULT_TERMS_DAYS = 30


def get_invoice(store: Store, ref: str) -> sqlite3.Row:
    """Resolve an invoice by code (case-insensitive) or numeric id."""
    return resolve_ref(
        store,
        "SELECT i.*, o.code AS order_code, o.status AS order_status, c.code AS"
        " customer_code, c.name AS customer_name FROM invoices i JOIN orders o ON"
        " o.id = i.order_id JOIN customers c ON c.id = o.customer_id",
        ref,
        "invoice",
        key="i.code",
    )


def _paid_cents(store: Store, invoice_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM payments"
            " WHERE invoice_id = ?",
            (invoice_id,),
        )
        or 0
    )


def _invoice_view(
    store: Store,
    row: sqlite3.Row,
    *,
    as_of: date,
    payments: list[sqlite3.Row] | None = None,
) -> dict[str, Any]:
    data = row_dict(row) or {}
    total = int(data.pop("total_cents"))
    if payments is None:
        payments = store.all(
            "SELECT * FROM payments WHERE invoice_id = ?" " ORDER BY paid_on, id",
            (row["id"],),
        )
    # The paid total is the sum of the very payments the view
    # lists, so a batched caller needs no second query per invoice
    # and the two numbers can never disagree.
    paid = sum(int(payment["amount_cents"]) for payment in payments)
    balance = total - paid
    data["subtotal"] = format_money(int(data.pop("subtotal_cents")))
    data["discount"] = format_money(int(data.pop("discount_cents")))
    data["tax_pct"] = format_scaled(int(data.pop("tax_pct_x100")), 100)
    data["tax"] = format_money(int(data.pop("tax_cents")))
    data["total"] = format_money(total)
    data["paid"] = format_money(paid)
    data["balance"] = format_money(balance)
    overdue = balance > 0 and date.fromisoformat(str(row["due_on"])) < as_of
    data["overdue"] = overdue
    data["effective_status"] = "overdue" if overdue else row["status"]
    views: list[dict[str, Any]] = []
    for payment in payments:
        view = row_dict(payment) or {}
        view["amount"] = format_money(int(view.pop("amount_cents")))
        views.append(view)
    data["payments"] = views
    return data


def _invoice_views(
    store: Store, rows: list[sqlite3.Row], *, as_of: date
) -> list[dict[str, Any]]:
    """Views for a whole list: payments fetched once, grouped here."""
    grouped: dict[int, list[sqlite3.Row]] = {int(row["id"]): [] for row in rows}
    if grouped:
        marks = ", ".join("?" for _ in grouped)
        for payment in store.all(
            "SELECT * FROM payments"  # noqa: S608
            f" WHERE invoice_id IN ({marks}) ORDER BY paid_on, id",
            tuple(grouped),
        ):
            grouped[int(payment["invoice_id"])].append(payment)
    return [
        _invoice_view(store, row, as_of=as_of, payments=grouped[int(row["id"])])
        for row in rows
    ]


def _as_of(args: argparse.Namespace) -> date:
    if getattr(args, "as_of", None):
        return parse_date(args.as_of, "as-of")
    return date.today()


def add_invoice(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    order = get_order(store, args.order)
    if order["status"] not in ("shipped", "delivered"):
        raise TransitionError(
            f"order {order['code']} is {order['status']}; invoices are "
            "raised on shipped or delivered orders"
        )
    existing = store.one("SELECT code FROM invoices WHERE order_id = ?", (order["id"],))
    if existing is not None:
        raise TransitionError(
            f"order {order['code']} already has invoice {existing['code']}"
        )
    tax_x100 = (
        parse_scaled(args.tax_pct, "tax-pct", 100, minimum=0, maximum=10000)
        if args.tax_pct
        else 0
    )
    issued_on = (
        parse_date(args.issued_on, "issued-on") if args.issued_on else date.today()
    )
    due_on = (
        parse_date(args.due_on, "due-on")
        if args.due_on
        else issued_on + timedelta(days=DEFAULT_TERMS_DAYS)
    )
    if due_on < issued_on:
        raise ValidationError("due-on cannot be before issued-on")
    totals = order_totals(store, order)
    tax_cents = pct_of(totals["total_cents"], tax_x100)
    total_cents = totals["total_cents"] + tax_cents
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO invoices (code, order_id, issued_on, due_on,"
                " tax_pct_x100, subtotal_cents, discount_cents, tax_cents,"
                " total_cents, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    order["id"],
                    issued_on.isoformat(),
                    due_on.isoformat(),
                    tax_x100,
                    totals["subtotal_cents"],
                    totals["discount_cents"],
                    tax_cents,
                    total_cents,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"invoice {code!r} already exists"
            ) from exc
        invoice_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "invoicing.invoice_add",
            "invoice",
            invoice_id,
            {
                "code": code,
                "order": order["code"],
                "total": format_money(total_cents),
            },
        )
    return {
        "invoice": _invoice_view(store, get_invoice(store, code), as_of=date.today())
    }


def list_invoices(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = _as_of(args)
    rows = store.all(
        "SELECT i.*, o.code AS order_code, o.status AS order_status,"
        " c.code AS customer_code, c.name AS customer_name"
        " FROM invoices i JOIN orders o ON o.id = i.order_id"
        " JOIN customers c ON c.id = o.customer_id ORDER BY i.due_on, i.id"
    )
    views = _invoice_views(store, rows, as_of=as_of)
    if args.status:
        wanted = require_choice(args.status, "status", INVOICE_STATUSES)
        views = [view for view in views if view["effective_status"] == wanted]
    if args.customer:
        views = [
            view
            for view in views
            if str(view["customer_code"]).lower() == args.customer.lower()
        ]
    return {"as_of": as_of.isoformat(), "invoices": views}


def show_invoice(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "invoice": _invoice_view(
            store, get_invoice(store, args.code), as_of=_as_of(args)
        )
    }


def pay_invoice(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    invoice = get_invoice(store, args.code)
    amount_cents = parse_money(args.amount, "amount")
    if amount_cents <= 0:
        raise ValidationError("amount must be positive")
    paid_on = parse_date(args.on, "on") if args.on else date.today()
    if paid_on < date.fromisoformat(str(invoice["issued_on"])):
        raise ValidationError(
            f"payment date {paid_on} is before the invoice was issued "
            f"({invoice['issued_on']})"
        )
    method = require_choice(args.method, "method", PAYMENT_METHODS)
    with store.write(args.actor):
        fresh = get_invoice(store, args.code)
        balance = int(fresh["total_cents"]) - _paid_cents(store, int(fresh["id"]))
        if balance <= 0:
            raise TransitionError(f"invoice {invoice['code']} is already paid in full")
        if amount_cents > balance:
            raise InsufficientError(
                f"payment {format_money(amount_cents)} exceeds the "
                f"{format_money(balance)} balance on invoice "
                f"{invoice['code']}"
            )
        store.conn.execute(
            "INSERT INTO payments (invoice_id, paid_on, amount_cents,"
            " method, reference, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                fresh["id"],
                paid_on.isoformat(),
                amount_cents,
                method,
                optional_text(args.reference),
                optional_text(args.notes),
                now_iso(),
            ),
        )
        new_balance = balance - amount_cents
        status = "paid" if new_balance == 0 else "partially_paid"
        store.conn.execute(
            "UPDATE invoices SET status = ? WHERE id = ?", (status, fresh["id"])
        )
        store.audit(
            args.actor,
            "invoicing.payment",
            "invoice",
            int(fresh["id"]),
            {
                "code": invoice["code"],
                "amount": format_money(amount_cents),
                "balance": format_money(new_balance),
            },
        )
    return {
        "invoice": _invoice_view(
            store, get_invoice(store, args.code), as_of=date.today()
        )
    }


def sales_summary(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = _as_of(args)
    orders_by_status: dict[str, int] = {}
    for row in store.all("SELECT status, COUNT(*) AS n FROM orders GROUP BY status"):
        orders_by_status[str(row["status"])] = int(row["n"])
    invoiced = int(
        store.scalar("SELECT COALESCE(SUM(total_cents), 0) FROM invoices") or 0
    )
    collected = int(
        store.scalar("SELECT COALESCE(SUM(amount_cents), 0) FROM payments") or 0
    )
    overdue_rows = store.all(
        "SELECT i.*, o.code AS order_code, o.status AS order_status,"
        " c.code AS customer_code, c.name AS customer_name"
        " FROM invoices i JOIN orders o ON o.id = i.order_id"
        " JOIN customers c ON c.id = o.customer_id"
        " WHERE i.status != 'paid' AND i.due_on < ? ORDER BY i.due_on",
        (as_of.isoformat(),),
    )
    overdue = _invoice_views(store, overdue_rows, as_of=as_of)
    stock = store.one(
        "SELECT COALESCE(SUM(cases_on_hand), 0) AS on_hand,"
        " COALESCE(SUM(cases_reserved), 0) AS reserved FROM finished_stock"
    )
    return {
        "as_of": as_of.isoformat(),
        "orders_by_status": orders_by_status,
        "invoiced": format_money(invoiced),
        "collected": format_money(collected),
        "outstanding": format_money(invoiced - collected),
        "overdue_invoices": len(overdue),
        "overdue": [
            {
                "code": view["code"],
                "customer_code": view["customer_code"],
                "due_on": view["due_on"],
                "balance": view["balance"],
            }
            for view in overdue
        ],
        "cases_on_hand": 0 if stock is None else int(stock["on_hand"]),
        "cases_reserved": 0 if stock is None else int(stock["reserved"]),
        "cases_available": (
            0 if stock is None else int(stock["on_hand"]) - int(stock["reserved"])
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    invoice = sub.add_parser("invoice", help="invoices").add_subparsers(
        dest="invoice_command", required=True
    )
    p = invoice.add_parser("add", help="invoice a shipped/delivered order")
    p.add_argument("code")
    p.add_argument("--order", required=True)
    p.add_argument("--tax-pct", help="tax on the discounted total, e.g. 20")
    p.add_argument("--issued-on")
    p.add_argument("--due-on", help="default: issued + 30 days")
    p.add_argument("--notes")
    p.set_defaults(handler=add_invoice)
    p = invoice.add_parser("list", help="list invoices")
    p.add_argument("--status", choices=INVOICE_STATUSES)
    p.add_argument("--customer")
    p.add_argument("--as-of", help="judge overdue as of YYYY-MM-DD")
    p.set_defaults(handler=list_invoices)
    p = invoice.add_parser("show", help="show an invoice and its payments")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_invoice)
    p = invoice.add_parser("pay", help="record a payment")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--on")
    p.add_argument("--method", choices=PAYMENT_METHODS, default="bank")
    p.add_argument("--reference")
    p.add_argument("--notes")
    p.set_defaults(handler=pay_invoice)

    p = sub.add_parser("sales", help="sales, receivables and stock summary")
    p.add_argument("--as-of")
    p.set_defaults(handler=sales_summary)
