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

from caskly.common import resolve_ref
from caskly.store import Store, row_dict
from caskly.values import format_money, format_scaled


def pct_of(amount_cents: int, pct_x100: int) -> int:
    """``pct_x100`` percent of a cent amount, rounded half-up."""
    return (amount_cents * pct_x100 + 5000) // 10000


def get_order(store: Store, ref: str) -> sqlite3.Row:
    """Resolve an order by code (case-insensitive) or numeric id."""
    return resolve_ref(
        store,
        "SELECT o.*, c.code AS customer_code, c.name AS customer_name, c.kind AS"
        " customer_kind FROM orders o JOIN customers c ON c.id = o.customer_id",
        ref,
        "order",
        key="o.code",
    )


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


def _totals_from_subtotal(subtotal: int, discount_pct_x100: int) -> dict[str, int]:
    discount = pct_of(subtotal, discount_pct_x100)
    return {
        "subtotal_cents": subtotal,
        "discount_cents": discount,
        "total_cents": subtotal - discount,
    }


def order_totals(store: Store, order: sqlite3.Row) -> dict[str, int]:
    """Subtotal, discount and total in cents for an order."""
    subtotal = sum(
        int(line["cases"]) * int(line["unit_price_cents"])
        for line in order_lines(store, int(order["id"]))
    )
    return _totals_from_subtotal(subtotal, int(order["discount_pct_x100"]))


def order_subtotals(store: Store, order_ids: list[int]) -> dict[int, int]:
    """Line subtotal per order id, in one grouped query.

    List paths (customer register, order list, exposure) used to
    price every order with its own line query; the batch keeps the
    same integer-cents arithmetic in a constant number of queries.
    Orders with no lines read as zero, exactly as the per-order sum
    of an empty line list did.
    """
    if not order_ids:
        return {}
    marks = ", ".join("?" for _ in order_ids)
    rows = store.all(
        "SELECT order_id, SUM(cases * unit_price_cents) AS subtotal"  # noqa: S608
        f" FROM order_lines WHERE order_id IN ({marks}) GROUP BY order_id",
        tuple(order_ids),
    )
    found = {int(row["order_id"]): int(row["subtotal"] or 0) for row in rows}
    return {order_id: found.get(order_id, 0) for order_id in order_ids}


def order_totals_map(
    store: Store, orders: list[sqlite3.Row]
) -> dict[int, dict[str, int]]:
    """Totals for many orders, priced from one grouped line query."""
    subtotals = order_subtotals(store, [int(order["id"]) for order in orders])
    return {
        int(order["id"]): _totals_from_subtotal(
            subtotals[int(order["id"])], int(order["discount_pct_x100"])
        )
        for order in orders
    }


def customer_exposures(store: Store, customer_ids: list[int]) -> dict[int, int]:
    """Exposure per customer id, in a constant number of queries.

    Two grouped queries (unpaid invoice balances, uninvoiced
    confirmed/shipped/delivered orders priced through the grouped
    line subtotals) replace the per-customer, per-order loop the
    customer register used to run.
    """
    if not customer_ids:
        return {}
    marks = ", ".join("?" for _ in customer_ids)
    exposure = {customer_id: 0 for customer_id in customer_ids}
    for row in store.all(
        "SELECT o.customer_id AS customer_id,"  # noqa: S608
        " SUM(i.total_cents - COALESCE(p.paid, 0)) AS balance"
        " FROM invoices i JOIN orders o ON o.id = i.order_id"
        " LEFT JOIN (SELECT invoice_id, SUM(amount_cents) AS paid"
        "            FROM payments GROUP BY invoice_id) p"
        "   ON p.invoice_id = i.id"
        f" WHERE o.customer_id IN ({marks}) AND i.status != 'paid'"
        " GROUP BY o.customer_id",
        tuple(customer_ids),
    ):
        exposure[int(row["customer_id"])] += int(row["balance"] or 0)
    uninvoiced = store.all(
        "SELECT o.id, o.customer_id, o.discount_pct_x100 FROM orders o"  # noqa: S608
        f" WHERE o.customer_id IN ({marks})"
        " AND o.status IN ('confirmed', 'shipped', 'delivered')"
        " AND NOT EXISTS (SELECT 1 FROM invoices i WHERE i.order_id = o.id)",
        tuple(customer_ids),
    )
    for order_id, totals in order_totals_map(store, uninvoiced).items():
        owner = next(
            int(order["customer_id"])
            for order in uninvoiced
            if int(order["id"]) == order_id
        )
        exposure[owner] += totals["total_cents"]
    return exposure


def customer_exposure(store: Store, customer_id: int) -> int:
    """Unpaid invoice balances + uninvoiced confirmed/shipped totals."""
    return customer_exposures(store, [customer_id])[customer_id]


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


def order_views(store: Store, orders: list[sqlite3.Row]) -> list[dict[str, Any]]:
    """Views for many orders with grouped line/invoice queries.

    Same dicts :func:`order_view` builds one at a time -- lines,
    totals, invoice code/status -- but the lines for every order
    arrive in one query and the invoices in another, so list paths
    stay flat as the order book grows.
    """
    if not orders:
        return []
    ids = [int(order["id"]) for order in orders]
    marks = ", ".join("?" for _ in ids)
    lines_by_order: dict[int, list[dict[str, Any]]] = {i: [] for i in ids}
    for line in store.all(
        "SELECT l.*, s.code AS stock_code, s.bottle_ml, s.bottles_per_case,"  # noqa: S608
        " s.cases_on_hand, s.cases_reserved, wl.code AS lot_code,"
        " wl.vintage AS lot_vintage FROM order_lines l"
        " JOIN finished_stock s ON s.id = l.stock_id"
        " JOIN wine_lots wl ON wl.id = s.lot_id"
        f" WHERE l.order_id IN ({marks}) ORDER BY l.id",
        tuple(ids),
    ):
        view = row_dict(line) or {}
        price = int(view.pop("unit_price_cents"))
        view["price_per_case"] = format_money(price)
        view["line_total"] = format_money(price * int(view["cases"]))
        view["cases_available"] = int(view.pop("cases_on_hand")) - int(
            view.pop("cases_reserved")
        )
        lines_by_order[int(line["order_id"])].append(view)
    invoices = {
        int(row["order_id"]): row
        for row in store.all(
            "SELECT order_id, code, status FROM invoices"  # noqa: S608
            f" WHERE order_id IN ({marks})",
            tuple(ids),
        )
    }
    totals_map = order_totals_map(store, orders)
    views = []
    for order in orders:
        data = row_dict(order) or {}
        data["discount_pct"] = format_scaled(int(data.pop("discount_pct_x100")), 100)
        data["lines"] = lines_by_order[int(order["id"])]
        totals = totals_map[int(order["id"])]
        data["subtotal"] = format_money(totals["subtotal_cents"])
        data["discount"] = format_money(totals["discount_cents"])
        data["total"] = format_money(totals["total_cents"])
        invoice = invoices.get(int(order["id"]))
        data["invoice_code"] = None if invoice is None else invoice["code"]
        data["invoice_status"] = None if invoice is None else invoice["status"]
        views.append(data)
    return views
