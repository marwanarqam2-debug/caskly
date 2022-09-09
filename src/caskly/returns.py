"""Customer returns and credit notes against shipped orders.

A return is opened against a shipped or delivered sales order --
the cases have to have left the cellar before they can come back --
with a reason kind (corked, faulty, damaged, wrong item, over
supply, recall, other). Lines name finished stock that was on the
order, capped at the ordered cases minus whatever earlier live
returns already claim, so the same cases can never be returned (or
credited) twice; rejected and cancelled returns release their
claim. Lifecycle: requested -> received -> inspected -> credited,
with rejection or cancellation only before inspection, because
inspection moves stock and that movement is not silently undone.

Inspection is per line and decides the physical fate: resaleable
cases go straight back on hand, damaged/faulty cases are
destroyed, and quarantine cases are held off the books until a
later release decision restocks or destroys them. One condition
per line: a mixed pallet is two returns, not one ambiguous line.

Crediting issues a credit note (its own unique code) for inspected
cases, in whole or in part -- several notes can credit one return
in tranches, never beyond the inspected cases. The money mirrors
the original sale exactly: gross is cases times the order line's
unit price, the order discount percentage comes off half-up, and
the invoice tax percentage (when an invoice exists) is added back
on the discounted amount, each step rounded half-up to the cent
per note. Invoice totals are never mutated: the note records how
much was applied against the invoice balance still owed (total
minus payments minus earlier applied credits), and any remainder
-- including the whole note when the invoice is already paid --
becomes refund due. With no invoice yet, the credit stands as
account credit. The return view shows the resulting net owed.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.errors import (
    ConflictError,
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.orders import get_order, pct_of
from caskly.stock import get_stock
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

REASON_KINDS = (
    "corked",
    "faulty",
    "damaged",
    "wrong_item",
    "over_supply",
    "recall",
    "other",
)
STATUSES = (
    "requested",
    "received",
    "inspected",
    "credited",
    "rejected",
    "cancelled",
)
# Returns in these statuses still claim their cases against the order.
LIVE = ("requested", "received", "inspected", "credited")
CONDITIONS = ("resaleable", "damaged", "faulty", "quarantine")
DISPOSITIONS = (
    "pending",
    "restocked",
    "destroyed",
    "quarantined",
    "released_restocked",
    "released_destroyed",
)
CREDIT_STATUSES = (
    "applied",
    "partially_applied",
    "refund_due",
    "account_credit",
)


def get_return(store: Store, ref: str) -> sqlite3.Row:
    """Resolve a return by code (case-insensitive) or numeric id."""
    row = store.one(
        "SELECT r.*, o.code AS order_code, o.status AS order_status,"
        " o.discount_pct_x100, c.code AS customer_code,"
        " c.name AS customer_name FROM customer_returns r"
        " JOIN orders o ON o.id = r.order_id"
        " JOIN customers c ON c.id = o.customer_id"
        " WHERE r.code = ? COLLATE NOCASE OR r.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no customer return {ref!r}")
    return row


def _lines(store: Store, return_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT l.*, s.code AS stock_code, s.bottles_per_case,"
        " ol.unit_price_cents, ol.cases AS ordered_cases"
        " FROM return_lines l"
        " JOIN finished_stock s ON s.id = l.stock_id"
        " JOIN customer_returns r ON r.id = l.return_id"
        " JOIN order_lines ol ON ol.order_id = r.order_id"
        "   AND ol.stock_id = l.stock_id"
        " WHERE l.return_id = ? ORDER BY l.id",
        (return_id,),
    )


def _credit_notes(store: Store, return_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT cn.*, i.code AS invoice_code FROM credit_notes cn"
        " LEFT JOIN invoices i ON i.id = cn.invoice_id"
        " WHERE cn.return_id = ? ORDER BY cn.id",
        (return_id,),
    )


def _invoice_for_order(store: Store, order_id: int) -> sqlite3.Row | None:
    return store.one("SELECT * FROM invoices WHERE order_id = ?", (order_id,))


def _invoice_position(store: Store, invoice: sqlite3.Row) -> dict[str, Any]:
    """Invoice total, payments, applied credits and net still owed."""
    paid = int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM payments"
            " WHERE invoice_id = ?",
            (invoice["id"],),
        )
        or 0
    )
    applied = int(
        store.scalar(
            "SELECT COALESCE(SUM(applied_cents), 0) FROM credit_notes"
            " WHERE invoice_id = ?",
            (invoice["id"],),
        )
        or 0
    )
    total = int(invoice["total_cents"])
    net_owed = max(0, total - paid - applied)
    return {
        "invoice_code": invoice["code"],
        "invoice_status": invoice["status"],
        "invoice_total_cents": total,
        "invoice_total": format_money(total),
        "paid_cents": paid,
        "paid": format_money(paid),
        "credits_applied_cents": applied,
        "credits_applied": format_money(applied),
        "net_owed_cents": net_owed,
        "net_owed": format_money(net_owed),
    }


def _line_view(row: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(row) or {}
    price = int(view["unit_price_cents"])
    view["unit_price"] = format_money(price)
    view["line_value_cents"] = price * int(view["cases"])
    view["line_value"] = format_money(price * int(view["cases"]))
    view["creditable_cases"] = (
        int(view["cases"]) - int(view["credited_cases"])
        if view["condition"] is not None
        else 0
    )
    return view


def _credit_view(row: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(row) or {}
    for key in (
        "gross_cents",
        "discount_cents",
        "net_cents",
        "tax_cents",
        "total_cents",
        "applied_cents",
        "refund_due_cents",
    ):
        view[key.removesuffix("_cents")] = format_money(int(view[key]))
    return view


def return_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(row) or {}
    view["discount_pct"] = format_scaled(int(view.pop("discount_pct_x100")), 100)
    lines = [_line_view(line) for line in _lines(store, int(row["id"]))]
    notes = [_credit_view(note) for note in _credit_notes(store, int(row["id"]))]
    view["lines"] = lines
    view["credit_notes"] = notes
    view["total_cases"] = sum(int(line["cases"]) for line in lines)
    view["inspected_cases"] = sum(
        int(line["cases"]) for line in lines if line["condition"] is not None
    )
    view["credited_cases"] = sum(int(line["credited_cases"]) for line in lines)
    view["restocked_cases"] = sum(
        int(line["cases"])
        for line in lines
        if line["disposition"] in ("restocked", "released_restocked")
    )
    view["destroyed_cases"] = sum(
        int(line["cases"])
        for line in lines
        if line["disposition"] in ("destroyed", "released_destroyed")
    )
    view["quarantined_cases"] = sum(
        int(line["cases"]) for line in lines if line["disposition"] == "quarantined"
    )
    view["credited_total_cents"] = sum(int(n["total_cents"]) for n in notes)
    view["credited_total"] = format_money(view["credited_total_cents"])
    view["refund_due_cents"] = sum(int(n["refund_due_cents"]) for n in notes)
    view["refund_due"] = format_money(view["refund_due_cents"])
    invoice = _invoice_for_order(store, int(row["order_id"]))
    view["invoice"] = _invoice_position(store, invoice) if invoice else None
    warnings: list[str] = []
    if view["status"] in ("requested", "received") and not lines:
        warnings.append("no lines on the return yet")
    if view["quarantined_cases"]:
        warnings.append(
            f"{view['quarantined_cases']} case(s) held in quarantine"
            " awaiting a release decision"
        )
    if view["status"] == "inspected" and view["credited_cases"] == 0:
        warnings.append("inspected but not yet credited")
    if view["refund_due_cents"]:
        warnings.append(f"{view['refund_due']} is refund due to the customer")
    view["warnings"] = warnings
    return view


def _summary(view: dict[str, Any]) -> dict[str, Any]:
    return {
        "code": view["code"],
        "order_code": view["order_code"],
        "customer_code": view["customer_code"],
        "customer_name": view["customer_name"],
        "reason_kind": view["reason_kind"],
        "status": view["status"],
        "total_cases": view["total_cases"],
        "credited_cases": view["credited_cases"],
        "credited_total": view["credited_total"],
        "refund_due": view["refund_due"],
        "quarantined_cases": view["quarantined_cases"],
        "requested_on": view["requested_on"],
        "warnings": view["warnings"],
    }


def _audit(
    store: Store, actor: str, action: str, ret: sqlite3.Row, **details: Any
) -> None:
    store.audit(
        actor,
        f"return.{action}",
        "customer_returns",
        int(ret["id"]),
        {"code": ret["code"], **details},
    )


def _require_status(row: sqlite3.Row, allowed: tuple[str, ...], what: str) -> None:
    if row["status"] not in allowed:
        raise TransitionError(f"return {row['code']} is {row['status']}; {what}")


def _claimed_cases(
    store: Store, order_id: int, stock_id: int, *, exclude_return_id: int | None = None
) -> int:
    """Cases of a stock already claimed by live returns on an order."""
    sql = (
        "SELECT COALESCE(SUM(l.cases), 0) FROM return_lines l"
        " JOIN customer_returns r ON r.id = l.return_id"
        " WHERE r.order_id = ? AND l.stock_id = ?"
        " AND r.status IN ('requested', 'received', 'inspected', 'credited')"
    )
    params: list[Any] = [order_id, stock_id]
    if exclude_return_id is not None:
        sql += " AND r.id != ?"
        params.append(exclude_return_id)
    return int(store.scalar(sql, tuple(params)) or 0)


def add_return(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    order = get_order(store, args.order)
    if order["status"] not in ("shipped", "delivered"):
        raise TransitionError(
            f"order {order['code']} is {order['status']}; returns open"
            " only against shipped or delivered orders"
        )
    reason_kind = require_choice(args.reason_kind, "reason-kind", REASON_KINDS)
    requested_on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        fresh_order = get_order(store, args.order)
        if fresh_order["status"] not in ("shipped", "delivered"):
            raise TransitionError(
                f"order {fresh_order['code']} is {fresh_order['status']};"
                " returns open only against shipped or delivered orders"
            )
        try:
            store.conn.execute(
                "INSERT INTO customer_returns (code, order_id,"
                " reason_kind, requested_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    code,
                    fresh_order["id"],
                    reason_kind,
                    requested_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"return {code!r} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "add",
            get_return(store, code),
            order=fresh_order["code"],
            reason_kind=reason_kind,
        )
    return {"return": return_view(store, get_return(store, code))}


def add_line(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    ret = get_return(store, args.code)
    _require_status(ret, ("requested",), "lines change only while requested")
    stock = get_stock(store, args.stock)
    cases = require_int(args.cases, "cases", minimum=1)
    with store.write(args.actor):
        fresh = get_return(store, args.code)
        _require_status(fresh, ("requested",), "lines change only while requested")
        order_line = store.one(
            "SELECT * FROM order_lines WHERE order_id = ? AND stock_id = ?",
            (fresh["order_id"], stock["id"]),
        )
        if order_line is None:
            raise ValidationError(
                f"stock {stock['code']} was not on order"
                f" {fresh['order_code']}; only ordered stock can be"
                " returned against it"
            )
        clash = store.one(
            "SELECT id FROM return_lines WHERE return_id = ? AND stock_id = ?",
            (fresh["id"], stock["id"]),
        )
        if clash is not None:
            raise ConflictError(
                f"stock {stock['code']} is already a line on return" f" {fresh['code']}"
            )
        claimed = _claimed_cases(store, int(fresh["order_id"]), int(stock["id"]))
        ordered = int(order_line["cases"])
        if claimed + cases > ordered:
            raise InsufficientError(
                f"order {fresh['order_code']} shipped {ordered} cases"
                f" of {stock['code']} and live returns already claim"
                f" {claimed}; {cases} more would exceed the shipment"
            )
        store.conn.execute(
            "INSERT INTO return_lines (return_id, stock_id, cases,"
            " created_at) VALUES (?, ?, ?, ?)",
            (fresh["id"], stock["id"], cases, now_iso()),
        )
        _audit(store, args.actor, "line", fresh, stock=stock["code"], cases=cases)
    return {"return": return_view(store, get_return(store, args.code))}


def list_returns(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT r.*, o.code AS order_code, o.status AS order_status,"
        " o.discount_pct_x100, c.code AS customer_code,"
        " c.name AS customer_name FROM customer_returns r"
        " JOIN orders o ON o.id = r.order_id"
        " JOIN customers c ON c.id = o.customer_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND r.status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    if args.reason_kind:
        sql += " AND r.reason_kind = ?"
        params.append(require_choice(args.reason_kind, "reason-kind", REASON_KINDS))
    if args.customer:
        sql += " AND c.code = ? COLLATE NOCASE"
        params.append(require_text(args.customer, "customer", max_len=64))
    rows = store.all(sql + " ORDER BY r.id DESC", tuple(params))
    views = [_summary(return_view(store, row)) for row in rows]
    return {
        "returns": views,
        "total_cases": sum(int(view["total_cases"]) for view in views),
    }


def show_return(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"return": return_view(store, get_return(store, args.code))}


def receive(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    ret = get_return(store, args.code)
    _require_status(ret, ("requested",), "only a requested return can be received")
    on = parse_date(args.on, "on") if args.on else date.today()
    if ret["requested_on"] and on < parse_date(str(ret["requested_on"])):
        raise ValidationError("received date is before the requested date")
    with store.write(args.actor):
        fresh = get_return(store, args.code)
        _require_status(
            fresh, ("requested",), "only a requested return can be received"
        )
        if not _lines(store, int(fresh["id"])):
            raise ConflictError(
                f"return {fresh['code']} has no lines; add cases before" " receiving it"
            )
        store.conn.execute(
            "UPDATE customer_returns SET status = 'received',"
            " received_on = ? WHERE id = ?",
            (on.isoformat(), fresh["id"]),
        )
        _audit(store, args.actor, "receive", fresh, received_on=on.isoformat())
    return {"return": return_view(store, get_return(store, args.code))}


def inspect_line(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    ret = get_return(store, args.code)
    _require_status(
        ret,
        ("received", "inspected"),
        "inspection needs a received return",
    )
    stock = get_stock(store, args.stock)
    condition = require_choice(args.condition, "condition", CONDITIONS)
    on = parse_date(args.on, "on") if args.on else date.today()
    disposition = {
        "resaleable": "restocked",
        "damaged": "destroyed",
        "faulty": "destroyed",
        "quarantine": "quarantined",
    }[condition]
    with store.write(args.actor):
        fresh = get_return(store, args.code)
        _require_status(
            fresh, ("received", "inspected"), "inspection needs a received return"
        )
        line = store.one(
            "SELECT * FROM return_lines WHERE return_id = ? AND stock_id = ?",
            (fresh["id"], stock["id"]),
        )
        if line is None:
            raise NotFoundError(
                f"return {fresh['code']} has no line for stock {stock['code']}"
            )
        if line["condition"] is not None:
            raise ConflictError(
                f"stock {stock['code']} on return {fresh['code']} was"
                f" already inspected as {line['condition']}"
            )
        store.conn.execute(
            "UPDATE return_lines SET condition = ?, disposition = ?,"
            " inspected_on = ? WHERE id = ?",
            (condition, disposition, on.isoformat(), line["id"]),
        )
        if disposition == "restocked":
            store.conn.execute(
                "UPDATE finished_stock SET cases_on_hand ="
                " cases_on_hand + ? WHERE id = ?",
                (line["cases"], stock["id"]),
            )
        store.conn.execute(
            "UPDATE customer_returns SET status = 'inspected',"
            " inspected_on = COALESCE(inspected_on, ?) WHERE id = ?",
            (on.isoformat(), fresh["id"]),
        )
        _audit(
            store,
            args.actor,
            "inspect",
            fresh,
            stock=stock["code"],
            condition=condition,
            disposition=disposition,
            cases=int(line["cases"]),
        )
    return {"return": return_view(store, get_return(store, args.code))}


def release_quarantine(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    ret = get_return(store, args.code)
    _require_status(
        ret,
        ("inspected", "credited"),
        "quarantine release needs an inspected return",
    )
    stock = get_stock(store, args.stock)
    decision = require_choice(args.decision, "decision", ("restock", "destroy"))
    disposition = (
        "released_restocked" if decision == "restock" else "released_destroyed"
    )
    with store.write(args.actor):
        fresh = get_return(store, args.code)
        _require_status(
            fresh,
            ("inspected", "credited"),
            "quarantine release needs an inspected return",
        )
        line = store.one(
            "SELECT * FROM return_lines WHERE return_id = ? AND stock_id = ?",
            (fresh["id"], stock["id"]),
        )
        if line is None:
            raise NotFoundError(
                f"return {fresh['code']} has no line for stock {stock['code']}"
            )
        if line["disposition"] != "quarantined":
            raise ConflictError(
                f"stock {stock['code']} on return {fresh['code']} is"
                f" {line['disposition']}, not quarantined"
            )
        store.conn.execute(
            "UPDATE return_lines SET disposition = ? WHERE id = ?",
            (disposition, line["id"]),
        )
        if decision == "restock":
            store.conn.execute(
                "UPDATE finished_stock SET cases_on_hand ="
                " cases_on_hand + ? WHERE id = ?",
                (line["cases"], stock["id"]),
            )
        _audit(
            store,
            args.actor,
            "release",
            fresh,
            stock=stock["code"],
            decision=decision,
            cases=int(line["cases"]),
        )
    return {"return": return_view(store, get_return(store, args.code))}


def _parse_credit_lines(
    store: Store, ret: sqlite3.Row, specs: list[str] | None
) -> list[tuple[sqlite3.Row, int]]:
    """Resolve --line STOCK:CASES specs, or all creditable cases."""
    lines = _lines(store, int(ret["id"]))
    by_stock = {str(line["stock_code"]).lower(): line for line in lines}
    chosen: list[tuple[sqlite3.Row, int]] = []
    if not specs:
        for line in lines:
            creditable = int(line["cases"]) - int(line["credited_cases"])
            if line["condition"] is not None and creditable > 0:
                chosen.append((line, creditable))
        return chosen
    seen: set[int] = set()
    for spec in specs:
        stock_ref, sep, cases_text = spec.rpartition(":")
        if not sep or not stock_ref or not cases_text.isdigit():
            raise ValidationError(f"credit line {spec!r} must look like STOCK:CASES")
        found = by_stock.get(stock_ref.lower())
        if found is None:
            raise NotFoundError(
                f"return {ret['code']} has no line for stock {stock_ref!r}"
            )
        if int(found["id"]) in seen:
            raise ConflictError(f"stock {stock_ref!r} named twice in one credit")
        seen.add(int(found["id"]))
        cases = require_int(int(cases_text), "cases", minimum=1)
        if found["condition"] is None:
            raise TransitionError(
                f"stock {found['stock_code']} on return {ret['code']}"
                " has not been inspected; inspect before crediting"
            )
        creditable = int(found["cases"]) - int(found["credited_cases"])
        if cases > creditable:
            raise InsufficientError(
                f"cannot credit {cases} cases of {found['stock_code']};"
                f" only {creditable} inspected cases remain"
                " uncredited (double-crediting is refused)"
            )
        chosen.append((found, cases))
    return chosen


def credit(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    ret = get_return(store, args.code)
    _require_status(ret, ("inspected",), "crediting needs an inspected return")
    credit_code = require_code(args.credit_code, "credit-code")
    on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        fresh = get_return(store, args.code)
        _require_status(fresh, ("inspected",), "crediting needs an inspected return")
        chosen = _parse_credit_lines(store, fresh, args.line)
        if not chosen:
            raise ConflictError(
                f"return {fresh['code']} has no inspected uncredited" " cases to credit"
            )
        gross = sum(cases * int(line["unit_price_cents"]) for line, cases in chosen)
        discount = pct_of(gross, int(fresh["discount_pct_x100"]))
        net = gross - discount
        invoice = _invoice_for_order(store, int(fresh["order_id"]))
        tax = pct_of(net, int(invoice["tax_pct_x100"])) if invoice else 0
        total = net + tax
        if invoice is None:
            status, applied, refund_due = "account_credit", 0, 0
        else:
            owed = _invoice_position(store, invoice)["net_owed_cents"]
            applied = min(total, int(owed))
            refund_due = total - applied
            if refund_due == 0:
                status = "applied"
            elif applied == 0:
                status = "refund_due"
            else:
                status = "partially_applied"
        try:
            cur = store.conn.execute(
                "INSERT INTO credit_notes (code, return_id, invoice_id,"
                " issued_on, gross_cents, discount_cents, net_cents,"
                " tax_cents, total_cents, applied_cents,"
                " refund_due_cents, status, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    credit_code,
                    fresh["id"],
                    invoice["id"] if invoice else None,
                    on.isoformat(),
                    gross,
                    discount,
                    net,
                    tax,
                    total,
                    applied,
                    refund_due,
                    status,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"credit note {credit_code!r} already exists"
            ) from exc
        note_id = int(cur.lastrowid or 0)
        for line, cases in chosen:
            store.conn.execute(
                "INSERT INTO credit_note_lines (credit_note_id,"
                " return_line_id, cases, unit_price_cents, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (note_id, line["id"], cases, line["unit_price_cents"], now_iso()),
            )
            store.conn.execute(
                "UPDATE return_lines SET credited_cases ="
                " credited_cases + ? WHERE id = ?",
                (cases, line["id"]),
            )
        # Fully credited once every line is inspected and credited
        # in full; a partial credit leaves the return inspected.
        remaining = store.scalar(
            "SELECT COUNT(*) FROM return_lines WHERE return_id = ?"
            " AND (condition IS NULL OR credited_cases < cases)",
            (fresh["id"],),
        )
        if int(remaining or 0) == 0:
            store.conn.execute(
                "UPDATE customer_returns SET status = 'credited',"
                " credited_on = ? WHERE id = ?",
                (on.isoformat(), fresh["id"]),
            )
        _audit(
            store,
            args.actor,
            "credit",
            fresh,
            credit_code=credit_code,
            total=format_money(total),
            status=status,
            applied=format_money(applied),
            refund_due=format_money(refund_due),
        )
    return {"return": return_view(store, get_return(store, args.code))}


def _close_uninspected(
    store: Store, args: argparse.Namespace, *, status: str
) -> dict[str, Any]:
    ret = get_return(store, args.code)
    _require_status(
        ret,
        ("requested", "received"),
        f"only a requested or received return can be {status};"
        " inspected stock movements are not undone",
    )
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        fresh = get_return(store, args.code)
        _require_status(
            fresh,
            ("requested", "received"),
            f"only a requested or received return can be {status}",
        )
        store.conn.execute(
            "UPDATE customer_returns SET status = ?, close_reason = ?" " WHERE id = ?",
            (status, reason, fresh["id"]),
        )
        _audit(store, args.actor, status, fresh, reason=reason)
    return {"return": return_view(store, get_return(store, args.code))}


def reject(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _close_uninspected(store, args, status="rejected")


def cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _close_uninspected(store, args, status="cancelled")


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all(
        "SELECT r.*, o.code AS order_code, o.status AS order_status,"
        " o.discount_pct_x100, c.code AS customer_code,"
        " c.name AS customer_name FROM customer_returns r"
        " JOIN orders o ON o.id = r.order_id"
        " JOIN customers c ON c.id = o.customer_id ORDER BY r.id"
    )
    views = [return_view(store, row) for row in rows]
    by_status = {
        status: sum(1 for view in views if view["status"] == status)
        for status in STATUSES
    }
    by_reason: dict[str, dict[str, Any]] = {}
    for kind in REASON_KINDS:
        group = [view for view in views if view["reason_kind"] == kind]
        by_reason[kind] = {
            "returns": len(group),
            "cases": sum(int(v["total_cases"]) for v in group),
            "credited_total_cents": sum(int(v["credited_total_cents"]) for v in group),
        }
    by_customer: dict[str, dict[str, Any]] = {}
    for view in views:
        entry = by_customer.setdefault(
            str(view["customer_code"]),
            {
                "customer_code": view["customer_code"],
                "customer_name": view["customer_name"],
                "returns": 0,
                "cases": 0,
                "credited_total_cents": 0,
                "refund_due_cents": 0,
            },
        )
        entry["returns"] += 1
        entry["cases"] += int(view["total_cases"])
        entry["credited_total_cents"] += int(view["credited_total_cents"])
        entry["refund_due_cents"] += int(view["refund_due_cents"])
    shipped_cases = int(
        store.scalar(
            "SELECT COALESCE(SUM(l.cases), 0) FROM order_lines l"
            " JOIN orders o ON o.id = l.order_id"
            " WHERE o.status IN ('shipped', 'delivered')"
        )
        or 0
    )
    returned_cases = sum(
        int(view["total_cases"])
        for view in views
        if view["status"] in ("received", "inspected", "credited")
    )
    inspected_cases = sum(int(view["inspected_cases"]) for view in views)
    restocked_cases = sum(int(view["restocked_cases"]) for view in views)
    return {
        "returns": len(views),
        "by_status": by_status,
        "by_reason": by_reason,
        "by_customer": sorted(
            by_customer.values(), key=lambda entry: str(entry["customer_code"])
        ),
        "quarantine_held": [
            {"code": view["code"], "cases": view["quarantined_cases"]}
            for view in views
            if view["quarantined_cases"]
        ],
        "totals": {
            "shipped_cases": shipped_cases,
            "returned_cases": returned_cases,
            "return_rate_pct": percent(returned_cases, shipped_cases),
            "inspected_cases": inspected_cases,
            "restocked_cases": restocked_cases,
            "resaleable_recovery_pct": percent(restocked_cases, inspected_cases),
            "destroyed_cases": sum(int(v["destroyed_cases"]) for v in views),
            "credited_total_cents": sum(int(v["credited_total_cents"]) for v in views),
            "credited_total": format_money(
                sum(int(v["credited_total_cents"]) for v in views)
            ),
            "refund_due_cents": sum(int(v["refund_due_cents"]) for v in views),
        },
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    returns = sub.add_parser(
        "return", help="customer returns and credit notes"
    ).add_subparsers(dest="return_command", required=True)
    p = returns.add_parser("add", help="open a return against a shipped order")
    p.add_argument("code")
    p.add_argument("--order", required=True)
    p.add_argument("--reason-kind", choices=REASON_KINDS, default="other")
    p.add_argument("--on", help="requested date (default today)")
    p.add_argument("--notes")
    p.set_defaults(handler=add_return)
    p = returns.add_parser("line", help="add a returned stock line")
    p.add_argument("code")
    p.add_argument("--stock", required=True)
    p.add_argument("--cases", type=int, required=True)
    p.set_defaults(handler=add_line)
    p = returns.add_parser("list", help="list returns")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--reason-kind", choices=REASON_KINDS)
    p.add_argument("--customer")
    p.set_defaults(handler=list_returns)
    p = returns.add_parser("show", help="show a return, lines and credit notes")
    p.add_argument("code")
    p.set_defaults(handler=show_return)
    p = returns.add_parser("receive", help="mark a requested return received")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=receive)
    p = returns.add_parser("inspect", help="inspect a line and decide its fate")
    p.add_argument("code")
    p.add_argument("--stock", required=True)
    p.add_argument("--condition", required=True, choices=CONDITIONS)
    p.add_argument("--on")
    p.set_defaults(handler=inspect_line)
    p = returns.add_parser(
        "release", help="release quarantined cases to restock or destroy"
    )
    p.add_argument("code")
    p.add_argument("--stock", required=True)
    p.add_argument("--decision", required=True, choices=("restock", "destroy"))
    p.set_defaults(handler=release_quarantine)
    p = returns.add_parser("credit", help="issue a credit note for inspected cases")
    p.add_argument("code")
    p.add_argument("--credit-code", required=True)
    p.add_argument(
        "--line",
        action="append",
        help="partial credit line STOCK:CASES (repeatable)",
    )
    p.add_argument("--on", help="credit note date (default today)")
    p.add_argument("--notes")
    p.set_defaults(handler=credit)
    p = returns.add_parser("reject", help="reject before inspection")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=reject)
    p = returns.add_parser("cancel", help="cancel before inspection")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel)
    p = returns.add_parser("report", help="returns by reason/customer, rates")
    p.set_defaults(handler=report)
