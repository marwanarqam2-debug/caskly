"""Cellar-door tastings: bookings, capacity and bottles poured.

A tasting has a seat capacity and a per-seat fee. Bookings (for a
known customer or a named guest) hold seats until cancelled, so
the room can never be oversold; completing a tasting turns any
booking still merely ``booked`` into a no-show.

Bottles poured are drawn from finished stock: loose bottles first,
then by breaking available (unreserved) cases, with the remainder
of a broken case becoming loose. Reserved cases are never touched,
so a tasting cannot drink wine already promised to an order.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.customers import get_customer
from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.stock import get_stock
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    require_choice,
    require_code,
    require_int,
    require_text,
)

TASTING_STATUSES = ("scheduled", "completed", "cancelled")
BOOKING_STATUSES = ("booked", "attended", "no_show", "cancelled")
#: Booking statuses that still hold seats.
SEAT_HOLDING = ("booked", "attended")


def get_tasting(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM tastings WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no tasting {ref!r}")
    return row


def seats_taken(store: Store, tasting_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(seats), 0) FROM tasting_bookings"
            " WHERE tasting_id = ? AND status IN ('booked', 'attended')",
            (tasting_id,),
        )
        or 0
    )


def tasting_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    fee = int(data.pop("fee_cents"))
    data["fee_per_seat"] = format_money(fee)
    taken = seats_taken(store, int(row["id"]))
    data["seats_booked"] = taken
    data["seats_available"] = int(row["capacity"]) - taken
    data["fee_total_booked"] = format_money(fee * taken)
    bookings = store.all(
        "SELECT b.*, c.code AS customer_code FROM tasting_bookings b"
        " LEFT JOIN customers c ON c.id = b.customer_id"
        " WHERE b.tasting_id = ? ORDER BY b.id",
        (row["id"],),
    )
    data["bookings"] = [row_dict(booking) for booking in bookings]
    wines = store.all(
        "SELECT w.*, s.code AS stock_code, wl.code AS lot_code,"
        " wl.vintage AS lot_vintage FROM tasting_wines w"
        " JOIN finished_stock s ON s.id = w.stock_id"
        " JOIN wine_lots wl ON wl.id = s.lot_id"
        " WHERE w.tasting_id = ? ORDER BY w.id",
        (row["id"],),
    )
    data["wines"] = [row_dict(wine) for wine in wines]
    data["bottles_poured"] = sum(int(wine["bottles_opened"]) for wine in wines)
    return data


def add_tasting(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    on_date = parse_date(args.on, "on").isoformat()
    capacity = require_int(args.capacity, "capacity", minimum=1, maximum=1000)
    fee = parse_money(args.fee, "fee") if args.fee else 0
    if fee < 0:
        raise ValidationError("fee must not be negative")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO tastings (code, title, on_date, host,"
                " capacity, fee_cents, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.title, "title"),
                    on_date,
                    optional_text(args.host),
                    capacity,
                    fee,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"tasting {code!r} already exists"
            ) from exc
        tasting_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "tasting.add",
            "tasting",
            tasting_id,
            {"code": code, "on": on_date, "capacity": capacity},
        )
    return {"tasting": tasting_view(store, get_tasting(store, code))}


def list_tastings(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM tastings WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", TASTING_STATUSES))
    rows = store.all(sql + " ORDER BY on_date, id", tuple(params))
    return {"tastings": [tasting_view(store, row) for row in rows]}


def show_tasting(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"tasting": tasting_view(store, get_tasting(store, args.code))}


def book_tasting(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    tasting = get_tasting(store, args.code)
    if tasting["status"] != "scheduled":
        raise TransitionError(
            f"tasting {tasting['code']} is {tasting['status']};" " bookings are closed"
        )
    seats = require_int(args.seats, "seats", minimum=1)
    customer_id: int | None = None
    guest_name = optional_text(args.guest)
    if args.customer:
        customer = get_customer(store, args.customer)
        if customer["status"] != "active":
            raise TransitionError(f"customer {customer['code']} is suspended")
        customer_id = int(customer["id"])
        guest_name = guest_name or str(customer["name"])
    if not guest_name:
        raise ValidationError("a booking needs --customer or --guest")
    with store.write(args.actor):
        taken = seats_taken(store, int(tasting["id"]))
        if taken + seats > int(tasting["capacity"]):
            raise InsufficientError(
                f"tasting {tasting['code']} has"
                f" {int(tasting['capacity']) - taken} seat(s) left,"
                f" booking needs {seats}"
            )
        cur = store.conn.execute(
            "INSERT INTO tasting_bookings (tasting_id, customer_id,"
            " guest_name, seats, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                tasting["id"],
                customer_id,
                guest_name,
                seats,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        booking_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "tasting.book",
            "tasting",
            int(tasting["id"]),
            {"code": tasting["code"], "seats": seats, "guest": guest_name},
        )
    return {
        "booking_id": booking_id,
        "tasting": tasting_view(store, get_tasting(store, args.code)),
    }


def _booking_transition(
    store: Store, args: argparse.Namespace, target: str
) -> dict[str, Any]:
    booking = store.one(
        "SELECT b.*, t.code AS tasting_code, t.status AS tasting_status"
        " FROM tasting_bookings b JOIN tastings t ON t.id = b.tasting_id"
        " WHERE b.id = ?",
        (args.booking_id,),
    )
    if booking is None:
        raise NotFoundError(f"no tasting booking {args.booking_id}")
    if booking["status"] != "booked":
        raise TransitionError(
            f"booking {args.booking_id} is {booking['status']};"
            f" it cannot become {target}"
        )
    if target == "attended" and booking["tasting_status"] == "cancelled":
        raise TransitionError(f"tasting {booking['tasting_code']} is cancelled")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE tasting_bookings SET status = ? WHERE id = ?",
            (target, args.booking_id),
        )
        store.audit(
            args.actor,
            f"tasting.booking_{target}",
            "tasting",
            int(booking["tasting_id"]),
            {"booking": args.booking_id, "to": target},
        )
    return {
        "tasting": tasting_view(store, get_tasting(store, str(booking["tasting_code"])))
    }


def attend_booking(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _booking_transition(store, args, "attended")


def cancel_booking(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _booking_transition(store, args, "cancelled")


def pour_wine(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Open bottles for a tasting, drawing loose bottles then cases."""
    tasting = get_tasting(store, args.code)
    if tasting["status"] == "cancelled":
        raise TransitionError(f"tasting {tasting['code']} is cancelled")
    stock = get_stock(store, args.stock)
    bottles = require_int(args.bottles, "bottles", minimum=1)
    with store.write(args.actor):
        fresh = store.one("SELECT * FROM finished_stock WHERE id = ?", (stock["id"],))
        if fresh is None:  # pragma: no cover - FK guarantees the row
            raise NotFoundError(f"no finished stock {args.stock!r}")
        per_case = int(fresh["bottles_per_case"])
        loose = int(fresh["loose_bottles"])
        available_cases = int(fresh["cases_on_hand"]) - int(fresh["cases_reserved"])
        available_bottles = loose + available_cases * per_case
        if bottles > available_bottles:
            raise InsufficientError(
                f"stock {fresh['code']} has {available_bottles}"
                f" unreserved bottle(s), tasting needs {bottles}"
            )
        remaining = bottles
        from_loose = min(loose, remaining)
        loose -= from_loose
        remaining -= from_loose
        cases_broken = 0
        if remaining:
            cases_broken = -(-remaining // per_case)
            loose += cases_broken * per_case - remaining
        store.conn.execute(
            "UPDATE finished_stock SET cases_on_hand = cases_on_hand - ?,"
            " loose_bottles = ? WHERE id = ?",
            (cases_broken, loose, fresh["id"]),
        )
        try:
            store.conn.execute(
                "INSERT INTO tasting_wines (tasting_id, stock_id,"
                " bottles_opened, notes, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    tasting["id"],
                    fresh["id"],
                    bottles,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError:
            store.conn.execute(
                "UPDATE tasting_wines SET bottles_opened ="
                " bottles_opened + ? WHERE tasting_id = ? AND stock_id = ?",
                (bottles, tasting["id"], fresh["id"]),
            )
        store.audit(
            args.actor,
            "tasting.pour",
            "tasting",
            int(tasting["id"]),
            {
                "code": tasting["code"],
                "stock": fresh["code"],
                "bottles": bottles,
                "cases_broken": cases_broken,
            },
        )
    return {"tasting": tasting_view(store, get_tasting(store, args.code))}


def complete_tasting(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    tasting = get_tasting(store, args.code)
    if tasting["status"] != "scheduled":
        raise TransitionError(
            f"tasting {tasting['code']} is {tasting['status']};"
            " only a scheduled tasting can complete"
        )
    with store.write(args.actor):
        no_shows = store.conn.execute(
            "UPDATE tasting_bookings SET status = 'no_show'"
            " WHERE tasting_id = ? AND status = 'booked'",
            (tasting["id"],),
        ).rowcount
        store.conn.execute(
            "UPDATE tastings SET status = 'completed' WHERE id = ?",
            (tasting["id"],),
        )
        store.audit(
            args.actor,
            "tasting.complete",
            "tasting",
            int(tasting["id"]),
            {"code": tasting["code"], "no_shows": no_shows},
        )
    return {"tasting": tasting_view(store, get_tasting(store, args.code))}


def cancel_tasting(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    tasting = get_tasting(store, args.code)
    if tasting["status"] != "scheduled":
        raise TransitionError(
            f"tasting {tasting['code']} is {tasting['status']};"
            " only a scheduled tasting can be cancelled"
        )
    poured = int(
        store.scalar(
            "SELECT COALESCE(SUM(bottles_opened), 0) FROM tasting_wines"
            " WHERE tasting_id = ?",
            (tasting["id"],),
        )
        or 0
    )
    if poured:
        raise TransitionError(
            f"tasting {tasting['code']} already opened {poured}"
            " bottle(s); complete it instead of cancelling"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE tasting_bookings SET status = 'cancelled'"
            " WHERE tasting_id = ? AND status = 'booked'",
            (tasting["id"],),
        )
        store.conn.execute(
            "UPDATE tastings SET status = 'cancelled' WHERE id = ?",
            (tasting["id"],),
        )
        store.audit(
            args.actor,
            "tasting.cancel",
            "tasting",
            int(tasting["id"]),
            {"code": tasting["code"]},
        )
    return {"tasting": tasting_view(store, get_tasting(store, args.code))}


def register(sub: argparse._SubParsersAction[Any]) -> None:
    tasting = sub.add_parser("tasting", help="cellar-door tastings").add_subparsers(
        dest="tasting_command", required=True
    )
    p = tasting.add_parser("add", help="schedule a tasting")
    p.add_argument("code")
    p.add_argument("--title", required=True)
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--capacity", type=int, required=True)
    p.add_argument("--fee", help="per-seat fee USD")
    p.add_argument("--host")
    p.add_argument("--notes")
    p.set_defaults(handler=add_tasting)
    p = tasting.add_parser("list", help="list tastings")
    p.add_argument("--status", choices=TASTING_STATUSES)
    p.set_defaults(handler=list_tastings)
    p = tasting.add_parser("show", help="show a tasting with bookings/wines")
    p.add_argument("code")
    p.set_defaults(handler=show_tasting)
    p = tasting.add_parser("book", help="book seats")
    p.add_argument("code")
    p.add_argument("--seats", type=int, default=1)
    p.add_argument("--customer")
    p.add_argument("--guest")
    p.add_argument("--notes")
    p.set_defaults(handler=book_tasting)
    p = tasting.add_parser("attend", help="mark a booking attended")
    p.add_argument("booking_id", type=int)
    p.set_defaults(handler=attend_booking)
    p = tasting.add_parser("unbook", help="cancel a booking, freeing seats")
    p.add_argument("booking_id", type=int)
    p.set_defaults(handler=cancel_booking)
    p = tasting.add_parser("pour", help="open bottles from finished stock")
    p.add_argument("code")
    p.add_argument("--stock", required=True)
    p.add_argument("--bottles", type=int, required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=pour_wine)
    p = tasting.add_parser("complete", help="complete; booked becomes no-show")
    p.add_argument("code")
    p.set_defaults(handler=complete_tasting)
    p = tasting.add_parser("cancel", help="cancel a scheduled tasting")
    p.add_argument("code")
    p.set_defaults(handler=cancel_tasting)
