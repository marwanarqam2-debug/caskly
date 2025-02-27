"""Verjus: the acid juice of grapes picked deliberately unripe.

Verjus -- green juice -- is what the kitchen used before lemons
travelled: grapes thinned or picked weeks before ripeness,
pressed hard while the acid is still fierce and the sugar has
barely begun, settled, pasteurised and bottled as a bright,
winey acid for sauces and dressings. Everything that makes it
verjus is the opposite of wine, and the rules say so:

* A lot starts from a block and variety, in a tank, barrel or
  cask, with the fruit mass, pressed volume, harvest Brix,
  titratable acidity and pH recorded. The Brix has a ceiling,
  not a floor: past fourteen the fruit was ripening toward wine
  and the juice is must, not verjus. Acidity has a floor and pH
  a ceiling for the same reason -- verjus that is not fiercely
  acid is just thin grape juice. Colour follows the fruit as it
  does for pomace: white juice from white varieties, red from
  red, rose from either.
* Press yield is banded in litres per tonne. Unripe fruit is
  hard and gives grudgingly; a yield past the band means ripe
  fruit or a press run into the bitter seeds, and under the
  floor the press never really closed.
* Settling is a calendar, then pasteurisation is an event with
  its own physics: a temperature band hot enough to stabilise
  and cool enough not to cook the freshness out, held for
  minutes that count. Pasteurising before the settling calendar
  is earned just cooks the sediment in, and pasteurising twice
  dulls what the first pass saved, so both are refused.
* Finishing judges the calendar and the pasteurisation first,
  then the juice itself: acidity still above its floor, pH and
  Brix still under their ceilings, volatile acidity near zero
  because verjus must never have fermented, and final volume no
  more than the press gave.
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

LOT_STATUSES = ("settling", "finished", "discarded")
COLOURS = ("red", "white", "rose")
# Juice colours a variety colour can honestly give.
VARIETY_COLOURS: dict[str, tuple[str, ...]] = {
    "red": ("red", "rose"),
    "white": ("white", "rose"),
    "rose": ("rose",),
}
VESSEL_KINDS = ("tank", "barrel", "cask")
# Harvest Brix band, centi: unripe by definition, not green water.
BRIX_CENTI = (600, 1400)
# Titratable acidity floor at pressing, centi g/L tartaric.
ACIDITY_FLOOR_CENTI_G_L = 1800
# pH band, centi: fierce, but not acidulated from a bag.
PH_CENTI = (240, 320)
# Press yield band, litres per tonne of unripe fruit.
YIELD_L_PER_TONNE = (350, 650)
# Settling calendar, days.
SETTLING_DAYS = (14, 90)
# Pasteurisation temperature band, degrees C x10, and hold floor.
PASTEURISATION_C_X10 = (720, 850)
PASTEURISATION_HOLD_MINUTES = 2
# Finishing bands: acidity may soften a little in settling.
FINAL_ACIDITY_FLOOR_CENTI_G_L = 1600
FINAL_PH_CEILING_CENTI = 330
# Verjus must never have fermented: volatile acidity ceiling.
VA_CEILING_CENTI_G_L = 30
HOT_C_X10 = 240

_audit = entity_auditor("verjus")


def _centi(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=minimum, maximum=maximum)


def yield_l_per_tonne(row: sqlite3.Row) -> int:
    """Pressed litres per tonne of fruit, whole litres."""
    return int(row["pressed_volume_ml"]) * 1000 // int(row["fruit_mass_g"])


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM verjus_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "verjus lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM verjus_events WHERE lot_id = ? ORDER BY event_on, id",
        (lot_id,),
    )


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    started = parse_date(str(row["started_on"]))
    finished = parse_date(str(row["finished_on"])) if row["finished_on"] else None
    days = max(((finished or today) - started).days, 0)
    pasteurised = [e for e in events if e["kind"] == "pasteurisation"]
    measured = [int(e["volume_ml"]) for e in events if e["volume_ml"] is not None]
    acidity = [
        int(e["acidity_centi_g_l"])
        for e in events
        if e["acidity_centi_g_l"] is not None
    ]
    ph = [int(e["ph_centi"]) for e in events if e["ph_centi"] is not None]
    return {
        "days_settling": days,
        "min_days": SETTLING_DAYS[0],
        "max_days": SETTLING_DAYS[1],
        "calendar_earned": bool(SETTLING_DAYS[0] <= days <= SETTLING_DAYS[1]),
        "yield_l_per_tonne": yield_l_per_tonne(row),
        "pasteurised": bool(pasteurised),
        "pasteurised_on": (str(pasteurised[-1]["event_on"]) if pasteurised else None),
        "current_volume_l": (format_scaled(measured[-1], 1000) if measured else None),
        "latest_acidity_g_l": (format_scaled(acidity[-1], 100) if acidity else None),
        "latest_ph": format_scaled(ph[-1], 100) if ph else None,
        "acid_fading_readings": sum(
            1 for value in acidity if value < ACIDITY_FLOOR_CENTI_G_L
        ),
        "ph_rising_readings": sum(1 for value in ph if value > PH_CENTI[1]),
        "hot_readings": sum(
            1
            for e in events
            if e["kind"] == "reading"
            and e["temperature_c_x10"] is not None
            and int(e["temperature_c_x10"]) > HOT_C_X10
        ),
        "events": len(events),
    }


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("vessel_capacity_ml", None)
    for field, label, scale in (
        ("fruit_mass_g", "fruit_mass_kg", 1000),
        ("pressed_volume_ml", "pressed_volume_l", 1000),
        ("harvest_brix_centi", "harvest_brix", 100),
        ("acidity_centi_g_l", "acidity_g_l", 100),
        ("ph_centi", "ph", 100),
        ("final_volume_ml", "final_volume_l", 1000),
        ("final_acidity_centi_g_l", "final_acidity_g_l", 100),
        ("final_ph_centi", "final_ph", 100),
        ("final_brix_centi", "final_brix", 100),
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
            f"vessel {vessel['code']} is a {vessel['kind']}; verjus"
            " settles in a tank, barrel or cask"
        )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it cannot"
            " hold a settling lot"
        )
    colour = require_choice(args.colour, "colour", COLOURS)
    variety_colour = str(variety["color"])
    if colour not in VARIETY_COLOURS.get(variety_colour, ()):
        raise ValidationError(
            f"{colour} juice does not come off {variety['name']}, a"
            f" {variety_colour} variety; it can give"
            f" {' or '.join(VARIETY_COLOURS.get(variety_colour, ()))}"
            " juice"
        )
    fruit_g = parse_scaled(args.fruit_mass_kg, "fruit-mass-kg", 1000, minimum=1)
    pressed_ml = parse_scaled(
        args.pressed_volume_l, "pressed-volume-l", 1000, minimum=1
    )
    brix = _centi(args.harvest_brix, "harvest-brix", minimum=1, maximum=4000)
    if brix is None:
        raise ValidationError("harvest-brix is required")
    if not BRIX_CENTI[0] <= brix <= BRIX_CENTI[1]:
        raise ValidationError(
            f"harvest Brix {format_scaled(brix, 100)} is outside"
            f" {format_scaled(BRIX_CENTI[0], 100)}-"
            f"{format_scaled(BRIX_CENTI[1], 100)}; past the ceiling"
            " the fruit was ripening toward wine and the juice is"
            " must, not verjus"
        )
    acidity = _centi(args.acidity_g_l, "acidity-g-l", minimum=1, maximum=4500)
    if acidity is None:
        raise ValidationError("acidity-g-l is required")
    if acidity < ACIDITY_FLOOR_CENTI_G_L:
        raise ValidationError(
            f"acidity {format_scaled(acidity, 100)} g/L is under the"
            " 18 g/L floor; verjus that is not fiercely acid is"
            " just thin grape juice"
        )
    ph = _centi(args.ph, "ph", minimum=1, maximum=700)
    if ph is None:
        raise ValidationError("ph is required")
    if not PH_CENTI[0] <= ph <= PH_CENTI[1]:
        raise ValidationError(
            f"pH {format_scaled(ph, 100)} is outside"
            f" {format_scaled(PH_CENTI[0], 100)}-"
            f"{format_scaled(PH_CENTI[1], 100)}; verjus lives at the"
            " acid end of the cellar"
        )
    pressed_yield = pressed_ml * 1000 // fruit_g
    if not YIELD_L_PER_TONNE[0] <= pressed_yield <= YIELD_L_PER_TONNE[1]:
        raise ValidationError(
            f"press yield {pressed_yield} L/t is outside"
            f" {YIELD_L_PER_TONNE[0]}-{YIELD_L_PER_TONNE[1]} L/t;"
            " unripe fruit gives grudgingly, and past the band the"
            " press ran into ripe fruit or bitter seeds"
        )
    if pressed_ml > int(vessel["capacity_ml"]):
        raise ValidationError(
            f"pressed juice {format_scaled(pressed_ml, 1000)} L does"
            f" not fit vessel {vessel['code']} at"
            f" {format_scaled(int(vessel['capacity_ml']), 1000)} L"
        )
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO verjus_lots (code, block_id, variety_id,"
                " vessel_id, vintage, colour, fruit_mass_g,"
                " pressed_volume_ml, harvest_brix_centi,"
                " acidity_centi_g_l, ph_centi, started_on, notes,"
                " created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    int(variety["id"]),
                    int(vessel["id"]),
                    vintage,
                    colour,
                    fruit_g,
                    pressed_ml,
                    brix,
                    acidity,
                    ph,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"verjus lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "verjus_lots",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            variety=variety["name"],
            vessel=vessel["code"],
            colour=colour,
            yield_l_per_tonne=pressed_yield,
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def _settling(store: Store, ref: str) -> sqlite3.Row:
    row = get_lot(store, ref)
    if row["status"] != "settling":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; events belong"
            " to verjus still settling"
        )
    return row


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _settling(store, args.code)
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the pressing")
    acidity = _centi(args.acidity_g_l, "acidity-g-l", maximum=4500)
    ph = _centi(args.ph, "ph", maximum=700)
    brix = _centi(args.brix, "brix", maximum=4000)
    temperature = (
        None
        if args.temperature_c is None
        else parse_scaled(
            args.temperature_c, "temperature-c", 10, minimum=-100, maximum=500
        )
    )
    volume_ml = (
        None
        if args.volume_l is None
        else parse_scaled(args.volume_l, "volume-l", 1000, minimum=1)
    )
    if volume_ml is not None and volume_ml > int(row["vessel_capacity_ml"]):
        raise ValidationError("measured volume exceeds the vessel")
    if all(v is None for v in (acidity, ph, brix, temperature, volume_ml)):
        raise ValidationError("a reading must measure something")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO verjus_events (lot_id, event_on, kind,"
                " acidity_centi_g_l, ph_centi, brix_centi,"
                " temperature_c_x10, volume_ml, notes, created_at)"
                " VALUES (?, ?, 'reading', ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    acidity,
                    ph,
                    brix,
                    temperature,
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
            "verjus_lots",
            int(row["id"]),
            code=row["code"],
            acidity_g_l=(None if acidity is None else format_scaled(acidity, 100)),
            ph=None if ph is None else format_scaled(ph, 100),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def pasteurise(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _settling(store, args.code)
    event_on = on_date(args)
    days = (event_on - parse_date(str(row["started_on"]))).days
    if days < SETTLING_DAYS[0]:
        raise ValidationError(
            f"{days} days is not settling; pasteurising before"
            f" {SETTLING_DAYS[0]} days just cooks the sediment in"
        )
    if lot_state(store, row, event_on)["pasteurised"]:
        raise TransitionError(
            f"lot {row['code']} is already pasteurised; a second"
            " pass dulls what the first one saved"
        )
    temperature = parse_scaled(
        args.temperature_c, "temperature-c", 10, minimum=1, maximum=1200
    )
    if not PASTEURISATION_C_X10[0] <= temperature <= PASTEURISATION_C_X10[1]:
        raise ValidationError(
            f"pasteurisation at {format_scaled(temperature, 10)} C"
            f" is outside {format_scaled(PASTEURISATION_C_X10[0], 10)}-"
            f"{format_scaled(PASTEURISATION_C_X10[1], 10)} C; cooler"
            " does not stabilise, hotter cooks the freshness out"
        )
    hold = parse_scaled(args.hold_minutes, "hold-minutes", 1, minimum=1, maximum=240)
    if hold < PASTEURISATION_HOLD_MINUTES:
        raise ValidationError(
            f"a {hold} minute hold is a warm rinse; pasteurisation"
            f" holds at least {PASTEURISATION_HOLD_MINUTES} minutes"
        )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO verjus_events (lot_id, event_on, kind,"
                " temperature_c_x10, hold_minutes, notes, created_at)"
                " VALUES (?, ?, 'pasteurisation', ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    temperature,
                    hold,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"lot {row['code']} already has a pasteurisation on"
                f" {event_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.pasteurise",
            "verjus_lots",
            int(row["id"]),
            code=row["code"],
            temperature_c=format_scaled(temperature, 10),
            hold_minutes=hold,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _settling(store, args.code)
    finished_on = on_date(args)
    override = optional_text(args.override)
    days = (finished_on - parse_date(str(row["started_on"]))).days
    if days < SETTLING_DAYS[0] and not override:
        raise ValidationError(
            f"{days} days is not settling; verjus needs"
            f" {SETTLING_DAYS[0]} days to fall bright -- finishing"
            " early needs an --override recording why"
        )
    if days > SETTLING_DAYS[1] and not override:
        raise ValidationError(
            f"{days} days unpasteurised and unsettled is past the"
            f" {SETTLING_DAYS[1]} day ceiling -- record an"
            " --override"
        )
    if not lot_state(store, row, finished_on)["pasteurised"] and not override:
        raise ValidationError(
            "unpasteurised verjus referments in the bottle;"
            " pasteurise it or record an --override"
        )
    acidity = _centi(args.acidity_g_l, "acidity-g-l", minimum=1, maximum=4500)
    if acidity is None:
        raise ValidationError("acidity-g-l is required")
    if acidity < FINAL_ACIDITY_FLOOR_CENTI_G_L and not override:
        raise ValidationError(
            f"acidity {format_scaled(acidity, 100)} g/L has faded"
            " under the 16 g/L finishing floor without an"
            " --override"
        )
    ph = _centi(args.ph, "ph", minimum=1, maximum=700)
    if ph is None:
        raise ValidationError("ph is required")
    if ph > FINAL_PH_CEILING_CENTI and not override:
        raise ValidationError(
            f"pH {format_scaled(ph, 100)} is past the 3.3 ceiling"
            " without an --override"
        )
    brix = _centi(args.brix, "brix", minimum=1, maximum=4000)
    if brix is None:
        raise ValidationError("brix is required")
    if brix > BRIX_CENTI[1] and not override:
        raise ValidationError(
            f"Brix {format_scaled(brix, 100)} is past the 14"
            " ceiling; sweet verjus is must that escaped -- record"
            " an --override"
        )
    va = _centi(args.va_g_l, "va-g-l", maximum=500)
    if va is None:
        raise ValidationError("va-g-l is required")
    if va > VA_CEILING_CENTI_G_L and not override:
        raise ValidationError(
            f"volatile acidity {format_scaled(va, 100)} g/L is past"
            " 0.30 g/L; this juice fermented, and verjus must"
            " never ferment -- record an --override"
        )
    final_ml = parse_scaled(args.final_volume_l, "final-volume-l", 1000, minimum=1)
    if final_ml > int(row["pressed_volume_ml"]):
        raise ValidationError(
            "final volume exceeds the pressed juice; settling does" " not create verjus"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE verjus_lots SET status = 'finished',"
            " finished_on = ?, final_volume_ml = ?,"
            " final_acidity_centi_g_l = ?, final_ph_centi = ?,"
            " final_brix_centi = ?, final_va_centi_g_l = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                finished_on.isoformat(),
                final_ml,
                acidity,
                ph,
                brix,
                va,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.finish",
            "verjus_lots",
            int(row["id"]),
            code=row["code"],
            days_settling=days,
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
            "UPDATE verjus_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "verjus_lots",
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
        " FROM verjus_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND l.status = ?"
        params.append(require_choice(args.status, "status", LOT_STATUSES))
    if args.colour:
        sql += " AND l.colour = ?"
        params.append(require_choice(args.colour, "colour", COLOURS))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY l.started_on DESC, l.id DESC", tuple(params))
    return {"lots": [lot_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "colours": {
            colour: [
                variety
                for variety, allowed in VARIETY_COLOURS.items()
                if colour in allowed
            ]
            for colour in COLOURS
        },
        "harvest_brix": [format_scaled(v, 100) for v in BRIX_CENTI],
        "acidity_floor_g_l": format_scaled(ACIDITY_FLOOR_CENTI_G_L, 100),
        "ph": [format_scaled(v, 100) for v in PH_CENTI],
        "yield_l_per_tonne": list(YIELD_L_PER_TONNE),
        "settling_days": list(SETTLING_DAYS),
        "pasteurisation_c": [format_scaled(v, 10) for v in PASTEURISATION_C_X10],
        "pasteurisation_hold_minutes": PASTEURISATION_HOLD_MINUTES,
        "va_ceiling_g_l": format_scaled(VA_CEILING_CENTI_G_L, 100),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM verjus_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id"
        " ORDER BY l.started_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    settling = [v for v in views if v["status"] == "settling"]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        "settling": len(settling),
        "finished": len(finished),
        "finished_by_colour": {
            colour: sum(1 for v in finished if v["colour"] == colour)
            for colour in COLOURS
        },
        "ready_to_finish": [
            v for v in settling if v["calendar_earned"] and v["pasteurised"]
        ],
        "awaiting_pasteurisation": [
            v for v in settling if v["calendar_earned"] and not v["pasteurised"]
        ],
        "settling_lots": settling,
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
        "verjus", help="acid juice of deliberately unripe grapes"
    ).add_subparsers(dest="verjus_command", required=True)
    p = top.add_parser("start", help="press unripe fruit for verjus")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--variety", required=True)
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--colour", required=True, choices=COLOURS)
    p.add_argument("--fruit-mass-kg", required=True)
    p.add_argument("--pressed-volume-l", required=True)
    p.add_argument("--harvest-brix", required=True)
    p.add_argument("--acidity-g-l", required=True)
    p.add_argument("--ph", required=True)
    p.add_argument("--on", help="pressed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("read", help="record a settling reading")
    p.add_argument("code")
    p.add_argument("--acidity-g-l")
    p.add_argument("--ph")
    p.add_argument("--brix")
    p.add_argument("--temperature-c")
    p.add_argument("--volume-l")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("pasteurise", help="pasteurise settled verjus")
    p.add_argument("code")
    p.add_argument("--temperature-c", required=True)
    p.add_argument("--hold-minutes", required=True)
    p.add_argument("--on", help="pasteurised YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=pasteurise)
    p = top.add_parser("finish", help="finish against calendar and acid")
    p.add_argument("code")
    p.add_argument("--acidity-g-l", required=True)
    p.add_argument("--ph", required=True)
    p.add_argument("--brix", required=True)
    p.add_argument("--va-g-l", required=True)
    p.add_argument("--final-volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list verjus lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--colour", choices=COLOURS)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="colours, acid bands and calendars")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="verjus lots across colours")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
