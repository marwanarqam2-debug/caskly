"""Winery restaurant: tables, menu, reservations and service.

The terrace restaurant is where most visitors meet the estate's
wines, and its book has rules a plain register would miss:

* a table has seats and an area; a party larger than the table
  cannot book it, and a retired table takes no new reservations
  (nor can it retire under future bookings);
* dishes carry a course, a price and a plate cost, so food-cost
  percent is known before the month ends; repricing a dish never
  rewrites lines already ordered -- each line freezes price and
  cost at the moment it is ordered;
* a reservation holds one table for one slot (lunch or dinner) on
  one day -- enforced in the schema as well as in code -- and a
  per-person deposit is due up front; payments before seating are
  capped at that deposit;
* service is a state machine: booked, then seated on the day,
  lines move ordered -> fired -> served (or voided before firing),
  and completion requires every line settled and the bill paid;
* the bill is the served-and-fired lines plus a service percent
  frozen on the reservation; tips are ledgered separately and
  never count toward the bill;
* cancellation refunds the deposit on a notice ladder, a no-show
  forfeits whatever deposit was paid, and refunds pay out through
  the same ledger, capped at what is owed.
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

AREAS = ("terrace", "barrel_hall", "garden", "private")
COURSES = ("starter", "main", "dessert", "wine", "coffee")
SLOTS = ("lunch", "dinner")
RESERVATION_STATUSES = ("booked", "seated", "completed", "cancelled", "no_show")
LINE_STATUSES = ("ordered", "fired", "served", "voided")
PAYMENT_METHODS = ("cash", "card", "transfer")
# (minimum days of notice, deposit refund percent), best first.
CANCEL_TIERS = ((2, 100), (1, 50), (0, 0))


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def cancel_refund_percent(days_notice: int) -> int:
    for minimum, pct in CANCEL_TIERS:
        if days_notice >= minimum:
            return pct
    return 0  # pragma: no cover - the 0 tier always matches


def get_table(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM dining_tables WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no dining table {ref!r}")
    return row


def get_dish(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM menu_dishes WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no menu dish {ref!r}")
    return row


def get_reservation(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM reservations WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no reservation {ref!r}")
    return row


def _ledger(store: Store, reservation_id: int, kind: str) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM reservation_payments"
            " WHERE reservation_id = ? AND kind = ?",
            (reservation_id, kind),
        )
        or 0
    )


def _lines(store: Store, reservation_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT l.*, d.code AS dish_code, d.name AS dish_name, d.course"
        " FROM reservation_lines l JOIN menu_dishes d ON d.id = l.dish_id"
        " WHERE l.reservation_id = ? ORDER BY l.id",
        (reservation_id,),
    )


def bill_totals(store: Store, reservation: sqlite3.Row) -> dict[str, int]:
    """Subtotal over non-voided lines, service, total and plate cost."""
    subtotal = 0
    cost = 0
    for line in _lines(store, int(reservation["id"])):
        if line["status"] == "voided":
            continue
        subtotal += int(line["quantity"]) * int(line["unit_price_cents"])
        cost += int(line["quantity"]) * int(line["unit_cost_cents"])
    service = (subtotal * int(reservation["service_percent"]) + 50) // 100
    return {
        "subtotal_cents": subtotal,
        "service_cents": service,
        "total_cents": subtotal + service,
        "cost_cents": cost,
    }


def reservation_view(store: Store, reservation: sqlite3.Row) -> dict[str, Any]:
    table = store.one(
        "SELECT * FROM dining_tables WHERE id = ?", (reservation["table_id"],)
    )
    totals = bill_totals(store, reservation)
    paid = _ledger(store, int(reservation["id"]), "payment")
    refunded = _ledger(store, int(reservation["id"]), "refund")
    tips = _ledger(store, int(reservation["id"]), "tip")
    deposit_due = int(reservation["deposit_due_cents"])
    refund_owed = int(reservation["refund_due_cents"]) - refunded
    return {
        "id": int(reservation["id"]),
        "code": reservation["code"],
        "table": None if table is None else table["code"],
        "guest": reservation["guest"],
        "party_size": int(reservation["party_size"]),
        "reserved_on": reservation["reserved_on"],
        "slot": reservation["slot"],
        "status": reservation["status"],
        "deposit_due": format_money(deposit_due),
        "deposit_due_cents": deposit_due,
        "deposit_paid": paid >= deposit_due,
        "subtotal": format_money(totals["subtotal_cents"]),
        "service_percent": int(reservation["service_percent"]),
        "service_charge": format_money(totals["service_cents"]),
        "total": format_money(totals["total_cents"]),
        "total_cents": totals["total_cents"],
        "plate_cost": format_money(totals["cost_cents"]),
        "food_cost_percent": percent(totals["cost_cents"], totals["subtotal_cents"]),
        "paid": format_money(paid),
        "paid_cents": paid,
        "balance_outstanding": format_money(max(0, totals["total_cents"] - paid)),
        "balance_outstanding_cents": max(0, totals["total_cents"] - paid),
        "tips": format_money(tips),
        "tips_cents": tips,
        "refund_due": format_money(int(reservation["refund_due_cents"])),
        "refunded": format_money(refunded),
        "refund_owed": format_money(max(0, refund_owed)),
        "refund_owed_cents": max(0, refund_owed),
        "forfeited": format_money(int(reservation["forfeited_cents"])),
        "booked_on": reservation["booked_on"],
        "notes": reservation["notes"],
    }


def table_view(store: Store, table: sqlite3.Row, on: date) -> dict[str, Any]:
    upcoming = int(
        store.scalar(
            "SELECT COUNT(*) FROM reservations WHERE table_id = ?"
            " AND status = 'booked' AND reserved_on >= ?",
            (table["id"], on.isoformat()),
        )
        or 0
    )
    return {
        "id": int(table["id"]),
        "code": table["code"],
        "name": table["name"],
        "area": table["area"],
        "seats": int(table["seats"]),
        "status": table["status"],
        "upcoming_bookings": upcoming,
        "notes": table["notes"],
    }


def dish_view(dish: sqlite3.Row) -> dict[str, Any]:
    price = int(dish["price_cents"])
    cost = int(dish["cost_cents"])
    return {
        "id": int(dish["id"]),
        "code": dish["code"],
        "name": dish["name"],
        "course": dish["course"],
        "price": format_money(price),
        "price_cents": price,
        "plate_cost": format_money(cost),
        "margin": format_money(price - cost),
        "food_cost_percent": percent(cost, price),
        "status": dish["status"],
        "allergens": dish["allergens"],
    }


def table_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    area = require_choice(args.area, "area", AREAS)
    seats = require_int(args.seats, "seats", minimum=1, maximum=100)
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO dining_tables (code, name, area, seats,"
                " status, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, 'active', ?, ?, ?)",
                (
                    code,
                    name,
                    area,
                    seats,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"dining table {code!r} already exists"
            ) from exc
        table = get_table(store, code)
        store.audit(
            args.actor,
            "restaurant_table_add",
            "dining_tables",
            int(table["id"]),
            {"code": code, "seats": seats},
        )
    return {"table": table_view(store, get_table(store, code), date.today())}


def table_retire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        table = get_table(store, args.code)
        if table["status"] != "active":
            raise TransitionError(f"table {table['code']} is already retired")
        future = int(
            store.scalar(
                "SELECT COUNT(*) FROM reservations WHERE table_id = ?"
                " AND status IN ('booked', 'seated') AND reserved_on >= ?",
                (table["id"], on.isoformat()),
            )
            or 0
        )
        if future:
            raise TransitionError(
                f"table {table['code']} has {future} upcoming"
                " reservation(s); honour or move them before retiring it"
            )
        store.conn.execute(
            "UPDATE dining_tables SET status = 'retired' WHERE id = ?",
            (table["id"],),
        )
        store.audit(
            args.actor,
            "restaurant_table_retire",
            "dining_tables",
            int(table["id"]),
            {"code": table["code"]},
        )
    return {"table": table_view(store, get_table(store, args.code), on)}


def table_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    sql = "SELECT * FROM dining_tables WHERE 1 = 1"
    params: list[Any] = []
    if args.area:
        sql += " AND area = ?"
        params.append(require_choice(args.area, "area", AREAS))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", ("active", "retired")))
    rows = store.all(sql + " ORDER BY area, code", tuple(params))
    views = [table_view(store, row, on) for row in rows]
    return {"tables": views, "count": len(views)}


def dish_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    course = require_choice(args.course, "course", COURSES)
    price = parse_money(args.price, "price")
    cost = parse_money(args.cost, "cost")
    if price <= 0:
        raise ValidationError("price must be positive")
    if cost < 0:
        raise ValidationError("cost cannot be negative")
    if cost > price:
        raise ValidationError("plate cost cannot exceed the menu price")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO menu_dishes (code, name, course, price_cents,"
                " cost_cents, status, allergens, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                (
                    code,
                    name,
                    course,
                    price,
                    cost,
                    optional_text(args.allergens),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"menu dish {code!r} already exists"
            ) from exc
        dish = get_dish(store, code)
        store.audit(
            args.actor,
            "restaurant_dish_add",
            "menu_dishes",
            int(dish["id"]),
            {"code": code, "course": course},
        )
    return {"dish": dish_view(get_dish(store, code))}


def dish_reprice(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    price = parse_money(args.price, "price")
    if price <= 0:
        raise ValidationError("price must be positive")
    with store.write(args.actor):
        dish = get_dish(store, args.code)
        if dish["status"] != "active":
            raise TransitionError(f"dish {dish['code']} is retired from the menu")
        if price < int(dish["cost_cents"]):
            raise ValidationError("price cannot drop below the plate cost")
        store.conn.execute(
            "UPDATE menu_dishes SET price_cents = ? WHERE id = ?",
            (price, dish["id"]),
        )
        store.audit(
            args.actor,
            "restaurant_dish_reprice",
            "menu_dishes",
            int(dish["id"]),
            {"code": dish["code"], "price_cents": price},
        )
    return {"dish": dish_view(get_dish(store, args.code))}


def dish_retire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        dish = get_dish(store, args.code)
        if dish["status"] != "active":
            raise TransitionError(f"dish {dish['code']} is already retired")
        open_lines = int(
            store.scalar(
                "SELECT COUNT(*) FROM reservation_lines WHERE dish_id = ?"
                " AND status IN ('ordered', 'fired')",
                (dish["id"],),
            )
            or 0
        )
        if open_lines:
            raise TransitionError(
                f"dish {dish['code']} has {open_lines} line(s) still in"
                " service; serve or void them before retiring it"
            )
        store.conn.execute(
            "UPDATE menu_dishes SET status = 'retired' WHERE id = ?",
            (dish["id"],),
        )
        store.audit(
            args.actor,
            "restaurant_dish_retire",
            "menu_dishes",
            int(dish["id"]),
            {"code": dish["code"]},
        )
    return {"dish": dish_view(get_dish(store, args.code))}


def menu_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM menu_dishes WHERE 1 = 1"
    params: list[Any] = []
    if args.course:
        sql += " AND course = ?"
        params.append(require_choice(args.course, "course", COURSES))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", ("active", "retired")))
    rows = store.all(sql + " ORDER BY course, name", tuple(params))
    views = [dish_view(row) for row in rows]
    return {"dishes": views, "count": len(views)}


def book(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    guest = require_text(args.guest, "guest")
    party = require_int(args.party_size, "party-size", minimum=1, maximum=100)
    reserved_on = parse_date(args.reserved_on, "reserved-on")
    booked_on = (
        parse_date(args.booked_on, "booked-on") if args.booked_on else date.today()
    )
    slot = require_choice(args.slot, "slot", SLOTS)
    deposit_each = parse_money(args.deposit_per_person, "deposit-per-person")
    if deposit_each < 0:
        raise ValidationError("deposit-per-person cannot be negative")
    service = require_int(
        args.service_percent, "service-percent", minimum=0, maximum=50
    )
    if reserved_on < booked_on:
        raise ValidationError("reserved-on cannot be before the booking date")
    with store.write(args.actor):
        table = get_table(store, args.table)
        if table["status"] != "active":
            raise TransitionError(
                f"table {table['code']} is retired and takes no reservations"
            )
        if party > int(table["seats"]):
            raise ConflictError(
                f"party of {party} does not fit table {table['code']}"
                f" with {table['seats']} seats"
            )
        clash = store.one(
            "SELECT code FROM reservations WHERE table_id = ?"
            " AND reserved_on = ? AND slot = ?"
            " AND status IN ('booked', 'seated')",
            (table["id"], reserved_on.isoformat(), slot),
        )
        if clash is not None:
            raise ConflictError(
                f"table {table['code']} is already held for {slot} on"
                f" {reserved_on.isoformat()} by {clash['code']}"
            )
        try:
            store.conn.execute(
                "INSERT INTO reservations (code, table_id, guest,"
                " party_size, reserved_on, slot, status,"
                " deposit_due_cents, service_percent, booked_on,"
                " notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'booked', ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    table["id"],
                    guest,
                    party,
                    reserved_on.isoformat(),
                    slot,
                    deposit_each * party,
                    service,
                    booked_on.isoformat(),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"reservation {code!r} already exists"
            ) from exc
        reservation = get_reservation(store, code)
        store.audit(
            args.actor,
            "restaurant_book",
            "reservations",
            int(reservation["id"]),
            {"code": code, "table": table["code"], "slot": slot},
        )
    return {"reservation": reservation_view(store, get_reservation(store, code))}


def _pay(store: Store, args: argparse.Namespace, kind: str) -> dict[str, Any]:
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    method = require_choice(args.method, "method", PAYMENT_METHODS)
    on = _on(args)
    with store.write(args.actor):
        reservation = get_reservation(store, args.code)
        view = reservation_view(store, reservation)
        if kind == "payment":
            if reservation["status"] not in ("booked", "seated"):
                raise TransitionError(
                    f"reservation {reservation['code']} is"
                    f" {reservation['status']}; it takes no payments"
                )
            if reservation["status"] == "booked":
                cap = int(view["deposit_due_cents"]) - int(view["paid_cents"])
                what = "deposit still due"
            else:
                cap = int(view["balance_outstanding_cents"])
                what = "bill outstanding"
            if amount > cap:
                raise InsufficientError(
                    f"payment {format_money(amount)} exceeds the"
                    f" {format_money(max(0, cap))} {what} on"
                    f" reservation {reservation['code']}"
                )
        elif kind == "tip":
            if reservation["status"] not in ("seated", "completed"):
                raise TransitionError("tips are recorded once the party is seated")
        else:  # refund
            if reservation["status"] != "cancelled":
                raise TransitionError(
                    f"reservation {reservation['code']} is"
                    f" {reservation['status']}; refunds only follow"
                    " a cancellation"
                )
            owed = int(view["refund_owed_cents"])
            if amount > owed:
                raise InsufficientError(
                    f"refund {format_money(amount)} exceeds the"
                    f" {format_money(owed)} refund owed on"
                    f" reservation {reservation['code']}"
                )
        store.conn.execute(
            "INSERT INTO reservation_payments (reservation_id, kind,"
            " amount_cents, method, paid_on, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                reservation["id"],
                kind,
                amount,
                method,
                on.isoformat(),
                args.actor,
                now_iso(),
            ),
        )
        store.audit(
            args.actor,
            f"restaurant_{kind}",
            "reservations",
            int(reservation["id"]),
            {"code": reservation["code"], "amount_cents": amount},
        )
    return {"reservation": reservation_view(store, get_reservation(store, args.code))}


def pay(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _pay(store, args, "payment")


def tip(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _pay(store, args, "tip")


def refund(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _pay(store, args, "refund")


def seat(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        reservation = get_reservation(store, args.code)
        if reservation["status"] != "booked":
            raise TransitionError(
                f"reservation {reservation['code']} is"
                f" {reservation['status']}; only a booked party seats"
            )
        if on.isoformat() != str(reservation["reserved_on"]):
            raise TransitionError(
                f"reservation {reservation['code']} is for"
                f" {reservation['reserved_on']}; it seats that day"
            )
        view = reservation_view(store, reservation)
        if not view["deposit_paid"]:
            raise TransitionError(
                f"reservation {reservation['code']} still owes its"
                f" {view['deposit_due']} deposit; settle it before"
                " seating"
            )
        store.conn.execute(
            "UPDATE reservations SET status = 'seated' WHERE id = ?",
            (reservation["id"],),
        )
        store.audit(
            args.actor,
            "restaurant_seat",
            "reservations",
            int(reservation["id"]),
            {"code": reservation["code"]},
        )
    return {"reservation": reservation_view(store, get_reservation(store, args.code))}


def order(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    quantity = require_int(args.quantity, "quantity", minimum=1, maximum=200)
    with store.write(args.actor):
        reservation = get_reservation(store, args.code)
        if reservation["status"] != "seated":
            raise TransitionError(
                f"reservation {reservation['code']} is"
                f" {reservation['status']}; orders need a seated party"
            )
        dish = get_dish(store, args.dish)
        if dish["status"] != "active":
            raise TransitionError(f"dish {dish['code']} is retired from the menu")
        cursor = store.conn.execute(
            "INSERT INTO reservation_lines (reservation_id, dish_id,"
            " quantity, unit_price_cents, unit_cost_cents, status,"
            " notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, 'ordered', ?, ?, ?)",
            (
                reservation["id"],
                dish["id"],
                quantity,
                dish["price_cents"],
                dish["cost_cents"],
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        line_id = int(cursor.lastrowid or 0)
        store.audit(
            args.actor,
            "restaurant_order",
            "reservations",
            int(reservation["id"]),
            {
                "code": reservation["code"],
                "dish": dish["code"],
                "quantity": quantity,
                "line_id": line_id,
            },
        )
    result = show(store, args)
    result["line_id"] = line_id
    return result


def _line_transition(
    store: Store, args: argparse.Namespace, expected: str, new: str, verb: str
) -> dict[str, Any]:
    with store.write(args.actor):
        reservation = get_reservation(store, args.code)
        if reservation["status"] != "seated":
            raise TransitionError(
                f"reservation {reservation['code']} is"
                f" {reservation['status']}; the kitchen only works"
                " a seated table"
            )
        line = store.one(
            "SELECT * FROM reservation_lines WHERE id = ?" " AND reservation_id = ?",
            (args.line, reservation["id"]),
        )
        if line is None:
            raise NotFoundError(
                f"no line {args.line} on reservation {reservation['code']}"
            )
        if line["status"] != expected:
            raise TransitionError(
                f"line {args.line} is {line['status']}; only an"
                f" {expected} line can {verb}"
            )
        store.conn.execute(
            "UPDATE reservation_lines SET status = ? WHERE id = ?",
            (new, line["id"]),
        )
        store.audit(
            args.actor,
            f"restaurant_{verb}",
            "reservations",
            int(reservation["id"]),
            {"code": reservation["code"], "line_id": int(line["id"])},
        )
    return show(store, args)


def fire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _line_transition(store, args, "ordered", "fired", "fire")


def serve(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _line_transition(store, args, "fired", "served", "serve")


def void_line(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _line_transition(store, args, "ordered", "voided", "void")


def cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        reservation = get_reservation(store, args.code)
        if reservation["status"] != "booked":
            raise TransitionError(
                f"reservation {reservation['code']} is"
                f" {reservation['status']}; only a booked reservation"
                " cancels"
            )
        reserved_on = date.fromisoformat(str(reservation["reserved_on"]))
        if on > reserved_on:
            raise ValidationError("cancellation date is after the reserved date")
        paid = _ledger(store, int(reservation["id"]), "payment")
        pct = cancel_refund_percent((reserved_on - on).days)
        refund_due = (paid * pct + 50) // 100
        store.conn.execute(
            "UPDATE reservations SET status = 'cancelled',"
            " refund_due_cents = ?, forfeited_cents = ? WHERE id = ?",
            (refund_due, paid - refund_due, reservation["id"]),
        )
        store.audit(
            args.actor,
            "restaurant_cancel",
            "reservations",
            int(reservation["id"]),
            {
                "code": reservation["code"],
                "refund_percent": pct,
                "refund_due_cents": refund_due,
            },
        )
    return {"reservation": reservation_view(store, get_reservation(store, args.code))}


def no_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        reservation = get_reservation(store, args.code)
        if reservation["status"] != "booked":
            raise TransitionError(
                f"reservation {reservation['code']} is"
                f" {reservation['status']}; only a booked party can"
                " no-show"
            )
        if on < date.fromisoformat(str(reservation["reserved_on"])):
            raise TransitionError(
                f"reservation {reservation['code']} is for"
                f" {reservation['reserved_on']}; the party still has"
                " its day to arrive"
            )
        paid = _ledger(store, int(reservation["id"]), "payment")
        store.conn.execute(
            "UPDATE reservations SET status = 'no_show',"
            " forfeited_cents = ? WHERE id = ?",
            (paid, reservation["id"]),
        )
        store.audit(
            args.actor,
            "restaurant_no_show",
            "reservations",
            int(reservation["id"]),
            {"code": reservation["code"], "forfeited_cents": paid},
        )
    return {"reservation": reservation_view(store, get_reservation(store, args.code))}


def complete(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        reservation = get_reservation(store, args.code)
        if reservation["status"] != "seated":
            raise TransitionError(
                f"reservation {reservation['code']} is"
                f" {reservation['status']}; only a seated party"
                " completes"
            )
        lines = _lines(store, int(reservation["id"]))
        open_lines = [line for line in lines if line["status"] in ("ordered", "fired")]
        if open_lines:
            raise TransitionError(
                f"reservation {reservation['code']} has"
                f" {len(open_lines)} line(s) still in the kitchen;"
                " serve or void them first"
            )
        if not any(line["status"] == "served" for line in lines):
            raise TransitionError(
                f"reservation {reservation['code']} was served"
                " nothing; cancel or no-show it instead"
            )
        view = reservation_view(store, reservation)
        outstanding = int(view["balance_outstanding_cents"])
        if outstanding:
            raise TransitionError(
                f"reservation {reservation['code']} still owes"
                f" {format_money(outstanding)}; settle the bill"
                " before completing"
            )
        store.conn.execute(
            "UPDATE reservations SET status = 'completed' WHERE id = ?",
            (reservation["id"],),
        )
        store.audit(
            args.actor,
            "restaurant_complete",
            "reservations",
            int(reservation["id"]),
            {"code": reservation["code"]},
        )
    return {"reservation": reservation_view(store, get_reservation(store, args.code))}


def show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reservation = get_reservation(store, args.code)
    lines = [
        {
            "line_id": int(line["id"]),
            "dish": line["dish_code"],
            "name": line["dish_name"],
            "course": line["course"],
            "quantity": int(line["quantity"]),
            "unit_price": format_money(int(line["unit_price_cents"])),
            "line_total": format_money(
                int(line["quantity"]) * int(line["unit_price_cents"])
            ),
            "status": line["status"],
        }
        for line in _lines(store, int(reservation["id"]))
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
            "SELECT * FROM reservation_payments WHERE reservation_id = ?"
            " ORDER BY id",
            (reservation["id"],),
        )
    ]
    return {
        "reservation": reservation_view(store, reservation),
        "lines": lines,
        "payments": payments,
    }


def reservation_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM reservations WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", RESERVATION_STATUSES))
    if args.on:
        sql += " AND reserved_on = ?"
        params.append(parse_date(args.on, "on").isoformat())
    rows = store.all(sql + " ORDER BY reserved_on, slot, code", tuple(params))
    views = [reservation_view(store, row) for row in rows]
    return {"reservations": views, "count": len(views)}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    rows = store.all("SELECT * FROM reservations ORDER BY reserved_on, code")
    views = [reservation_view(store, row) for row in rows]
    completed = [v for v in views if v["status"] == "completed"]
    covers = sum(int(v["party_size"]) for v in completed)
    revenue = sum(int(v["total_cents"]) for v in completed)
    subtotal = sum(
        bill_totals(store, row)["subtotal_cents"]
        for row in rows
        if row["status"] == "completed"
    )
    cost = sum(
        bill_totals(store, row)["cost_cents"]
        for row in rows
        if row["status"] == "completed"
    )
    by_course: dict[str, dict[str, Any]] = {}
    for row in store.all(
        "SELECT d.course, SUM(l.quantity) AS qty,"
        " SUM(l.quantity * l.unit_price_cents) AS cents"
        " FROM reservation_lines l"
        " JOIN menu_dishes d ON d.id = l.dish_id"
        " JOIN reservations r ON r.id = l.reservation_id"
        " WHERE r.status = 'completed' AND l.status = 'served'"
        " GROUP BY d.course"
    ):
        by_course[str(row["course"])] = {
            "quantity": int(row["qty"] or 0),
            "revenue": format_money(int(row["cents"] or 0)),
            "revenue_cents": int(row["cents"] or 0),
        }
    settled = [v for v in views if v["status"] in ("completed", "no_show")]
    return {
        "as_of": on.isoformat(),
        "tables": int(store.scalar("SELECT COUNT(*) FROM dining_tables") or 0),
        "dishes": int(
            store.scalar("SELECT COUNT(*) FROM menu_dishes WHERE status = 'active'")
            or 0
        ),
        "reservations": len(views),
        "booked": sum(1 for v in views if v["status"] == "booked"),
        "completed": len(completed),
        "cancelled": sum(1 for v in views if v["status"] == "cancelled"),
        "no_shows": sum(1 for v in views if v["status"] == "no_show"),
        "no_show_percent": percent(
            sum(1 for v in views if v["status"] == "no_show"), len(settled)
        ),
        "covers": covers,
        "revenue": format_money(revenue),
        "revenue_cents": revenue,
        "average_spend_per_cover": format_money(revenue // covers if covers else 0),
        "food_cost_percent": percent(cost, subtotal),
        "tips_total": format_money(sum(int(v["tips_cents"]) for v in views)),
        "forfeited_total": format_money(
            int(
                store.scalar(
                    "SELECT COALESCE(SUM(forfeited_cents), 0)" " FROM reservations"
                )
                or 0
            )
        ),
        "refunds_owed": format_money(sum(int(v["refund_owed_cents"]) for v in views)),
        "upcoming": [
            {
                "code": v["code"],
                "table": v["table"],
                "guest": v["guest"],
                "reserved_on": v["reserved_on"],
                "slot": v["slot"],
                "party_size": v["party_size"],
            }
            for v in views
            if v["status"] == "booked" and str(v["reserved_on"]) >= on.isoformat()
        ],
        "by_course": by_course,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    rest = sub.add_parser(
        "restaurant", help="winery restaurant tables, menu and service"
    ).add_subparsers(dest="restaurant_command", required=True)

    p = rest.add_parser("table-add", help="add a dining table")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--area", default="terrace", choices=AREAS)
    p.add_argument("--seats", type=int, required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=table_add)

    p = rest.add_parser("table-retire", help="retire a table")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=table_retire)

    p = rest.add_parser("tables", help="list dining tables")
    p.add_argument("--area")
    p.add_argument("--status")
    p.add_argument("--on")
    p.set_defaults(handler=table_list)

    p = rest.add_parser("dish-add", help="add a menu dish")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--course", default="main", choices=COURSES)
    p.add_argument("--price", required=True)
    p.add_argument("--cost", required=True)
    p.add_argument("--allergens")
    p.set_defaults(handler=dish_add)

    p = rest.add_parser("dish-reprice", help="reprice a dish")
    p.add_argument("code")
    p.add_argument("--price", required=True)
    p.set_defaults(handler=dish_reprice)

    p = rest.add_parser("dish-retire", help="retire a dish")
    p.add_argument("code")
    p.set_defaults(handler=dish_retire)

    p = rest.add_parser("menu", help="list the menu")
    p.add_argument("--course")
    p.add_argument("--status")
    p.set_defaults(handler=menu_list)

    p = rest.add_parser("book", help="book a table for a slot")
    p.add_argument("code")
    p.add_argument("--table", required=True)
    p.add_argument("--guest", required=True)
    p.add_argument("--party-size", type=int, required=True)
    p.add_argument("--reserved-on", required=True)
    p.add_argument("--slot", default="dinner", choices=SLOTS)
    p.add_argument("--deposit-per-person", default="0")
    p.add_argument("--service-percent", type=int, default=10)
    p.add_argument("--booked-on")
    p.add_argument("--notes")
    p.set_defaults(handler=book)

    for name, handler, help_text in (
        ("pay", pay, "pay deposit or bill"),
        ("tip", tip, "record a tip"),
        ("refund", refund, "pay out a cancellation refund"),
    ):
        p = rest.add_parser(name, help=help_text)
        p.add_argument("code")
        p.add_argument("--amount", required=True)
        p.add_argument("--method", default="card", choices=PAYMENT_METHODS)
        p.add_argument("--on")
        p.set_defaults(handler=handler)

    p = rest.add_parser("seat", help="seat a booked party")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=seat)

    p = rest.add_parser("order", help="order a dish")
    p.add_argument("code")
    p.add_argument("--dish", required=True)
    p.add_argument("--quantity", type=int, default=1)
    p.add_argument("--notes")
    p.set_defaults(handler=order)

    for name, handler, help_text in (
        ("fire", fire, "fire an ordered line"),
        ("serve", serve, "serve a fired line"),
        ("void", void_line, "void an ordered line"),
    ):
        p = rest.add_parser(name, help=help_text)
        p.add_argument("code")
        p.add_argument("--line", type=int, required=True)
        p.set_defaults(handler=handler)

    p = rest.add_parser("cancel", help="cancel with deposit ladder")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=cancel)

    p = rest.add_parser("no-show", help="mark a party no-show")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=no_show)

    p = rest.add_parser("complete", help="complete a settled table")
    p.add_argument("code")
    p.set_defaults(handler=complete)

    p = rest.add_parser("show", help="show a reservation and bill")
    p.add_argument("code")
    p.set_defaults(handler=show)

    p = rest.add_parser("list", help="list reservations")
    p.add_argument("--status")
    p.add_argument("--on")
    p.set_defaults(handler=reservation_list)

    p = rest.add_parser("report", help="covers, revenue, food cost")
    p.add_argument("--on")
    p.set_defaults(handler=report)
