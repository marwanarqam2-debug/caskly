"""Biological ageing under flor: fino, manzanilla and vin jaune.

Some white wines age not sealed away from air but under a living
veil of yeast -- flor -- that floats on the surface, feeds on
oxygen and alcohol, and leaves the wine bone dry, pale and
smelling of almonds and chamomile. The veil only forms with
headspace, so these barrels are deliberately never filled, and
the discipline differs sharply by style:

* A lot starts in a barrel or cask -- flor needs wood and a
  surface, not a sealed tank -- from a white variety, with the
  fill level leaving the style's ullage: fino and manzanilla
  barrels sit about five-sixths full (10-25% headspace), vin
  jaune starts fuller and the ullage grows as it evaporates
  (5-20%). A brim-full vessel is refused: no oxygen, no veil,
  just an ordinary white wine pretending.
* Style is a calendar and a climate. Fino and manzanilla need
  at least 24 months under flor; vin jaune needs 75 months --
  six years and three months -- untouched. Manzanilla is the
  coastal wine and its cellar humidity readings are judged
  against a 65% floor; a dry inland cellar makes fino, whatever
  the label hoped.
* Readings track the veil itself: flor coverage percent,
  temperature, humidity, acetaldehyde (the almond note the veil
  makes), volatile acidity (the vinegar note when it fails) and
  the measured volume, so evaporation is derived rather than
  guessed. Coverage under half the surface is a breaking veil;
  volatile acidity past 0.60 g/L is acetic trouble; both are
  counted, and a lot whose veil has been broken for two
  consecutive readings is flagged for rescue or declassification.
* Topping is where styles part company. Fino and manzanilla may
  be topped with wine of the same age, recorded by volume, but
  never back to brim-full -- the headspace is the point. Vin
  jaune is never topped at all: the growing ullage is the wine,
  and topping it needs an override that records the name being
  given up.
* Finishing judges the calendar first -- no override makes 74
  months into vin jaune, only a declassification override
  records finishing early under a lesser name -- then the
  chemistry: acetaldehyde inside the style band, volatile
  acidity under the ceiling, alcohol inside the style band,
  evaporation loss per year inside the sanity band (a barrel
  losing 10% a year is leaking, not breathing), and for fino
  and manzanilla a veil still covering most of the surface at
  the end.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_vessel
from caskly.common import entity_auditor, get_block, get_variety, on_date, resolve_ref
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
from caskly.store import Store, row_dict
from caskly.values import (
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    require_choice,
    require_code,
    require_text,
)

LOT_STATUSES = ("ageing", "finished", "discarded")
STYLES = ("fino", "manzanilla", "vin_jaune")
# Minimum months under flor before the name is earned.
STYLE_MIN_MONTHS: dict[str, int] = {
    "fino": 24,
    "manzanilla": 24,
    "vin_jaune": 75,
}
# Ullage at filling, percent of vessel capacity x10.
STYLE_ULLAGE_PCT_X10: dict[str, tuple[int, int]] = {
    "fino": (100, 250),
    "manzanilla": (100, 250),
    "vin_jaune": (50, 200),
}
# Acetaldehyde band at finishing, mg/L.
STYLE_ACETALDEHYDE_MG_L: dict[str, tuple[int, int]] = {
    "fino": (250, 550),
    "manzanilla": (250, 550),
    "vin_jaune": (300, 650),
}
# Alcohol band at finishing, centi-percent.
STYLE_ABV_CENTI: dict[str, tuple[int, int]] = {
    "fino": (1450, 1750),
    "manzanilla": (1450, 1750),
    "vin_jaune": (1250, 1550),
}
VESSEL_KINDS = ("barrel", "cask")
VEIL_BREAKING_PCT = 50  # coverage under half the surface
VEIL_HEALTHY_PCT = 70
VA_CEILING_CENTI_G_L = 60  # 0.60 g/L volatile acidity
MANZANILLA_HUMIDITY_FLOOR_PCT = 65
HOT_C_X10 = 220  # past 22 C the veil thins and VA climbs
COLD_C_X10 = 120  # under 12 C the veil sleeps
# Evaporation sanity band, percent of fill volume per year x10.
EVAP_MIN_PCT_YEAR_X10 = 10  # 1.0%/yr: suspiciously sealed
EVAP_MAX_PCT_YEAR_X10 = 80  # 8.0%/yr: leaking, not breathing
# Topping may never bring ullage under this, percent x10.
TOP_MIN_ULLAGE_PCT_X10 = 80

_audit = entity_auditor("flor")


def _centi(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=minimum, maximum=maximum)


def months_between(start: date, end: date) -> int:
    """Whole calendar months from start to end, never negative."""
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if end.day < start.day:
        months -= 1
    return max(months, 0)


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM flor_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "flor lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM flor_events WHERE lot_id = ? ORDER BY event_on, id",
        (lot_id,),
    )


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    readings = [e for e in events if e["kind"] == "reading"]
    tops = [e for e in events if e["kind"] == "top"]
    started = parse_date(str(row["started_on"]))
    finished = parse_date(str(row["finished_on"])) if row["finished_on"] else None
    months = months_between(started, finished or today)
    style = str(row["style"])
    capacity_ml = int(row["vessel_capacity_ml"])
    fill_ml = int(row["fill_volume_ml"])
    topped_ml = sum(int(e["volume_ml"] or 0) for e in tops)
    measured = [int(e["volume_ml"]) for e in readings if e["volume_ml"] is not None]
    current_ml = measured[-1] if measured else fill_ml + topped_ml
    ullage_pct_x10 = (capacity_ml - current_ml) * 1000 // capacity_ml
    coverages = [
        int(e["coverage_pct"]) for e in readings if e["coverage_pct"] is not None
    ]
    broken_streak = 0
    for coverage in reversed(coverages):
        if coverage < VEIL_BREAKING_PCT:
            broken_streak += 1
        else:
            break
    humidities = [
        int(e["humidity_pct"]) for e in readings if e["humidity_pct"] is not None
    ]
    evap_pct_year_x10 = None
    if months >= 6 and measured:
        lost_ml = fill_ml + topped_ml - current_ml
        evap_pct_year_x10 = lost_ml * 1000 * 12 // (fill_ml * months)
    return {
        "months_under_flor": months,
        "min_months": STYLE_MIN_MONTHS[style],
        "calendar_earned": bool(months >= STYLE_MIN_MONTHS[style]),
        "ullage_pct": format_scaled(ullage_pct_x10, 10),
        "current_volume_l": format_scaled(current_ml, 1000),
        "topped_volume_l": format_scaled(topped_ml, 1000),
        "top_events": len(tops),
        "latest_coverage_pct": coverages[-1] if coverages else None,
        "veil_breaking_readings": sum(1 for c in coverages if c < VEIL_BREAKING_PCT),
        "veil_broken_streak": broken_streak,
        "veil_at_risk": bool(row["status"] == "ageing" and broken_streak >= 2),
        "acetic_readings": sum(
            1
            for e in readings
            if e["va_centi_g_l"] is not None
            and int(e["va_centi_g_l"]) > VA_CEILING_CENTI_G_L
        ),
        "hot_readings": sum(
            1
            for e in readings
            if e["temperature_c_x10"] is not None
            and int(e["temperature_c_x10"]) > HOT_C_X10
        ),
        "cold_readings": sum(
            1
            for e in readings
            if e["temperature_c_x10"] is not None
            and int(e["temperature_c_x10"]) < COLD_C_X10
        ),
        "mean_humidity_pct": (
            None
            if not humidities
            else format_scaled(sum(humidities) * 10 // len(humidities), 10)
        ),
        "humidity_below_manzanilla_floor": bool(
            style == "manzanilla"
            and humidities
            and sum(humidities) < MANZANILLA_HUMIDITY_FLOOR_PCT * len(humidities)
        ),
        "evaporation_pct_per_year": (
            None if evap_pct_year_x10 is None else format_scaled(evap_pct_year_x10, 10)
        ),
        "events": len(events),
    }


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("vessel_capacity_ml", None)
    for field, label, scale in (
        ("fill_volume_ml", "fill_volume_l", 1000),
        ("final_volume_ml", "final_volume_l", 1000),
        ("final_abv_centi", "final_abv_pct", 100),
        ("final_va_centi_g_l", "final_va_g_l", 100),
    ):
        value = data.pop(field)
        data[label] = None if value is None else format_scaled(int(value), scale)
    data.update(lot_state(store, row, as_of))
    return data


def start(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired")
    variety = get_variety(store, args.variety)
    if variety["color"] != "white":
        raise ValidationError(
            f"{variety['name']} is a {variety['color']} variety; flor"
            " ageing is white wine under a veil -- red wine under"
            " flor is a fault, not a style"
        )
    vessel = get_vessel(store, args.vessel)
    if vessel["kind"] not in VESSEL_KINDS:
        raise ValidationError(
            f"vessel {vessel['code']} is a {vessel['kind']}; flor"
            " needs a barrel or cask with a surface to float on"
        )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it cannot"
            " hold an ageing lot"
        )
    style = require_choice(args.style, "style", STYLES)
    capacity_ml = int(vessel["capacity_ml"])
    fill_ml = parse_scaled(args.fill_volume_l, "fill-volume-l", 1000, minimum=1)
    if fill_ml > capacity_ml:
        raise ValidationError(
            f"{format_scaled(fill_ml, 1000)} L does not fit vessel"
            f" {vessel['code']} at {format_scaled(capacity_ml, 1000)} L"
        )
    ullage_pct_x10 = (capacity_ml - fill_ml) * 1000 // capacity_ml
    low, high = STYLE_ULLAGE_PCT_X10[style]
    if ullage_pct_x10 < low:
        raise ValidationError(
            f"ullage {format_scaled(ullage_pct_x10, 10)}% starves the"
            f" veil; {style} barrels are filled leaving"
            f" {format_scaled(low, 10)}-{format_scaled(high, 10)}%"
            " headspace -- no oxygen, no flor"
        )
    if ullage_pct_x10 > high:
        raise ValidationError(
            f"ullage {format_scaled(ullage_pct_x10, 10)}% is past the"
            f" {style} band {format_scaled(low, 10)}-"
            f"{format_scaled(high, 10)}%; that much air oxidises"
            " faster than the veil can protect"
        )
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO flor_lots (code, block_id, variety_id,"
                " vessel_id, vintage, style, fill_volume_ml,"
                " started_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    int(variety["id"]),
                    int(vessel["id"]),
                    vintage,
                    style,
                    fill_ml,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"flor lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "flor_lots",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            variety=variety["name"],
            vessel=vessel["code"],
            style=style,
            ullage_pct=format_scaled(ullage_pct_x10, 10),
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def _ageing(store: Store, ref: str) -> sqlite3.Row:
    row = get_lot(store, ref)
    if row["status"] != "ageing":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; readings and"
            " topping belong to wine still under its veil"
        )
    return row


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _ageing(store, args.code)
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the ageing")
    coverage = (
        None
        if args.coverage_pct is None
        else parse_scaled(args.coverage_pct, "coverage-pct", 1, minimum=0, maximum=100)
    )
    temperature = (
        None
        if args.temperature_c is None
        else parse_scaled(
            args.temperature_c, "temperature-c", 10, minimum=-100, maximum=500
        )
    )
    humidity = (
        None
        if args.humidity_pct is None
        else parse_scaled(args.humidity_pct, "humidity-pct", 1, minimum=0, maximum=100)
    )
    acetaldehyde = (
        None
        if args.acetaldehyde_mg_l is None
        else parse_scaled(
            args.acetaldehyde_mg_l, "acetaldehyde-mg-l", 1, minimum=0, maximum=2000
        )
    )
    va = _centi(args.va_g_l, "va-g-l", maximum=500)
    volume_ml = (
        None
        if args.volume_l is None
        else parse_scaled(args.volume_l, "volume-l", 1000, minimum=1)
    )
    if volume_ml is not None and volume_ml > int(row["vessel_capacity_ml"]):
        raise ValidationError(
            f"measured {format_scaled(volume_ml, 1000)} L in a vessel"
            f" holding {format_scaled(int(row['vessel_capacity_ml']), 1000)}"
            " L; check the dipstick"
        )
    if all(
        v is None
        for v in (coverage, temperature, humidity, acetaldehyde, va, volume_ml)
    ):
        raise ValidationError("a reading must measure something")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO flor_events (lot_id, event_on, kind,"
                " coverage_pct, temperature_c_x10, humidity_pct,"
                " acetaldehyde_mg_l, va_centi_g_l, volume_ml, notes,"
                " created_at) VALUES (?, ?, 'reading', ?, ?, ?, ?, ?,"
                " ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    coverage,
                    temperature,
                    humidity,
                    acetaldehyde,
                    va,
                    volume_ml,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"lot {row['code']} already has a reading on"
                f" {event_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.read",
            "flor_lots",
            int(row["id"]),
            code=row["code"],
            coverage_pct=coverage,
            va_g_l=None if va is None else format_scaled(va, 100),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def top_up(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _ageing(store, args.code)
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("topping cannot predate the ageing")
    override = optional_text(args.override)
    style = str(row["style"])
    if style == "vin_jaune" and not override:
        raise ValidationError(
            "vin jaune is never topped; the growing ullage is the"
            " wine -- topping it needs an --override recording the"
            " name being given up"
        )
    volume_ml = parse_scaled(args.volume_l, "volume-l", 1000, minimum=1)
    state = lot_state(store, row, event_on)
    current_ml = int(
        parse_scaled(str(state["current_volume_l"]), "current", 1000, minimum=0)
    )
    capacity_ml = int(row["vessel_capacity_ml"])
    new_ml = current_ml + volume_ml
    if new_ml > capacity_ml:
        raise ValidationError(
            f"topping {format_scaled(volume_ml, 1000)} L overflows"
            f" vessel {row['vessel_code']}"
        )
    ullage_pct_x10 = (capacity_ml - new_ml) * 1000 // capacity_ml
    if ullage_pct_x10 < TOP_MIN_ULLAGE_PCT_X10 and not override:
        raise ValidationError(
            f"topping to {format_scaled(ullage_pct_x10, 10)}% ullage"
            " drowns the veil; flor barrels keep at least 8.0%"
            " headspace -- the headspace is the point"
        )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO flor_events (lot_id, event_on, kind,"
                " volume_ml, notes, created_at)"
                " VALUES (?, ?, 'top', ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    volume_ml,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"lot {row['code']} already has a top recorded on"
                f" {event_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.top",
            "flor_lots",
            int(row["id"]),
            code=row["code"],
            volume_l=format_scaled(volume_ml, 1000),
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _ageing(store, args.code)
    finished_on = on_date(args)
    override = optional_text(args.override)
    style = str(row["style"])
    months = months_between(parse_date(str(row["started_on"])), finished_on)
    if months < STYLE_MIN_MONTHS[style] and not override:
        raise ValidationError(
            f"{months} months under flor is not {style}; the name"
            f" needs {STYLE_MIN_MONTHS[style]} months -- finishing"
            " early needs an --override recording the lesser name"
            " it is declassified to"
        )
    acetaldehyde = parse_scaled(
        args.acetaldehyde_mg_l, "acetaldehyde-mg-l", 1, minimum=0, maximum=2000
    )
    low, high = STYLE_ACETALDEHYDE_MG_L[style]
    if not low <= acetaldehyde <= high and not override:
        raise ValidationError(
            f"acetaldehyde {acetaldehyde} mg/L is outside the {style}"
            f" band {low}-{high} mg/L; the almond note does not"
            " match the declared style without an --override"
        )
    va = _centi(args.va_g_l, "va-g-l", maximum=500)
    if va is None:
        raise ValidationError("va-g-l is required")
    if va > VA_CEILING_CENTI_G_L and not override:
        raise ValidationError(
            f"volatile acidity {format_scaled(va, 100)} g/L is past"
            " 0.60 g/L; the veil failed and the wine is turning --"
            " that finish needs an --override"
        )
    final_abv = _centi(args.final_abv_pct, "final-abv-pct", minimum=1, maximum=2000)
    if final_abv is None:
        raise ValidationError("final-abv-pct is required")
    abv_low, abv_high = STYLE_ABV_CENTI[style]
    if not abv_low <= final_abv <= abv_high and not override:
        raise ValidationError(
            f"alcohol {format_scaled(final_abv, 100)}% is outside the"
            f" {style} band {format_scaled(abv_low, 100)}-"
            f"{format_scaled(abv_high, 100)}% without an --override"
        )
    final_ml = parse_scaled(args.final_volume_l, "final-volume-l", 1000, minimum=1)
    if final_ml > int(row["vessel_capacity_ml"]):
        raise ValidationError("final volume exceeds the vessel")
    state = lot_state(store, row, finished_on)
    if style in ("fino", "manzanilla"):
        coverage = state["latest_coverage_pct"]
        if coverage is not None and int(coverage) < VEIL_HEALTHY_PCT and not override:
            raise ValidationError(
                f"the veil covered only {coverage}% at the last"
                f" reading; {style} finishes under a living veil of"
                f" at least {VEIL_HEALTHY_PCT}% -- record an"
                " --override for a broken-veil finish"
            )
        if state["humidity_below_manzanilla_floor"] and not override:
            raise ValidationError(
                "mean cellar humidity sat under the 65% manzanilla"
                " floor; a dry inland cellar makes fino, whatever"
                " the label hoped -- record an --override"
            )
    evap = state["evaporation_pct_per_year"]
    if evap is not None and not override:
        evap_x10 = parse_scaled(str(evap), "evaporation", 10, minimum=-1000)
        if evap_x10 > EVAP_MAX_PCT_YEAR_X10:
            raise ValidationError(
                f"evaporation {evap}% per year is past 8.0%; that"
                " barrel is leaking, not breathing -- record an"
                " --override"
            )
        if 0 <= evap_x10 < EVAP_MIN_PCT_YEAR_X10 and months >= 24:
            raise ValidationError(
                f"evaporation {evap}% per year under flor is"
                " suspiciously sealed; a veiled barrel breathes --"
                " check the volume readings or record an --override"
            )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE flor_lots SET status = 'finished', finished_on = ?,"
            " final_volume_ml = ?, final_abv_centi = ?,"
            " final_acetaldehyde_mg_l = ?, final_va_centi_g_l = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                finished_on.isoformat(),
                final_ml,
                final_abv,
                acetaldehyde,
                va,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.finish",
            "flor_lots",
            int(row["id"]),
            code=row["code"],
            months_under_flor=months,
            acetaldehyde_mg_l=acetaldehyde,
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), finished_on)}


def discard(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] in ("finished", "discarded"):
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; it cannot be discarded"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE flor_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "flor_lots",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"lot": lot_view(store, get_lot(store, args.code))}


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM flor_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND l.status = ?"
        params.append(require_choice(args.status, "status", LOT_STATUSES))
    if args.style:
        sql += " AND l.style = ?"
        params.append(require_choice(args.style, "style", STYLES))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY l.started_on DESC, l.id DESC", tuple(params))
    return {"lots": [lot_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "styles": {
            style: {
                "min_months": STYLE_MIN_MONTHS[style],
                "ullage_pct": [
                    format_scaled(v, 10) for v in STYLE_ULLAGE_PCT_X10[style]
                ],
                "acetaldehyde_mg_l": list(STYLE_ACETALDEHYDE_MG_L[style]),
                "abv_pct": [format_scaled(v, 100) for v in STYLE_ABV_CENTI[style]],
                "topping": (
                    "never; the growing ullage is the wine"
                    if style == "vin_jaune"
                    else "same-age wine, keeping 8.0% headspace"
                ),
            }
            for style in STYLES
        },
        "veil_breaking_pct": VEIL_BREAKING_PCT,
        "va_ceiling_g_l": format_scaled(VA_CEILING_CENTI_G_L, 100),
        "manzanilla_humidity_floor_pct": MANZANILLA_HUMIDITY_FLOOR_PCT,
        "evaporation_pct_per_year": [
            format_scaled(EVAP_MIN_PCT_YEAR_X10, 10),
            format_scaled(EVAP_MAX_PCT_YEAR_X10, 10),
        ],
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM flor_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id"
        " ORDER BY l.started_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    ageing = [v for v in views if v["status"] == "ageing"]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        "ageing": len(ageing),
        "finished": len(finished),
        "finished_by_style": {
            style: sum(1 for v in finished if v["style"] == style) for style in STYLES
        },
        "veil_at_risk": [v for v in ageing if v["veil_at_risk"]],
        "calendar_earned": [v for v in ageing if v["calendar_earned"]],
        "ageing_lots": ageing,
        "finished_volume_l": format_scaled(
            sum(
                int(row["final_volume_ml"] or 0)
                for row in rows
                if row["status"] == "finished"
            ),
            1000,
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "flor", help="biological ageing under a flor veil"
    ).add_subparsers(dest="flor_command", required=True)
    p = top.add_parser("start", help="fill a barrel leaving flor headspace")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--variety", required=True)
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--fill-volume-l", required=True)
    p.add_argument("--on", help="started YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("read", help="record a veil and cellar reading")
    p.add_argument("code")
    p.add_argument("--coverage-pct")
    p.add_argument("--temperature-c")
    p.add_argument("--humidity-pct")
    p.add_argument("--acetaldehyde-mg-l")
    p.add_argument("--va-g-l")
    p.add_argument("--volume-l")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("top", help="top with same-age wine (never vin jaune)")
    p.add_argument("code")
    p.add_argument("--volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="topped YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=top_up)
    p = top.add_parser("finish", help="finish against calendar and chemistry")
    p.add_argument("code")
    p.add_argument("--acetaldehyde-mg-l", required=True)
    p.add_argument("--va-g-l", required=True)
    p.add_argument("--final-abv-pct", required=True)
    p.add_argument("--final-volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list flor lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--style", choices=STYLES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="style calendars and bands")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="flor lots across styles")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
