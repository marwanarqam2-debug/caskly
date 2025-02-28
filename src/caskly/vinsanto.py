"""Vin santo: dried grapes, sealed caratelli and the madre.

Vin santo is patience made drinkable. Grapes dry on mats until
they have lost a third to more than half their weight, the
raisined must goes into small sealed barrels -- caratelli --
on top of the madre, the living sediment of every vintage
before, and nobody opens the barrel for years. The rules here
follow that arc:

* A lot starts at the drying mats: block, variety, style and
  the caratello it will sleep in. Style follows the fruit --
  bianco from white varieties, occhio di pernice, the partridge
  eye, from red -- and the barrel must be small, because a
  caratello is defined by its size: fifty to two hundred and
  twenty-five litres, sealed with wax and left alone.
* Drying is arithmetic. Harvest Brix and the weight the mats
  take away predict the pressed must: sugar is conserved while
  water leaves, so drying Brix rises in inverse proportion to
  the weight that remains, and pressed volume is banded in
  litres per hundred kilos of dried fruit. Pressing too early
  -- under the style's minimum weeks on the mats -- or losing
  too little or too much weight is refused, because the
  concentration is the wine.
* The madre is recorded at pressing as a share of the barrel:
  too little and the new must ferments without its ancestors,
  too much and there is no room for the vintage. From then the
  barrel is sealed; readings are ullage, alcohol, residual
  sugar and volatile acidity taken through the bung, and a
  reading that shows the ullage shrinking means somebody topped
  a barrel that is supposed to breathe down on its own.
* Finishing judges the calendar first -- years sealed, per
  style -- then alcohol and residual sugar in their bands,
  volatile acidity under its ceiling, and final volume against
  the evaporation the years predict: a caratello loses a
  measured share each year, and a barrel that comes back full
  was never really sealed.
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

LOT_STATUSES = ("drying", "ageing", "finished", "discarded")
STYLES = ("bianco", "occhio-di-pernice")
# Styles a variety colour can honestly give.
VARIETY_STYLES: dict[str, tuple[str, ...]] = {
    "red": ("occhio-di-pernice",),
    "white": ("bianco",),
    "rose": (),
}
# A caratello is a small barrel; the size is the definition.
VESSEL_KINDS = ("barrel",)
CARATELLO_ML = (50_000, 225_000)
# Harvest Brix band, centi: ripe but not yet raisined on the vine.
HARVEST_BRIX_CENTI = (1800, 2800)
# Weight lost on the mats, percent x10.
WEIGHT_LOSS_PCT_X10 = (300, 600)
# Minimum weeks drying before pressing, per style.
MIN_DRYING_DAYS = {"bianco": 60, "occhio-di-pernice": 75}
# Pressed must per 100 kg of dried grapes, litres x10.
PRESS_YIELD_L_X10 = (250, 450)
# Madre share of the barrel at pressing, percent x10.
MADRE_PCT_X10 = (50, 250)
# Minimum years sealed in the caratello, per style.
MIN_AGEING_DAYS = {"bianco": 3 * 365, "occhio-di-pernice": 4 * 365}
# Finished alcohol band, percent x100.
ALCOHOL_CENTI = (1400, 1900)
# Finished residual sugar band, g/L x10.
RESIDUAL_SUGAR_X10 = (500, 2000)
# Volatile acidity ceiling at finishing, centi g/L.
VA_CEILING_CENTI_G_L = 160
# Evaporation through the sealed wood, percent of volume a year x10.
EVAPORATION_PCT_X10_YEAR = 40
# Final volume may drift this far from the evaporation model, percent.
VOLUME_DRIFT_PCT = 20

_audit = entity_auditor("vinsanto")


def _centi(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=minimum, maximum=maximum)


def _deci(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 10, minimum=minimum, maximum=maximum)


def predicted(row: sqlite3.Row) -> tuple[int, int]:
    """Drying arithmetic: (dried_brix_centi, pressed_ml_at_mid_yield).

    Sugar is conserved on the mats while water leaves, so the
    Brix of the dried fruit is the harvest Brix divided by the
    share of weight that remains. Pressed volume at the middle
    of the yield band is the day-one expectation the press is
    later judged against.
    """
    remaining_x10 = 1000 - int(row["weight_loss_pct_x10"])
    dried_brix = int(row["harvest_brix_centi"]) * 1000 // remaining_x10
    dried_kg_x10 = int(row["grape_kg_x10"]) * remaining_x10 // 1000
    mid_yield_x10 = sum(PRESS_YIELD_L_X10) // 2
    pressed_ml = dried_kg_x10 * mid_yield_x10 // 10
    return dried_brix, pressed_ml


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM vinsanto_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "vin santo lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM vinsanto_events WHERE lot_id = ?" " ORDER BY event_on, id",
        (lot_id,),
    )


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    started = parse_date(str(row["started_on"]))
    pressed = parse_date(str(row["pressed_on"])) if row["pressed_on"] else None
    finished = parse_date(str(row["finished_on"])) if row["finished_on"] else None
    dried_brix, pressed_ml = predicted(row)
    ullages = [int(e["ullage_ml"]) for e in events if e["ullage_ml"] is not None]
    return {
        "days_drying": max(((pressed or today) - started).days, 0),
        "days_ageing": (max(((finished or today) - pressed).days, 0) if pressed else 0),
        "predicted_dried_brix": format_scaled(dried_brix, 100),
        "predicted_pressed_volume_l": format_scaled(pressed_ml, 1000),
        "latest_ullage_l": (format_scaled(ullages[-1], 1000) if ullages else None),
        "ullage_shrinks": sum(
            1
            for earlier, later in zip(ullages, ullages[1:], strict=False)
            if later < earlier
        ),
        "acetic_readings": sum(
            1
            for e in events
            if e["va_centi_g_l"] is not None
            and int(e["va_centi_g_l"]) > VA_CEILING_CENTI_G_L
        ),
        "events": len(events),
    }


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("vessel_capacity_ml", None)
    for field, label, scale in (
        ("grape_kg_x10", "grape_kg", 10),
        ("harvest_brix_centi", "harvest_brix", 100),
        ("weight_loss_pct_x10", "weight_loss_pct", 10),
        ("pressed_volume_ml", "pressed_volume_l", 1000),
        ("madre_pct_x10", "madre_pct", 10),
        ("final_volume_ml", "final_volume_l", 1000),
        ("final_alcohol_centi", "final_alcohol_pct", 100),
        ("final_sugar_x10", "final_residual_sugar_g_l", 10),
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
    vessel = get_vessel(store, args.vessel)
    if vessel["kind"] not in VESSEL_KINDS:
        raise ValidationError(
            f"vessel {vessel['code']} is a {vessel['kind']}; vin"
            " santo sleeps in a caratello, a small sealed barrel"
        )
    capacity = int(vessel["capacity_ml"])
    if not CARATELLO_ML[0] <= capacity <= CARATELLO_ML[1]:
        raise ValidationError(
            f"vessel {vessel['code']} holds"
            f" {format_scaled(capacity, 1000)} L; a caratello is"
            f" {format_scaled(CARATELLO_ML[0], 1000)}-"
            f"{format_scaled(CARATELLO_ML[1], 1000)} L, and the"
            " size is the definition"
        )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it"
            " cannot take a vin santo lot"
        )
    style = require_choice(args.style, "style", STYLES)
    variety_colour = str(variety["color"])
    if style not in VARIETY_STYLES.get(variety_colour, ()):
        raise ValidationError(
            f"{style} does not come off {variety['name']}, a"
            f" {variety_colour} variety; bianco is white fruit and"
            " occhio di pernice is red"
        )
    grape_kg = _deci(args.grape_kg, "grape-kg", minimum=1, maximum=1_000_000)
    if grape_kg is None:
        raise ValidationError("grape-kg is required")
    harvest_brix = _centi(args.harvest_brix, "harvest-brix", minimum=1, maximum=6000)
    if harvest_brix is None:
        raise ValidationError("harvest-brix is required")
    if not HARVEST_BRIX_CENTI[0] <= harvest_brix <= HARVEST_BRIX_CENTI[1]:
        raise ValidationError(
            f"harvest Brix {format_scaled(harvest_brix, 100)} is"
            f" outside {format_scaled(HARVEST_BRIX_CENTI[0], 100)}-"
            f"{format_scaled(HARVEST_BRIX_CENTI[1], 100)}; the mats"
            " do the concentrating, not the vine"
        )
    weight_loss = _deci(args.weight_loss_pct, "weight-loss-pct", minimum=1, maximum=900)
    if weight_loss is None:
        raise ValidationError("weight-loss-pct is required")
    if not WEIGHT_LOSS_PCT_X10[0] <= weight_loss <= WEIGHT_LOSS_PCT_X10[1]:
        raise ValidationError(
            f"declared weight loss {format_scaled(weight_loss, 10)}%"
            f" is outside {format_scaled(WEIGHT_LOSS_PCT_X10[0], 10)}-"
            f"{format_scaled(WEIGHT_LOSS_PCT_X10[1], 10)}%; under the"
            " band it is late-harvest wine, past it the mats took"
            " flavour with the water"
        )
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO vinsanto_lots (code, block_id, variety_id,"
                " vessel_id, vintage, style, grape_kg_x10,"
                " harvest_brix_centi, weight_loss_pct_x10, started_on,"
                " notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    int(variety["id"]),
                    int(vessel["id"]),
                    vintage,
                    style,
                    grape_kg,
                    harvest_brix,
                    weight_loss,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"vin santo lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "vinsanto_lots",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            variety=variety["name"],
            vessel=vessel["code"],
            style=style,
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def press(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "drying":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; only fruit on"
            " the mats can be pressed"
        )
    pressed_on = on_date(args)
    override = optional_text(args.override)
    drying_days = (pressed_on - parse_date(str(row["started_on"]))).days
    minimum = MIN_DRYING_DAYS[str(row["style"])]
    if drying_days < minimum and not override:
        raise ValidationError(
            f"{drying_days} days on the mats is not drying;"
            f" {row['style']} needs {minimum} days before the"
            " press -- record an --override"
        )
    pressed_ml = parse_scaled(
        args.pressed_volume_l, "pressed-volume-l", 1000, minimum=1
    )
    if pressed_ml > int(row["vessel_capacity_ml"]):
        raise ValidationError(
            f"pressed must {format_scaled(pressed_ml, 1000)} L does"
            f" not fit caratello {row['vessel_code']} at"
            f" {format_scaled(int(row['vessel_capacity_ml']), 1000)} L"
        )
    dried_kg_x10 = (
        int(row["grape_kg_x10"]) * (1000 - int(row["weight_loss_pct_x10"])) // 1000
    )
    yield_x10 = pressed_ml * 10 // dried_kg_x10 if dried_kg_x10 else 0
    if not PRESS_YIELD_L_X10[0] <= yield_x10 <= PRESS_YIELD_L_X10[1] and (not override):
        raise ValidationError(
            f"press yield {format_scaled(yield_x10, 10)} L per"
            " 100 kg dried fruit is outside"
            f" {format_scaled(PRESS_YIELD_L_X10[0], 10)}-"
            f"{format_scaled(PRESS_YIELD_L_X10[1], 10)}; the fruit"
            " was not dried as declared -- record an --override"
        )
    madre = _deci(args.madre_pct, "madre-pct", minimum=1, maximum=900)
    if madre is None:
        raise ValidationError("madre-pct is required")
    if not MADRE_PCT_X10[0] <= madre <= MADRE_PCT_X10[1] and not override:
        raise ValidationError(
            f"madre {format_scaled(madre, 10)}% of the barrel is"
            f" outside {format_scaled(MADRE_PCT_X10[0], 10)}-"
            f"{format_scaled(MADRE_PCT_X10[1], 10)}%; too little and"
            " the must ferments without its ancestors, too much"
            " and there is no room for the vintage -- record an"
            " --override"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vinsanto_lots SET status = 'ageing',"
            " pressed_on = ?, pressed_volume_ml = ?,"
            " madre_pct_x10 = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                pressed_on.isoformat(),
                pressed_ml,
                madre,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.press",
            "vinsanto_lots",
            int(row["id"]),
            code=row["code"],
            drying_days=drying_days,
            madre_pct=format_scaled(madre, 10),
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), pressed_on)}


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "ageing":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; readings belong"
            " to a sealed caratello still ageing"
        )
    event_on = on_date(args)
    if row["pressed_on"] and event_on < parse_date(str(row["pressed_on"])):
        raise ValidationError("a reading cannot predate the pressing")
    ullage_ml = (
        None
        if args.ullage_l is None
        else parse_scaled(args.ullage_l, "ullage-l", 1000, minimum=0)
    )
    alcohol = _centi(args.alcohol_pct, "alcohol-pct", maximum=2500)
    sugar = _deci(args.residual_sugar_g_l, "residual-sugar-g-l", maximum=5000)
    va = _centi(args.va_g_l, "va-g-l", maximum=500)
    if all(v is None for v in (ullage_ml, alcohol, sugar, va)):
        raise ValidationError("a reading must measure something")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO vinsanto_events (lot_id, event_on, kind,"
                " ullage_ml, alcohol_centi, sugar_x10, va_centi_g_l,"
                " notes, created_at)"
                " VALUES (?, ?, 'reading', ?, ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    ullage_ml,
                    alcohol,
                    sugar,
                    va,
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
            "vinsanto_lots",
            int(row["id"]),
            code=row["code"],
            ullage_l=(None if ullage_ml is None else format_scaled(ullage_ml, 1000)),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "ageing":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; only an ageing"
            " caratello can be opened and finished"
        )
    finished_on = on_date(args)
    override = optional_text(args.override)
    pressed_on = parse_date(str(row["pressed_on"]))
    ageing_days = (finished_on - pressed_on).days
    minimum = MIN_AGEING_DAYS[str(row["style"])]
    if ageing_days < minimum and not override:
        raise ValidationError(
            f"{ageing_days} days sealed is not vin santo;"
            f" {row['style']} needs {minimum} days in the"
            " caratello -- record an --override"
        )
    alcohol = _centi(args.alcohol_pct, "alcohol-pct", minimum=1, maximum=2500)
    if alcohol is None:
        raise ValidationError("alcohol-pct is required")
    if not ALCOHOL_CENTI[0] <= alcohol <= ALCOHOL_CENTI[1] and not override:
        raise ValidationError(
            f"alcohol {format_scaled(alcohol, 100)}% is outside the"
            f" vin santo band {format_scaled(ALCOHOL_CENTI[0], 100)}-"
            f"{format_scaled(ALCOHOL_CENTI[1], 100)}% without an"
            " --override"
        )
    sugar = _deci(
        args.residual_sugar_g_l, "residual-sugar-g-l", minimum=1, maximum=5000
    )
    if sugar is None:
        raise ValidationError("residual-sugar-g-l is required")
    if not RESIDUAL_SUGAR_X10[0] <= sugar <= RESIDUAL_SUGAR_X10[1] and (not override):
        raise ValidationError(
            f"residual sugar {format_scaled(sugar, 10)} g/L is"
            f" outside {format_scaled(RESIDUAL_SUGAR_X10[0], 10)}-"
            f"{format_scaled(RESIDUAL_SUGAR_X10[1], 10)} g/L; the"
            " dried fruit promised sweetness -- record an"
            " --override"
        )
    va = _centi(args.va_g_l, "va-g-l", maximum=500)
    if va is None:
        raise ValidationError("va-g-l is required")
    if va > VA_CEILING_CENTI_G_L and not override:
        raise ValidationError(
            f"volatile acidity {format_scaled(va, 100)} g/L is past"
            f" {format_scaled(VA_CEILING_CENTI_G_L, 100)} g/L; the"
            " sealed barrel breathed vinegar -- record an"
            " --override"
        )
    final_ml = parse_scaled(args.final_volume_l, "final-volume-l", 1000, minimum=1)
    pressed_ml = int(row["pressed_volume_ml"] or 0)
    if final_ml > pressed_ml:
        raise ValidationError(
            "final volume exceeds the must that was pressed; a"
            " sealed caratello only loses"
        )
    years_x10 = ageing_days * 10 // 365
    expected_ml = (
        pressed_ml * (1000 - EVAPORATION_PCT_X10_YEAR * years_x10 // 10) // 1000
    )
    if (
        expected_ml > 0
        and abs(final_ml - expected_ml) * 100 > (expected_ml * VOLUME_DRIFT_PCT)
        and not override
    ):
        raise ValidationError(
            f"final volume {format_scaled(final_ml, 1000)} L is"
            f" more than {VOLUME_DRIFT_PCT}% from the"
            f" {format_scaled(expected_ml, 1000)} L the evaporation"
            " model predicts; a barrel that comes back full was"
            " never really sealed -- record an --override"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE vinsanto_lots SET status = 'finished',"
            " finished_on = ?, final_volume_ml = ?,"
            " final_alcohol_centi = ?, final_sugar_x10 = ?,"
            " final_va_centi_g_l = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                finished_on.isoformat(),
                final_ml,
                alcohol,
                sugar,
                va,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.finish",
            "vinsanto_lots",
            int(row["id"]),
            code=row["code"],
            ageing_days=ageing_days,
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
            "UPDATE vinsanto_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "vinsanto_lots",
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
        " FROM vinsanto_lots l"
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
            style: [
                variety
                for variety, allowed in VARIETY_STYLES.items()
                if style in allowed
            ]
            for style in STYLES
        },
        "caratello_l": [format_scaled(v, 1000) for v in CARATELLO_ML],
        "harvest_brix": [format_scaled(v, 100) for v in HARVEST_BRIX_CENTI],
        "weight_loss_pct": [format_scaled(v, 10) for v in WEIGHT_LOSS_PCT_X10],
        "min_drying_days": MIN_DRYING_DAYS,
        "press_yield_l_per_100kg": [format_scaled(v, 10) for v in PRESS_YIELD_L_X10],
        "madre_pct": [format_scaled(v, 10) for v in MADRE_PCT_X10],
        "min_ageing_days": MIN_AGEING_DAYS,
        "alcohol_pct": [format_scaled(v, 100) for v in ALCOHOL_CENTI],
        "residual_sugar_g_l": [format_scaled(v, 10) for v in RESIDUAL_SUGAR_X10],
        "va_ceiling_g_l": format_scaled(VA_CEILING_CENTI_G_L, 100),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM vinsanto_lots l"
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
        "drying": sum(1 for v in views if v["status"] == "drying"),
        "ageing": len(ageing),
        "finished": len(finished),
        "finished_by_style": {
            style: sum(1 for v in finished if v["style"] == style) for style in STYLES
        },
        "topped": [v for v in ageing if int(v["ullage_shrinks"]) > 0],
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
        "vinsanto", help="dried grapes sealed in caratelli on the madre"
    ).add_subparsers(dest="vinsanto_command", required=True)
    p = top.add_parser("start", help="lay grapes on the drying mats")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--variety", required=True)
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--grape-kg", required=True)
    p.add_argument("--harvest-brix", required=True)
    p.add_argument("--weight-loss-pct", required=True)
    p.add_argument("--on", help="laid out YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("press", help="press dried fruit onto the madre")
    p.add_argument("code")
    p.add_argument("--pressed-volume-l", required=True)
    p.add_argument("--madre-pct", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="pressed YYYY-MM-DD")
    p.set_defaults(handler=press)
    p = top.add_parser("read", help="record a caratello reading")
    p.add_argument("code")
    p.add_argument("--ullage-l")
    p.add_argument("--alcohol-pct")
    p.add_argument("--residual-sugar-g-l")
    p.add_argument("--va-g-l")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("finish", help="open the caratello and finish")
    p.add_argument("code")
    p.add_argument("--alcohol-pct", required=True)
    p.add_argument("--residual-sugar-g-l", required=True)
    p.add_argument("--va-g-l", required=True)
    p.add_argument("--final-volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list vin santo lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--style", choices=STYLES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="styles, caratelli and calendars")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="vin santo across styles")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
