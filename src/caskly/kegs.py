"""Keg fleet for wine on tap: cleaning gates, fills, deposits, returns.

A keg is a reusable pressure vessel that leaves the estate, sits in
someone else's cold room, and -- usually -- comes back. The money
and the hygiene both live in the cycle, so the cycle is a state
machine rather than a register:

* a keg starts ``dirty`` and only a recorded clean makes it
  ``cleaned``: the method must reach its minimum temperature and
  the ATP swab must pass, otherwise the attempt is booked as a
  failed clean and the keg stays dirty;
* filling needs a cleaned keg whose annual pressure test is
  current, a lot that is ageing or ready (never must, fermenting,
  bottled or archived), and enough wine in that lot -- the fill
  volume is deducted from the lot inside the same transaction;
* dispatch to an active customer charges the keg's deposit;
  return refunds it less any damage fee, a damaged keg goes to
  ``maintenance`` instead of back into the wash queue, and a lost
  keg forfeits its deposit until it is found;
* every transition is an event row, so turnaround time, clean
  failure rate, deposit liability and overdue kegs are derived
  from history, not maintained by hand.

The report flags kegs out past the overdue window, filled kegs
past their best-before date, and pressure tests due or overdue.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.cellar import get_lot
from caskly.common import entity_auditor, litres, on_date, parse_litres
from caskly.customers import get_customer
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
    parse_money,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
)

MATERIALS = ("stainless", "pet")
STATUSES = (
    "dirty",
    "cleaned",
    "filled",
    "at_customer",
    "maintenance",
    "lost",
    "retired",
)
CLEAN_METHODS = ("caustic", "steam", "peracetic")
# Minimum working temperature per method, degrees C x10.
CLEAN_MIN_TEMP_X10 = {"caustic": 600, "steam": 900, "peracetic": 200}
ATP_PASS_RLU = 150
PRESSURE_TEST_DAYS = 365
OVERDUE_DAYS = 60
DEFAULT_SHELF_DAYS = 90
RETURN_CONDITIONS = ("good", "damaged", "leaking")

_audit = entity_auditor("keg")


def get_keg(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT k.*, c.code AS customer_code, l.code AS lot_code"
        " FROM kegs k"
        " LEFT JOIN customers c ON c.id = k.current_customer_id"
        " LEFT JOIN wine_lots l ON l.id = k.current_lot_id"
        " WHERE k.code = ? COLLATE NOCASE OR k.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no keg {ref!r}")
    return row


def _event(
    store: Store,
    keg: sqlite3.Row,
    kind: str,
    on: date,
    actor: str,
    *,
    customer_id: int | None = None,
    lot_id: int | None = None,
    volume_ml: int | None = None,
    deposit_delta_cents: int = 0,
    damage_cents: int = 0,
    days_out: int | None = None,
    condition: str = "",
    notes: str = "",
) -> int:
    cursor = store.conn.execute(
        "INSERT INTO keg_events (keg_id, kind, customer_id, lot_id,"
        " volume_ml, deposit_delta_cents, damage_cents, days_out,"
        " condition, event_on, notes, actor, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            keg["id"],
            kind,
            customer_id,
            lot_id,
            volume_ml,
            deposit_delta_cents,
            damage_cents,
            days_out,
            condition,
            on.isoformat(),
            notes,
            actor,
            now_iso(),
        ),
    )
    return int(cursor.lastrowid or 0)


def _require_status(keg: sqlite3.Row, allowed: tuple[str, ...], action: str) -> None:
    if keg["status"] not in allowed:
        raise TransitionError(
            f"keg {keg['code']} is {keg['status']}; {action} needs"
            f" {' or '.join(allowed)}"
        )


def pressure_due_on(keg: sqlite3.Row) -> date:
    base = keg["last_pressure_test_on"] or keg["acquired_on"]
    return date.fromisoformat(str(base)) + timedelta(days=PRESSURE_TEST_DAYS)


def keg_view(keg: sqlite3.Row, as_of: date) -> dict[str, Any]:
    due = pressure_due_on(keg)
    days_out = None
    if keg["status"] == "at_customer" and keg["dispatched_on"]:
        days_out = (as_of - date.fromisoformat(str(keg["dispatched_on"]))).days
    return {
        "id": int(keg["id"]),
        "code": keg["code"],
        "size_l": litres(int(keg["size_ml"])),
        "material": keg["material"],
        "status": keg["status"],
        "deposit": format_money(int(keg["deposit_cents"])),
        "cycles": int(keg["cycles"]),
        "clean_failures": int(keg["clean_failures"]),
        "acquired_on": keg["acquired_on"],
        "last_cleaned_on": keg["last_cleaned_on"],
        "pressure_test_due_on": due.isoformat(),
        "pressure_test_overdue": as_of > due and keg["status"] != "retired",
        "customer": keg["customer_code"],
        "lot": keg["lot_code"],
        "filled_on": keg["filled_on"],
        "best_before_on": keg["best_before_on"],
        "dispatched_on": keg["dispatched_on"],
        "days_out": days_out,
        "overdue": days_out is not None and days_out > OVERDUE_DAYS,
        "notes": keg["notes"],
    }


def keg_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    size_ml = parse_litres(args.size_l, "size-l")
    if size_ml <= 0 or size_ml > 100_000:
        raise ValidationError("size-l must be between 0 and 100 litres")
    material = require_choice(args.material, "material", MATERIALS)
    deposit_cents = parse_money(args.deposit, "deposit") if args.deposit else 0
    if deposit_cents < 0:
        raise ValidationError("deposit cannot be negative")
    on = on_date(args)
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO kegs (code, size_ml, material, status,"
                " deposit_cents, acquired_on, last_pressure_test_on,"
                " notes, actor, created_at)"
                " VALUES (?, ?, ?, 'dirty', ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    size_ml,
                    material,
                    deposit_cents,
                    on.isoformat(),
                    on.isoformat(),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"keg {code!r} already exists") from exc
        keg = get_keg(store, code)
        _event(store, keg, "registered", on, args.actor)
        _audit(
            store,
            args.actor,
            "add",
            "kegs",
            int(keg["id"]),
            code=code,
            size_l=litres(size_ml),
        )
    return {"keg": keg_view(get_keg(store, code), on)}


def keg_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    rows = store.all(
        "SELECT k.*, c.code AS customer_code, l.code AS lot_code"
        " FROM kegs k"
        " LEFT JOIN customers c ON c.id = k.current_customer_id"
        " LEFT JOIN wine_lots l ON l.id = k.current_lot_id"
        " ORDER BY k.code"
    )
    if args.status:
        status = require_choice(args.status, "status", STATUSES)
        rows = [r for r in rows if r["status"] == status]
    return {"kegs": [keg_view(r, on) for r in rows], "count": len(rows)}


def keg_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    keg = get_keg(store, args.keg)
    events = store.all(
        "SELECT e.*, c.code AS customer_code, l.code AS lot_code"
        " FROM keg_events e"
        " LEFT JOIN customers c ON c.id = e.customer_id"
        " LEFT JOIN wine_lots l ON l.id = e.lot_id"
        " WHERE e.keg_id = ? ORDER BY e.event_on, e.id",
        (keg["id"],),
    )
    return {
        "keg": keg_view(keg, on),
        "events": [
            {
                "id": int(e["id"]),
                "kind": e["kind"],
                "event_on": e["event_on"],
                "customer": e["customer_code"],
                "lot": e["lot_code"],
                "volume_l": (
                    litres(int(e["volume_ml"])) if e["volume_ml"] is not None else None
                ),
                "deposit_delta": format_money(int(e["deposit_delta_cents"])),
                "damage": format_money(int(e["damage_cents"])),
                "days_out": e["days_out"],
                "condition": e["condition"],
                "notes": e["notes"],
            }
            for e in events
        ],
    }


def keg_clean(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    method = require_choice(args.method, "method", CLEAN_METHODS)
    temp_x10 = parse_scaled(args.temp_c, "temp-c", 10, minimum=0)
    atp = require_int(args.atp_rlu, "atp-rlu", minimum=0)
    minimum = CLEAN_MIN_TEMP_X10[method]
    if temp_x10 < minimum:
        raise ValidationError(
            f"{method} cleaning must reach {minimum // 10} C;"
            f" {args.temp_c} C is a rinse, not a clean"
        )
    on = on_date(args)
    passed = atp <= ATP_PASS_RLU
    with store.write(args.actor):
        keg = get_keg(store, args.keg)
        _require_status(keg, ("dirty",), "cleaning")
        if passed:
            store.conn.execute(
                "UPDATE kegs SET status = 'cleaned', last_cleaned_on = ?"
                " WHERE id = ?",
                (on.isoformat(), keg["id"]),
            )
            kind = "cleaned"
        else:
            store.conn.execute(
                "UPDATE kegs SET clean_failures = clean_failures + 1" " WHERE id = ?",
                (keg["id"],),
            )
            kind = "clean_failed"
        _event(
            store,
            keg,
            kind,
            on,
            args.actor,
            notes=f"{method} at {args.temp_c} C, ATP {atp} RLU",
        )
        _audit(
            store,
            args.actor,
            kind,
            "kegs",
            int(keg["id"]),
            code=keg["code"],
            method=method,
            atp_rlu=atp,
        )
    return {
        "clean": {
            "keg": keg["code"],
            "method": method,
            "atp_rlu": atp,
            "atp_pass_limit_rlu": ATP_PASS_RLU,
            "passed": passed,
            "status": "cleaned" if passed else "dirty",
        },
        "keg": keg_view(get_keg(store, args.keg), on),
    }


def keg_pressure_test(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    result = require_choice(args.result, "result", ("pass", "fail"))
    on = on_date(args)
    with store.write(args.actor):
        keg = get_keg(store, args.keg)
        _require_status(keg, ("dirty", "cleaned", "maintenance"), "a pressure test")
        if result == "pass":
            store.conn.execute(
                "UPDATE kegs SET last_pressure_test_on = ?,"
                " status = CASE WHEN status = 'maintenance'"
                " THEN 'dirty' ELSE status END WHERE id = ?",
                (on.isoformat(), keg["id"]),
            )
        else:
            store.conn.execute(
                "UPDATE kegs SET status = 'maintenance' WHERE id = ?",
                (keg["id"],),
            )
        _event(
            store,
            keg,
            "pressure_test",
            on,
            args.actor,
            condition=result,
            notes=optional_text(args.notes),
        )
        _audit(
            store,
            args.actor,
            "pressure_test",
            "kegs",
            int(keg["id"]),
            code=keg["code"],
            result=result,
        )
    return {"keg": keg_view(get_keg(store, args.keg), on)}


def keg_fill(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    volume_ml = parse_litres(args.volume_l, "volume-l") if args.volume_l else None
    shelf_days = require_int(args.shelf_days, "shelf-days", minimum=1)
    on = on_date(args)
    with store.write(args.actor):
        keg = get_keg(store, args.keg)
        _require_status(keg, ("cleaned",), "filling")
        if on > pressure_due_on(keg):
            raise TransitionError(
                f"keg {keg['code']} pressure test was due"
                f" {pressure_due_on(keg).isoformat()}; test before filling"
            )
        lot = get_lot(store, args.lot)
        if lot["status"] not in ("ageing", "ready"):
            raise TransitionError(
                f"lot {lot['code']} is {lot['status']};"
                " only ageing or ready wine goes on tap"
            )
        fill_ml = volume_ml if volume_ml is not None else int(keg["size_ml"])
        if fill_ml <= 0 or fill_ml > int(keg["size_ml"]):
            raise ValidationError(
                f"fill must be between 0 and {litres(int(keg['size_ml']))} L"
                f" for keg {keg['code']}"
            )
        if fill_ml > int(lot["volume_ml"]):
            raise InsufficientError(
                f"lot {lot['code']} holds {litres(int(lot['volume_ml']))} L;"
                f" cannot fill {litres(fill_ml)} L"
            )
        store.conn.execute(
            "UPDATE wine_lots SET volume_ml = volume_ml - ? WHERE id = ?",
            (fill_ml, lot["id"]),
        )
        best_before = on + timedelta(days=shelf_days)
        store.conn.execute(
            "UPDATE kegs SET status = 'filled', current_lot_id = ?,"
            " filled_on = ?, best_before_on = ?, cycles = cycles + 1"
            " WHERE id = ?",
            (lot["id"], on.isoformat(), best_before.isoformat(), keg["id"]),
        )
        _event(
            store,
            keg,
            "filled",
            on,
            args.actor,
            lot_id=int(lot["id"]),
            volume_ml=fill_ml,
        )
        _audit(
            store,
            args.actor,
            "fill",
            "kegs",
            int(keg["id"]),
            code=keg["code"],
            lot=lot["code"],
            volume_l=litres(fill_ml),
        )
    return {"keg": keg_view(get_keg(store, args.keg), on)}


def keg_dispatch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    with store.write(args.actor):
        keg = get_keg(store, args.keg)
        _require_status(keg, ("filled",), "dispatch")
        customer = get_customer(store, args.customer)
        if customer["status"] != "active":
            raise TransitionError(
                f"customer {customer['code']} is {customer['status']};"
                " no kegs out to a suspended account"
            )
        deposit = int(keg["deposit_cents"])
        store.conn.execute(
            "UPDATE kegs SET status = 'at_customer',"
            " current_customer_id = ?, dispatched_on = ? WHERE id = ?",
            (customer["id"], on.isoformat(), keg["id"]),
        )
        _event(
            store,
            keg,
            "dispatched",
            on,
            args.actor,
            customer_id=int(customer["id"]),
            lot_id=keg["current_lot_id"],
            deposit_delta_cents=deposit,
            notes=optional_text(args.notes),
        )
        _audit(
            store,
            args.actor,
            "dispatch",
            "kegs",
            int(keg["id"]),
            code=keg["code"],
            customer=customer["code"],
            deposit=format_money(deposit),
        )
    return {
        "dispatch": {
            "keg": keg["code"],
            "customer": customer["code"],
            "deposit_charged": format_money(deposit),
            "dispatched_on": on.isoformat(),
        },
        "keg": keg_view(get_keg(store, args.keg), on),
    }


def keg_return(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    condition = require_choice(args.condition, "condition", RETURN_CONDITIONS)
    damage_cents = parse_money(args.damage_fee, "damage-fee") if args.damage_fee else 0
    if damage_cents < 0:
        raise ValidationError("damage-fee cannot be negative")
    if condition == "good" and damage_cents:
        raise ValidationError("a good return carries no damage fee")
    on = on_date(args)
    with store.write(args.actor):
        keg = get_keg(store, args.keg)
        _require_status(keg, ("at_customer",), "return")
        deposit = int(keg["deposit_cents"])
        if damage_cents > deposit:
            raise ValidationError(
                f"damage fee exceeds the {format_money(deposit)} deposit"
            )
        dispatched = date.fromisoformat(str(keg["dispatched_on"]))
        if on < dispatched:
            raise ValidationError("return date is before dispatch")
        days_out = (on - dispatched).days
        refund = deposit - damage_cents
        new_status = "dirty" if condition == "good" else "maintenance"
        store.conn.execute(
            "UPDATE kegs SET status = ?, current_customer_id = NULL,"
            " current_lot_id = NULL, filled_on = NULL,"
            " best_before_on = NULL, dispatched_on = NULL WHERE id = ?",
            (new_status, keg["id"]),
        )
        _event(
            store,
            keg,
            "returned",
            on,
            args.actor,
            customer_id=keg["current_customer_id"],
            # The whole deposit liability clears on return; the
            # refund/damage split is recorded alongside it.
            deposit_delta_cents=-deposit,
            damage_cents=damage_cents,
            days_out=days_out,
            condition=condition,
            notes=optional_text(args.notes),
        )
        _audit(
            store,
            args.actor,
            "return",
            "kegs",
            int(keg["id"]),
            code=keg["code"],
            condition=condition,
            refund=format_money(refund),
            days_out=days_out,
        )
    return {
        "return": {
            "keg": keg["code"],
            "condition": condition,
            "days_out": days_out,
            "deposit_refunded": format_money(refund),
            "damage_fee": format_money(damage_cents),
            "status": new_status,
        },
        "keg": keg_view(get_keg(store, args.keg), on),
    }


def _simple_transition(
    store: Store,
    args: argparse.Namespace,
    *,
    allowed: tuple[str, ...],
    target: str,
    kind: str,
    action: str,
    clear_customer: bool = False,
    forfeit_deposit: bool = False,
) -> dict[str, Any]:
    on = on_date(args)
    with store.write(args.actor):
        keg = get_keg(store, args.keg)
        _require_status(keg, allowed, action)
        deposit_delta = -int(keg["deposit_cents"]) if forfeit_deposit else 0
        if clear_customer:
            store.conn.execute(
                "UPDATE kegs SET status = ?, current_customer_id = NULL,"
                " current_lot_id = NULL, filled_on = NULL,"
                " best_before_on = NULL, dispatched_on = NULL WHERE id = ?",
                (target, keg["id"]),
            )
        else:
            store.conn.execute(
                "UPDATE kegs SET status = ? WHERE id = ?",
                (target, keg["id"]),
            )
        _event(
            store,
            keg,
            kind,
            on,
            args.actor,
            customer_id=keg["current_customer_id"],
            deposit_delta_cents=deposit_delta,
            notes=optional_text(getattr(args, "notes", None)),
        )
        _audit(store, args.actor, kind, "kegs", int(keg["id"]), code=keg["code"])
    return {"keg": keg_view(get_keg(store, args.keg), on)}


def keg_maintenance(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _simple_transition(
        store,
        args,
        allowed=("dirty", "cleaned"),
        target="maintenance",
        kind="maintenance",
        action="maintenance",
    )


def keg_repair(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    # A repaired keg goes back through the wash queue, never
    # straight to cleaned.
    return _simple_transition(
        store,
        args,
        allowed=("maintenance",),
        target="dirty",
        kind="repaired",
        action="repair",
    )


def keg_lost(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _simple_transition(
        store,
        args,
        allowed=("at_customer",),
        target="lost",
        kind="lost",
        action="marking lost",
        clear_customer=True,
        forfeit_deposit=True,
    )


def keg_found(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _simple_transition(
        store,
        args,
        allowed=("lost",),
        target="dirty",
        kind="found",
        action="marking found",
    )


def keg_retire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _simple_transition(
        store,
        args,
        allowed=("dirty", "cleaned", "maintenance"),
        target="retired",
        kind="retired",
        action="retirement",
    )


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = on_date(args)
    rows = store.all(
        "SELECT k.*, c.code AS customer_code, l.code AS lot_code"
        " FROM kegs k"
        " LEFT JOIN customers c ON c.id = k.current_customer_id"
        " LEFT JOIN wine_lots l ON l.id = k.current_lot_id"
        " ORDER BY k.code"
    )
    views = [keg_view(r, on) for r in rows]
    by_status = {status: 0 for status in STATUSES}
    for view in views:
        by_status[str(view["status"])] += 1
    liability = int(
        store.scalar("SELECT COALESCE(SUM(deposit_delta_cents), 0) FROM keg_events")
        or 0
    )
    returns = store.all(
        "SELECT days_out FROM keg_events WHERE kind = 'returned'"
        " AND days_out IS NOT NULL"
    )
    avg_days_out = (
        round(sum(int(r["days_out"]) for r in returns) / len(returns), 1)
        if returns
        else None
    )
    cleans = int(
        store.scalar(
            "SELECT COUNT(*) FROM keg_events"
            " WHERE kind IN ('cleaned', 'clean_failed')"
        )
        or 0
    )
    clean_failures = int(
        store.scalar("SELECT COUNT(*) FROM keg_events WHERE kind = 'clean_failed'") or 0
    )
    overdue = [v for v in views if v["overdue"]]
    past_best = [
        v
        for v in views
        if v["status"] in ("filled", "at_customer")
        and v["best_before_on"]
        and str(v["best_before_on"]) < on.isoformat()
    ]
    pressure_due = [
        v
        for v in views
        if v["status"] != "retired"
        and str(v["pressure_test_due_on"]) <= (on + timedelta(days=30)).isoformat()
    ]
    return {
        "as_of": on.isoformat(),
        "fleet": len(rows),
        "by_status": by_status,
        "deposit_liability": format_money(liability),
        "total_cycles": sum(int(r["cycles"]) for r in rows),
        "returns": len(returns),
        "avg_days_out": avg_days_out,
        "clean_failure_rate_pct": percent(clean_failures, cleans),
        "overdue_kegs": [
            {
                "keg": v["code"],
                "customer": v["customer"],
                "days_out": v["days_out"],
            }
            for v in overdue
        ],
        "past_best_before": [v["code"] for v in past_best],
        "pressure_test_due_30d": [
            {"keg": v["code"], "due_on": v["pressure_test_due_on"]}
            for v in pressure_due
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    keg = sub.add_parser(
        "keg", help="wine-on-tap keg fleet, cleaning, deposits and returns"
    ).add_subparsers(dest="keg_command", required=True)

    p = keg.add_parser("add", help="register a keg (starts dirty)")
    p.add_argument("code")
    p.add_argument("--size-l", required=True)
    p.add_argument("--material", default="stainless", choices=MATERIALS)
    p.add_argument("--deposit")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=keg_add)

    p = keg.add_parser("list", help="list the fleet")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--on")
    p.set_defaults(handler=keg_list)

    p = keg.add_parser("show", help="one keg with its event history")
    p.add_argument("keg")
    p.add_argument("--on")
    p.set_defaults(handler=keg_show)

    p = keg.add_parser("clean", help="record a clean with ATP swab result")
    p.add_argument("keg")
    p.add_argument("--method", required=True, choices=CLEAN_METHODS)
    p.add_argument("--temp-c", required=True)
    p.add_argument("--atp-rlu", type=int, required=True)
    p.add_argument("--on")
    p.set_defaults(handler=keg_clean)

    p = keg.add_parser("pressure-test", help="annual pressure test result")
    p.add_argument("keg")
    p.add_argument("--result", required=True, choices=("pass", "fail"))
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=keg_pressure_test)

    p = keg.add_parser("fill", help="fill a cleaned keg from a lot")
    p.add_argument("keg")
    p.add_argument("--lot", required=True)
    p.add_argument("--volume-l")
    p.add_argument("--shelf-days", type=int, default=DEFAULT_SHELF_DAYS)
    p.add_argument("--on")
    p.set_defaults(handler=keg_fill)

    p = keg.add_parser("dispatch", help="send a filled keg to a customer")
    p.add_argument("keg")
    p.add_argument("--customer", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=keg_dispatch)

    p = keg.add_parser("return", help="book a keg back in")
    p.add_argument("keg")
    p.add_argument("--condition", default="good", choices=RETURN_CONDITIONS)
    p.add_argument("--damage-fee")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=keg_return)

    for name, handler, help_text in (
        ("maintenance", keg_maintenance, "pull a keg for maintenance"),
        ("repair", keg_repair, "return a repaired keg to the wash queue"),
        ("lost", keg_lost, "mark a keg lost at a customer (deposit forfeit)"),
        ("found", keg_found, "a lost keg turned up"),
        ("retire", keg_retire, "retire a keg from the fleet"),
    ):
        p = keg.add_parser(name, help=help_text)
        p.add_argument("keg")
        p.add_argument("--on")
        p.add_argument("--notes")
        p.set_defaults(handler=handler)

    p = keg.add_parser("report", help="fleet, liability and overdue picture")
    p.add_argument("--on")
    p.set_defaults(handler=report)
