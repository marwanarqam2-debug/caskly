"""Wine auctions: catalogued lots, bidding, hammer and settlement.

Twice a year the estate sells library vintages and donated cases
under the hammer. The rules that keep an auction honest are all
state and arithmetic, so they live here rather than in a notebook:

* an auction is catalogued in draft -- lots may only be added or
  withdrawn before it opens, and it cannot open empty;
* a bid must beat the current high bid by at least the auction's
  minimum increment; the first bid may open below reserve, because
  reserve gates the hammer, not the bidding;
* a lot hammers only when the high bid meets reserve, recording
  buyer and hammer price; a lot whose reserve is met cannot be
  passed, and a lot below reserve cannot be sold -- it is passed
  as unsold or withdrawn before bidding starts;
* the buyer pays hammer plus buyer premium (a percentage frozen
  on the auction), settlement payments are a ledger capped at the
  total due, and lots still owing past the settlement window are
  flagged overdue;
* the auction closes only when every lot is terminal (sold,
  unsold or withdrawn), and cancels only before anything sells;
* the report carries sell-through, hammer and premium totals,
  collected versus outstanding, and the top lot.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.errors import (
    ConflictError,
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store
from caskly.values import (
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

AUCTION_STATUSES = ("draft", "open", "closed", "cancelled")
LOT_STATUSES = ("catalogued", "open", "sold", "unsold", "withdrawn")
TERMINAL_LOTS = ("sold", "unsold", "withdrawn")
PAYMENT_METHODS = ("cash", "card", "transfer")


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def get_auction(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM auctions WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no auction {ref!r}")
    return row


def _get_lot(store: Store, auction: sqlite3.Row, lot_number: int) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM auction_lots WHERE auction_id = ? AND lot_number = ?",
        (auction["id"], lot_number),
    )
    if row is None:
        raise NotFoundError(f"auction {auction['code']} has no lot {lot_number}")
    return row


def _high_bid(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT * FROM auction_bids WHERE lot_id = ?"
        " ORDER BY amount_cents DESC, id LIMIT 1",
        (lot_id,),
    )


def _premium_cents(auction: sqlite3.Row, hammer_cents: int) -> int:
    """Buyer premium, rounded half up to the cent."""
    bp = int(auction["buyer_premium_bp"])
    return (hammer_cents * bp + 5000) // 10000


def _paid_cents(store: Store, lot_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM auction_payments"
            " WHERE lot_id = ?",
            (lot_id,),
        )
        or 0
    )


def lot_view(
    store: Store, auction: sqlite3.Row, lot: sqlite3.Row, on: date
) -> dict[str, Any]:
    high = _high_bid(store, int(lot["id"]))
    bids = int(
        store.scalar("SELECT COUNT(*) FROM auction_bids WHERE lot_id = ?", (lot["id"],))
        or 0
    )
    hammer = lot["hammer_cents"]
    premium = _premium_cents(auction, int(hammer)) if hammer is not None else None
    total_due = (
        int(hammer) + premium if hammer is not None and premium is not None else None
    )
    paid = _paid_cents(store, int(lot["id"]))
    outstanding = total_due - paid if total_due is not None else None
    settlement = None
    overdue = False
    if lot["status"] == "sold" and outstanding is not None:
        if outstanding == 0:
            settlement = "settled"
        elif paid > 0:
            settlement = "part_paid"
        else:
            settlement = "unpaid"
        due_by = date.fromisoformat(str(lot["sold_on"])) + timedelta(
            days=int(auction["settlement_days"])
        )
        overdue = outstanding > 0 and on > due_by
    return {
        "lot_number": int(lot["lot_number"]),
        "wine": lot["wine"],
        "vintage": int(lot["vintage"]),
        "bottles": int(lot["bottles"]),
        "seller": lot["seller"],
        "status": lot["status"],
        "reserve": format_money(int(lot["reserve_cents"])),
        "reserve_cents": int(lot["reserve_cents"]),
        "estimate_low": (
            None
            if lot["estimate_low_cents"] is None
            else format_money(int(lot["estimate_low_cents"]))
        ),
        "estimate_high": (
            None
            if lot["estimate_high_cents"] is None
            else format_money(int(lot["estimate_high_cents"]))
        ),
        "bids": bids,
        "high_bid": (None if high is None else format_money(int(high["amount_cents"]))),
        "high_bid_cents": None if high is None else int(high["amount_cents"]),
        "high_bidder": None if high is None else high["bidder"],
        "reserve_met": (
            high is not None and int(high["amount_cents"]) >= int(lot["reserve_cents"])
        ),
        "hammer": None if hammer is None else format_money(int(hammer)),
        "hammer_cents": hammer,
        "buyer": lot["buyer"],
        "sold_on": lot["sold_on"],
        "buyer_premium": None if premium is None else format_money(premium),
        "total_due": None if total_due is None else format_money(total_due),
        "total_due_cents": total_due,
        "paid": format_money(paid),
        "paid_cents": paid,
        "outstanding": (None if outstanding is None else format_money(outstanding)),
        "outstanding_cents": outstanding,
        "settlement": settlement,
        "settlement_overdue": overdue,
    }


def auction_view(
    store: Store, auction: sqlite3.Row, on: date, *, with_lots: bool = False
) -> dict[str, Any]:
    lots = store.all(
        "SELECT * FROM auction_lots WHERE auction_id = ? ORDER BY lot_number",
        (auction["id"],),
    )
    views = [lot_view(store, auction, lot, on) for lot in lots]
    hammer_total = sum(int(v["hammer_cents"] or 0) for v in views)
    premium_total = sum(
        _premium_cents(auction, int(v["hammer_cents"]))
        for v in views
        if v["hammer_cents"] is not None
    )
    view: dict[str, Any] = {
        "id": int(auction["id"]),
        "code": auction["code"],
        "title": auction["title"],
        "held_on": auction["held_on"],
        "venue": auction["venue"],
        "status": auction["status"],
        "buyer_premium_percent": format_scaled(int(auction["buyer_premium_bp"]), 100),
        "min_increment": format_money(int(auction["min_increment_cents"])),
        "settlement_days": int(auction["settlement_days"]),
        "lots": len(views),
        "lots_sold": sum(1 for v in views if v["status"] == "sold"),
        "lots_unsold": sum(1 for v in views if v["status"] == "unsold"),
        "lots_withdrawn": sum(1 for v in views if v["status"] == "withdrawn"),
        "hammer_total": format_money(hammer_total),
        "hammer_total_cents": hammer_total,
        "premium_total": format_money(premium_total),
        "collected": format_money(sum(int(v["paid_cents"]) for v in views)),
        "outstanding": format_money(
            sum(int(v["outstanding_cents"] or 0) for v in views)
        ),
        "notes": auction["notes"],
    }
    if with_lots:
        view["lot_details"] = views
    return view


def _require_status(auction: sqlite3.Row, allowed: tuple[str, ...], what: str) -> None:
    if auction["status"] not in allowed:
        raise TransitionError(
            f"auction {auction['code']} is {auction['status']}; {what}"
            f" requires {' or '.join(allowed)}"
        )


def auction_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    title = require_text(args.title, "title")
    held = parse_date(args.held_on, "held-on")
    premium_bp = parse_scaled(
        args.buyer_premium_percent,
        "buyer-premium-percent",
        100,
        minimum=0,
        maximum=10000,
    )
    increment = parse_money(args.min_increment, "min-increment")
    if increment <= 0:
        raise ValidationError("min-increment must be positive")
    settlement = require_int(
        args.settlement_days, "settlement-days", minimum=0, maximum=365
    )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO auctions (code, title, held_on, venue,"
                " buyer_premium_bp, min_increment_cents, settlement_days,"
                " status, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?)",
                (
                    code,
                    title,
                    held.isoformat(),
                    optional_text(args.venue),
                    premium_bp,
                    increment,
                    settlement,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"auction {code!r} already exists"
            ) from exc
        auction = get_auction(store, code)
        store.audit(
            args.actor,
            "auction_add",
            "auctions",
            int(auction["id"]),
            {"code": code, "title": title},
        )
    return {"auction": auction_view(store, get_auction(store, code), held)}


def lot_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    wine = require_text(args.wine, "wine")
    vintage = require_int(args.vintage, "vintage", minimum=1900, maximum=2100)
    bottles = require_int(args.bottles, "bottles", minimum=1, maximum=100000)
    lot_number = require_int(args.lot, "lot", minimum=1, maximum=100000)
    reserve = parse_money(args.reserve, "reserve")
    if reserve < 0:
        raise ValidationError("reserve cannot be negative")
    low = parse_money(args.estimate_low, "estimate-low") if args.estimate_low else None
    high = (
        parse_money(args.estimate_high, "estimate-high") if args.estimate_high else None
    )
    for label, value in (("estimate-low", low), ("estimate-high", high)):
        if value is not None and value < 0:
            raise ValidationError(f"{label} cannot be negative")
    if low is not None and high is not None and low > high:
        raise ValidationError("estimate-low cannot exceed estimate-high")
    if high is not None and reserve > high:
        raise ValidationError(
            "reserve above the high estimate will not sell;"
            " lower the reserve or raise the estimate"
        )
    with store.write(args.actor):
        auction = get_auction(store, args.code)
        _require_status(auction, ("draft",), "adding lots")
        try:
            store.conn.execute(
                "INSERT INTO auction_lots (auction_id, lot_number, wine,"
                " vintage, bottles, seller, reserve_cents,"
                " estimate_low_cents, estimate_high_cents, status, notes,"
                " actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'catalogued', ?, ?, ?)",
                (
                    auction["id"],
                    lot_number,
                    wine,
                    vintage,
                    bottles,
                    optional_text(args.seller),
                    reserve,
                    low,
                    high,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"auction {auction['code']} already has lot {lot_number}",
            ) from exc
        store.audit(
            args.actor,
            "auction_lot_add",
            "auctions",
            int(auction["id"]),
            {"code": auction["code"], "lot": lot_number, "wine": wine},
        )
    auction = get_auction(store, args.code)
    lot = _get_lot(store, auction, lot_number)
    return {
        "auction": auction_view(store, auction, date.today()),
        "lot": lot_view(store, auction, lot, date.today()),
    }


def auction_open(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        auction = get_auction(store, args.code)
        _require_status(auction, ("draft",), "opening")
        live = int(
            store.scalar(
                "SELECT COUNT(*) FROM auction_lots WHERE auction_id = ?"
                " AND status = 'catalogued'",
                (auction["id"],),
            )
            or 0
        )
        if live == 0:
            raise TransitionError(
                f"auction {auction['code']} has no catalogued lots;"
                " catalogue at least one lot before opening"
            )
        store.conn.execute(
            "UPDATE auctions SET status = 'open' WHERE id = ?",
            (auction["id"],),
        )
        store.audit(
            args.actor,
            "auction_open",
            "auctions",
            int(auction["id"]),
            {"code": auction["code"], "lots": live},
        )
    return {"auction": auction_view(store, get_auction(store, args.code), date.today())}


def lot_withdraw(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        auction = get_auction(store, args.code)
        _require_status(auction, ("draft", "open"), "withdrawing a lot")
        lot = _get_lot(store, auction, args.lot)
        if lot["status"] in TERMINAL_LOTS:
            raise TransitionError(f"lot {args.lot} is already {lot['status']}")
        bids = int(
            store.scalar(
                "SELECT COUNT(*) FROM auction_bids WHERE lot_id = ?",
                (lot["id"],),
            )
            or 0
        )
        if bids:
            raise TransitionError(
                f"lot {args.lot} has {bids} bid(s); a lot under bid"
                " cannot be withdrawn"
            )
        store.conn.execute(
            "UPDATE auction_lots SET status = 'withdrawn' WHERE id = ?",
            (lot["id"],),
        )
        store.audit(
            args.actor,
            "auction_lot_withdraw",
            "auctions",
            int(auction["id"]),
            {"code": auction["code"], "lot": args.lot},
        )
    auction = get_auction(store, args.code)
    return {
        "lot": lot_view(
            store, auction, _get_lot(store, auction, args.lot), date.today()
        )
    }


def lot_bid(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    bidder = require_text(args.bidder, "bidder")
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    on = _on(args)
    with store.write(args.actor):
        auction = get_auction(store, args.code)
        _require_status(auction, ("open",), "bidding")
        lot = _get_lot(store, auction, args.lot)
        if lot["status"] not in ("catalogued", "open"):
            raise TransitionError(
                f"lot {args.lot} is {lot['status']}; bidding is closed"
            )
        high = _high_bid(store, int(lot["id"]))
        if high is not None:
            floor = int(high["amount_cents"]) + int(auction["min_increment_cents"])
            if amount < floor:
                raise ConflictError(
                    f"bid {format_money(amount)} does not beat the high"
                    f" bid {format_money(int(high['amount_cents']))} by"
                    f" the {format_money(int(auction['min_increment_cents']))}"
                    f" minimum increment; bid at least"
                    f" {format_money(floor)}"
                )
        store.conn.execute(
            "INSERT INTO auction_bids (lot_id, bidder, amount_cents,"
            " bid_on, actor, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (lot["id"], bidder, amount, on.isoformat(), args.actor, now_iso()),
        )
        store.conn.execute(
            "UPDATE auction_lots SET status = 'open' WHERE id = ?",
            (lot["id"],),
        )
        store.audit(
            args.actor,
            "auction_bid",
            "auctions",
            int(auction["id"]),
            {
                "code": auction["code"],
                "lot": args.lot,
                "bidder": bidder,
                "amount_cents": amount,
            },
        )
    auction = get_auction(store, args.code)
    return {"lot": lot_view(store, auction, _get_lot(store, auction, args.lot), on)}


def lot_hammer(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        auction = get_auction(store, args.code)
        _require_status(auction, ("open",), "hammering a lot")
        lot = _get_lot(store, auction, args.lot)
        if lot["status"] != "open":
            raise TransitionError(
                f"lot {args.lot} is {lot['status']}; only a lot under" " bid can hammer"
            )
        high = _high_bid(store, int(lot["id"]))
        if high is None:  # pragma: no cover - open implies a bid
            raise TransitionError(f"lot {args.lot} has no bids")
        if int(high["amount_cents"]) < int(lot["reserve_cents"]):
            raise TransitionError(
                f"high bid {format_money(int(high['amount_cents']))} is"
                f" below the {format_money(int(lot['reserve_cents']))}"
                " reserve; the lot cannot sell -- pass it as unsold"
            )
        store.conn.execute(
            "UPDATE auction_lots SET status = 'sold', hammer_cents = ?,"
            " buyer = ?, sold_on = ? WHERE id = ?",
            (high["amount_cents"], high["bidder"], on.isoformat(), lot["id"]),
        )
        store.audit(
            args.actor,
            "auction_hammer",
            "auctions",
            int(auction["id"]),
            {
                "code": auction["code"],
                "lot": args.lot,
                "buyer": high["bidder"],
                "hammer_cents": int(high["amount_cents"]),
            },
        )
    auction = get_auction(store, args.code)
    return {"lot": lot_view(store, auction, _get_lot(store, auction, args.lot), on)}


def lot_pass(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        auction = get_auction(store, args.code)
        _require_status(auction, ("open",), "passing a lot")
        lot = _get_lot(store, auction, args.lot)
        if lot["status"] not in ("catalogued", "open"):
            raise TransitionError(f"lot {args.lot} is already {lot['status']}")
        high = _high_bid(store, int(lot["id"]))
        if high is not None and int(high["amount_cents"]) >= int(lot["reserve_cents"]):
            raise TransitionError(
                f"lot {args.lot} has met its reserve at"
                f" {format_money(int(high['amount_cents']))}; hammer it"
                " rather than passing"
            )
        store.conn.execute(
            "UPDATE auction_lots SET status = 'unsold' WHERE id = ?",
            (lot["id"],),
        )
        store.audit(
            args.actor,
            "auction_pass",
            "auctions",
            int(auction["id"]),
            {"code": auction["code"], "lot": args.lot},
        )
    auction = get_auction(store, args.code)
    return {"lot": lot_view(store, auction, _get_lot(store, auction, args.lot), on)}


def lot_pay(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    method = require_choice(args.method, "method", PAYMENT_METHODS)
    on = _on(args)
    with store.write(args.actor):
        auction = get_auction(store, args.code)
        lot = _get_lot(store, auction, args.lot)
        if lot["status"] != "sold":
            raise TransitionError(
                f"lot {args.lot} is {lot['status']}; only a sold lot"
                " takes settlement payments"
            )
        if on < date.fromisoformat(str(lot["sold_on"])):
            raise ValidationError("payment date is before the sale date")
        view = lot_view(store, auction, lot, on)
        outstanding = int(view["outstanding_cents"] or 0)
        if amount > outstanding:
            raise InsufficientError(
                f"payment {format_money(amount)} exceeds the"
                f" {format_money(outstanding)} outstanding on lot"
                f" {args.lot} (hammer plus buyer premium, less paid)"
            )
        store.conn.execute(
            "INSERT INTO auction_payments (lot_id, amount_cents, method,"
            " paid_on, actor, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (lot["id"], amount, method, on.isoformat(), args.actor, now_iso()),
        )
        store.audit(
            args.actor,
            "auction_pay",
            "auctions",
            int(auction["id"]),
            {
                "code": auction["code"],
                "lot": args.lot,
                "amount_cents": amount,
                "method": method,
            },
        )
    auction = get_auction(store, args.code)
    return {"lot": lot_view(store, auction, _get_lot(store, auction, args.lot), on)}


def auction_close(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        auction = get_auction(store, args.code)
        _require_status(auction, ("open",), "closing")
        pending = int(
            store.scalar(
                "SELECT COUNT(*) FROM auction_lots WHERE auction_id = ?"
                " AND status IN ('catalogued', 'open')",
                (auction["id"],),
            )
            or 0
        )
        if pending:
            raise TransitionError(
                f"auction {auction['code']} still has {pending} lot(s)"
                " neither sold, unsold nor withdrawn; finish the"
                " rostrum before closing"
            )
        store.conn.execute(
            "UPDATE auctions SET status = 'closed' WHERE id = ?",
            (auction["id"],),
        )
        store.audit(
            args.actor,
            "auction_close",
            "auctions",
            int(auction["id"]),
            {"code": auction["code"]},
        )
    return {
        "auction": auction_view(
            store, get_auction(store, args.code), date.today(), with_lots=True
        )
    }


def auction_cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        auction = get_auction(store, args.code)
        _require_status(auction, ("draft", "open"), "cancelling")
        sold = int(
            store.scalar(
                "SELECT COUNT(*) FROM auction_lots WHERE auction_id = ?"
                " AND status = 'sold'",
                (auction["id"],),
            )
            or 0
        )
        if sold:
            raise TransitionError(
                f"auction {auction['code']} has {sold} sold lot(s);"
                " it cannot be cancelled -- close it instead"
            )
        store.conn.execute(
            "UPDATE auctions SET status = 'cancelled' WHERE id = ?",
            (auction["id"],),
        )
        store.audit(
            args.actor,
            "auction_cancel",
            "auctions",
            int(auction["id"]),
            {"code": auction["code"]},
        )
    return {"auction": auction_view(store, get_auction(store, args.code), date.today())}


def auction_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    auction = get_auction(store, args.code)
    return {"auction": auction_view(store, auction, on, with_lots=True)}


def lot_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    auction = get_auction(store, args.code)
    lot = _get_lot(store, auction, args.lot)
    bids = [
        {
            "bidder": r["bidder"],
            "amount": format_money(int(r["amount_cents"])),
            "amount_cents": int(r["amount_cents"]),
            "bid_on": r["bid_on"],
        }
        for r in store.all(
            "SELECT * FROM auction_bids WHERE lot_id = ? ORDER BY id",
            (lot["id"],),
        )
    ]
    payments = [
        {
            "amount": format_money(int(r["amount_cents"])),
            "amount_cents": int(r["amount_cents"]),
            "method": r["method"],
            "paid_on": r["paid_on"],
        }
        for r in store.all(
            "SELECT * FROM auction_payments WHERE lot_id = ? ORDER BY id",
            (lot["id"],),
        )
    ]
    return {
        "auction": auction["code"],
        "lot": lot_view(store, auction, lot, on),
        "bids": bids,
        "payments": payments,
    }


def auction_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    sql = "SELECT * FROM auctions WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", AUCTION_STATUSES))
    rows = store.all(sql + " ORDER BY held_on, code", tuple(params))
    views = [auction_view(store, row, on) for row in rows]
    return {"auctions": views, "count": len(views)}


def auction_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    rows = store.all("SELECT * FROM auctions ORDER BY held_on, code")
    views = [auction_view(store, row, on) for row in rows]
    lots_offered = sum(int(v["lots"]) - int(v["lots_withdrawn"]) for v in views)
    lots_sold = sum(int(v["lots_sold"]) for v in views)
    hammer_total = sum(int(v["hammer_total_cents"]) for v in views)
    overdue: list[dict[str, Any]] = []
    for row in rows:
        for lot in store.all(
            "SELECT * FROM auction_lots WHERE auction_id = ?"
            " AND status = 'sold' ORDER BY lot_number",
            (row["id"],),
        ):
            view = lot_view(store, row, lot, on)
            if view["settlement_overdue"]:
                overdue.append(
                    {
                        "auction": row["code"],
                        "lot_number": view["lot_number"],
                        "buyer": view["buyer"],
                        "outstanding": view["outstanding"],
                        "sold_on": view["sold_on"],
                    }
                )
    top = store.one(
        "SELECT a.code AS auction, l.lot_number, l.wine, l.vintage,"
        " l.hammer_cents, l.buyer FROM auction_lots l"
        " JOIN auctions a ON a.id = l.auction_id"
        " WHERE l.status = 'sold' ORDER BY l.hammer_cents DESC LIMIT 1"
    )
    collected = int(
        store.scalar("SELECT COALESCE(SUM(amount_cents), 0) FROM auction_payments") or 0
    )
    premium_total = sum(
        _premium_cents(row, int(lot["hammer_cents"]))
        for row in rows
        for lot in store.all(
            "SELECT * FROM auction_lots WHERE auction_id = ?" " AND status = 'sold'",
            (row["id"],),
        )
    )
    return {
        "as_of": on.isoformat(),
        "auctions": len(views),
        "lots_offered": lots_offered,
        "lots_sold": lots_sold,
        "sell_through_percent": percent(lots_sold, lots_offered),
        "hammer_total": format_money(hammer_total),
        "premium_total": format_money(premium_total),
        "collected_total": format_money(collected),
        "outstanding_total": format_money(hammer_total + premium_total - collected),
        "average_hammer": (
            format_money(hammer_total // lots_sold) if lots_sold else None
        ),
        "settlement_overdue": overdue,
        "top_lot": (
            {
                "auction": top["auction"],
                "lot_number": int(top["lot_number"]),
                "wine": top["wine"],
                "vintage": int(top["vintage"]),
                "hammer": format_money(int(top["hammer_cents"])),
                "buyer": top["buyer"],
            }
            if top is not None
            else None
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    auction = sub.add_parser(
        "auction", help="wine auctions, lots, bidding and settlement"
    ).add_subparsers(dest="auction_command", required=True)

    p = auction.add_parser("add", help="create a draft auction")
    p.add_argument("code")
    p.add_argument("--title", required=True)
    p.add_argument("--held-on", required=True)
    p.add_argument("--venue")
    p.add_argument("--buyer-premium-percent", default="15")
    p.add_argument("--min-increment", default="5")
    p.add_argument("--settlement-days", type=int, default=14)
    p.add_argument("--notes")
    p.set_defaults(handler=auction_add)

    p = auction.add_parser("lot-add", help="catalogue a lot (draft only)")
    p.add_argument("code")
    p.add_argument("--lot", type=int, required=True)
    p.add_argument("--wine", required=True)
    p.add_argument("--vintage", type=int, required=True)
    p.add_argument("--bottles", type=int, default=12)
    p.add_argument("--reserve", required=True)
    p.add_argument("--estimate-low")
    p.add_argument("--estimate-high")
    p.add_argument("--seller")
    p.add_argument("--notes")
    p.set_defaults(handler=lot_add)

    p = auction.add_parser("open", help="open bidding")
    p.add_argument("code")
    p.set_defaults(handler=auction_open)

    p = auction.add_parser("lot-withdraw", help="withdraw an unbid lot")
    p.add_argument("code")
    p.add_argument("--lot", type=int, required=True)
    p.set_defaults(handler=lot_withdraw)

    p = auction.add_parser("bid", help="place a bid on a lot")
    p.add_argument("code")
    p.add_argument("--lot", type=int, required=True)
    p.add_argument("--bidder", required=True)
    p.add_argument("--amount", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=lot_bid)

    p = auction.add_parser("hammer", help="sell a lot at its high bid")
    p.add_argument("code")
    p.add_argument("--lot", type=int, required=True)
    p.add_argument("--on")
    p.set_defaults(handler=lot_hammer)

    p = auction.add_parser("pass", help="pass a lot as unsold")
    p.add_argument("code")
    p.add_argument("--lot", type=int, required=True)
    p.add_argument("--on")
    p.set_defaults(handler=lot_pass)

    p = auction.add_parser("pay", help="settle a sold lot")
    p.add_argument("code")
    p.add_argument("--lot", type=int, required=True)
    p.add_argument("--amount", required=True)
    p.add_argument("--method", default="transfer", choices=PAYMENT_METHODS)
    p.add_argument("--on")
    p.set_defaults(handler=lot_pay)

    p = auction.add_parser("close", help="close a finished auction")
    p.add_argument("code")
    p.set_defaults(handler=auction_close)

    p = auction.add_parser("cancel", help="cancel before anything sells")
    p.add_argument("code")
    p.set_defaults(handler=auction_cancel)

    p = auction.add_parser("show", help="show an auction with its lots")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=auction_show)

    p = auction.add_parser("lot-show", help="show a lot, bids and payments")
    p.add_argument("code")
    p.add_argument("--lot", type=int, required=True)
    p.add_argument("--on")
    p.set_defaults(handler=lot_show)

    p = auction.add_parser("list", help="list auctions")
    p.add_argument("--status")
    p.add_argument("--on")
    p.set_defaults(handler=auction_list)

    p = auction.add_parser("report", help="sell-through and settlement")
    p.add_argument("--on")
    p.set_defaults(handler=auction_report)
