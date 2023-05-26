"""Guest accommodation: rooms, seasonal rates and stays.

Six rooms above the barrel hall and two cottages in the vines.
The stay book has to be exact about nights and money:

* a room has a kind, a guest cap and a base nightly rate; seasonal
  rate windows override the base for the nights they cover, and
  two windows for one room may never overlap;
* a booking prices every night at booking time -- season rate
  where a window covers the night, base rate otherwise -- and
  freezes the total, so later rate changes never rewrite a stay
  already sold; the deposit due is the first night;
* two live stays can never overlap in one room (the checkout day
  is free for the next arrival), a party must fit the room, and a
  retired room takes no bookings nor retires under future stays;
* payments before check-in are capped at the deposit; extras
  (breakfast, a case of estate wine, late checkout) price on top
  during the stay and reopen the balance;
* check-in requires the deposit paid and the room clean -- a
  pending housekeeping task blocks it -- and checkout requires
  the balance settled and drops a fresh cleaning task, so a room
  can never be sold dirty twice;
* extending a stay reprices only the added nights at current
  rates and re-checks the room is free; cancellation refunds on
  a notice ladder, a no-show forfeits the deposit paid, and the
  report carries room nights, ADR, occupancy against the rooms
  on the books, arrivals and dirty rooms.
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

ROOM_KINDS = ("room", "suite", "cottage")
STAY_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
PAYMENT_METHODS = ("cash", "card", "transfer")
TASK_KINDS = ("clean", "inspect", "maintenance")
# (minimum days of notice, refund percent of money paid), best first.
CANCEL_TIERS = ((7, 100), (3, 50), (0, 0))
MAX_NIGHTS = 90


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def cancel_refund_percent(days_notice: int) -> int:
    for minimum, pct in CANCEL_TIERS:
        if days_notice >= minimum:
            return pct
    return 0  # pragma: no cover - the 0 tier always matches


def get_room(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM guest_rooms WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no guest room {ref!r}")
    return row


def get_stay(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM guest_stays WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no guest stay {ref!r}")
    return row


def nightly_rate(store: Store, room: sqlite3.Row, night: date) -> int:
    row = store.one(
        "SELECT nightly_cents FROM room_rates WHERE room_id = ?"
        " AND starts_on <= ? AND ends_on >= ?",
        (room["id"], night.isoformat(), night.isoformat()),
    )
    if row is not None:
        return int(row["nightly_cents"])
    return int(room["base_rate_cents"])


def price_nights(
    store: Store, room: sqlite3.Row, first: date, nights: int
) -> list[tuple[date, int]]:
    return [
        (
            first + timedelta(days=i),
            nightly_rate(store, room, first + timedelta(days=i)),
        )
        for i in range(nights)
    ]


def _ledger(store: Store, stay_id: int, kind: str) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM stay_payments"
            " WHERE stay_id = ? AND kind = ?",
            (stay_id, kind),
        )
        or 0
    )


def _extras_cents(store: Store, stay_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(quantity * unit_price_cents), 0)"
            " FROM stay_extras WHERE stay_id = ?",
            (stay_id,),
        )
        or 0
    )


def _pending_tasks(store: Store, room_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COUNT(*) FROM housekeeping_tasks"
            " WHERE room_id = ? AND status = 'pending'",
            (room_id,),
        )
        or 0
    )


def stay_view(store: Store, stay: sqlite3.Row) -> dict[str, Any]:
    room = store.one("SELECT * FROM guest_rooms WHERE id = ?", (stay["room_id"],))
    extras = _extras_cents(store, int(stay["id"]))
    total = int(stay["room_total_cents"]) + extras
    paid = _ledger(store, int(stay["id"]), "payment")
    refunded = _ledger(store, int(stay["id"]), "refund")
    refund_owed = int(stay["refund_due_cents"]) - refunded
    nights = (
        date.fromisoformat(str(stay["check_out"]))
        - date.fromisoformat(str(stay["check_in"]))
    ).days
    return {
        "id": int(stay["id"]),
        "code": stay["code"],
        "room": None if room is None else room["code"],
        "guest": stay["guest"],
        "guests": int(stay["guests"]),
        "check_in": stay["check_in"],
        "check_out": stay["check_out"],
        "nights": nights,
        "status": stay["status"],
        "room_total": format_money(int(stay["room_total_cents"])),
        "room_total_cents": int(stay["room_total_cents"]),
        "extras_total": format_money(extras),
        "total": format_money(total),
        "total_cents": total,
        "average_nightly": format_money(
            int(stay["room_total_cents"]) // nights if nights else 0
        ),
        "deposit_due": format_money(int(stay["deposit_due_cents"])),
        "deposit_due_cents": int(stay["deposit_due_cents"]),
        "deposit_paid": paid >= int(stay["deposit_due_cents"]),
        "paid": format_money(paid),
        "paid_cents": paid,
        "balance_outstanding": format_money(max(0, total - paid)),
        "balance_outstanding_cents": max(0, total - paid),
        "refund_due": format_money(int(stay["refund_due_cents"])),
        "refunded": format_money(refunded),
        "refund_owed": format_money(max(0, refund_owed)),
        "refund_owed_cents": max(0, refund_owed),
        "forfeited": format_money(int(stay["forfeited_cents"])),
        "booked_on": stay["booked_on"],
        "notes": stay["notes"],
    }


def room_view(store: Store, room: sqlite3.Row, on: date) -> dict[str, Any]:
    upcoming = int(
        store.scalar(
            "SELECT COUNT(*) FROM guest_stays WHERE room_id = ?"
            " AND status = 'booked' AND check_out > ?",
            (room["id"], on.isoformat()),
        )
        or 0
    )
    pending = _pending_tasks(store, int(room["id"]))
    return {
        "id": int(room["id"]),
        "code": room["code"],
        "name": room["name"],
        "kind": room["kind"],
        "max_guests": int(room["max_guests"]),
        "base_rate": format_money(int(room["base_rate_cents"])),
        "status": room["status"],
        "clean": pending == 0,
        "pending_tasks": pending,
        "upcoming_stays": upcoming,
        "notes": room["notes"],
    }


def room_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    kind = require_choice(args.kind, "kind", ROOM_KINDS)
    max_guests = require_int(args.max_guests, "max-guests", minimum=1, maximum=50)
    rate = parse_money(args.base_rate, "base-rate")
    if rate <= 0:
        raise ValidationError("base-rate must be positive")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO guest_rooms (code, name, kind, max_guests,"
                " base_rate_cents, status, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                (
                    code,
                    name,
                    kind,
                    max_guests,
                    rate,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"guest room {code!r} already exists"
            ) from exc
        room = get_room(store, code)
        store.audit(
            args.actor,
            "stay_room_add",
            "guest_rooms",
            int(room["id"]),
            {"code": code, "kind": kind},
        )
    return {"room": room_view(store, get_room(store, code), date.today())}


def room_retire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        room = get_room(store, args.code)
        if room["status"] != "active":
            raise TransitionError(f"room {room['code']} is already retired")
        future = int(
            store.scalar(
                "SELECT COUNT(*) FROM guest_stays WHERE room_id = ?"
                " AND status IN ('booked', 'checked_in')"
                " AND check_out > ?",
                (room["id"], on.isoformat()),
            )
            or 0
        )
        if future:
            raise TransitionError(
                f"room {room['code']} has {future} upcoming stay(s);"
                " honour or move them before retiring it"
            )
        store.conn.execute(
            "UPDATE guest_rooms SET status = 'retired' WHERE id = ?",
            (room["id"],),
        )
        store.audit(
            args.actor,
            "stay_room_retire",
            "guest_rooms",
            int(room["id"]),
            {"code": room["code"]},
        )
    return {"room": room_view(store, get_room(store, args.code), on)}


def room_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    sql = "SELECT * FROM guest_rooms WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", ("active", "retired")))
    rows = store.all(sql + " ORDER BY code", tuple(params))
    views = [room_view(store, row, on) for row in rows]
    return {"rooms": views, "count": len(views)}


def rate_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    starts = parse_date(args.starts_on, "starts-on")
    ends = parse_date(args.ends_on, "ends-on")
    if ends < starts:
        raise ValidationError("ends-on cannot be before starts-on")
    nightly = parse_money(args.nightly, "nightly")
    if nightly <= 0:
        raise ValidationError("nightly must be positive")
    label = require_text(args.label, "label")
    with store.write(args.actor):
        room = get_room(store, args.room)
        clash = store.one(
            "SELECT label, starts_on, ends_on FROM room_rates"
            " WHERE room_id = ? AND starts_on <= ? AND ends_on >= ?",
            (room["id"], ends.isoformat(), starts.isoformat()),
        )
        if clash is not None:
            raise ConflictError(
                f"room {room['code']} already has rate {clash['label']!r}"
                f" covering {clash['starts_on']} to {clash['ends_on']};"
                " seasonal windows cannot overlap"
            )
        store.conn.execute(
            "INSERT INTO room_rates (room_id, label, starts_on, ends_on,"
            " nightly_cents, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                room["id"],
                label,
                starts.isoformat(),
                ends.isoformat(),
                nightly,
                args.actor,
                now_iso(),
            ),
        )
        store.audit(
            args.actor,
            "stay_rate_add",
            "guest_rooms",
            int(room["id"]),
            {"room": room["code"], "label": label},
        )
    return {"room": room_view(store, get_room(store, args.room), date.today())}


def rate_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    room = get_room(store, args.room)
    rows = store.all(
        "SELECT * FROM room_rates WHERE room_id = ? ORDER BY starts_on",
        (room["id"],),
    )
    return {
        "room": room["code"],
        "base_rate": format_money(int(room["base_rate_cents"])),
        "rates": [
            {
                "label": row["label"],
                "starts_on": row["starts_on"],
                "ends_on": row["ends_on"],
                "nightly": format_money(int(row["nightly_cents"])),
            }
            for row in rows
        ],
        "count": len(rows),
    }


def _check_free(
    store: Store, room_id: int, check_in: date, check_out: date, exclude: int
) -> None:
    clash = store.one(
        "SELECT code, check_in, check_out FROM guest_stays"
        " WHERE room_id = ? AND status IN ('booked', 'checked_in')"
        " AND check_in < ? AND check_out > ? AND id != ?",
        (room_id, check_out.isoformat(), check_in.isoformat(), exclude),
    )
    if clash is not None:
        raise ConflictError(
            f"room is already held by {clash['code']} from"
            f" {clash['check_in']} to {clash['check_out']}"
        )


def book(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    guest = require_text(args.guest, "guest")
    guests = require_int(args.guests, "guests", minimum=1, maximum=50)
    check_in = parse_date(args.check_in, "check-in")
    check_out = parse_date(args.check_out, "check-out")
    booked_on = (
        parse_date(args.booked_on, "booked-on") if args.booked_on else date.today()
    )
    nights = (check_out - check_in).days
    if nights < 1:
        raise ValidationError("check-out must be after check-in")
    if nights > MAX_NIGHTS:
        raise ValidationError(f"stays are capped at {MAX_NIGHTS} nights")
    if check_in < booked_on:
        raise ValidationError("check-in cannot be before the booking date")
    with store.write(args.actor):
        room = get_room(store, args.room)
        if room["status"] != "active":
            raise TransitionError(f"room {room['code']} is retired and takes no stays")
        if guests > int(room["max_guests"]):
            raise ConflictError(
                f"{guests} guests do not fit {room['code']}, which"
                f" sleeps {room['max_guests']}"
            )
        _check_free(store, int(room["id"]), check_in, check_out, -1)
        priced = price_nights(store, room, check_in, nights)
        total = sum(cents for _, cents in priced)
        try:
            store.conn.execute(
                "INSERT INTO guest_stays (code, room_id, guest, guests,"
                " check_in, check_out, status, room_total_cents,"
                " deposit_due_cents, booked_on, notes, actor,"
                " created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'booked', ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    room["id"],
                    guest,
                    guests,
                    check_in.isoformat(),
                    check_out.isoformat(),
                    total,
                    priced[0][1],
                    booked_on.isoformat(),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"guest stay {code!r} already exists"
            ) from exc
        stay = get_stay(store, code)
        store.audit(
            args.actor,
            "stay_book",
            "guest_stays",
            int(stay["id"]),
            {"code": code, "room": room["code"], "nights": nights},
        )
    return {"stay": stay_view(store, get_stay(store, code))}


def _pay(store: Store, args: argparse.Namespace, kind: str) -> dict[str, Any]:
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    method = require_choice(args.method, "method", PAYMENT_METHODS)
    on = _on(args)
    with store.write(args.actor):
        stay = get_stay(store, args.code)
        view = stay_view(store, stay)
        if kind == "payment":
            if stay["status"] not in ("booked", "checked_in"):
                raise TransitionError(
                    f"stay {stay['code']} is {stay['status']}; it" " takes no payments"
                )
            if stay["status"] == "booked":
                cap = int(view["deposit_due_cents"]) - int(view["paid_cents"])
                what = "deposit still due"
            else:
                cap = int(view["balance_outstanding_cents"])
                what = "balance outstanding"
            if amount > cap:
                raise InsufficientError(
                    f"payment {format_money(amount)} exceeds the"
                    f" {format_money(max(0, cap))} {what} on stay"
                    f" {stay['code']}"
                )
        else:
            if stay["status"] != "cancelled":
                raise TransitionError(
                    f"stay {stay['code']} is {stay['status']}; refunds"
                    " only follow a cancellation"
                )
            owed = int(view["refund_owed_cents"])
            if amount > owed:
                raise InsufficientError(
                    f"refund {format_money(amount)} exceeds the"
                    f" {format_money(owed)} refund owed on stay"
                    f" {stay['code']}"
                )
        store.conn.execute(
            "INSERT INTO stay_payments (stay_id, kind, amount_cents,"
            " method, paid_on, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (stay["id"], kind, amount, method, on.isoformat(), args.actor, now_iso()),
        )
        store.audit(
            args.actor,
            f"stay_{kind}",
            "guest_stays",
            int(stay["id"]),
            {"code": stay["code"], "amount_cents": amount},
        )
    return {"stay": stay_view(store, get_stay(store, args.code))}


def pay(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _pay(store, args, "payment")


def refund(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _pay(store, args, "refund")


def check_in(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        stay = get_stay(store, args.code)
        if stay["status"] != "booked":
            raise TransitionError(
                f"stay {stay['code']} is {stay['status']}; only a"
                " booked stay checks in"
            )
        if on < date.fromisoformat(str(stay["check_in"])) or on >= date.fromisoformat(
            str(stay["check_out"])
        ):
            raise TransitionError(
                f"stay {stay['code']} runs {stay['check_in']} to"
                f" {stay['check_out']}; check-in falls inside it"
            )
        view = stay_view(store, stay)
        if not view["deposit_paid"]:
            raise TransitionError(
                f"stay {stay['code']} still owes its"
                f" {view['deposit_due']} deposit; settle it before"
                " check-in"
            )
        pending = _pending_tasks(store, int(stay["room_id"]))
        if pending:
            room = get_room(store, str(stay["room_id"]))
            raise TransitionError(
                f"room {room['code']} has {pending} pending"
                " housekeeping task(s); it is not ready for guests"
            )
        store.conn.execute(
            "UPDATE guest_stays SET status = 'checked_in' WHERE id = ?",
            (stay["id"],),
        )
        store.audit(
            args.actor,
            "stay_check_in",
            "guest_stays",
            int(stay["id"]),
            {"code": stay["code"]},
        )
    return {"stay": stay_view(store, get_stay(store, args.code))}


def extra(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    item = require_text(args.item, "item")
    quantity = require_int(args.quantity, "quantity", minimum=1, maximum=1000)
    unit = parse_money(args.unit_price, "unit-price")
    if unit < 0:
        raise ValidationError("unit-price cannot be negative")
    with store.write(args.actor):
        stay = get_stay(store, args.code)
        if stay["status"] != "checked_in":
            raise TransitionError(
                f"stay {stay['code']} is {stay['status']}; extras"
                " are charged during the stay"
            )
        store.conn.execute(
            "INSERT INTO stay_extras (stay_id, item, quantity,"
            " unit_price_cents, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (stay["id"], item, quantity, unit, args.actor, now_iso()),
        )
        store.audit(
            args.actor,
            "stay_extra",
            "guest_stays",
            int(stay["id"]),
            {"code": stay["code"], "item": item, "quantity": quantity},
        )
    return {"stay": stay_view(store, get_stay(store, args.code))}


def extend(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    new_out = parse_date(args.check_out, "check-out")
    with store.write(args.actor):
        stay = get_stay(store, args.code)
        if stay["status"] not in ("booked", "checked_in"):
            raise TransitionError(
                f"stay {stay['code']} is {stay['status']}; it cannot" " be extended"
            )
        old_out = date.fromisoformat(str(stay["check_out"]))
        added = (new_out - old_out).days
        if added < 1:
            raise ValidationError("check-out must move later to extend")
        total_nights = (new_out - date.fromisoformat(str(stay["check_in"]))).days
        if total_nights > MAX_NIGHTS:
            raise ValidationError(f"stays are capped at {MAX_NIGHTS} nights")
        _check_free(
            store,
            int(stay["room_id"]),
            date.fromisoformat(str(stay["check_in"])),
            new_out,
            int(stay["id"]),
        )
        room = get_room(store, str(stay["room_id"]))
        added_cents = sum(
            cents for _, cents in price_nights(store, room, old_out, added)
        )
        store.conn.execute(
            "UPDATE guest_stays SET check_out = ?,"
            " room_total_cents = room_total_cents + ? WHERE id = ?",
            (new_out.isoformat(), added_cents, stay["id"]),
        )
        store.audit(
            args.actor,
            "stay_extend",
            "guest_stays",
            int(stay["id"]),
            {"code": stay["code"], "added_nights": added, "added_cents": added_cents},
        )
    return {"stay": stay_view(store, get_stay(store, args.code))}


def check_out(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        stay = get_stay(store, args.code)
        if stay["status"] != "checked_in":
            raise TransitionError(
                f"stay {stay['code']} is {stay['status']}; only a"
                " checked-in stay checks out"
            )
        if on < date.fromisoformat(str(stay["check_in"])):
            raise ValidationError("checkout date is before check-in")
        view = stay_view(store, stay)
        outstanding = int(view["balance_outstanding_cents"])
        if outstanding:
            raise TransitionError(
                f"stay {stay['code']} still owes"
                f" {format_money(outstanding)}; settle the balance"
                " before checkout"
            )
        store.conn.execute(
            "UPDATE guest_stays SET status = 'completed' WHERE id = ?",
            (stay["id"],),
        )
        cursor = store.conn.execute(
            "INSERT INTO housekeeping_tasks (room_id, kind, status,"
            " due_on, notes, actor, created_at)"
            " VALUES (?, 'clean', 'pending', ?, ?, ?, ?)",
            (
                stay["room_id"],
                on.isoformat(),
                f"after stay {stay['code']}",
                args.actor,
                now_iso(),
            ),
        )
        store.audit(
            args.actor,
            "stay_check_out",
            "guest_stays",
            int(stay["id"]),
            {"code": stay["code"], "housekeeping_task": int(cursor.lastrowid or 0)},
        )
    return {"stay": stay_view(store, get_stay(store, args.code))}


def cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        stay = get_stay(store, args.code)
        if stay["status"] != "booked":
            raise TransitionError(
                f"stay {stay['code']} is {stay['status']}; only a"
                " booked stay cancels"
            )
        check_in_on = date.fromisoformat(str(stay["check_in"]))
        if on > check_in_on:
            raise ValidationError("cancellation date is after check-in")
        paid = _ledger(store, int(stay["id"]), "payment")
        pct = cancel_refund_percent((check_in_on - on).days)
        refund_due = (paid * pct + 50) // 100
        store.conn.execute(
            "UPDATE guest_stays SET status = 'cancelled',"
            " refund_due_cents = ?, forfeited_cents = ? WHERE id = ?",
            (refund_due, paid - refund_due, stay["id"]),
        )
        store.audit(
            args.actor,
            "stay_cancel",
            "guest_stays",
            int(stay["id"]),
            {
                "code": stay["code"],
                "refund_percent": pct,
                "refund_due_cents": refund_due,
            },
        )
    return {"stay": stay_view(store, get_stay(store, args.code))}


def no_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        stay = get_stay(store, args.code)
        if stay["status"] != "booked":
            raise TransitionError(
                f"stay {stay['code']} is {stay['status']}; only a"
                " booked stay can no-show"
            )
        if on < date.fromisoformat(str(stay["check_in"])):
            raise TransitionError(
                f"stay {stay['code']} checks in {stay['check_in']};"
                " the guest still has their day to arrive"
            )
        paid = _ledger(store, int(stay["id"]), "payment")
        store.conn.execute(
            "UPDATE guest_stays SET status = 'no_show',"
            " forfeited_cents = ? WHERE id = ?",
            (paid, stay["id"]),
        )
        store.audit(
            args.actor,
            "stay_no_show",
            "guest_stays",
            int(stay["id"]),
            {"code": stay["code"], "forfeited_cents": paid},
        )
    return {"stay": stay_view(store, get_stay(store, args.code))}


def task_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    kind = require_choice(args.kind, "kind", TASK_KINDS)
    due = parse_date(args.due_on, "due-on") if args.due_on else date.today()
    with store.write(args.actor):
        room = get_room(store, args.room)
        cursor = store.conn.execute(
            "INSERT INTO housekeeping_tasks (room_id, kind, status,"
            " due_on, notes, actor, created_at)"
            " VALUES (?, ?, 'pending', ?, ?, ?, ?)",
            (
                room["id"],
                kind,
                due.isoformat(),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        task_id = int(cursor.lastrowid or 0)
        store.audit(
            args.actor,
            "stay_task_add",
            "guest_rooms",
            int(room["id"]),
            {"room": room["code"], "kind": kind, "task_id": task_id},
        )
    result = task_list(store, args)
    result["task_id"] = task_id
    return result


def task_done(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        task = store.one("SELECT * FROM housekeeping_tasks WHERE id = ?", (args.task,))
        if task is None:
            raise NotFoundError(f"no housekeeping task {args.task}")
        if task["status"] != "pending":
            raise TransitionError(f"task {args.task} is already done")
        store.conn.execute(
            "UPDATE housekeeping_tasks SET status = 'done',"
            " done_on = ? WHERE id = ?",
            (on.isoformat(), task["id"]),
        )
        store.audit(
            args.actor,
            "stay_task_done",
            "guest_rooms",
            int(task["room_id"]),
            {"task_id": int(task["id"]), "kind": task["kind"]},
        )
    return {"task_id": int(args.task), "status": "done", "done_on": on.isoformat()}


def task_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT t.*, r.code AS room_code FROM housekeeping_tasks t"
        " JOIN guest_rooms r ON r.id = t.room_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if getattr(args, "room", None):
        sql += " AND t.room_id = ?"
        params.append(int(get_room(store, args.room)["id"]))
    if getattr(args, "status", None):
        sql += " AND t.status = ?"
        params.append(require_choice(args.status, "status", ("pending", "done")))
    rows = store.all(sql + " ORDER BY t.due_on, t.id", tuple(params))
    return {
        "tasks": [
            {
                "task_id": int(row["id"]),
                "room": row["room_code"],
                "kind": row["kind"],
                "status": row["status"],
                "due_on": row["due_on"],
                "done_on": row["done_on"],
                "notes": row["notes"],
            }
            for row in rows
        ],
        "count": len(rows),
    }


def show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    stay = get_stay(store, args.code)
    extras = [
        {
            "item": row["item"],
            "quantity": int(row["quantity"]),
            "unit_price": format_money(int(row["unit_price_cents"])),
            "line_total": format_money(
                int(row["quantity"]) * int(row["unit_price_cents"])
            ),
        }
        for row in store.all(
            "SELECT * FROM stay_extras WHERE stay_id = ? ORDER BY id",
            (stay["id"],),
        )
    ]
    payments = [
        {
            "kind": row["kind"],
            "amount": format_money(int(row["amount_cents"])),
            "amount_cents": int(row["amount_cents"]),
            "method": row["method"],
            "paid_on": row["paid_on"],
        }
        for row in store.all(
            "SELECT * FROM stay_payments WHERE stay_id = ? ORDER BY id",
            (stay["id"],),
        )
    ]
    return {"stay": stay_view(store, stay), "extras": extras, "payments": payments}


def stay_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM guest_stays WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", STAY_STATUSES))
    if args.room:
        sql += " AND room_id = ?"
        params.append(int(get_room(store, args.room)["id"]))
    rows = store.all(sql + " ORDER BY check_in, code", tuple(params))
    views = [stay_view(store, row) for row in rows]
    return {"stays": views, "count": len(views)}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    rows = store.all("SELECT * FROM guest_stays ORDER BY check_in, code")
    views = [stay_view(store, row) for row in rows]
    completed = [v for v in views if v["status"] == "completed"]
    room_nights = sum(int(v["nights"]) for v in completed)
    room_revenue = sum(int(v["room_total_cents"]) for v in completed)
    total_revenue = sum(int(v["total_cents"]) for v in completed)
    active_rooms = int(
        store.scalar("SELECT COUNT(*) FROM guest_rooms WHERE status = 'active'") or 0
    )
    # Occupancy over the trailing 30 nights ending on the report date.
    window_start = on - timedelta(days=29)
    sold = 0
    for row in rows:
        if row["status"] not in ("completed", "checked_in"):
            continue
        first = max(date.fromisoformat(str(row["check_in"])), window_start)
        last = min(date.fromisoformat(str(row["check_out"])), on + timedelta(days=1))
        sold += max(0, (last - first).days)
    settled = [v for v in views if v["status"] in ("completed", "no_show")]
    dirty = [
        str(row["code"])
        for row in store.all(
            "SELECT DISTINCT r.code FROM guest_rooms r"
            " JOIN housekeeping_tasks t ON t.room_id = r.id"
            " WHERE t.status = 'pending' ORDER BY r.code"
        )
    ]
    return {
        "as_of": on.isoformat(),
        "rooms": active_rooms,
        "stays": len(views),
        "booked": sum(1 for v in views if v["status"] == "booked"),
        "checked_in": sum(1 for v in views if v["status"] == "checked_in"),
        "completed": len(completed),
        "cancelled": sum(1 for v in views if v["status"] == "cancelled"),
        "no_shows": sum(1 for v in views if v["status"] == "no_show"),
        "no_show_percent": percent(
            sum(1 for v in views if v["status"] == "no_show"), len(settled)
        ),
        "room_nights_sold": room_nights,
        "room_revenue": format_money(room_revenue),
        "total_revenue": format_money(total_revenue),
        "total_revenue_cents": total_revenue,
        "average_daily_rate": format_money(
            room_revenue // room_nights if room_nights else 0
        ),
        "occupancy_percent_30d": percent(sold, active_rooms * 30),
        "forfeited_total": format_money(
            int(
                store.scalar(
                    "SELECT COALESCE(SUM(forfeited_cents), 0)" " FROM guest_stays"
                )
                or 0
            )
        ),
        "refunds_owed": format_money(sum(int(v["refund_owed_cents"]) for v in views)),
        "dirty_rooms": dirty,
        "arrivals": [
            {
                "code": v["code"],
                "room": v["room"],
                "guest": v["guest"],
                "check_in": v["check_in"],
                "check_out": v["check_out"],
                "nights": v["nights"],
            }
            for v in views
            if v["status"] == "booked" and str(v["check_in"]) >= on.isoformat()
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    stay = sub.add_parser(
        "stay", help="guest rooms, seasonal rates and stays"
    ).add_subparsers(dest="stay_command", required=True)

    p = stay.add_parser("room-add", help="add a guest room")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", default="room", choices=ROOM_KINDS)
    p.add_argument("--max-guests", type=int, required=True)
    p.add_argument("--base-rate", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=room_add)

    p = stay.add_parser("room-retire", help="retire a room")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=room_retire)

    p = stay.add_parser("rooms", help="list guest rooms")
    p.add_argument("--status")
    p.add_argument("--on")
    p.set_defaults(handler=room_list)

    p = stay.add_parser("rate-add", help="add a seasonal rate window")
    p.add_argument("--room", required=True)
    p.add_argument("--label", required=True)
    p.add_argument("--starts-on", required=True)
    p.add_argument("--ends-on", required=True)
    p.add_argument("--nightly", required=True)
    p.set_defaults(handler=rate_add)

    p = stay.add_parser("rates", help="list seasonal rates")
    p.add_argument("--room", required=True)
    p.set_defaults(handler=rate_list)

    p = stay.add_parser("book", help="book a stay")
    p.add_argument("code")
    p.add_argument("--room", required=True)
    p.add_argument("--guest", required=True)
    p.add_argument("--guests", type=int, default=2)
    p.add_argument("--check-in", required=True)
    p.add_argument("--check-out", required=True)
    p.add_argument("--booked-on")
    p.add_argument("--notes")
    p.set_defaults(handler=book)

    for name, handler, help_text in (
        ("pay", pay, "pay deposit or balance"),
        ("refund", refund, "pay out a cancellation refund"),
    ):
        p = stay.add_parser(name, help=help_text)
        p.add_argument("code")
        p.add_argument("--amount", required=True)
        p.add_argument("--method", default="card", choices=PAYMENT_METHODS)
        p.add_argument("--on")
        p.set_defaults(handler=handler)

    p = stay.add_parser("check-in", help="check a guest in")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=check_in)

    p = stay.add_parser("extra", help="charge an extra to the stay")
    p.add_argument("code")
    p.add_argument("--item", required=True)
    p.add_argument("--quantity", type=int, default=1)
    p.add_argument("--unit-price", required=True)
    p.set_defaults(handler=extra)

    p = stay.add_parser("extend", help="extend the checkout date")
    p.add_argument("code")
    p.add_argument("--check-out", required=True)
    p.set_defaults(handler=extend)

    p = stay.add_parser("check-out", help="check out, settle, queue cleaning")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=check_out)

    p = stay.add_parser("cancel", help="cancel with refund ladder")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=cancel)

    p = stay.add_parser("no-show", help="mark a guest no-show")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=no_show)

    p = stay.add_parser("task-add", help="add a housekeeping task")
    p.add_argument("--room", required=True)
    p.add_argument("--kind", default="clean", choices=TASK_KINDS)
    p.add_argument("--due-on")
    p.add_argument("--notes")
    p.add_argument("--status")
    p.set_defaults(handler=task_add)

    p = stay.add_parser("task-done", help="complete a housekeeping task")
    p.add_argument("--task", type=int, required=True)
    p.add_argument("--on")
    p.set_defaults(handler=task_done)

    p = stay.add_parser("tasks", help="list housekeeping tasks")
    p.add_argument("--room")
    p.add_argument("--status")
    p.set_defaults(handler=task_list)

    p = stay.add_parser("show", help="show a stay with extras")
    p.add_argument("code")
    p.set_defaults(handler=show)

    p = stay.add_parser("list", help="list stays")
    p.add_argument("--status")
    p.add_argument("--room")
    p.set_defaults(handler=stay_list)

    p = stay.add_parser("report", help="room nights, ADR, occupancy")
    p.add_argument("--on")
    p.set_defaults(handler=report)
