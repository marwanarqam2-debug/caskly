"""Wedding and event venue hire: spaces, bookings and deposits.

The barrel hall and the lawn earn their keep on Saturdays. This
module keeps the hire book exact:

* a space has seated and standing capacities, a hire fee and the
  deposit percent that secures a date; a retired space takes no
  new bookings, and a space with future confirmed bookings cannot
  retire under them;
* a booking starts as an enquiry -- guests must fit the space,
  the event cannot predate the booking, and extras (chairs, glass
  hire, the good barrels as tables) price on top of the hire fee;
* confirming requires the deposit paid and the date free: two
  confirmed bookings can never hold the same space on the same
  day, however many enquiries were chasing it;
* payments are a ledger capped at the outstanding balance, so the
  book never collects more than the event costs, and adding an
  extra after paying in full simply reopens a balance;
* cancellation refunds scale with notice -- full refund at six
  months, stepping down to nothing inside a fortnight -- recorded
  as a refund owed and paid out through the same ledger;
* completion requires the day to have arrived and the balance
  settled; the report carries booked revenue, collected and
  outstanding, refunds owed, upcoming events and cancellations.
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

EVENT_KINDS = ("wedding", "celebration", "corporate", "tasting")
BOOKING_STATUSES = ("enquiry", "confirmed", "completed", "cancelled")
SPACE_STATUSES = ("active", "retired")
PAYMENT_METHODS = ("cash", "card", "transfer")
# (minimum days of notice, refund percent of money paid), best first.
REFUND_TIERS = ((180, 100), (90, 75), (30, 50), (14, 25), (0, 0))


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def refund_percent_for(days_notice: int) -> int:
    for minimum, pct in REFUND_TIERS:
        if days_notice >= minimum:
            return pct
    return 0  # pragma: no cover - the 0 tier always matches


def get_space(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM venue_spaces WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no venue space {ref!r}")
    return row


def get_booking(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM venue_bookings WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no venue booking {ref!r}")
    return row


def _extras_cents(store: Store, booking_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(quantity * unit_price_cents), 0)"
            " FROM venue_extras WHERE booking_id = ?",
            (booking_id,),
        )
        or 0
    )


def _ledger(store: Store, booking_id: int, kind: str) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM venue_payments"
            " WHERE booking_id = ? AND kind = ?",
            (booking_id, kind),
        )
        or 0
    )


def _paid_cents(store: Store, booking_id: int) -> int:
    return _ledger(store, booking_id, "payment")


def _refunded_cents(store: Store, booking_id: int) -> int:
    return _ledger(store, booking_id, "refund")


def booking_view(store: Store, booking: sqlite3.Row) -> dict[str, Any]:
    space = store.one("SELECT * FROM venue_spaces WHERE id = ?", (booking["space_id"],))
    extras = _extras_cents(store, int(booking["id"]))
    total = int(booking["hire_fee_cents"]) + extras
    paid = _paid_cents(store, int(booking["id"]))
    refunded = _refunded_cents(store, int(booking["id"]))
    refund_owed = int(booking["refund_due_cents"]) - refunded
    return {
        "id": int(booking["id"]),
        "code": booking["code"],
        "space": None if space is None else space["code"],
        "client": booking["client"],
        "event_kind": booking["event_kind"],
        "event_on": booking["event_on"],
        "guests": int(booking["guests"]),
        "status": booking["status"],
        "hire_fee": format_money(int(booking["hire_fee_cents"])),
        "extras_total": format_money(extras),
        "total": format_money(total),
        "total_cents": total,
        "deposit_due": format_money(int(booking["deposit_due_cents"])),
        "deposit_due_cents": int(booking["deposit_due_cents"]),
        "deposit_paid": paid >= int(booking["deposit_due_cents"]),
        "paid": format_money(paid),
        "paid_cents": paid,
        "balance_outstanding": format_money(max(0, total - paid)),
        "balance_outstanding_cents": max(0, total - paid),
        "booked_on": booking["booked_on"],
        "cancelled_on": booking["cancelled_on"],
        "refund_percent": booking["refund_percent"],
        "refund_due": format_money(int(booking["refund_due_cents"])),
        "refunded": format_money(refunded),
        "refund_owed": format_money(max(0, refund_owed)),
        "refund_owed_cents": max(0, refund_owed),
        "notes": booking["notes"],
    }


def space_view(store: Store, space: sqlite3.Row, on: date) -> dict[str, Any]:
    upcoming = int(
        store.scalar(
            "SELECT COUNT(*) FROM venue_bookings WHERE space_id = ?"
            " AND status = 'confirmed' AND event_on >= ?",
            (space["id"], on.isoformat()),
        )
        or 0
    )
    return {
        "id": int(space["id"]),
        "code": space["code"],
        "name": space["name"],
        "status": space["status"],
        "capacity_seated": int(space["capacity_seated"]),
        "capacity_standing": int(space["capacity_standing"]),
        "hire_fee": format_money(int(space["hire_fee_cents"])),
        "deposit_percent": int(space["deposit_percent"]),
        "upcoming_confirmed": upcoming,
        "notes": space["notes"],
    }


def space_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    seated = require_int(
        args.capacity_seated, "capacity-seated", minimum=1, maximum=100000
    )
    standing = require_int(
        args.capacity_standing, "capacity-standing", minimum=1, maximum=100000
    )
    if standing < seated:
        raise ValidationError("capacity-standing cannot be below capacity-seated")
    fee = parse_money(args.hire_fee, "hire-fee")
    if fee <= 0:
        raise ValidationError("hire-fee must be positive")
    deposit = require_int(
        args.deposit_percent, "deposit-percent", minimum=1, maximum=100
    )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO venue_spaces (code, name, capacity_seated,"
                " capacity_standing, hire_fee_cents, deposit_percent,"
                " status, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                (
                    code,
                    name,
                    seated,
                    standing,
                    fee,
                    deposit,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"venue space {code!r} already exists"
            ) from exc
        space = get_space(store, code)
        store.audit(
            args.actor,
            "wedding_space_add",
            "venue_spaces",
            int(space["id"]),
            {"code": code, "name": name},
        )
    return {"space": space_view(store, get_space(store, code), date.today())}


def space_retire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        space = get_space(store, args.code)
        if space["status"] != "active":
            raise TransitionError(f"space {space['code']} is already retired")
        future = int(
            store.scalar(
                "SELECT COUNT(*) FROM venue_bookings WHERE space_id = ?"
                " AND status = 'confirmed' AND event_on >= ?",
                (space["id"], on.isoformat()),
            )
            or 0
        )
        if future:
            raise TransitionError(
                f"space {space['code']} has {future} future confirmed"
                " booking(s); honour or move them before retiring it"
            )
        store.conn.execute(
            "UPDATE venue_spaces SET status = 'retired' WHERE id = ?",
            (space["id"],),
        )
        store.audit(
            args.actor,
            "wedding_space_retire",
            "venue_spaces",
            int(space["id"]),
            {"code": space["code"]},
        )
    return {"space": space_view(store, get_space(store, args.code), on)}


def space_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    sql = "SELECT * FROM venue_spaces WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", SPACE_STATUSES))
    rows = store.all(sql + " ORDER BY name, code", tuple(params))
    views = [space_view(store, row, on) for row in rows]
    return {"spaces": views, "count": len(views)}


def booking_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    client = require_text(args.client, "client")
    kind = require_choice(args.event_kind, "event-kind", EVENT_KINDS)
    event_on = parse_date(args.event_on, "event-on")
    booked_on = (
        parse_date(args.booked_on, "booked-on") if args.booked_on else date.today()
    )
    guests = require_int(args.guests, "guests", minimum=1, maximum=100000)
    if event_on < booked_on:
        raise ValidationError("event-on cannot be before the booking date")
    with store.write(args.actor):
        space = get_space(store, args.space)
        if space["status"] != "active":
            raise TransitionError(
                f"space {space['code']} is retired and takes no bookings"
            )
        if guests > int(space["capacity_standing"]):
            raise ConflictError(
                f"{guests} guests do not fit {space['code']}: standing"
                f" capacity is {space['capacity_standing']}"
            )
        fee = int(space["hire_fee_cents"])
        deposit_due = (fee * int(space["deposit_percent"]) + 50) // 100
        try:
            store.conn.execute(
                "INSERT INTO venue_bookings (code, space_id, client,"
                " event_kind, event_on, guests, status, hire_fee_cents,"
                " deposit_due_cents, booked_on, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'enquiry', ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    space["id"],
                    client,
                    kind,
                    event_on.isoformat(),
                    guests,
                    fee,
                    deposit_due,
                    booked_on.isoformat(),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"venue booking {code!r} already exists"
            ) from exc
        booking = get_booking(store, code)
        store.audit(
            args.actor,
            "wedding_book",
            "venue_bookings",
            int(booking["id"]),
            {
                "code": code,
                "space": space["code"],
                "event_on": event_on.isoformat(),
            },
        )
    return {"booking": booking_view(store, get_booking(store, code))}


def booking_extra(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    item = require_text(args.item, "item")
    quantity = require_int(args.quantity, "quantity", minimum=1, maximum=100000)
    unit = parse_money(args.unit_price, "unit-price")
    if unit < 0:
        raise ValidationError("unit-price cannot be negative")
    with store.write(args.actor):
        booking = get_booking(store, args.code)
        if booking["status"] not in ("enquiry", "confirmed"):
            raise TransitionError(
                f"booking {booking['code']} is {booking['status']};"
                " extras can only change before the event"
            )
        store.conn.execute(
            "INSERT INTO venue_extras (booking_id, item, quantity,"
            " unit_price_cents, actor, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (booking["id"], item, quantity, unit, args.actor, now_iso()),
        )
        store.audit(
            args.actor,
            "wedding_extra",
            "venue_bookings",
            int(booking["id"]),
            {"code": booking["code"], "item": item, "quantity": quantity},
        )
    return {"booking": booking_view(store, get_booking(store, args.code))}


def booking_pay(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    method = require_choice(args.method, "method", PAYMENT_METHODS)
    on = _on(args)
    with store.write(args.actor):
        booking = get_booking(store, args.code)
        if booking["status"] not in ("enquiry", "confirmed"):
            raise TransitionError(
                f"booking {booking['code']} is {booking['status']};"
                " it takes no further payments"
            )
        if on < date.fromisoformat(str(booking["booked_on"])):
            raise ValidationError("payment date is before the booking date")
        view = booking_view(store, booking)
        outstanding = int(view["balance_outstanding_cents"])
        if amount > outstanding:
            raise InsufficientError(
                f"payment {format_money(amount)} exceeds the"
                f" {format_money(outstanding)} outstanding on booking"
                f" {booking['code']}"
            )
        store.conn.execute(
            "INSERT INTO venue_payments (booking_id, kind, amount_cents,"
            " method, paid_on, actor, created_at)"
            " VALUES (?, 'payment', ?, ?, ?, ?, ?)",
            (booking["id"], amount, method, on.isoformat(), args.actor, now_iso()),
        )
        store.audit(
            args.actor,
            "wedding_pay",
            "venue_bookings",
            int(booking["id"]),
            {"code": booking["code"], "amount_cents": amount},
        )
    return {"booking": booking_view(store, get_booking(store, args.code))}


def booking_confirm(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        booking = get_booking(store, args.code)
        if booking["status"] != "enquiry":
            raise TransitionError(
                f"booking {booking['code']} is {booking['status']};"
                " only an enquiry can be confirmed"
            )
        space = get_space(store, str(booking["space_id"]))
        if space["status"] != "active":
            raise TransitionError(
                f"space {space['code']} is retired; the booking cannot" " be confirmed"
            )
        clash = store.one(
            "SELECT code FROM venue_bookings WHERE space_id = ?"
            " AND event_on = ? AND status = 'confirmed' AND id != ?",
            (booking["space_id"], booking["event_on"], booking["id"]),
        )
        if clash is not None:
            raise ConflictError(
                f"{space['code']} is already booked on"
                f" {booking['event_on']} by {clash['code']}; the date"
                " is gone"
            )
        paid = _paid_cents(store, int(booking["id"]))
        deposit_due = int(booking["deposit_due_cents"])
        if paid < deposit_due:
            raise TransitionError(
                f"booking {booking['code']} has paid"
                f" {format_money(paid)} of its"
                f" {format_money(deposit_due)} deposit; the date is"
                " secured when the deposit lands"
            )
        store.conn.execute(
            "UPDATE venue_bookings SET status = 'confirmed' WHERE id = ?",
            (booking["id"],),
        )
        store.audit(
            args.actor,
            "wedding_confirm",
            "venue_bookings",
            int(booking["id"]),
            {"code": booking["code"]},
        )
    return {"booking": booking_view(store, get_booking(store, args.code))}


def booking_cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        booking = get_booking(store, args.code)
        if booking["status"] not in ("enquiry", "confirmed"):
            raise TransitionError(
                f"booking {booking['code']} is {booking['status']};"
                " it cannot be cancelled"
            )
        event_on = date.fromisoformat(str(booking["event_on"]))
        if on > event_on:
            raise ValidationError("cancellation date is after the event date")
        paid = _paid_cents(store, int(booking["id"]))
        if booking["status"] == "enquiry":
            pct = 100
        else:
            pct = refund_percent_for((event_on - on).days)
        refund_due = (paid * pct + 50) // 100
        store.conn.execute(
            "UPDATE venue_bookings SET status = 'cancelled',"
            " cancelled_on = ?, refund_percent = ?,"
            " refund_due_cents = ? WHERE id = ?",
            (on.isoformat(), pct, refund_due, booking["id"]),
        )
        store.audit(
            args.actor,
            "wedding_cancel",
            "venue_bookings",
            int(booking["id"]),
            {
                "code": booking["code"],
                "refund_percent": pct,
                "refund_due_cents": refund_due,
            },
        )
    return {"booking": booking_view(store, get_booking(store, args.code))}


def booking_refund(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    method = require_choice(args.method, "method", PAYMENT_METHODS)
    on = _on(args)
    with store.write(args.actor):
        booking = get_booking(store, args.code)
        if booking["status"] != "cancelled":
            raise TransitionError(
                f"booking {booking['code']} is {booking['status']};"
                " refunds only follow a cancellation"
            )
        view = booking_view(store, booking)
        owed = int(view["refund_owed_cents"])
        if amount > owed:
            raise InsufficientError(
                f"refund {format_money(amount)} exceeds the"
                f" {format_money(owed)} refund owed on booking"
                f" {booking['code']}"
            )
        store.conn.execute(
            "INSERT INTO venue_payments (booking_id, kind, amount_cents,"
            " method, paid_on, actor, created_at)"
            " VALUES (?, 'refund', ?, ?, ?, ?, ?)",
            (booking["id"], amount, method, on.isoformat(), args.actor, now_iso()),
        )
        store.audit(
            args.actor,
            "wedding_refund",
            "venue_bookings",
            int(booking["id"]),
            {"code": booking["code"], "amount_cents": amount},
        )
    return {"booking": booking_view(store, get_booking(store, args.code))}


def booking_complete(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        booking = get_booking(store, args.code)
        if booking["status"] != "confirmed":
            raise TransitionError(
                f"booking {booking['code']} is {booking['status']};"
                " only a confirmed booking can complete"
            )
        if on < date.fromisoformat(str(booking["event_on"])):
            raise TransitionError(
                f"booking {booking['code']} is for"
                f" {booking['event_on']}; it cannot complete before"
                " the day"
            )
        view = booking_view(store, booking)
        outstanding = int(view["balance_outstanding_cents"])
        if outstanding:
            raise TransitionError(
                f"booking {booking['code']} still owes"
                f" {format_money(outstanding)}; settle the balance"
                " before completing"
            )
        store.conn.execute(
            "UPDATE venue_bookings SET status = 'completed' WHERE id = ?",
            (booking["id"],),
        )
        store.audit(
            args.actor,
            "wedding_complete",
            "venue_bookings",
            int(booking["id"]),
            {"code": booking["code"]},
        )
    return {"booking": booking_view(store, get_booking(store, args.code))}


def booking_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    booking = get_booking(store, args.code)
    extras = [
        {
            "item": r["item"],
            "quantity": int(r["quantity"]),
            "unit_price": format_money(int(r["unit_price_cents"])),
            "line_total": format_money(int(r["quantity"]) * int(r["unit_price_cents"])),
        }
        for r in store.all(
            "SELECT * FROM venue_extras WHERE booking_id = ? ORDER BY id",
            (booking["id"],),
        )
    ]
    payments = [
        {
            "kind": r["kind"],
            "amount": format_money(int(r["amount_cents"])),
            "amount_cents": int(r["amount_cents"]),
            "method": r["method"],
            "paid_on": r["paid_on"],
        }
        for r in store.all(
            "SELECT * FROM venue_payments WHERE booking_id = ? ORDER BY id",
            (booking["id"],),
        )
    ]
    return {
        "booking": booking_view(store, booking),
        "extras": extras,
        "payments": payments,
    }


def booking_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM venue_bookings WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", BOOKING_STATUSES))
    if args.space:
        sql += " AND space_id = ?"
        params.append(int(get_space(store, args.space)["id"]))
    rows = store.all(sql + " ORDER BY event_on, code", tuple(params))
    views = [booking_view(store, row) for row in rows]
    return {"bookings": views, "count": len(views)}


def wedding_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    rows = store.all("SELECT * FROM venue_bookings ORDER BY event_on, code")
    views = [booking_view(store, row) for row in rows]
    live = [v for v in views if v["status"] in ("confirmed", "completed")]
    booked_revenue = sum(int(v["total_cents"]) for v in live)
    collected = sum(int(v["paid_cents"]) for v in views)
    refunded = int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM venue_payments"
            " WHERE kind = 'refund'"
        )
        or 0
    )
    upcoming = [
        {
            "code": v["code"],
            "space": v["space"],
            "client": v["client"],
            "event_on": v["event_on"],
            "guests": v["guests"],
            "balance_outstanding": v["balance_outstanding"],
        }
        for v in views
        if v["status"] == "confirmed" and str(v["event_on"]) >= on.isoformat()
    ]
    by_space: dict[str, dict[str, Any]] = {}
    for v in live:
        bucket = by_space.setdefault(str(v["space"]), {"events": 0, "revenue_cents": 0})
        bucket["events"] += 1
        bucket["revenue_cents"] += int(v["total_cents"])
    for bucket in by_space.values():
        bucket["revenue"] = format_money(bucket["revenue_cents"])
    cancelled = [v for v in views if v["status"] == "cancelled"]
    return {
        "as_of": on.isoformat(),
        "spaces": int(store.scalar("SELECT COUNT(*) FROM venue_spaces") or 0),
        "bookings": len(views),
        "enquiries": sum(1 for v in views if v["status"] == "enquiry"),
        "confirmed": sum(1 for v in views if v["status"] == "confirmed"),
        "completed": sum(1 for v in views if v["status"] == "completed"),
        "cancelled": len(cancelled),
        "cancellation_percent": percent(
            len(cancelled),
            sum(1 for v in views if v["status"] != "enquiry"),
        ),
        "booked_revenue": format_money(booked_revenue),
        "collected_total": format_money(collected),
        "refunded_total": format_money(refunded),
        "net_collected": format_money(collected - refunded),
        "outstanding_total": format_money(
            sum(int(v["balance_outstanding_cents"]) for v in live)
        ),
        "refunds_owed": format_money(sum(int(v["refund_owed_cents"]) for v in views)),
        "upcoming": upcoming,
        "by_space": by_space,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    wedding = sub.add_parser(
        "wedding", help="wedding and event venue hire"
    ).add_subparsers(dest="wedding_command", required=True)

    p = wedding.add_parser("space-add", help="add a hire space")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--capacity-seated", type=int, required=True)
    p.add_argument("--capacity-standing", type=int, required=True)
    p.add_argument("--hire-fee", required=True)
    p.add_argument("--deposit-percent", type=int, default=25)
    p.add_argument("--notes")
    p.set_defaults(handler=space_add)

    p = wedding.add_parser("space-retire", help="retire a space")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=space_retire)

    p = wedding.add_parser("spaces", help="list hire spaces")
    p.add_argument("--status")
    p.add_argument("--on")
    p.set_defaults(handler=space_list)

    p = wedding.add_parser("book", help="open a booking enquiry")
    p.add_argument("code")
    p.add_argument("--space", required=True)
    p.add_argument("--client", required=True)
    p.add_argument("--event-kind", default="wedding", choices=EVENT_KINDS)
    p.add_argument("--event-on", required=True)
    p.add_argument("--guests", type=int, required=True)
    p.add_argument("--booked-on")
    p.add_argument("--notes")
    p.set_defaults(handler=booking_add)

    p = wedding.add_parser("extra", help="add a priced extra")
    p.add_argument("code")
    p.add_argument("--item", required=True)
    p.add_argument("--quantity", type=int, default=1)
    p.add_argument("--unit-price", required=True)
    p.set_defaults(handler=booking_extra)

    p = wedding.add_parser("pay", help="pay deposit or balance")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--method", default="transfer", choices=PAYMENT_METHODS)
    p.add_argument("--on")
    p.set_defaults(handler=booking_pay)

    p = wedding.add_parser("confirm", help="confirm once deposit paid")
    p.add_argument("code")
    p.set_defaults(handler=booking_confirm)

    p = wedding.add_parser("cancel", help="cancel with tiered refund")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=booking_cancel)

    p = wedding.add_parser("refund", help="pay out a cancellation refund")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--method", default="transfer", choices=PAYMENT_METHODS)
    p.add_argument("--on")
    p.set_defaults(handler=booking_refund)

    p = wedding.add_parser("complete", help="complete a settled event")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=booking_complete)

    p = wedding.add_parser("show", help="show a booking with extras")
    p.add_argument("code")
    p.set_defaults(handler=booking_show)

    p = wedding.add_parser("list", help="list bookings")
    p.add_argument("--status")
    p.add_argument("--space")
    p.set_defaults(handler=booking_list)

    p = wedding.add_parser("report", help="revenue, refunds, upcoming")
    p.add_argument("--on")
    p.set_defaults(handler=wedding_report)
