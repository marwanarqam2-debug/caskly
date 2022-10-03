"""En primeur futures: selling a vintage before it is bottled.

A campaign offers a capped number of cases from one wine lot at a
fixed case price inside an offer window, with delivery promised
from a later date. The cap is physical: a campaign can never offer
more cases than the lot's volume could fill at twelve 750 ml
bottles a case, so the estate cannot sell wine it does not have.

Allocations are offered to named customers. An offer reserves its
cases against the campaign cap; accepting may take fewer cases
than offered and releases the rest back to the pool, declining or
expiring releases all of them. The case price is snapshotted onto
the allocation at offer time, payments arrive in tranches capped
at the balance due, and fulfilment -- only after the campaign has
closed, the delivery date has arrived and the allocation is paid
in full -- draws real cases from finished stock of the same lot.
Cancelling an allocation or a campaign refunds every payment in
the ledger rather than deleting it.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_lot
from caskly.customers import get_customer
from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.invoicing import PAYMENT_METHODS
from caskly.stock import get_stock
from caskly.store import Store
from caskly.values import (
    format_money,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

CAMPAIGN_STATUSES = ("draft", "open", "closed", "cancelled")
ALLOCATION_STATUSES = (
    "offered",
    "accepted",
    "declined",
    "expired",
    "fulfilled",
    "cancelled",
)
LIVE_STATUSES = ("offered", "accepted", "fulfilled")
CASE_ML = 12 * 750


def get_campaign(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM futures_campaigns WHERE code = ? COLLATE NOCASE",
        (ref,),
    )
    if row is None:
        raise NotFoundError(f"futures campaign {ref!r} not found")
    return row


def get_allocation(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM futures_allocations WHERE code = ? COLLATE NOCASE",
        (ref,),
    )
    if row is None:
        raise NotFoundError(f"futures allocation {ref!r} not found")
    return row


def _allocations(store: Store, campaign_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT a.*, c.code AS customer_code, c.name AS customer_name"
        " FROM futures_allocations a"
        " JOIN customers c ON c.id = a.customer_id"
        " WHERE a.campaign_id = ? ORDER BY a.id",
        (campaign_id,),
    )


def _paid_cents(store: Store, allocation_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(CASE WHEN kind = 'payment'"
            " THEN amount_cents ELSE -amount_cents END), 0)"
            " FROM futures_payments WHERE allocation_id = ?",
            (allocation_id,),
        )
    )


def _due_cents(row: sqlite3.Row) -> int:
    accepted = row["cases_accepted"]
    if accepted is None:
        return 0
    return int(accepted) * int(row["case_price_cents"])


def allocation_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    customer = store.one(
        "SELECT code, name FROM customers WHERE id = ?",
        (row["customer_id"],),
    )
    campaign = store.one(
        "SELECT code FROM futures_campaigns WHERE id = ?",
        (row["campaign_id"],),
    )
    due = _due_cents(row)
    paid = _paid_cents(store, int(row["id"]))
    return {
        "code": row["code"],
        "campaign": campaign["code"] if campaign else None,
        "customer": customer["code"] if customer else None,
        "customer_name": customer["name"] if customer else None,
        "status": row["status"],
        "cases_offered": int(row["cases_offered"]),
        "cases_accepted": row["cases_accepted"],
        "case_price": format_money(int(row["case_price_cents"])),
        "case_price_cents": int(row["case_price_cents"]),
        "total_due": format_money(due),
        "total_due_cents": due,
        "paid": format_money(paid),
        "paid_cents": paid,
        "balance": format_money(due - paid),
        "balance_cents": due - paid,
        "offered_on": row["offered_on"],
        "responded_on": row["responded_on"],
        "fulfilled_on": row["fulfilled_on"],
        "notes": row["notes"],
        "payments": [
            {
                "kind": payment["kind"],
                "amount": format_money(int(payment["amount_cents"])),
                "amount_cents": int(payment["amount_cents"]),
                "method": payment["method"],
                "reference": payment["reference"],
                "paid_on": payment["paid_on"],
            }
            for payment in store.all(
                "SELECT * FROM futures_payments" " WHERE allocation_id = ? ORDER BY id",
                (row["id"],),
            )
        ],
    }


def _reserved_cases(store: Store, campaign_id: int) -> int:
    """Cases committed: full offers plus accepted quantities."""
    total = 0
    for row in _allocations(store, campaign_id):
        if row["status"] == "offered":
            total += int(row["cases_offered"])
        elif row["status"] in ("accepted", "fulfilled"):
            total += int(row["cases_accepted"] or 0)
    return total


def campaign_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    lot = store.one(
        "SELECT code, name, vintage, volume_ml FROM wine_lots WHERE id = ?",
        (row["lot_id"],),
    )
    allocations = _allocations(store, int(row["id"]))
    accepted_cases = sum(
        int(a["cases_accepted"] or 0)
        for a in allocations
        if a["status"] in ("accepted", "fulfilled")
    )
    fulfilled_cases = sum(
        int(a["cases_accepted"] or 0) for a in allocations if a["status"] == "fulfilled"
    )
    due = sum(_due_cents(a) for a in allocations)
    paid = sum(_paid_cents(store, int(a["id"])) for a in allocations)
    reserved = _reserved_cases(store, int(row["id"]))
    warnings: list[str] = []
    if row["status"] == "open" and reserved >= int(row["cases_offered"]):
        warnings.append("fully allocated; no cases left to offer")
    if row["status"] == "closed" and due > paid:
        warnings.append(
            f"{format_money(due - paid)} still outstanding on" " accepted allocations"
        )
    return {
        "code": row["code"],
        "status": row["status"],
        "lot": lot["code"] if lot else None,
        "lot_name": lot["name"] if lot else None,
        "vintage": lot["vintage"] if lot else None,
        "case_price": format_money(int(row["case_price_cents"])),
        "case_price_cents": int(row["case_price_cents"]),
        "cases_offered": int(row["cases_offered"]),
        "cases_reserved": reserved,
        "cases_available": int(row["cases_offered"]) - reserved,
        "cases_accepted": accepted_cases,
        "cases_fulfilled": fulfilled_cases,
        "sell_through_percent": percent(accepted_cases, int(row["cases_offered"])),
        "total_due": format_money(due),
        "total_paid": format_money(paid),
        "total_balance": format_money(due - paid),
        "opens_on": row["opens_on"],
        "closes_on": row["closes_on"],
        "delivery_from": row["delivery_from"],
        "notes": row["notes"],
        "warnings": warnings,
        "allocations": [allocation_view(store, a) for a in allocations],
    }


def _summary(view: dict[str, Any]) -> dict[str, Any]:
    return {
        key: view[key]
        for key in (
            "code",
            "status",
            "lot",
            "vintage",
            "case_price",
            "cases_offered",
            "cases_available",
            "cases_accepted",
            "sell_through_percent",
            "closes_on",
            "delivery_from",
            "warnings",
        )
    }


def _audit(
    store: Store,
    actor: str,
    action: str,
    entity: str,
    row: sqlite3.Row,
    **details: Any,
) -> None:
    store.audit(
        actor,
        f"futures.{action}",
        entity,
        int(row["id"]),
        {"code": row["code"], **details},
    )


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def add_campaign(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    if lot["status"] in ("bottled", "archived"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; en primeur sells"
            " wine that is not bottled yet"
        )
    price = parse_money(args.case_price, "case-price")
    if price <= 0:
        raise ValidationError("case-price must be positive")
    cases = require_int(args.cases, "cases", minimum=1, maximum=1000000)
    volume_ml = int(lot["volume_ml"])
    if volume_ml <= 0:
        raise ValidationError(
            f"lot {lot['code']} has no recorded volume to sell against"
        )
    capacity = volume_ml // CASE_ML
    if cases > capacity:
        raise ValidationError(
            f"lot {lot['code']} holds {volume_ml / 1000:.0f} L, enough"
            f" for {capacity} cases; cannot offer {cases}"
        )
    opens = parse_date(args.opens, "opens") if args.opens else date.today()
    closes = parse_date(args.closes, "closes")
    delivery = parse_date(args.delivery_from, "delivery-from")
    if closes < opens:
        raise ValidationError("--closes must not be before --opens")
    if delivery <= closes:
        raise ValidationError("--delivery-from must be after the offer window closes")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO futures_campaigns (code, lot_id,"
                " case_price_cents, cases_offered, opens_on, closes_on,"
                " delivery_from, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    lot["id"],
                    price,
                    cases,
                    opens.isoformat(),
                    closes.isoformat(),
                    delivery.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"futures campaign {code!r} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "campaign.add",
            "futures_campaigns",
            get_campaign(store, code),
            lot=lot["code"],
            cases=cases,
        )
    return {"campaign": campaign_view(store, get_campaign(store, code))}


def _set_campaign_status(
    store: Store, args: argparse.Namespace, target: str
) -> dict[str, Any]:
    with store.write(args.actor):
        campaign = get_campaign(store, args.code)
        current = str(campaign["status"])
        allowed = {
            "open": ("draft",),
            "closed": ("open",),
            "cancelled": ("draft", "open"),
        }[target]
        if current not in allowed:
            raise TransitionError(
                f"campaign {campaign['code']} is {current};"
                f" it cannot become {target}"
            )
        expired = 0
        refunded = 0
        if target == "closed":
            cursor = store.conn.execute(
                "UPDATE futures_allocations SET status = 'expired'"
                " WHERE campaign_id = ? AND status = 'offered'",
                (campaign["id"],),
            )
            expired = cursor.rowcount
        if target == "cancelled":
            for allocation in _allocations(store, int(campaign["id"])):
                if allocation["status"] not in ("offered", "accepted"):
                    continue
                paid = _paid_cents(store, int(allocation["id"]))
                if paid > 0:
                    store.conn.execute(
                        "INSERT INTO futures_payments (allocation_id,"
                        " kind, amount_cents, method, reference,"
                        " paid_on, actor, created_at)"
                        " VALUES (?, 'refund', ?, 'bank',"
                        " 'campaign cancelled', ?, ?, ?)",
                        (
                            allocation["id"],
                            paid,
                            date.today().isoformat(),
                            args.actor,
                            now_iso(),
                        ),
                    )
                    refunded += paid
                store.conn.execute(
                    "UPDATE futures_allocations SET status = 'cancelled'"
                    " WHERE id = ?",
                    (allocation["id"],),
                )
        store.conn.execute(
            "UPDATE futures_campaigns SET status = ? WHERE id = ?",
            (target, campaign["id"]),
        )
        _audit(
            store,
            args.actor,
            f"campaign.{target}",
            "futures_campaigns",
            campaign,
            expired_offers=expired,
            refunded_cents=refunded,
        )
    return {"campaign": campaign_view(store, get_campaign(store, args.code))}


def open_campaign(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _set_campaign_status(store, args, "open")


def close_campaign(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _set_campaign_status(store, args, "closed")


def cancel_campaign(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    require_text(args.reason, "reason")
    return _set_campaign_status(store, args, "cancelled")


def show_campaign(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"campaign": campaign_view(store, get_campaign(store, args.code))}


def list_campaigns(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM futures_campaigns WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", CAMPAIGN_STATUSES))
    rows = store.all(sql + " ORDER BY opens_on, code", tuple(params))
    views = [_summary(campaign_view(store, row)) for row in rows]
    return {"campaigns": views, "count": len(views)}


def offer_allocation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    cases = require_int(args.cases, "cases", minimum=1, maximum=1000000)
    on = _on(args)
    with store.write(args.actor):
        campaign = get_campaign(store, args.campaign)
        if campaign["status"] != "open":
            raise TransitionError(
                f"campaign {campaign['code']} is {campaign['status']};"
                " allocations can only be offered while it is open"
            )
        if not (
            date.fromisoformat(campaign["opens_on"])
            <= on
            <= date.fromisoformat(campaign["closes_on"])
        ):
            raise TransitionError(
                f"offer date {on.isoformat()} is outside the campaign"
                f" window {campaign['opens_on']} to"
                f" {campaign['closes_on']}"
            )
        customer = get_customer(store, args.customer)
        if customer["status"] != "active":
            raise TransitionError(
                f"customer {customer['code']} is {customer['status']};"
                " allocations go to active customers"
            )
        for existing in _allocations(store, int(campaign["id"])):
            if (
                int(existing["customer_id"]) == int(customer["id"])
                and existing["status"] in LIVE_STATUSES
            ):
                raise TransitionError(
                    f"customer {customer['code']} already holds live"
                    f" allocation {existing['code']} in this campaign"
                )
        available = int(campaign["cases_offered"]) - _reserved_cases(
            store, int(campaign["id"])
        )
        if cases > available:
            raise InsufficientError(
                f"campaign {campaign['code']} has {available} cases"
                f" left to offer, not {cases}"
            )
        try:
            store.conn.execute(
                "INSERT INTO futures_allocations (code, campaign_id,"
                " customer_id, cases_offered, case_price_cents,"
                " offered_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    campaign["id"],
                    customer["id"],
                    cases,
                    campaign["case_price_cents"],
                    on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"futures allocation {code!r} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "offer",
            "futures_allocations",
            get_allocation(store, code),
            campaign=campaign["code"],
            customer=customer["code"],
            cases=cases,
        )
    return {"allocation": allocation_view(store, get_allocation(store, code))}


def _respond(store: Store, args: argparse.Namespace, accept: bool) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        allocation = get_allocation(store, args.code)
        if allocation["status"] != "offered":
            raise TransitionError(
                f"allocation {allocation['code']} is"
                f" {allocation['status']}; only an open offer can be"
                " answered"
            )
        campaign = get_campaign(
            store,
            str(
                store.scalar(
                    "SELECT code FROM futures_campaigns WHERE id = ?",
                    (allocation["campaign_id"],),
                )
            ),
        )
        if accept:
            if campaign["status"] != "open":
                raise TransitionError(
                    f"campaign {campaign['code']} is"
                    f" {campaign['status']}; offers can no longer"
                    " be accepted"
                )
            if on > date.fromisoformat(campaign["closes_on"]):
                raise TransitionError(
                    f"campaign {campaign['code']} closed for offers"
                    f" on {campaign['closes_on']}"
                )
            cases = (
                require_int(args.cases, "cases", minimum=1)
                if args.cases is not None
                else int(allocation["cases_offered"])
            )
            if cases > int(allocation["cases_offered"]):
                raise ValidationError(
                    f"allocation {allocation['code']} offered"
                    f" {allocation['cases_offered']} cases;"
                    f" cannot accept {cases}"
                )
            store.conn.execute(
                "UPDATE futures_allocations SET status = 'accepted',"
                " cases_accepted = ?, responded_on = ? WHERE id = ?",
                (cases, on.isoformat(), allocation["id"]),
            )
        else:
            store.conn.execute(
                "UPDATE futures_allocations SET status = 'declined',"
                " responded_on = ? WHERE id = ?",
                (on.isoformat(), allocation["id"]),
            )
        _audit(
            store,
            args.actor,
            "accept" if accept else "decline",
            "futures_allocations",
            allocation,
        )
    return {"allocation": allocation_view(store, get_allocation(store, args.code))}


def accept_allocation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _respond(store, args, True)


def decline_allocation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _respond(store, args, False)


def pay_allocation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    method = require_choice(args.method, "method", PAYMENT_METHODS)
    on = _on(args)
    with store.write(args.actor):
        allocation = get_allocation(store, args.code)
        if allocation["status"] != "accepted":
            raise TransitionError(
                f"allocation {allocation['code']} is"
                f" {allocation['status']}; only accepted allocations"
                " take payments"
            )
        balance = _due_cents(allocation) - _paid_cents(store, int(allocation["id"]))
        if amount > balance:
            raise ValidationError(
                f"payment {format_money(amount)} exceeds the"
                f" {format_money(balance)} balance on allocation"
                f" {allocation['code']}"
            )
        store.conn.execute(
            "INSERT INTO futures_payments (allocation_id, kind,"
            " amount_cents, method, reference, paid_on, actor,"
            " created_at) VALUES (?, 'payment', ?, ?, ?, ?, ?, ?)",
            (
                allocation["id"],
                amount,
                method,
                optional_text(args.ref, max_len=200),
                on.isoformat(),
                args.actor,
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "pay",
            "futures_allocations",
            allocation,
            amount_cents=amount,
        )
    return {"allocation": allocation_view(store, get_allocation(store, args.code))}


def cancel_allocation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reason = require_text(args.reason, "reason")
    on = _on(args)
    with store.write(args.actor):
        allocation = get_allocation(store, args.code)
        if allocation["status"] not in ("offered", "accepted"):
            raise TransitionError(
                f"allocation {allocation['code']} is"
                f" {allocation['status']}; it cannot be cancelled"
            )
        paid = _paid_cents(store, int(allocation["id"]))
        if paid > 0:
            store.conn.execute(
                "INSERT INTO futures_payments (allocation_id, kind,"
                " amount_cents, method, reference, paid_on, actor,"
                " created_at) VALUES (?, 'refund', ?, 'bank', ?, ?,"
                " ?, ?)",
                (
                    allocation["id"],
                    paid,
                    reason,
                    on.isoformat(),
                    args.actor,
                    now_iso(),
                ),
            )
        store.conn.execute(
            "UPDATE futures_allocations SET status = 'cancelled'" " WHERE id = ?",
            (allocation["id"],),
        )
        _audit(
            store,
            args.actor,
            "cancel",
            "futures_allocations",
            allocation,
            reason=reason,
            refunded_cents=paid,
        )
    return {"allocation": allocation_view(store, get_allocation(store, args.code))}


def fulfil_allocation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        allocation = get_allocation(store, args.code)
        if allocation["status"] != "accepted":
            raise TransitionError(
                f"allocation {allocation['code']} is"
                f" {allocation['status']}; only accepted allocations"
                " can be fulfilled"
            )
        campaign = store.one(
            "SELECT * FROM futures_campaigns WHERE id = ?",
            (allocation["campaign_id"],),
        )
        if campaign is None:  # pragma: no cover - FK guarantees it
            raise NotFoundError("campaign for allocation not found")
        if campaign["status"] != "closed":
            raise TransitionError(
                f"campaign {campaign['code']} is"
                f" {campaign['status']}; fulfilment starts once it"
                " has closed"
            )
        if on < date.fromisoformat(campaign["delivery_from"]):
            raise TransitionError(
                f"delivery for campaign {campaign['code']} starts"
                f" {campaign['delivery_from']}, not {on.isoformat()}"
            )
        balance = _due_cents(allocation) - _paid_cents(store, int(allocation["id"]))
        if balance > 0:
            raise TransitionError(
                f"allocation {allocation['code']} still owes"
                f" {format_money(balance)}; fulfilment needs payment"
                " in full"
            )
        stock = get_stock(store, args.stock)
        if int(stock["lot_id"]) != int(campaign["lot_id"]):
            raise ValidationError(
                f"stock {stock['code']} is not wine from the" " campaign lot"
            )
        cases = int(allocation["cases_accepted"] or 0)
        available = int(stock["cases_on_hand"]) - int(stock["cases_reserved"])
        if cases > available:
            raise InsufficientError(
                f"stock {stock['code']} has {available} unreserved"
                f" cases, allocation needs {cases}"
            )
        store.conn.execute(
            "UPDATE finished_stock SET cases_on_hand ="
            " cases_on_hand - ? WHERE id = ?",
            (cases, stock["id"]),
        )
        store.conn.execute(
            "UPDATE futures_allocations SET status = 'fulfilled',"
            " fulfilled_on = ?, stock_id = ? WHERE id = ?",
            (on.isoformat(), stock["id"], allocation["id"]),
        )
        _audit(
            store,
            args.actor,
            "fulfil",
            "futures_allocations",
            allocation,
            stock=stock["code"],
            cases=cases,
        )
    return {"allocation": allocation_view(store, get_allocation(store, args.code))}


def list_allocations(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM futures_allocations WHERE 1 = 1"
    params: list[Any] = []
    if args.campaign:
        campaign = get_campaign(store, args.campaign)
        sql += " AND campaign_id = ?"
        params.append(campaign["id"])
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", ALLOCATION_STATUSES))
    rows = store.all(sql + " ORDER BY id", tuple(params))
    views = [allocation_view(store, row) for row in rows]
    for view in views:
        view.pop("payments", None)
    return {"allocations": views, "count": len(views)}


def futures_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    campaigns = store.all("SELECT * FROM futures_campaigns ORDER BY opens_on, code")
    views = [campaign_view(store, row) for row in campaigns]
    due = sum(
        int(a["total_due_cents"])
        for view in views
        for a in view["allocations"]
        if a["status"] in ("accepted", "fulfilled")
    )
    paid = sum(
        int(a["paid_cents"])
        for view in views
        for a in view["allocations"]
        if a["status"] in ("accepted", "fulfilled")
    )
    by_status: dict[str, int] = {}
    for view in views:
        by_status[view["status"]] = by_status.get(view["status"], 0) + 1
    return {
        "campaigns": [_summary(view) for view in views],
        "campaign_count": len(views),
        "by_status": by_status,
        "cases_offered": sum(v["cases_offered"] for v in views),
        "cases_accepted": sum(v["cases_accepted"] for v in views),
        "cases_fulfilled": sum(v["cases_fulfilled"] for v in views),
        "total_due": format_money(due),
        "total_paid": format_money(paid),
        "total_outstanding": format_money(due - paid),
        "total_outstanding_cents": due - paid,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    futures = sub.add_parser(
        "futures", help="en primeur campaigns and allocations"
    ).add_subparsers(dest="futures_command", required=True)

    p = futures.add_parser("campaign-add", help="draft an en primeur campaign")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--case-price", required=True)
    p.add_argument("--cases", required=True, type=int)
    p.add_argument("--opens")
    p.add_argument("--closes", required=True)
    p.add_argument("--delivery-from", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=add_campaign)

    for name, handler, help_text in (
        ("open", open_campaign, "open a draft campaign for offers"),
        ("close", close_campaign, "close offers, expiring unanswered ones"),
        ("show", show_campaign, "show a campaign and its allocations"),
    ):
        p = futures.add_parser(name, help=help_text)
        p.add_argument("code")
        p.set_defaults(handler=handler)

    p = futures.add_parser(
        "cancel-campaign", help="cancel a campaign, refunding payments"
    )
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_campaign)

    p = futures.add_parser("campaigns", help="list campaigns")
    p.add_argument("--status", choices=CAMPAIGN_STATUSES)
    p.set_defaults(handler=list_campaigns)

    p = futures.add_parser("offer", help="offer cases to a customer")
    p.add_argument("code", help="allocation code")
    p.add_argument("--campaign", required=True)
    p.add_argument("--customer", required=True)
    p.add_argument("--cases", required=True, type=int)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=offer_allocation)

    p = futures.add_parser("accept", help="accept an offer, in part or full")
    p.add_argument("code")
    p.add_argument("--cases", type=int)
    p.add_argument("--on")
    p.set_defaults(handler=accept_allocation)

    p = futures.add_parser("decline", help="decline an offer")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=decline_allocation)

    p = futures.add_parser("pay", help="pay a tranche on an allocation")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--method", default="bank", choices=PAYMENT_METHODS)
    p.add_argument("--on")
    p.add_argument("--ref")
    p.set_defaults(handler=pay_allocation)

    p = futures.add_parser("cancel", help="cancel an allocation, refunding payments")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=cancel_allocation)

    p = futures.add_parser(
        "fulfil", help="deliver a paid allocation from finished stock"
    )
    p.add_argument("code")
    p.add_argument("--stock", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=fulfil_allocation)

    p = futures.add_parser("allocations", help="list allocations")
    p.add_argument("--campaign")
    p.add_argument("--status", choices=ALLOCATION_STATUSES)
    p.set_defaults(handler=list_allocations)

    p = futures.add_parser("report", help="campaigns, sell-through, balances")
    p.set_defaults(handler=futures_report)
