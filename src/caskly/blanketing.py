"""Inert-gas headspace blanketing of part-full vessels.

A part-full tank is a wine surface under a pocket of air, and
the air wins slowly: oxygen dissolves, aroma flattens, sulfur
dioxide is spent mopping up. The answer is a blanket -- inert
gas laid over the wine until headspace oxygen reaches a target
the style can live with. This module is that operation, at
vessel level: which gas, how much, what it cost, how long it
should hold, and whether a later reading proved it did.

It is deliberately not ``oxygen.py``, which records dissolved
oxygen in the wine itself (mg/L readings on a lot, pickup
across movements, treatments). Blanketing never measures the
wine; it manages the gas above it and the cylinders behind
it, and its verification reading is headspace oxygen percent.
The two meet only in one estimate: unprotected days are
converted to the DO pickup the wine is probably paying.

Rules, all exact integer arithmetic (ml, deci-percent, cents):

* Gases carry a cylinder bank: stock, capacity, gauge
  pressure, price per litre, low-stock threshold. Drawing
  scales pressure with remaining stock, as a real cylinder's
  does. A blanket the stock cannot cover is refused whole.
* Headspace is derived: capacity minus the wine actually in
  the vessel. Full and empty vessels both refuse.
* Gas volume is dilution physics: from air's 20.9% oxygen,
  each tenth-exchange leaves a gas-specific fraction behind.
  Argon stratifies and needs fewest exchanges; nitrogen mixes
  and needs most. Targets are by style, 1.0% white/sparkling
  to 3.0% fortified.
* Protection spans are per gas, scaled by seal quality. The
  due date is fixed at application; protected/due/overdue/
  never is derived against the day asked, never stored.
* A failing verification reading shortens protection to two
  days past the reading; a later pass restores the due date.
* Overdue risk tiers by style sensitivity (white grace 3
  days, fortified 14); pickup charges each unprotected day a
  style rate scaled by ullage, capped at saturation.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.cellar import get_vessel
from caskly.common import (
    by_code,
    deci_pct,
    entity_auditor,
    insert_row,
    litres,
    on_date,
    parse_litres,
)
from caskly.errors import (
    InsufficientError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store, row_dict
from caskly.values import (
    div_half_up,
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
)

GAS_KINDS = ("nitrogen", "argon", "co2", "blend")
SEALS = ("tight", "standard", "poor")
PROTECTION_STATES = ("protected", "due", "overdue", "never")
RISK_TIERS = ("watch", "elevated", "critical")
STYLES = ("white", "sparkling", "rose", "red", "dessert", "fortified")

# Air, in deci-percent oxygen: the headspace every blanket starts from.
AIR_O2_DECI = 209
# Fraction of headspace oxygen surviving one tenth-exchange, per
# mille. Argon (density 1.38x air) stratifies and displaces; CO2
# (1.52x) would displace better still but dissolves into the wine
# and is partly lost to it; nitrogen (0.97x) merely mixes, which
# is the textbook e^-N dilution. Blends sit between their parts.
SURVIVAL_PER_MILLE = {"nitrogen": 905, "argon": 850, "co2": 875, "blend": 885}
# Days a blanket holds under a perfect seal, by gas: the denser,
# more stratified layer is disturbed and leaked away slowest.
BASE_PROTECTION_DAYS = {"nitrogen": 14, "argon": 30, "co2": 21, "blend": 21}
# Seal quality scales that span; a poor lid is the usual reason a
# blanket "didn't last", so it is priced in up front.
SEAL_PERCENT = {"tight": 100, "standard": 70, "poor": 40}
# Default headspace oxygen target by style, deci-percent.
TARGET_O2_DECI = dict(zip(STYLES, (10, 10, 15, 20, 25, 30), strict=True))
# Days past due a style tolerates before risk escalates a tier.
GRACE_DAYS = dict(zip(STYLES, (3, 3, 7, 7, 14, 14), strict=True))
# Dissolved-oxygen pickup charged per unprotected day at a full
# headspace, centi-mg/L, scaled by the actual ullage fraction.
PICKUP_CENTI_PER_DAY = dict(zip(STYLES, (6, 6, 5, 3, 2, 1), strict=True))
# Sensitivity order for a vessel holding several lots: the most
# delicate occupant sets the target, the grace and the rate.
SENSITIVITY = {style: index for index, style in enumerate(STYLES)}
# A failing verification leaves this many days to re-blanket.
FAILED_GRACE_DAYS = 2
# "Due" begins this many days before the due date.
DUE_WINDOW_DAYS = 3
# Saturation ceiling for the pickup estimate, centi-mg/L.
SATURATION_CENTI = 800
MIN_TARGET_DECI = 5
MAX_TARGET_DECI = 50
MAX_PRESSURE_DECI_BAR = 3_000

_audit = entity_auditor("blanketing")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def exchanges_x10(kind: str, target_deci: int) -> int:
    """Tenth-exchanges of ``kind`` to dilute air to ``target_deci``.

    Exact integer dilution: oxygen starts at air's 20.9% and each
    tenth-exchange multiplies what remains by the gas's survival
    fraction, half-up. Argon reaches a white's 1.0% in 1.9
    exchanges where nitrogen needs 3.1 -- the density difference,
    priced in gas.
    """
    survival = SURVIVAL_PER_MILLE[kind]
    oxygen = AIR_O2_DECI
    tenths = 0
    while oxygen > target_deci:
        oxygen = div_half_up(oxygen * survival, 1_000)
        tenths += 1
    return tenths


def gas_required_ml(headspace_ml: int, kind: str, target_deci: int) -> int:
    """Gas to blanket ``headspace_ml`` down to the oxygen target."""
    return div_half_up(headspace_ml * exchanges_x10(kind, target_deci), 10)


def protection_days(kind: str, seal: str) -> int:
    """Days a blanket of ``kind`` holds under a ``seal`` lid."""
    days = div_half_up(BASE_PROTECTION_DAYS[kind] * SEAL_PERCENT[seal], 100)
    return max(days, 1)


def risk_tier(style: str, days_overdue: int) -> str:
    """Overdue risk for ``style``: grace, twice grace, then critical."""
    grace = GRACE_DAYS[style]
    if days_overdue <= grace:
        return "watch"
    if days_overdue <= 2 * grace:
        return "elevated"
    return "critical"


def pickup_centi(style: str, days: int, headspace_ml: int, capacity_ml: int) -> int:
    """Estimated DO pickup, centi-mg/L, for unprotected days.

    The style's daily rate assumes a full headspace of air; a
    vessel 90% full exposes a tenth of that surface-to-volume
    geometry, so the charge scales with the ullage fraction and
    never exceeds saturation -- wine cannot hold more.
    """
    if days <= 0 or capacity_ml <= 0:
        return 0
    charged = div_half_up(
        days * PICKUP_CENTI_PER_DAY[style] * headspace_ml, capacity_ml
    )
    return min(charged, SATURATION_CENTI)


def get_gas(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "blanket_gases", ref, "blanketing gas")


def _occupants(store: Store, vessel_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM wine_lots WHERE vessel_id = ? AND volume_ml > 0"
        " AND status NOT IN ('bottled', 'archived') ORDER BY code",
        (vessel_id,),
    )


def _style_of(occupants: list[sqlite3.Row]) -> str | None:
    if not occupants:
        return None
    return min(
        (str(lot["style"]) for lot in occupants),
        key=lambda style: SENSITIVITY[style],
    )


def _latest_event(store: Store, vessel_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT e.*, g.code AS gas_code, g.kind AS gas_kind,"
        " v.code AS vessel_code FROM blanket_events e"
        " JOIN blanket_gases g ON g.id = e.gas_id"
        " JOIN vessels v ON v.id = e.vessel_id"
        " WHERE e.vessel_id = ? ORDER BY e.applied_on DESC, e.id DESC"
        " LIMIT 1",
        (vessel_id,),
    )


def _verifications(store: Store, event_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM blanket_verifications WHERE event_id = ?"
        " ORDER BY measured_on, id",
        (event_id,),
    )


def _effective_due(event: sqlite3.Row, verifications: list[sqlite3.Row]) -> date:
    """Due date after verification verdicts are taken into account.

    The latest verdict governs: a failure pulls protection in to
    ``FAILED_GRACE_DAYS`` past the reading (never pushing it
    out), a later pass restores the date set at application.
    """
    due = parse_date(str(event["due_on"]))
    if not verifications:
        return due
    latest = verifications[-1]
    if latest["verdict"] == "pass":
        return due
    shortened = parse_date(str(latest["measured_on"])) + timedelta(
        days=FAILED_GRACE_DAYS
    )
    return min(due, shortened)


def gas_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    drawn = int(
        store.scalar(
            "SELECT COALESCE(SUM(gas_ml), 0) FROM blanket_events" " WHERE gas_id = ?",
            (int(row["id"]),),
        )
        or 0
    )
    spent = int(
        store.scalar(
            "SELECT COALESCE(SUM(cost_cents), 0) FROM blanket_events"
            " WHERE gas_id = ?",
            (int(row["id"]),),
        )
        or 0
    )
    data["stock_l"] = litres(int(row["stock_ml"]))
    data["capacity_l"] = litres(int(row["capacity_ml"]))
    data["low_stock_l"] = litres(int(row["low_stock_ml"]))
    data["pressure_bar"] = format_scaled(int(row["pressure_deci_bar"]), 10)
    data["price_per_l"] = format_money(int(row["price_cents_per_litre"]))
    data["low_stock"] = int(row["stock_ml"]) <= int(row["low_stock_ml"])
    data["blankets"] = int(
        store.scalar(
            "SELECT COUNT(*) FROM blanket_events WHERE gas_id = ?",
            (int(row["id"]),),
        )
        or 0
    )
    data["drawn_ml"] = drawn
    data["drawn_l"] = litres(drawn)
    data["spent_cents"] = spent
    data["spent"] = format_money(spent)
    return data


def event_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["headspace_l"] = litres(int(row["headspace_ml"]))
    data["wine_l"] = litres(int(row["wine_ml"]))
    data["gas_l"] = litres(int(row["gas_ml"]))
    data["exchanges"] = format_scaled(int(row["exchanges_x10"]), 10)
    data["target_o2_pct"] = format_scaled(int(row["target_o2_deci"]), 10)
    data["cost"] = format_money(int(row["cost_cents"]))
    return data


def vessel_status(store: Store, vessel: sqlite3.Row, as_of: date) -> dict[str, Any]:
    """Derived protection state of one vessel on ``as_of``.

    Nothing here is stored: headspace from the wine actually in
    the vessel, state from the latest blanket and its verdicts
    against the day asked about, so yesterday's answer and
    tomorrow's are both honest from the same rows.
    """
    capacity_ml = int(vessel["capacity_ml"])
    occupants = _occupants(store, int(vessel["id"]))
    wine_ml = sum(int(lot["volume_ml"]) for lot in occupants)
    headspace_ml = max(capacity_ml - wine_ml, 0)
    style = _style_of(occupants)
    event = _latest_event(store, int(vessel["id"]))
    data: dict[str, Any] = {
        "vessel_code": vessel["code"],
        "vessel_status": vessel["status"],
        "capacity_ml": capacity_ml,
        "capacity_l": litres(capacity_ml),
        "wine_ml": wine_ml,
        "wine_l": litres(wine_ml),
        "headspace_ml": headspace_ml,
        "headspace_l": litres(headspace_ml),
        "ullage_pct": percent(headspace_ml, capacity_ml),
        "lots": [str(lot["code"]) for lot in occupants],
        "style": style,
        "as_of": as_of.isoformat(),
    }
    flags: list[str] = []
    if occupants and headspace_ml == 0:
        flags.append("full")
    if not occupants:
        flags.append("empty")
    if event is None:
        data.update(
            protection_status="never",
            last_blanket_on=None,
            gas_code=None,
            target_o2_pct=None,
            due_on=None,
            effective_due_on=None,
            days_until_due=None,
            days_overdue=None,
            risk_tier=("elevated" if style in ("white", "sparkling") else "watch")
            if style is not None
            else None,
            latest_verification=None,
        )
        # Never blanketed: charge pickup from the day the oldest
        # occupant arrived, when that day is on record.
        started = [
            parse_date(str(lot["started_on"])) for lot in occupants if lot["started_on"]
        ]
        if style is not None and started:
            days = max((as_of - min(started)).days, 0)
            charged = pickup_centi(style, days, headspace_ml, capacity_ml)
        else:
            charged = None
        data["estimated_do_pickup_centi_mg_l"] = charged
        data["estimated_do_pickup_mg_l"] = (
            format_scaled(charged, 100) if charged is not None else None
        )
        data["flags"] = flags
        return data
    verifications = _verifications(store, int(event["id"]))
    due = _effective_due(event, verifications)
    days_until = (due - as_of).days
    if days_until < 0:
        state = "overdue"
    elif days_until <= DUE_WINDOW_DAYS:
        state = "due"
    else:
        state = "protected"
    days_overdue = max(-days_until, 0)
    event_style = str(event["style"])
    latest = verifications[-1] if verifications else None
    if latest is not None and latest["verdict"] == "fail":
        flags.append("verification-failed")
    if state == "overdue":
        flags.append("overdue")
    elif state == "due":
        flags.append("due")
    charged = (
        pickup_centi(event_style, days_overdue, headspace_ml, capacity_ml)
        if state == "overdue"
        else 0
    )
    data.update(
        protection_status=state,
        last_blanket_on=event["applied_on"],
        gas_code=event["gas_code"],
        gas_kind=event["gas_kind"],
        target_o2_pct=format_scaled(int(event["target_o2_deci"]), 10),
        due_on=event["due_on"],
        effective_due_on=due.isoformat(),
        days_until_due=days_until,
        days_overdue=days_overdue,
        risk_tier=(
            risk_tier(event_style, days_overdue) if state == "overdue" else None
        ),
        estimated_do_pickup_centi_mg_l=charged,
        estimated_do_pickup_mg_l=format_scaled(charged, 100),
        latest_verification=(
            {
                "measured_on": latest["measured_on"],
                "o2_pct": format_scaled(int(latest["o2_deci"]), 10),
                "verdict": latest["verdict"],
            }
            if latest is not None
            else None
        ),
        flags=flags,
    )
    return data


def add_gas(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", GAS_KINDS)
    stock_ml = parse_litres(args.stock_l, "stock-l")
    capacity_ml = (
        parse_litres(args.cylinder_l, "cylinder-l") if args.cylinder_l else stock_ml
    )
    _check(capacity_ml > 0, "cylinder-l must be more than zero")
    _check(
        stock_ml <= capacity_ml,
        f"stock {litres(stock_ml)} L exceeds the cylinder bank"
        f" capacity {litres(capacity_ml)} L",
    )
    pressure = (
        parse_scaled(
            args.pressure_bar,
            "pressure-bar",
            10,
            minimum=0,
            maximum=MAX_PRESSURE_DECI_BAR,
        )
        if args.pressure_bar
        else 0
    )
    price = parse_money(args.price_per_l, "price-per-l") if args.price_per_l else 0
    _check(price >= 0, "price-per-l cannot be negative")
    low_stock_ml = (
        parse_litres(args.low_stock_l, "low-stock-l")
        if args.low_stock_l
        else div_half_up(capacity_ml, 5)
    )
    _check(
        low_stock_ml <= capacity_ml,
        "low-stock-l cannot exceed the cylinder bank capacity",
    )
    with store.write(args.actor):
        try:
            gas_id = insert_row(
                store,
                "blanket_gases",
                code=code,
                kind=kind,
                stock_ml=stock_ml,
                capacity_ml=capacity_ml,
                pressure_deci_bar=pressure,
                price_cents_per_litre=price,
                low_stock_ml=low_stock_ml,
                supplier=optional_text(args.supplier),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"blanketing gas {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "gas_add",
            "blanket_gases",
            gas_id,
            code=code,
            kind=kind,
            stock_l=litres(stock_ml),
        )
    return {"gas": gas_view(store, get_gas(store, code))}


def list_gases(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all("SELECT * FROM blanket_gases ORDER BY code")
    return {"gases": [gas_view(store, row) for row in rows]}


def show_gas(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"gas": gas_view(store, get_gas(store, args.code))}


def restock_gas(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    gas = get_gas(store, args.code)
    added_ml = parse_litres(args.volume_l, "volume-l")
    _check(added_ml > 0, "volume-l must be more than zero")
    stock_ml = int(gas["stock_ml"])
    new_stock = stock_ml + added_ml
    _check(
        new_stock <= int(gas["capacity_ml"]),
        f"restock would take {gas['code']} to {litres(new_stock)} L,"
        f" over its {litres(int(gas['capacity_ml']))} L bank capacity",
    )
    if args.pressure_bar:
        pressure = parse_scaled(
            args.pressure_bar,
            "pressure-bar",
            10,
            minimum=0,
            maximum=MAX_PRESSURE_DECI_BAR,
        )
    elif stock_ml > 0:
        # Same bank, more gas in it: pressure follows the fill.
        pressure = div_half_up(int(gas["pressure_deci_bar"]) * new_stock, stock_ml)
        _check(
            pressure <= MAX_PRESSURE_DECI_BAR,
            "restock would over-pressure the bank; give the gauge"
            " reading with --pressure-bar",
        )
    else:
        pressure = int(gas["pressure_deci_bar"])
    price = (
        parse_money(args.price_per_l, "price-per-l")
        if args.price_per_l
        else int(gas["price_cents_per_litre"])
    )
    _check(price >= 0, "price-per-l cannot be negative")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE blanket_gases SET stock_ml = ?, pressure_deci_bar = ?,"
            " price_cents_per_litre = ? WHERE id = ?",
            (new_stock, pressure, price, int(gas["id"])),
        )
        _audit(
            store,
            args.actor,
            "gas_restock",
            "blanket_gases",
            int(gas["id"]),
            code=gas["code"],
            added_l=litres(added_ml),
            stock_l=litres(new_stock),
        )
    return {"gas": gas_view(store, get_gas(store, args.code))}


def apply_blanket(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    vessel = get_vessel(store, args.vessel)
    gas = get_gas(store, args.gas)
    seal = require_choice(args.seal, "seal", SEALS)
    applied = on_date(args)
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']};"
            " there is no wine surface to blanket"
        )
    occupants = _occupants(store, int(vessel["id"]))
    if not occupants:
        raise TransitionError(
            f"vessel {vessel['code']} holds no wine; blanketing an"
            " empty vessel protects nothing"
        )
    capacity_ml = int(vessel["capacity_ml"])
    wine_ml = sum(int(lot["volume_ml"]) for lot in occupants)
    headspace_ml = capacity_ml - wine_ml
    _check(
        headspace_ml > 0,
        f"vessel {vessel['code']} is full to {litres(capacity_ml)} L;"
        " a topped vessel has no headspace to blanket",
    )
    style = _style_of(occupants) or "red"
    if args.target_o2_pct:
        target = deci_pct(args.target_o2_pct, "target-o2-pct")
        _check(
            MIN_TARGET_DECI <= target <= MAX_TARGET_DECI,
            "target-o2-pct must be between 0.5 and 5.0",
        )
    else:
        target = TARGET_O2_DECI[style]
    latest = _latest_event(store, int(vessel["id"]))
    if latest is not None:
        _check(
            applied >= parse_date(str(latest["applied_on"])),
            f"vessel {vessel['code']} was last blanketed on"
            f" {latest['applied_on']}; a blanket cannot be"
            " backdated over it",
        )
    kind = str(gas["kind"])
    tenths = exchanges_x10(kind, target)
    gas_ml = div_half_up(headspace_ml * tenths, 10)
    stock_ml = int(gas["stock_ml"])
    if gas_ml > stock_ml:
        raise InsufficientError(
            f"blanketing {vessel['code']} needs {litres(gas_ml)} L of"
            f" {gas['code']} ({format_scaled(tenths, 10)} exchanges of"
            f" a {litres(headspace_ml)} L headspace) but only"
            f" {litres(stock_ml)} L is in stock; restock or use"
            " another gas -- a half-blanket is not recorded"
        )
    cost_cents = div_half_up(gas_ml * int(gas["price_cents_per_litre"]), 1_000)
    days = protection_days(kind, seal)
    due = applied + timedelta(days=days)
    new_stock = stock_ml - gas_ml
    pressure = (
        div_half_up(int(gas["pressure_deci_bar"]) * new_stock, stock_ml)
        if stock_ml > 0
        else int(gas["pressure_deci_bar"])
    )
    main_lot = max(occupants, key=lambda lot: int(lot["volume_ml"]))
    with store.write(args.actor):
        event_id = insert_row(
            store,
            "blanket_events",
            vessel_id=int(vessel["id"]),
            lot_id=int(main_lot["id"]),
            gas_id=int(gas["id"]),
            applied_on=applied.isoformat(),
            style=style,
            seal=seal,
            capacity_ml=capacity_ml,
            wine_ml=wine_ml,
            headspace_ml=headspace_ml,
            exchanges_x10=tenths,
            gas_ml=gas_ml,
            target_o2_deci=target,
            protection_days=days,
            due_on=due.isoformat(),
            cost_cents=cost_cents,
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        store.conn.execute(
            "UPDATE blanket_gases SET stock_ml = ?, pressure_deci_bar = ?"
            " WHERE id = ?",
            (new_stock, pressure, int(gas["id"])),
        )
        _audit(
            store,
            args.actor,
            "blanket_apply",
            "blanket_events",
            event_id,
            vessel=vessel["code"],
            gas=gas["code"],
            gas_l=litres(gas_ml),
            due_on=due.isoformat(),
            cost_cents=cost_cents,
        )
    row = store.one(
        "SELECT e.*, g.code AS gas_code, g.kind AS gas_kind,"
        " v.code AS vessel_code FROM blanket_events e"
        " JOIN blanket_gases g ON g.id = e.gas_id"
        " JOIN vessels v ON v.id = e.vessel_id WHERE e.id = ?",
        (event_id,),
    )
    if row is None:  # pragma: no cover - the row was just inserted
        raise ValidationError("blanket event vanished after insert")
    view = event_view(row)
    view["lot_code"] = main_lot["code"]
    view["gas_stock_ml"] = new_stock
    view["gas_stock_l"] = litres(new_stock)
    view["gas_pressure_bar"] = format_scaled(pressure, 10)
    view["low_stock"] = new_stock <= int(gas["low_stock_ml"])
    return {
        "blanket": view,
        "status": vessel_status(store, vessel, applied),
    }


def verify_blanket(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    vessel = get_vessel(store, args.vessel)
    measured = on_date(args)
    oxygen = deci_pct(args.o2_pct, "o2-pct")
    _check(
        oxygen <= AIR_O2_DECI,
        "o2-pct cannot exceed air's 20.9%; check the analyser",
    )
    event = _latest_event(store, int(vessel["id"]))
    if event is None:
        raise TransitionError(
            f"vessel {vessel['code']} has never been blanketed;"
            " there is no blanket to verify"
        )
    applied = parse_date(str(event["applied_on"]))
    _check(
        measured >= applied,
        f"the blanket on {vessel['code']} was applied"
        f" {event['applied_on']}; a verification cannot predate it",
    )
    verifications = _verifications(store, int(event["id"]))
    if verifications:
        last = parse_date(str(verifications[-1]["measured_on"]))
        _check(
            measured >= last,
            "verifications are chronological; this one predates"
            f" the {last.isoformat()} reading",
        )
    target = int(event["target_o2_deci"])
    verdict = "pass" if oxygen <= target else "fail"
    before_due = _effective_due(event, verifications)
    with store.write(args.actor):
        verification_id = insert_row(
            store,
            "blanket_verifications",
            event_id=int(event["id"]),
            vessel_id=int(vessel["id"]),
            measured_on=measured.isoformat(),
            o2_deci=oxygen,
            target_o2_deci=target,
            verdict=verdict,
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "verify",
            "blanket_verifications",
            verification_id,
            vessel=vessel["code"],
            o2_pct=format_scaled(oxygen, 10),
            verdict=verdict,
        )
    after_due = _effective_due(event, _verifications(store, int(event["id"])))
    status = vessel_status(store, vessel, measured)
    return {
        "verification": {
            "vessel_code": vessel["code"],
            "gas_code": event["gas_code"],
            "measured_on": measured.isoformat(),
            "o2_pct": format_scaled(oxygen, 10),
            "target_o2_pct": format_scaled(target, 10),
            "verdict": verdict,
            "due_on": event["due_on"],
            "effective_due_on": after_due.isoformat(),
            "shortened": after_due < before_due,
            "protection_status": status["protection_status"],
            "risk_tier": status["risk_tier"],
        }
    }


def status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    vessel = get_vessel(store, args.code)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    return {"status": vessel_status(store, vessel, as_of)}


def list_events(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT e.*, g.code AS gas_code, g.kind AS gas_kind,"
        " v.code AS vessel_code FROM blanket_events e"
        " JOIN blanket_gases g ON g.id = e.gas_id"
        " JOIN vessels v ON v.id = e.vessel_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.vessel:
        vessel = get_vessel(store, args.vessel)
        sql += " AND e.vessel_id = ?"
        params.append(int(vessel["id"]))
    if args.gas:
        gas = get_gas(store, args.gas)
        sql += " AND e.gas_id = ?"
        params.append(int(gas["id"]))
    rows = store.all(sql + " ORDER BY e.applied_on, e.id", tuple(params))
    events = [event_view(row) for row in rows]
    return {
        "events": events,
        "gas_used_ml": sum(int(row["gas_ml"]) for row in rows),
        "gas_used_l": litres(sum(int(row["gas_ml"]) for row in rows)),
        "cost_cents": sum(int(row["cost_cents"]) for row in rows),
        "cost": format_money(sum(int(row["cost_cents"]) for row in rows)),
    }


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "gas_kinds": list(GAS_KINDS),
        "seals": list(SEALS),
        "protection_states": list(PROTECTION_STATES),
        "risk_tiers": list(RISK_TIERS),
        "air_o2_pct": format_scaled(AIR_O2_DECI, 10),
        "target_o2_pct_by_style": {
            style: format_scaled(TARGET_O2_DECI[style], 10) for style in STYLES
        },
        "base_protection_days": dict(BASE_PROTECTION_DAYS),
        "seal_percent": dict(SEAL_PERCENT),
        "grace_days_by_style": dict(GRACE_DAYS),
        "due_window_days": DUE_WINDOW_DAYS,
        "failed_grace_days": FAILED_GRACE_DAYS,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    vessels = store.all(
        "SELECT * FROM vessels WHERE status IN ('empty', 'in_use')" " ORDER BY code"
    )
    statuses = [
        vessel_status(store, vessel, as_of)
        for vessel in vessels
        if _occupants(store, int(vessel["id"]))
    ]
    tier_rank = {tier: index for index, tier in enumerate(RISK_TIERS)}
    overdue = sorted(
        (s for s in statuses if s["protection_status"] == "overdue"),
        key=lambda s: (
            -tier_rank[str(s["risk_tier"])],
            -int(s["days_overdue"] or 0),
            str(s["vessel_code"]),
        ),
    )
    gases = [
        gas_view(store, row)
        for row in store.all("SELECT * FROM blanket_gases ORDER BY code")
    ]
    return {
        "as_of": as_of.isoformat(),
        "vessels": len(statuses),
        **{
            state: sum(1 for s in statuses if s["protection_status"] == state)
            for state in PROTECTION_STATES
        },
        "overdue_vessels": overdue,
        "due_vessels": [s for s in statuses if s["protection_status"] == "due"],
        "never_blanketed": [s for s in statuses if s["protection_status"] == "never"],
        "vessel_status": statuses,
        "low_stock_gases": [g for g in gases if g["low_stock"]],
        "gases": gases,
        "blankets": int(store.scalar("SELECT COUNT(*) FROM blanket_events") or 0),
        "gas_used_l": litres(
            int(
                store.scalar("SELECT COALESCE(SUM(gas_ml), 0) FROM blanket_events") or 0
            )
        ),
        "cost_cents": int(
            store.scalar("SELECT COALESCE(SUM(cost_cents), 0) FROM blanket_events") or 0
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "blanketing", help="inert-gas headspace blanketing of vessels"
    ).add_subparsers(dest="blanketing_command", required=True)
    gas = top.add_parser("gas", help="blanketing gas cylinder stock")
    gas_sub = gas.add_subparsers(dest="blanketing_gas_command", required=True)
    p = gas_sub.add_parser("add", help="register a gas cylinder bank")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=GAS_KINDS)
    p.add_argument("--stock-l", required=True)
    p.add_argument("--cylinder-l", help="bank capacity; defaults to stock")
    p.add_argument("--pressure-bar")
    p.add_argument("--price-per-l")
    p.add_argument("--low-stock-l")
    p.add_argument("--supplier")
    p.add_argument("--notes")
    p.set_defaults(handler=add_gas)
    p = gas_sub.add_parser("list", help="list gases and stock")
    p.set_defaults(handler=list_gases)
    p = gas_sub.add_parser("show", help="one gas in detail")
    p.add_argument("code")
    p.set_defaults(handler=show_gas)
    p = gas_sub.add_parser("restock", help="add gas to a cylinder bank")
    p.add_argument("code")
    p.add_argument("--volume-l", required=True)
    p.add_argument("--pressure-bar")
    p.add_argument("--price-per-l")
    p.set_defaults(handler=restock_gas)
    p = top.add_parser("blanket", help="blanket a part-full vessel")
    p.add_argument("--vessel", required=True)
    p.add_argument("--gas", required=True)
    p.add_argument("--seal", choices=SEALS, default="standard")
    p.add_argument("--target-o2-pct")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=apply_blanket)
    p = top.add_parser("verify", help="record a headspace oxygen reading")
    p.add_argument("--vessel", required=True)
    p.add_argument("--o2-pct", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=verify_blanket)
    p = top.add_parser("status", help="protection state of one vessel")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=status)
    p = top.add_parser("events", help="list blanket applications")
    p.add_argument("--vessel")
    p.add_argument("--gas")
    p.set_defaults(handler=list_events)
    p = top.add_parser("kinds", help="gases, targets and protection spans")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="overdue, due and low-stock report")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
