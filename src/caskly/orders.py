"""Order queries, totals and customer exposure.

Shared by the sales handlers, the customer register and invoicing,
so the money maths (integer cents, discount half-up on the
subtotal) and the credit-exposure definition exist exactly once.
Exposure is unpaid invoice balances plus confirmed/shipped/
delivered order totals not yet invoiced.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from caskly.errors import NotFoundError
from caskly.store import Store, row_dict
from caskly.values import format_money, format_scaled


def pct_of(amount_cents: int, pct_x100: int) -> int:
    """``pct_x100`` percent of a cent amount, rounded half-up."""
    return (amount_cents * pct_x100 + 5000) // 10000


def get_order(store: Store, ref: str) -> sqlite3.Row:
    """Resolve an order by code (case-insensitive) or numeric id."""
    row = store.one(
        "SELECT o.*, c.code AS customer_code, c.name AS customer_name,"
        " c.kind AS customer_kind FROM orders o"
        " JOIN customers c ON c.id = o.customer_id"
        " WHERE o.code = ? COLLATE NOCASE OR o.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no order {ref!r}")
    return row


def order_lines(store: Store, order_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT l.*, s.code AS stock_code, s.bottle_ml, s.bottles_per_case,"
        " s.cases_on_hand, s.cases_reserved, wl.code AS lot_code,"
        " wl.vintage AS lot_vintage FROM order_lines l"
        " JOIN finished_stock s ON s.id = l.stock_id"
        " JOIN wine_lots wl ON wl.id = s.lot_id"
        " WHERE l.order_id = ? ORDER BY l.id",
        (order_id,),
    )


def order_totals(store: Store, order: sqlite3.Row) -> dict[str, int]:
    """Subtotal, discount and total in cents for an order."""
    subtotal = sum(
        int(line["cases"]) * int(line["unit_price_cents"])
        for line in order_lines(store, int(order["id"]))
    )
    discount = pct_of(subtotal, int(order["discount_pct_x100"]))
    return {
        "subtotal_cents": subtotal,
        "discount_cents": discount,
        "total_cents": subtotal - discount,
    }


def customer_exposure(store: Store, customer_id: int) -> int:
    """Unpaid invoice balances + uninvoiced confirmed/shipped totals."""
    invoiced = int(
        store.scalar(
            "SELECT COALESCE(SUM(i.total_cents - COALESCE(p.paid, 0)), 0)"
            " FROM invoices i JOIN orders o ON o.id = i.order_id"
            " LEFT JOIN (SELECT invoice_id, SUM(amount_cents) AS paid"
            "            FROM payments GROUP BY invoice_id) p"
            "   ON p.invoice_id = i.id"
            " WHERE o.customer_id = ? AND i.status != 'paid'",
            (customer_id,),
        )
        or 0
    )
    uninvoiced = 0
    for order in store.all(
        "SELECT o.* FROM orders o WHERE o.customer_id = ?"
        " AND o.status IN ('confirmed', 'shipped', 'delivered')"
        " AND NOT EXISTS (SELECT 1 FROM invoices i WHERE i.order_id = o.id)",
        (customer_id,),
    ):
        uninvoiced += order_totals(store, order)["total_cents"]
    return invoiced + uninvoiced


def order_view(store: Store, order: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(order) or {}
    data["discount_pct"] = format_scaled(int(data.pop("discount_pct_x100")), 100)
    lines: list[dict[str, Any]] = []
    for line in order_lines(store, int(order["id"])):
        view = row_dict(line) or {}
        price = int(view.pop("unit_price_cents"))
        view["price_per_case"] = format_money(price)
        view["line_total"] = format_money(price * int(view["cases"]))
        view["cases_available"] = int(view.pop("cases_on_hand")) - int(
            view.pop("cases_reserved")
        )
        lines.append(view)
    data["lines"] = lines
    totals = order_totals(store, order)
    data["subtotal"] = format_money(totals["subtotal_cents"])
    data["discount"] = format_money(totals["discount_cents"])
    data["total"] = format_money(totals["total_cents"])
    invoice = store.one(
        "SELECT code, status FROM invoices WHERE order_id = ?", (order["id"],)
    )
    data["invoice_code"] = None if invoice is None else invoice["code"]
    data["invoice_status"] = None if invoice is None else invoice["status"]
    return data
