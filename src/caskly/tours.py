"""Cellar-door tours, events and visitor bookings.

The visitor programme sells seats, not wine: a tour product with a
capacity and a ticket price, sessions scheduled against it, and
bookings that hold places for a party. The rules that matter are
the ones a booking desk argues about:

* a session can never be oversold -- confirmed and held places
  together are capped at the session capacity, and a waitlisted
  booking is promoted in order when places free up;
* money is tracked per booking: deposit due at booking, balance
  before the session, refunds on cancellation scaled by how much
  notice was given, and no refund at all for a no-show;
* a session cannot run below its minimum party without an
  explicit override, and cancelling a session refunds everyone in
  full whatever the notice;
* check-in is per booking on the day, and the report separates
  gross takings, refunds and net, with occupancy and no-show
  rates, so the programme is judged on numbers.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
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

PRODUCT_KINDS = ("tour", "tasting", "masterclass", "dinner", "private_event")
SESSION_STATUSES = ("scheduled", "confirmed", "completed", "cancelled")
BOOKING_STATUSES = (
    "held",
    "confirmed",
    "waitlisted",
    "checked_in",
    "no_show",
    "cancelled",
)
LIVE_BOOKING_STATUSES = ("held", "confirmed", "checked_in")
# Cancellation refund ladder, by whole days of notice before the
# session date: (minimum days, percent of payments refunded).
REFUND_LADDER = ((14, 100), (7, 50), (2, 25), (0, 0))


def get_product(store: Store, ref: str) -> sqlite3.Row:
    row = store.one("SELECT * FROM tour_products WHERE code = ? COLLATE NOCASE", (ref,))
    if row is None:
        raise NotFoundError(f"tour product {ref!r} not found")
    return row


def get_session(store: Store, code: str) -> sqlite3.Row:
    row = store.one(
        "SELECT s.*, p.code AS product_code, p.name AS product_name,"
        " p.kind AS product_kind, p.capacity AS capacity,"
        " p.min_party AS min_party, p.price_cents AS price_cents,"
        " p.deposit_percent AS deposit_percent"
        " FROM tour_sessions s"
        " JOIN tour_products p ON p.id = s.product_id"
        " WHERE s.code = ? COLLATE NOCASE",
        (code,),
    )
    if row is None:
        raise NotFoundError(f"tour session {code!r} not found")
    return row


def _get_booking(store: Store, booking_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT b.*, s.code AS session_code, s.session_date AS session_date,"
        " s.status AS session_status, p.code AS product_code,"
        " p.price_cents AS price_cents, p.deposit_percent AS deposit_percent"
        " FROM tour_bookings b"
        " JOIN tour_sessions s ON s.id = b.session_id"
        " JOIN tour_products p ON p.id = s.product_id"
        " WHERE b.id = ?",
        (booking_id,),
    )
    if row is None:
        raise NotFoundError(f"tour booking {booking_id} not found")
    return row


def _places_taken(store: Store, session_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(party_size), 0) FROM tour_bookings"
            " WHERE session_id = ? AND status IN ('held', 'confirmed',"
            " 'checked_in')",
            (session_id,),
        )
    )


def _paid_cents(store: Store, booking_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM tour_payments"
            " WHERE booking_id = ?",
            (booking_id,),
        )
    )


def _refunded_cents(store: Store, booking_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(-amount_cents), 0) FROM tour_payments"
            " WHERE booking_id = ? AND amount_cents < 0",
            (booking_id,),
        )
    )


def _total_due(row: sqlite3.Row) -> int:
    return int(row["price_cents"]) * int(row["party_size"])


def _deposit_due(row: sqlite3.Row) -> int:
    # Round half-up to the cent.
    return (_total_due(row) * int(row["deposit_percent"]) + 50) // 100


def booking_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    paid = _paid_cents(store, int(row["id"]))
    refunded = _refunded_cents(store, int(row["id"]))
    total = _total_due(row)
    deposit = _deposit_due(row)
    net_paid = paid - refunded
    return {
        "id": int(row["id"]),
        "session": row["session_code"],
        "product": row["product_code"],
        "session_date": row["session_date"],
        "guest_name": row["guest_name"],
        "contact": row["contact"],
        "party_size": int(row["party_size"]),
        "status": row["status"],
        "total_due": format_money(total),
        "deposit_due": format_money(deposit),
        "paid": format_money(paid),
        "refunded": format_money(refunded),
        "balance_due": format_money(max(0, total - net_paid)),
        "deposit_met": net_paid >= deposit,
        "paid_in_full": net_paid >= total,
        "booked_on": row["booked_on"],
        "cancelled_on": row["cancelled_on"],
        "notes": row["notes"],
    }


def session_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    taken = _places_taken(store, int(row["id"]))
    capacity = int(row["capacity"])
    waitlisted = int(
        store.scalar(
            "SELECT COALESCE(SUM(party_size), 0) FROM tour_bookings"
            " WHERE session_id = ? AND status = 'waitlisted'",
            (row["id"],),
        )
    )
    checked_in = int(
        store.scalar(
            "SELECT COALESCE(SUM(party_size), 0) FROM tour_bookings"
            " WHERE session_id = ? AND status = 'checked_in'",
            (row["id"],),
        )
    )
    return {
        "code": row["code"],
        "product": row["product_code"],
        "product_name": row["product_name"],
        "kind": row["product_kind"],
        "session_date": row["session_date"],
        "start_time": row["start_time"],
        "guide": row["guide"],
        "status": row["status"],
        "capacity": capacity,
        "min_party": int(row["min_party"]),
        "price_per_guest": format_money(int(row["price_cents"])),
        "places_taken": taken,
        "places_left": capacity - taken,
        "waitlisted_places": waitlisted,
        "checked_in": checked_in,
        "occupancy_percent": percent(taken, capacity),
        "viable": taken >= int(row["min_party"]),
        "notes": row["notes"],
    }


def product_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    sessions = int(
        store.scalar(
            "SELECT COUNT(*) FROM tour_sessions WHERE product_id = ?",
            (row["id"],),
        )
    )
    return {
        "code": row["code"],
        "name": row["name"],
        "kind": row["kind"],
        "capacity": int(row["capacity"]),
        "min_party": int(row["min_party"]),
        "duration_minutes": int(row["duration_minutes"]),
        "price_per_guest": format_money(int(row["price_cents"])),
        "deposit_percent": int(row["deposit_percent"]),
        "active": bool(row["active"]),
        "sessions": sessions,
        "notes": row["notes"],
    }


def _audit(
    store: Store, actor: str, action: str, entity: str, row_id: int, **d: Any
) -> None:
    store.audit(actor, f"tours.{action}", entity, row_id, d)


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def _promote_waitlist(store: Store, session: sqlite3.Row, actor: str) -> int:
    """Promote waitlisted bookings in order while places allow."""
    promoted = 0
    while True:
        taken = _places_taken(store, int(session["id"]))
        left = int(session["capacity"]) - taken
        if left <= 0:
            return promoted
        nxt = store.one(
            "SELECT * FROM tour_bookings WHERE session_id = ?"
            " AND status = 'waitlisted' ORDER BY id LIMIT 1",
            (session["id"],),
        )
        if nxt is None or int(nxt["party_size"]) > left:
            return promoted
        store.conn.execute(
            "UPDATE tour_bookings SET status = 'held' WHERE id = ?",
            (nxt["id"],),
        )
        _audit(
            store,
            actor,
            "waitlist_promote",
            "tour_bookings",
            int(nxt["id"]),
            session=session["code"],
            party_size=int(nxt["party_size"]),
        )
        promoted += 1


def product_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    kind = require_choice(args.kind, "kind", PRODUCT_KINDS)
    capacity = require_int(args.capacity, "capacity", minimum=1, maximum=10000)
    min_party = require_int(args.min_party, "min-party", minimum=1)
    if min_party > capacity:
        raise ValidationError(
            "min-party cannot exceed capacity; the session could" " never be viable"
        )
    duration = require_int(
        args.duration_minutes, "duration-minutes", minimum=5, maximum=1440
    )
    price = parse_money(args.price, "price")
    if price < 0:
        raise ValidationError("price cannot be negative")
    deposit = require_int(
        args.deposit_percent, "deposit-percent", minimum=0, maximum=100
    )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO tour_products (code, name, kind, capacity,"
                " min_party, duration_minutes, price_cents,"
                " deposit_percent, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    kind,
                    capacity,
                    min_party,
                    duration,
                    price,
                    deposit,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"tour product {code!r} already exists"
            ) from exc
        product = get_product(store, code)
        _audit(
            store,
            args.actor,
            "product_add",
            "tour_products",
            int(product["id"]),
            code=code,
            kind=kind,
        )
    return {"product": product_view(store, get_product(store, code))}


def product_retire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        product = get_product(store, args.code)
        if not product["active"]:
            raise TransitionError(f"product {product['code']} is already retired")
        future = int(
            store.scalar(
                "SELECT COUNT(*) FROM tour_sessions WHERE product_id = ?"
                " AND status IN ('scheduled', 'confirmed')"
                " AND session_date >= ?",
                (product["id"], date.today().isoformat()),
            )
        )
        if future:
            raise TransitionError(
                f"product {product['code']} still has {future} upcoming"
                " session(s); cancel or complete them before retiring"
            )
        store.conn.execute(
            "UPDATE tour_products SET active = 0 WHERE id = ?", (product["id"],)
        )
        _audit(
            store,
            args.actor,
            "product_retire",
            "tour_products",
            int(product["id"]),
            code=product["code"],
        )
    return {"product": product_view(store, get_product(store, args.code))}


def product_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM tour_products WHERE 1 = 1"
    params: list[Any] = []
    if args.kind:
        sql += " AND kind = ?"
        params.append(require_choice(args.kind, "kind", PRODUCT_KINDS))
    if args.active_only:
        sql += " AND active = 1"
    rows = store.all(sql + " ORDER BY code", tuple(params))
    views = [product_view(store, row) for row in rows]
    return {"products": views, "count": len(views)}


def session_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    session_date = parse_date(args.date, "date")
    start_time = require_text(args.start_time, "start-time", max_len=10)
    parts = start_time.split(":")
    if (
        len(parts) != 2
        or not all(part.isdigit() for part in parts)
        or not (0 <= int(parts[0]) <= 23 and 0 <= int(parts[1]) <= 59)
    ):
        raise ValidationError("start-time must be HH:MM (24-hour)")
    guide = optional_text(args.guide, max_len=200)
    with store.write(args.actor):
        product = get_product(store, args.product)
        if not product["active"]:
            raise TransitionError(
                f"product {product['code']} is retired; no new sessions"
            )
        clash = store.one(
            "SELECT code FROM tour_sessions WHERE product_id = ?"
            " AND session_date = ? AND start_time = ?"
            " AND status != 'cancelled'",
            (product["id"], session_date.isoformat(), start_time),
        )
        if clash is not None:
            raise ValidationError(
                f"session {clash['code']} already runs {product['code']}"
                f" on {session_date.isoformat()} at {start_time}"
            )
        try:
            store.conn.execute(
                "INSERT INTO tour_sessions (code, product_id,"
                " session_date, start_time, guide, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    product["id"],
                    session_date.isoformat(),
                    start_time,
                    guide,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"tour session {code!r} already exists"
            ) from exc
        session = get_session(store, code)
        _audit(
            store,
            args.actor,
            "session_add",
            "tour_sessions",
            int(session["id"]),
            code=code,
            product=product["code"],
        )
    return {"session": session_view(store, get_session(store, code))}


def session_confirm(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        session = get_session(store, args.code)
        if session["status"] != "scheduled":
            raise TransitionError(
                f"session {session['code']} is {session['status']};"
                " only a scheduled session can be confirmed to run"
            )
        taken = _places_taken(store, int(session["id"]))
        if taken < int(session["min_party"]) and not args.override:
            raise TransitionError(
                f"session {session['code']} has {taken} place(s) taken,"
                f" below the minimum party of {session['min_party']};"
                " wait for more bookings, cancel it, or pass"
                " --override to run it anyway"
            )
        store.conn.execute(
            "UPDATE tour_sessions SET status = 'confirmed' WHERE id = ?",
            (session["id"],),
        )
        _audit(
            store,
            args.actor,
            "session_confirm",
            "tour_sessions",
            int(session["id"]),
            code=session["code"],
            places=taken,
            override=bool(args.override),
        )
    return {"session": session_view(store, get_session(store, args.code))}


def session_cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reason = require_text(args.reason, "reason")
    on = _on(args)
    refunded_total = 0
    with store.write(args.actor):
        session = get_session(store, args.code)
        if session["status"] in ("completed", "cancelled"):
            raise TransitionError(
                f"session {session['code']} is already {session['status']}"
            )
        bookings = store.all(
            "SELECT * FROM tour_bookings WHERE session_id = ?"
            " AND status IN ('held', 'confirmed', 'waitlisted')",
            (session["id"],),
        )
        for booking in bookings:
            net = _paid_cents(store, int(booking["id"])) - _refunded_cents(
                store, int(booking["id"])
            )
            if net > 0:
                store.conn.execute(
                    "INSERT INTO tour_payments (booking_id, amount_cents,"
                    " kind, paid_on, actor, created_at)"
                    " VALUES (?, ?, 'refund', ?, ?, ?)",
                    (booking["id"], -net, on.isoformat(), args.actor, now_iso()),
                )
                refunded_total += net
            store.conn.execute(
                "UPDATE tour_bookings SET status = 'cancelled',"
                " cancelled_on = ? WHERE id = ?",
                (on.isoformat(), booking["id"]),
            )
        store.conn.execute(
            "UPDATE tour_sessions SET status = 'cancelled', notes = ?" " WHERE id = ?",
            (reason, session["id"]),
        )
        _audit(
            store,
            args.actor,
            "session_cancel",
            "tour_sessions",
            int(session["id"]),
            code=session["code"],
            refunded=format_money(refunded_total),
        )
    return {
        "session": session_view(store, get_session(store, args.code)),
        "refunded": format_money(refunded_total),
    }


def session_complete(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    no_shows = 0
    with store.write(args.actor):
        session = get_session(store, args.code)
        if session["status"] not in ("scheduled", "confirmed"):
            raise TransitionError(
                f"session {session['code']} is {session['status']};"
                " it cannot be completed"
            )
        if on < date.fromisoformat(session["session_date"]):
            raise ValidationError(
                "a session cannot be completed before its date"
                f" {session['session_date']}"
            )
        # Anyone still merely held or confirmed never showed up.
        rows = store.all(
            "SELECT id, party_size FROM tour_bookings WHERE session_id = ?"
            " AND status IN ('held', 'confirmed')",
            (session["id"],),
        )
        for row in rows:
            no_shows += int(row["party_size"])
            store.conn.execute(
                "UPDATE tour_bookings SET status = 'no_show' WHERE id = ?",
                (row["id"],),
            )
        store.conn.execute(
            "UPDATE tour_bookings SET status = 'cancelled',"
            " cancelled_on = ? WHERE session_id = ?"
            " AND status = 'waitlisted'",
            (on.isoformat(), session["id"]),
        )
        store.conn.execute(
            "UPDATE tour_sessions SET status = 'completed' WHERE id = ?",
            (session["id"],),
        )
        _audit(
            store,
            args.actor,
            "session_complete",
            "tour_sessions",
            int(session["id"]),
            code=session["code"],
            no_show_places=no_shows,
        )
    return {
        "session": session_view(store, get_session(store, args.code)),
        "no_show_places": no_shows,
    }


def session_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    session = get_session(store, args.code)
    bookings = [
        booking_view(store, _get_booking(store, int(row["id"])))
        for row in store.all(
            "SELECT id FROM tour_bookings WHERE session_id = ? ORDER BY id",
            (session["id"],),
        )
    ]
    return {"session": session_view(store, session), "bookings": bookings}


def session_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT s.*, p.code AS product_code, p.name AS product_name,"
        " p.kind AS product_kind, p.capacity AS capacity,"
        " p.min_party AS min_party, p.price_cents AS price_cents,"
        " p.deposit_percent AS deposit_percent"
        " FROM tour_sessions s JOIN tour_products p ON p.id = s.product_id"
        " WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.product:
        sql += " AND s.product_id = ?"
        params.append(get_product(store, args.product)["id"])
    if args.status:
        sql += " AND s.status = ?"
        params.append(require_choice(args.status, "status", SESSION_STATUSES))
    if args.from_date:
        sql += " AND s.session_date >= ?"
        params.append(parse_date(args.from_date, "from").isoformat())
    if args.to_date:
        sql += " AND s.session_date <= ?"
        params.append(parse_date(args.to_date, "to").isoformat())
    rows = store.all(
        sql + " ORDER BY s.session_date, s.start_time, s.code", tuple(params)
    )
    views = [session_view(store, row) for row in rows]
    return {"sessions": views, "count": len(views)}


def booking_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    guest = require_text(args.guest_name, "guest-name")
    contact = require_text(args.contact, "contact", max_len=200)
    party = require_int(args.party_size, "party-size", minimum=1, maximum=10000)
    on = _on(args)
    with store.write(args.actor):
        session = get_session(store, args.session)
        if session["status"] not in ("scheduled", "confirmed"):
            raise TransitionError(
                f"session {session['code']} is {session['status']};"
                " it takes no bookings"
            )
        if on > date.fromisoformat(session["session_date"]):
            raise ValidationError(
                "booking date is after the session date" f" {session['session_date']}"
            )
        if party > int(session["capacity"]):
            raise ValidationError(
                f"party of {party} can never fit a capacity of"
                f" {session['capacity']}; book a private event instead"
            )
        taken = _places_taken(store, int(session["id"]))
        fits = taken + party <= int(session["capacity"])
        if not fits and not args.waitlist:
            raise InsufficientError(
                f"session {session['code']} has"
                f" {int(session['capacity']) - taken} place(s) left;"
                f" a party of {party} does not fit (pass --waitlist"
                " to queue)"
            )
        status = "held" if fits else "waitlisted"
        cursor = store.conn.execute(
            "INSERT INTO tour_bookings (session_id, guest_name, contact,"
            " party_size, status, booked_on, notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session["id"],
                guest,
                contact,
                party,
                status,
                on.isoformat(),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        booking_id = int(cursor.lastrowid or 0)
        _audit(
            store,
            args.actor,
            "booking_add",
            "tour_bookings",
            booking_id,
            session=session["code"],
            party_size=party,
            status=status,
        )
    return {"booking": booking_view(store, _get_booking(store, booking_id))}


def booking_pay(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("payment amount must be positive")
    on = _on(args)
    with store.write(args.actor):
        booking = _get_booking(store, args.booking_id)
        if booking["status"] in ("cancelled", "no_show"):
            raise TransitionError(
                f"booking {args.booking_id} is {booking['status']};"
                " it takes no payments"
            )
        if booking["status"] == "waitlisted":
            raise TransitionError(
                "a waitlisted booking takes no money until places"
                " are confirmed for it"
            )
        net = _paid_cents(store, args.booking_id) - _refunded_cents(
            store, args.booking_id
        )
        total = _total_due(booking)
        if net + amount > total:
            raise ValidationError(
                f"payment of {format_money(amount)} would exceed the"
                f" {format_money(total)} due"
                f" ({format_money(net)} already paid)"
            )
        store.conn.execute(
            "INSERT INTO tour_payments (booking_id, amount_cents, kind,"
            " paid_on, actor, created_at) VALUES (?, ?, 'payment', ?, ?, ?)",
            (args.booking_id, amount, on.isoformat(), args.actor, now_iso()),
        )
        # Meeting the deposit confirms a held booking.
        if booking["status"] == "held" and net + amount >= _deposit_due(booking):
            store.conn.execute(
                "UPDATE tour_bookings SET status = 'confirmed' WHERE id = ?",
                (args.booking_id,),
            )
        _audit(
            store,
            args.actor,
            "booking_pay",
            "tour_bookings",
            args.booking_id,
            amount=format_money(amount),
        )
    return {"booking": booking_view(store, _get_booking(store, args.booking_id))}


def _refund_percent(notice_days: int) -> int:
    for minimum, percent_refund in REFUND_LADDER:
        if notice_days >= minimum:
            return percent_refund
    return 0  # pragma: no cover - ladder ends at 0 days


def booking_cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        booking = _get_booking(store, args.booking_id)
        if booking["status"] not in ("held", "confirmed", "waitlisted"):
            raise TransitionError(
                f"booking {args.booking_id} is {booking['status']};"
                " it cannot be cancelled"
            )
        session = get_session(store, str(booking["session_code"]))
        notice = (date.fromisoformat(session["session_date"]) - on).days
        net = _paid_cents(store, args.booking_id) - _refunded_cents(
            store, args.booking_id
        )
        refund_percent = _refund_percent(max(0, notice))
        refund = net * refund_percent // 100
        if refund > 0:
            store.conn.execute(
                "INSERT INTO tour_payments (booking_id, amount_cents,"
                " kind, paid_on, actor, created_at)"
                " VALUES (?, ?, 'refund', ?, ?, ?)",
                (args.booking_id, -refund, on.isoformat(), args.actor, now_iso()),
            )
        store.conn.execute(
            "UPDATE tour_bookings SET status = 'cancelled',"
            " cancelled_on = ? WHERE id = ?",
            (on.isoformat(), args.booking_id),
        )
        promoted = _promote_waitlist(store, session, args.actor)
        _audit(
            store,
            args.actor,
            "booking_cancel",
            "tour_bookings",
            args.booking_id,
            refund=format_money(refund),
            refund_percent=refund_percent,
            promoted=promoted,
        )
    return {
        "booking": booking_view(store, _get_booking(store, args.booking_id)),
        "refund": format_money(refund),
        "refund_percent": refund_percent,
        "notice_days": notice,
        "waitlist_promoted": promoted,
    }


def booking_check_in(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        booking = _get_booking(store, args.booking_id)
        if booking["status"] not in ("held", "confirmed"):
            raise TransitionError(
                f"booking {args.booking_id} is {booking['status']};"
                " only a held or confirmed booking can check in"
            )
        if on != date.fromisoformat(booking["session_date"]):
            raise ValidationError(
                "check-in happens on the session date"
                f" {booking['session_date']}, not {on.isoformat()}"
            )
        net = _paid_cents(store, args.booking_id) - _refunded_cents(
            store, args.booking_id
        )
        if net < _total_due(booking) and not args.pay_at_door:
            raise TransitionError(
                f"booking {args.booking_id} still owes"
                f" {format_money(_total_due(booking) - net)}; settle"
                " it or pass --pay-at-door to record payment now"
            )
        if net < _total_due(booking):
            store.conn.execute(
                "INSERT INTO tour_payments (booking_id, amount_cents,"
                " kind, paid_on, actor, created_at)"
                " VALUES (?, ?, 'payment', ?, ?, ?)",
                (
                    args.booking_id,
                    _total_due(booking) - net,
                    on.isoformat(),
                    args.actor,
                    now_iso(),
                ),
            )
        store.conn.execute(
            "UPDATE tour_bookings SET status = 'checked_in' WHERE id = ?",
            (args.booking_id,),
        )
        _audit(
            store,
            args.actor,
            "check_in",
            "tour_bookings",
            args.booking_id,
            party_size=int(booking["party_size"]),
        )
    return {"booking": booking_view(store, _get_booking(store, args.booking_id))}


def booking_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT b.id FROM tour_bookings b WHERE 1 = 1"
    params: list[Any] = []
    if args.session:
        sql += " AND b.session_id = ?"
        params.append(get_session(store, args.session)["id"])
    if args.status:
        sql += " AND b.status = ?"
        params.append(require_choice(args.status, "status", BOOKING_STATUSES))
    rows = store.all(sql + " ORDER BY b.id", tuple(params))
    views = [booking_view(store, _get_booking(store, int(row["id"]))) for row in rows]
    return {"bookings": views, "count": len(views)}


def tours_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    since = (
        parse_date(args.since, "since")
        if args.since
        else date.today() - timedelta(days=365)
    )
    sessions = store.all(
        "SELECT s.*, p.code AS product_code, p.name AS product_name,"
        " p.kind AS product_kind, p.capacity AS capacity,"
        " p.min_party AS min_party, p.price_cents AS price_cents,"
        " p.deposit_percent AS deposit_percent"
        " FROM tour_sessions s JOIN tour_products p ON p.id = s.product_id"
        " WHERE s.session_date >= ? ORDER BY s.session_date",
        (since.isoformat(),),
    )
    views = [session_view(store, row) for row in sessions]
    completed = [v for v in views if v["status"] == "completed"]
    gross = int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM tour_payments"
            " WHERE amount_cents > 0 AND paid_on >= ?",
            (since.isoformat(),),
        )
    )
    refunds = int(
        store.scalar(
            "SELECT COALESCE(SUM(-amount_cents), 0) FROM tour_payments"
            " WHERE amount_cents < 0 AND paid_on >= ?",
            (since.isoformat(),),
        )
    )
    guests = int(
        store.scalar(
            "SELECT COALESCE(SUM(party_size), 0) FROM tour_bookings"
            " WHERE status = 'checked_in'"
        )
    )
    no_shows = int(
        store.scalar(
            "SELECT COALESCE(SUM(party_size), 0) FROM tour_bookings"
            " WHERE status = 'no_show'"
        )
    )
    by_kind: dict[str, dict[str, int]] = {}
    for view in views:
        bucket = by_kind.setdefault(
            str(view["kind"]), {"sessions": 0, "places_taken": 0, "capacity": 0}
        )
        bucket["sessions"] += 1
        bucket["places_taken"] += int(view["places_taken"])
        bucket["capacity"] += int(view["capacity"])
    return {
        "since": since.isoformat(),
        "products": int(store.scalar("SELECT COUNT(*) FROM tour_products")),
        "sessions": len(views),
        "completed_sessions": len(completed),
        "cancelled_sessions": sum(1 for v in views if v["status"] == "cancelled"),
        "upcoming_sessions": sum(
            1 for v in views if v["status"] in ("scheduled", "confirmed")
        ),
        "guests_checked_in": guests,
        "no_show_places": no_shows,
        "no_show_percent": percent(no_shows, guests + no_shows),
        "gross_takings": format_money(gross),
        "refunds": format_money(refunds),
        "net_takings": format_money(gross - refunds),
        "by_kind": by_kind,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    tours = sub.add_parser(
        "tours", help="cellar-door tours and visitor bookings"
    ).add_subparsers(dest="tours_command", required=True)

    p = tours.add_parser("product-add", help="define a tour product")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", required=True, choices=PRODUCT_KINDS)
    p.add_argument("--capacity", type=int, required=True)
    p.add_argument("--min-party", type=int, default=1)
    p.add_argument("--duration-minutes", type=int, default=90)
    p.add_argument("--price", required=True)
    p.add_argument("--deposit-percent", type=int, default=50)
    p.add_argument("--notes")
    p.set_defaults(handler=product_add)

    p = tours.add_parser("product-retire", help="retire a tour product")
    p.add_argument("code")
    p.set_defaults(handler=product_retire)

    p = tours.add_parser("products", help="list tour products")
    p.add_argument("--kind")
    p.add_argument("--active-only", action="store_true")
    p.set_defaults(handler=product_list)

    p = tours.add_parser("session-add", help="schedule a session")
    p.add_argument("code")
    p.add_argument("--product", required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--start-time", required=True)
    p.add_argument("--guide")
    p.add_argument("--notes")
    p.set_defaults(handler=session_add)

    p = tours.add_parser("session-confirm", help="confirm a session will run")
    p.add_argument("code")
    p.add_argument("--override", action="store_true")
    p.set_defaults(handler=session_confirm)

    p = tours.add_parser("session-cancel", help="cancel a session, refund all")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=session_cancel)

    p = tours.add_parser("session-complete", help="complete a session")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=session_complete)

    p = tours.add_parser("session-show", help="show a session and bookings")
    p.add_argument("code")
    p.set_defaults(handler=session_show)

    p = tours.add_parser("sessions", help="list sessions")
    p.add_argument("--product")
    p.add_argument("--status")
    p.add_argument("--from", dest="from_date")
    p.add_argument("--to", dest="to_date")
    p.set_defaults(handler=session_list)

    p = tours.add_parser("booking-add", help="book places for a party")
    p.add_argument("session")
    p.add_argument("--guest-name", required=True)
    p.add_argument("--contact", required=True)
    p.add_argument("--party-size", type=int, required=True)
    p.add_argument("--waitlist", action="store_true")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=booking_add)

    p = tours.add_parser("booking-pay", help="pay toward a booking")
    p.add_argument("booking_id", type=int)
    p.add_argument("--amount", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=booking_pay)

    p = tours.add_parser("booking-cancel", help="cancel a booking")
    p.add_argument("booking_id", type=int)
    p.add_argument("--on")
    p.set_defaults(handler=booking_cancel)

    p = tours.add_parser("check-in", help="check a booking in on the day")
    p.add_argument("booking_id", type=int)
    p.add_argument("--pay-at-door", action="store_true")
    p.add_argument("--on")
    p.set_defaults(handler=booking_check_in)

    p = tours.add_parser("bookings", help="list bookings")
    p.add_argument("--session")
    p.add_argument("--status")
    p.set_defaults(handler=booking_list)

    p = tours.add_parser("report", help="visitor programme totals")
    p.add_argument("--since")
    p.set_defaults(handler=tours_report)
