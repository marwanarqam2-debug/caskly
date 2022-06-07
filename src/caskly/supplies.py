"""Dry-goods and cellar supplies: lots, FEFO issuing, reorder watch.

Bottles, closures, labels, capsules, cartons, yeast, nutrients,
filter media and cleaning chemicals are stocked as dated lots. The
rules that make this more than a register:

* issuing draws first-expiry-first-out across available lots, so a
  yeast or SO2 lot near its date is used before a fresher one, and
  an expired lot is never issued -- it stays on the books, flagged,
  until it is adjusted out with a reason;
* a lot can be quarantined (suspect cork taint, damaged labels) and
  quarantined stock does not count as available for issuing;
* returns go back to the exact lot they came from and cannot exceed
  what that lot has net-issued;
* every supply carries a reorder level, and the report values what
  is on hand at lot cost, flags supplies at or below reorder, and
  lists lots expiring inside a horizon or already expired.

Quantities are integers in the supply's unit (``each`` for bottles
and closures, ``g``/``ml`` for cellar chemicals), and money is
integer USD cents per unit, so valuation is exact.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.bottling import get_run
from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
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

CATEGORIES = (
    "bottle",
    "closure",
    "label",
    "capsule",
    "carton",
    "yeast",
    "nutrient",
    "chemical",
    "filter",
    "cleaning",
    "other",
)
UNITS = ("each", "g", "kg", "ml", "l")
SUPPLY_STATUSES = ("active", "discontinued")
LOT_STATUSES = ("available", "quarantined", "void")
NEAR_EXPIRY_DAYS = 30


def get_supply(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM supplies WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no supply {ref!r}")
    return row


def _get_lot(store: Store, supply_id: int, lot_code: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM supply_lots WHERE supply_id = ?"
        " AND lot_code = ? COLLATE NOCASE",
        (supply_id, lot_code),
    )
    if row is None:
        raise NotFoundError(f"no lot {lot_code!r} for this supply")
    return row


def _lot_on_hand(store: Store, lot_id: int) -> int:
    received = int(
        store.scalar("SELECT quantity FROM supply_lots WHERE id = ?", (lot_id,)) or 0
    )
    moved = int(
        store.scalar(
            "SELECT COALESCE(SUM(quantity), 0) FROM supply_movements"
            " WHERE lot_id = ?",
            (lot_id,),
        )
        or 0
    )
    return received + moved


def _lot_view(store: Store, row: sqlite3.Row, as_of: date) -> dict[str, Any]:
    view = row_dict(row) or {}
    on_hand = _lot_on_hand(store, int(row["id"]))
    view["on_hand"] = on_hand
    view["value"] = format_money(on_hand * int(row["unit_cost_cents"]))
    expires = row["expires_on"]
    if expires:
        days = (parse_date(str(expires)) - as_of).days
        view["days_to_expiry"] = days
        view["expired"] = days < 0
        view["near_expiry"] = 0 <= days <= NEAR_EXPIRY_DAYS
    else:
        view["days_to_expiry"] = None
        view["expired"] = False
        view["near_expiry"] = False
    view["depleted"] = on_hand == 0
    return view


def _lots(store: Store, supply_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM supply_lots WHERE supply_id = ?"
        " ORDER BY expires_on IS NULL, expires_on, received_on, id",
        (supply_id,),
    )


def supply_view(store: Store, row: sqlite3.Row, as_of: date) -> dict[str, Any]:
    data = row_dict(row) or {}
    lots = [_lot_view(store, lot, as_of) for lot in _lots(store, int(row["id"]))]
    live = [lot for lot in lots if lot["status"] != "void"]
    on_hand = sum(int(lot["on_hand"]) for lot in live)
    available = sum(
        int(lot["on_hand"])
        for lot in live
        if lot["status"] == "available" and not lot["expired"]
    )
    data["lots"] = lots
    data["on_hand"] = on_hand
    data["available"] = available
    data["value_cents"] = sum(
        int(lot["on_hand"]) * int(lot["unit_cost_cents"]) for lot in live
    )
    data["value"] = format_money(int(data["value_cents"]))
    data["below_reorder"] = row["status"] == "active" and available <= int(
        row["reorder_level"]
    )
    return data


def add_supply(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    category = require_choice(args.category, "category", CATEGORIES)
    unit = require_choice(args.unit, "unit", UNITS)
    reorder = require_int(args.reorder_level, "reorder-level", minimum=0)
    shelf = (
        None
        if args.shelf_life_days is None
        else require_int(
            args.shelf_life_days, "shelf-life-days", minimum=1, maximum=3650
        )
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO supplies (code, name, category, unit,"
                " reorder_level, shelf_life_days, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.name, "name", max_len=200),
                    category,
                    unit,
                    reorder,
                    shelf,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"supply {code} already exists") from exc
        store.audit(
            args.actor,
            "supply.add",
            "supplies",
            int(cur.lastrowid or 0),
            {"code": code, "category": category, "unit": unit},
        )
    return {"supply": supply_view(store, get_supply(store, code), date.today())}


def receive(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    supply = get_supply(store, args.code)
    if supply["status"] != "active":
        raise TransitionError(
            f"supply {supply['code']} is discontinued; it cannot be received"
        )
    lot_code = require_code(args.lot, "lot")
    quantity = require_int(args.quantity, "quantity", minimum=1)
    received_on = parse_date(args.on, "on")
    unit_cost = parse_money(args.unit_cost, "unit-cost")
    if unit_cost < 0:
        raise ValidationError("unit-cost cannot be negative")
    if args.expires:
        expires: date | None = parse_date(args.expires, "expires")
    elif supply["shelf_life_days"]:
        expires = received_on + timedelta(days=int(supply["shelf_life_days"]))
    else:
        expires = None
    if expires is not None and expires < received_on:
        raise ValidationError(
            f"lot {lot_code} expires {expires}, before it is received"
            f" {received_on}; refuse the delivery"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO supply_lots (supply_id, lot_code, received_on,"
                " quantity, unit_cost_cents, expires_on, supplier, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    supply["id"],
                    lot_code,
                    received_on.isoformat(),
                    quantity,
                    unit_cost,
                    expires.isoformat() if expires else None,
                    optional_text(args.supplier, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"lot {lot_code} already exists for supply {supply['code']}",
            ) from exc
        store.audit(
            args.actor,
            "supply.receive",
            "supply_lots",
            int(cur.lastrowid or 0),
            {
                "supply": supply["code"],
                "lot": lot_code,
                "quantity": quantity,
                "expires_on": expires.isoformat() if expires else None,
            },
        )
    view = supply_view(store, get_supply(store, args.code), received_on)
    return {"supply": view}


def issue(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    supply = get_supply(store, args.code)
    quantity = require_int(args.quantity, "quantity", minimum=1)
    moved_on = parse_date(args.on, "on") if args.on else date.today()
    reference = optional_text(args.reference, max_len=200)
    if args.bottling_run:
        run = get_run(store, args.bottling_run)
        if run["status"] == "cancelled":
            raise TransitionError(
                f"bottling run {run['code']} is cancelled; nothing can be"
                " issued to it"
            )
        reference = reference or f"bottling run {run['code']}"
    allocations: list[dict[str, Any]] = []
    warnings: list[str] = []
    with store.write(args.actor):
        remaining = quantity
        for lot in _lots(store, int(supply["id"])):
            if remaining == 0:
                break
            if lot["status"] != "available":
                continue
            if lot["expires_on"] and parse_date(str(lot["expires_on"])) < moved_on:
                continue
            on_hand = _lot_on_hand(store, int(lot["id"]))
            if on_hand <= 0:
                continue
            take = min(on_hand, remaining)
            cur = store.conn.execute(
                "INSERT INTO supply_movements (lot_id, kind, quantity,"
                " moved_on, reference, reason, created_at)"
                " VALUES (?, 'issue', ?, ?, ?, '', ?)",
                (lot["id"], -take, moved_on.isoformat(), reference, now_iso()),
            )
            allocations.append(
                {
                    "lot_code": lot["lot_code"],
                    "quantity": take,
                    "movement_id": int(cur.lastrowid or 0),
                    "expires_on": lot["expires_on"],
                }
            )
            if lot["expires_on"]:
                days = (parse_date(str(lot["expires_on"])) - moved_on).days
                if days <= NEAR_EXPIRY_DAYS:
                    warnings.append(
                        f"lot {lot['lot_code']} expires in {days} days"
                        f" ({lot['expires_on']}); use it first"
                    )
            remaining -= take
        if remaining:
            available = quantity - remaining
            raise InsufficientError(
                f"supply {supply['code']} has {available} {supply['unit']}"
                f" available (unexpired, unquarantined) but {quantity}"
                " were requested; nothing was issued"
            )
        store.audit(
            args.actor,
            "supply.issue",
            "supplies",
            int(supply["id"]),
            {
                "code": supply["code"],
                "quantity": quantity,
                "reference": reference,
                "lots": [a["lot_code"] for a in allocations],
            },
        )
    view = supply_view(store, get_supply(store, args.code), moved_on)
    return {
        "supply": view,
        "issued": quantity,
        "allocations": allocations,
        "warnings": warnings,
    }


def return_to_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    supply = get_supply(store, args.code)
    lot = _get_lot(store, int(supply["id"]), require_code(args.lot, "lot"))
    if lot["status"] == "void":
        raise TransitionError(f"lot {lot['lot_code']} is void")
    quantity = require_int(args.quantity, "quantity", minimum=1)
    moved_on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        net_issued = -int(
            store.scalar(
                "SELECT COALESCE(SUM(quantity), 0) FROM supply_movements"
                " WHERE lot_id = ? AND kind IN ('issue', 'return')",
                (lot["id"],),
            )
            or 0
        )
        if quantity > net_issued:
            raise ValidationError(
                f"lot {lot['lot_code']} has net-issued {net_issued}"
                f" {supply['unit']}; cannot return {quantity}"
            )
        store.conn.execute(
            "INSERT INTO supply_movements (lot_id, kind, quantity, moved_on,"
            " reference, reason, created_at)"
            " VALUES (?, 'return', ?, ?, ?, '', ?)",
            (
                lot["id"],
                quantity,
                moved_on.isoformat(),
                optional_text(args.reference, max_len=200),
                now_iso(),
            ),
        )
        store.audit(
            args.actor,
            "supply.return",
            "supply_lots",
            int(lot["id"]),
            {"supply": supply["code"], "lot": lot["lot_code"], "quantity": quantity},
        )
    return {"supply": supply_view(store, get_supply(store, args.code), moved_on)}


def adjust(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    supply = get_supply(store, args.code)
    lot = _get_lot(store, int(supply["id"]), require_code(args.lot, "lot"))
    if lot["status"] == "void":
        raise TransitionError(f"lot {lot['lot_code']} is void")
    quantity = require_int(args.quantity, "quantity")
    if quantity == 0:
        raise ValidationError("adjustment quantity cannot be zero")
    reason = require_text(args.reason, "reason", max_len=500)
    moved_on = parse_date(args.on, "on") if args.on else date.today()
    with store.write(args.actor):
        on_hand = _lot_on_hand(store, int(lot["id"]))
        if on_hand + quantity < 0:
            raise ValidationError(
                f"lot {lot['lot_code']} has {on_hand} {supply['unit']} on"
                f" hand; adjusting by {quantity} would drive it negative"
            )
        store.conn.execute(
            "INSERT INTO supply_movements (lot_id, kind, quantity, moved_on,"
            " reference, reason, created_at)"
            " VALUES (?, 'adjust', ?, ?, '', ?, ?)",
            (lot["id"], quantity, moved_on.isoformat(), reason, now_iso()),
        )
        store.audit(
            args.actor,
            "supply.adjust",
            "supply_lots",
            int(lot["id"]),
            {
                "supply": supply["code"],
                "lot": lot["lot_code"],
                "quantity": quantity,
                "reason": reason,
            },
        )
    return {"supply": supply_view(store, get_supply(store, args.code), moved_on)}


def set_lot_status(
    store: Store, args: argparse.Namespace, status: str
) -> dict[str, Any]:
    supply = get_supply(store, args.code)
    lot = _get_lot(store, int(supply["id"]), require_code(args.lot, "lot"))
    if lot["status"] == "void":
        raise TransitionError(f"lot {lot['lot_code']} is void and final")
    if status == "void":
        movements = int(
            store.scalar(
                "SELECT COUNT(*) FROM supply_movements WHERE lot_id = ?",
                (lot["id"],),
            )
            or 0
        )
        if movements:
            raise TransitionError(
                f"lot {lot['lot_code']} has {movements} movements; adjust"
                " it out with a reason instead of voiding history"
            )
    if lot["status"] == status:
        raise TransitionError(f"lot {lot['lot_code']} is already {status}")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE supply_lots SET status = ? WHERE id = ?", (status, lot["id"])
        )
        store.audit(
            args.actor,
            f"supply.lot_{status}",
            "supply_lots",
            int(lot["id"]),
            {
                "supply": supply["code"],
                "lot": lot["lot_code"],
                "reason": optional_text(args.reason, max_len=500),
            },
        )
    return {"supply": supply_view(store, get_supply(store, args.code), date.today())}


def discontinue(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    supply = get_supply(store, args.code)
    if supply["status"] == "discontinued":
        raise TransitionError(f"supply {supply['code']} is already discontinued")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE supplies SET status = 'discontinued' WHERE id = ?",
            (supply["id"],),
        )
        store.audit(
            args.actor,
            "supply.discontinue",
            "supplies",
            int(supply["id"]),
            {"code": supply["code"]},
        )
    return {"supply": supply_view(store, get_supply(store, args.code), date.today())}


def list_supplies(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM supplies WHERE 1 = 1"
    params: list[Any] = []
    if args.category:
        sql += " AND category = ?"
        params.append(require_choice(args.category, "category", CATEGORIES))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", SUPPLY_STATUSES))
    rows = store.all(sql + " ORDER BY category, code", tuple(params))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    return {"supplies": [supply_view(store, row, as_of) for row in rows]}


def show_supply(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    return {"supply": supply_view(store, get_supply(store, args.code), as_of)}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    horizon = require_int(args.expiring_days, "expiring-days", minimum=0, maximum=3650)
    rows = store.all("SELECT * FROM supplies ORDER BY category, code")
    views = [supply_view(store, row, as_of) for row in rows]
    expiring: list[dict[str, Any]] = []
    expired: list[dict[str, Any]] = []
    for view in views:
        for lot in view["lots"]:
            if lot["status"] == "void" or int(lot["on_hand"]) <= 0:
                continue
            entry = {
                "supply_code": view["code"],
                "lot_code": lot["lot_code"],
                "on_hand": lot["on_hand"],
                "unit": view["unit"],
                "expires_on": lot["expires_on"],
                "days_to_expiry": lot["days_to_expiry"],
                "value": lot["value"],
            }
            if lot["expired"]:
                expired.append(entry)
            elif (
                lot["days_to_expiry"] is not None
                and int(lot["days_to_expiry"]) <= horizon
            ):
                expiring.append(entry)
    return {
        "as_of": as_of.isoformat(),
        "supplies": [
            {
                "code": v["code"],
                "name": v["name"],
                "category": v["category"],
                "unit": v["unit"],
                "status": v["status"],
                "on_hand": v["on_hand"],
                "available": v["available"],
                "reorder_level": v["reorder_level"],
                "below_reorder": v["below_reorder"],
                "value": v["value"],
            }
            for v in views
        ],
        "below_reorder": [v["code"] for v in views if v["below_reorder"]],
        "expiring": expiring,
        "expired": expired,
        "total_value_cents": sum(int(v["value_cents"]) for v in views),
        "total_value": format_money(sum(int(v["value_cents"]) for v in views)),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    sup = sub.add_parser("supply", help="dry-goods and cellar supplies").add_subparsers(
        dest="supply_command", required=True
    )
    p = sup.add_parser("add", help="register a supply item")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--category", choices=CATEGORIES, required=True)
    p.add_argument("--unit", choices=UNITS, default="each")
    p.add_argument("--reorder-level", type=int, default=0)
    p.add_argument("--shelf-life-days", type=int)
    p.add_argument("--notes")
    p.set_defaults(handler=add_supply)
    p = sup.add_parser("receive", help="receive a dated lot")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--quantity", type=int, required=True)
    p.add_argument("--on", required=True, help="received YYYY-MM-DD")
    p.add_argument("--unit-cost", required=True, help="USD per unit")
    p.add_argument("--expires", help="YYYY-MM-DD (else shelf life applies)")
    p.add_argument("--supplier")
    p.add_argument("--notes")
    p.set_defaults(handler=receive)
    p = sup.add_parser("issue", help="issue stock, first-expiry-first-out")
    p.add_argument("code")
    p.add_argument("--quantity", type=int, required=True)
    p.add_argument("--on", help="YYYY-MM-DD (default today)")
    p.add_argument("--bottling-run", help="bottling run code this feeds")
    p.add_argument("--reference")
    p.set_defaults(handler=issue)
    p = sup.add_parser("return", help="return unused stock to its lot")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--quantity", type=int, required=True)
    p.add_argument("--on")
    p.add_argument("--reference")
    p.set_defaults(handler=return_to_lot)
    p = sup.add_parser("adjust", help="adjust a lot with a reason")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--quantity", type=int, required=True, help="signed")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=adjust)
    for name, status, help_text in (
        ("quarantine", "quarantined", "hold a lot out of issuing"),
        ("release", "available", "return a quarantined lot to stock"),
        ("void-lot", "void", "void a lot received in error (no movements)"),
    ):
        p = sup.add_parser(name, help=help_text)
        p.add_argument("code")
        p.add_argument("--lot", required=True)
        p.add_argument("--reason")
        p.set_defaults(handler=lambda s, a, st=status: set_lot_status(s, a, st))
    p = sup.add_parser("discontinue", help="stop receiving a supply")
    p.add_argument("code")
    p.set_defaults(handler=discontinue)
    p = sup.add_parser("list", help="list supplies with stock")
    p.add_argument("--category", choices=CATEGORIES)
    p.add_argument("--status", choices=SUPPLY_STATUSES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_supplies)
    p = sup.add_parser("show", help="show one supply with its lots")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_supply)
    p = sup.add_parser("report", help="reorder, expiry and valuation report")
    p.add_argument("--as-of")
    p.add_argument("--expiring-days", type=int, default=60)
    p.set_defaults(handler=report)
