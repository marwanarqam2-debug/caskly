"""Skin-contact white wine: orange wine made like a red.

White grapes fermented on their skins -- the Georgian qvevri
tradition and its modern orange-wine revival -- trade the fresh
fruit of a pressed-first white for colour, phenolics and tannin
extracted over days to months of contact. This module records
that extraction honestly:

* A lot starts on a block with a named variety, and the variety
  must be white: red grapes on skins make red wine, and calling
  the result orange would be a lie about what is in the vessel.
  The maceration vessel is a real cellar vessel, and the fruit
  must physically fit it at the crushed-must bulk of about
  1.1 L/kg, skins and headspace included.
* Style is a contact-time band declared up front -- textured
  (2-10 days), amber (11-40), orange (41-120), extended
  (121-270) -- and the target days must sit inside the band.
  Pressing before the band minimum is not that style yet, and
  pressing past the maximum is over-extraction; both need a
  recorded override naming what changed.
* Cap management is work, not decoration: punch-downs and
  pump-overs are recorded with their daily count, and a lot
  whose cap has not been worked for over two days while sugar
  remains is flagged -- a dry cap is where acetic bacteria
  move in. Readings track temperature and Brix; Brix may not
  climb while fermenting on skins, hot readings past 28 C are
  counted as extraction/oxidation risk, and cold ones under
  12 C as sluggish.
* Pressing derives yield in litres per kilogram with the white
  press ceiling of 0.78 L/kg: skins hold wine back, and a
  yield past the ceiling means water, red fruit, or bad scales.
* Finishing judges the wine against its declared style: colour
  (absorbance at 420 nm) and tannin must land in the style band,
  alcohol must close against the starting Brix potential, the
  wine is dry unless an override says otherwise, and a lot
  declared 'natural' may not quietly carry added SO2 -- the
  claim is checked against the recorded addition, not the
  marketing.
* State is derived per lot -- contact days, cap work, days
  since the cap was worked, hot/cold readings, yield, band
  verdicts -- and the report rolls macerating lots, dry-cap
  risk and finished styles together.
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

LOT_STATUSES = ("macerating", "pressed", "finished", "discarded")
STYLES = ("textured", "amber", "orange", "extended")
# Contact-day band per style, inclusive.
STYLE_DAYS: dict[str, tuple[int, int]] = {
    "textured": (2, 10),
    "amber": (11, 40),
    "orange": (41, 120),
    "extended": (121, 270),
}
# Colour band per style, absorbance at 420 nm x100.
STYLE_COLOUR_X100: dict[str, tuple[int, int]] = {
    "textured": (10, 35),
    "amber": (35, 80),
    "orange": (60, 140),
    "extended": (90, 200),
}
# Tannin band per style, mg/L.
STYLE_TANNIN_MG_L: dict[str, tuple[int, int]] = {
    "textured": (50, 400),
    "amber": (300, 900),
    "orange": (600, 1500),
    "extended": (900, 2200),
}
WORK_KINDS = ("punch_down", "pump_over")
# Crushed white must on skins, millilitres of vessel per kilogram.
MUST_ML_PER_KG = 1100
# Press yield ceiling, millilitres per kilogram of fruit.
MAX_PRESS_ML_PER_KG = 780
BRIX_RISE_TOLERANCE_CENTI = 50  # 0.50 Brix of reading noise
HOT_C_X10 = 280  # past 28 C: extraction and oxidation risk
COLD_C_X10 = 120  # under 12 C: sluggish extraction
CAP_STALE_DAYS = 2
CAP_ACTIVE_BRIX_CENTI = 500  # sugar left means the cap still matters
# Potential alcohol per Brix, centi-percent per Brix centi x1000.
POTENTIAL_PER_BRIX_X1000 = 550
ABV_TOLERANCE_CENTI = 150
DRY_CEILING_CENTI_G_L = 400  # 4.00 g/L residual sugar

_audit = entity_auditor("skincontact")


def _centi(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=minimum, maximum=maximum)


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code"
        " FROM skin_contact_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "skin-contact lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM skin_contact_events WHERE lot_id = ?" " ORDER BY event_on, id",
        (lot_id,),
    )


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    work = [e for e in events if e["kind"] in WORK_KINDS]
    readings = [e for e in events if e["kind"] == "reading"]
    started = parse_date(str(row["started_on"]))
    contact_end = parse_date(str(row["pressed_on"])) if row["pressed_on"] else today
    contact_days = max((contact_end - started).days, 0)
    last_work = parse_date(str(work[-1]["event_on"])) if work else None
    days_since_work = (
        None if row["status"] != "macerating" else (today - (last_work or started)).days
    )
    latest_brix = next(
        (
            int(e["brix_centi"])
            for e in reversed(readings)
            if e["brix_centi"] is not None
        ),
        None,
    )
    sugar_left = latest_brix is None or latest_brix > CAP_ACTIVE_BRIX_CENTI
    style = str(row["style"])
    day_low, day_high = STYLE_DAYS[style]
    fruit_g = int(row["fruit_g"])
    press_ml = row["press_volume_ml"]
    colour = row["colour_a420_x100"]
    tannin = row["tannin_mg_l"]
    return {
        "contact_days": contact_days,
        "style_day_band": [day_low, day_high],
        "contact_in_band": bool(day_low <= contact_days <= day_high),
        "punch_downs": sum(int(e["times"]) for e in work if e["kind"] == "punch_down"),
        "pump_overs": sum(int(e["times"]) for e in work if e["kind"] == "pump_over"),
        "days_since_cap_work": days_since_work,
        "dry_cap_risk": bool(
            row["status"] == "macerating"
            and days_since_work is not None
            and days_since_work > CAP_STALE_DAYS
            and sugar_left
        ),
        "latest_temperature_c": (
            None
            if not readings or readings[-1]["temperature_c_x10"] is None
            else format_scaled(int(readings[-1]["temperature_c_x10"]), 10)
        ),
        "latest_brix": (
            None if latest_brix is None else format_scaled(latest_brix, 100)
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
        "press_yield_l_per_kg": (
            None
            if press_ml is None
            else format_scaled(int(press_ml) * 1000 // fruit_g, 1000)
        ),
        "colour_in_band": (
            None
            if colour is None
            else bool(
                STYLE_COLOUR_X100[style][0]
                <= int(colour)
                <= STYLE_COLOUR_X100[style][1]
            )
        ),
        "tannin_in_band": (
            None
            if tannin is None
            else bool(
                STYLE_TANNIN_MG_L[style][0]
                <= int(tannin)
                <= STYLE_TANNIN_MG_L[style][1]
            )
        ),
        "events": len(events),
    }


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["fruit_kg"] = format_scaled(int(data.pop("fruit_g")), 1000)
    data["natural_claim"] = bool(data["natural_claim"])
    for field, label, scale in (
        ("starting_brix_centi", "starting_brix", 100),
        ("press_volume_ml", "press_volume_l", 1000),
        ("colour_a420_x100", "colour_a420", 100),
        ("final_abv_centi", "final_abv_pct", 100),
        ("residual_sugar_centi_g_l", "residual_sugar_g_l", 100),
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
            f"{variety['name']} is a {variety['color']} variety;"
            " skin contact here is white grapes made like a red --"
            " red grapes on skins are red wine, not orange"
        )
    vessel = get_vessel(store, args.vessel)
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it cannot"
            " hold a maceration"
        )
    style = require_choice(args.style, "style", STYLES)
    target_days = parse_scaled(
        args.target_days, "target-days", 1, minimum=1, maximum=365
    )
    low, high = STYLE_DAYS[style]
    if not low <= target_days <= high:
        raise ValidationError(
            f"{style} skin contact runs {low}-{high} days; a target"
            f" of {target_days} days is a different style -- declare"
            " the style the calendar actually describes"
        )
    fruit_g = parse_scaled(args.fruit_kg, "fruit-kg", 1000, minimum=1)
    needed_ml = fruit_g * MUST_ML_PER_KG // 1000
    if needed_ml > int(vessel["capacity_ml"]):
        raise ValidationError(
            f"{format_scaled(fruit_g, 1000)} kg of crushed fruit on"
            f" skins needs about {format_scaled(needed_ml, 1000)} L"
            f" at 1.1 L/kg; vessel {vessel['code']} holds"
            f" {format_scaled(int(vessel['capacity_ml']), 1000)} L"
        )
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    starting_brix = _centi(args.starting_brix, "starting-brix", minimum=1, maximum=4000)
    if starting_brix is None:
        raise ValidationError("starting-brix is required")
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO skin_contact_lots (code, block_id,"
                " variety_id, vessel_id, vintage, style, target_days,"
                " fruit_g, starting_brix_centi, natural_claim,"
                " started_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    int(variety["id"]),
                    int(vessel["id"]),
                    vintage,
                    style,
                    target_days,
                    fruit_g,
                    starting_brix,
                    int(bool(args.natural)),
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"skin-contact lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "skin_contact_lots",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            variety=variety["name"],
            vessel=vessel["code"],
            style=style,
            target_days=target_days,
            natural_claim=bool(args.natural),
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def _macerating(store: Store, ref: str) -> sqlite3.Row:
    row = get_lot(store, ref)
    if row["status"] != "macerating":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; cap work and"
            " readings belong to fruit still on its skins"
        )
    return row


def work(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _macerating(store, args.code)
    kind = require_choice(args.kind, "kind", WORK_KINDS)
    times = parse_scaled(args.times, "times", 1, minimum=1, maximum=12)
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("cap work cannot predate the maceration")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO skin_contact_events (lot_id, event_on,"
                " kind, times, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    kind,
                    times,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"lot {row['code']} already has {kind} recorded on"
                f" {event_on.isoformat()}; add the counts together",
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.work",
            "skin_contact_lots",
            int(row["id"]),
            code=row["code"],
            kind=kind,
            times=times,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _macerating(store, args.code)
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the maceration")
    temperature = (
        None
        if args.temperature_c is None
        else parse_scaled(
            args.temperature_c, "temperature-c", 10, minimum=-100, maximum=500
        )
    )
    brix = _centi(args.brix, "brix", maximum=4000)
    if temperature is None and brix is None:
        raise ValidationError("a reading must measure something: temperature-c or brix")
    previous = [
        int(e["brix_centi"])
        for e in _events(store, int(row["id"]))
        if e["kind"] == "reading" and e["brix_centi"] is not None
    ]
    if (
        brix is not None
        and previous
        and brix > previous[-1] + BRIX_RISE_TOLERANCE_CENTI
    ):
        raise ValidationError(
            f"Brix climbed from {format_scaled(previous[-1], 100)} to"
            f" {format_scaled(brix, 100)}; fermenting on skins"
            " consumes sugar, it does not make it -- check the sample"
        )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO skin_contact_events (lot_id, event_on,"
                " kind, times, temperature_c_x10, brix_centi, notes,"
                " created_at) VALUES (?, ?, 'reading', 1, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    temperature,
                    brix,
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
            "skin_contact_lots",
            int(row["id"]),
            code=row["code"],
            temperature_c=(
                None if temperature is None else format_scaled(temperature, 10)
            ),
            brix=None if brix is None else format_scaled(brix, 100),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def press(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _macerating(store, args.code)
    pressed_on = on_date(args)
    contact_days = (pressed_on - parse_date(str(row["started_on"]))).days
    if contact_days < 0:
        raise ValidationError("pressing cannot predate the maceration")
    override = optional_text(args.override)
    low, high = STYLE_DAYS[str(row["style"])]
    if contact_days < low and not override:
        raise ValidationError(
            f"{contact_days} days on skins is not {row['style']}"
            f" yet; the band starts at {low} days -- pressing now"
            " needs an --override naming the style it becomes"
        )
    if contact_days > high and not override:
        raise ValidationError(
            f"{contact_days} days on skins is past the {row['style']}"
            f" band ceiling of {high} days; over-extraction needs"
            " an --override recording why it stayed"
        )
    press_ml = parse_scaled(args.press_volume_l, "press-volume-l", 1000, minimum=1)
    fruit_g = int(row["fruit_g"])
    if press_ml * 1000 > fruit_g * MAX_PRESS_ML_PER_KG:
        raise ValidationError(
            f"{format_scaled(press_ml, 1000)} L from"
            f" {format_scaled(fruit_g, 1000)} kg is past"
            f" {format_scaled(MAX_PRESS_ML_PER_KG, 1000)} L/kg;"
            " skins hold wine back at the press -- that yield"
            " means water, red fruit, or bad scales"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE skin_contact_lots SET status = 'pressed',"
            " pressed_on = ?, press_volume_ml = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (pressed_on.isoformat(), press_ml, override or None, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.press",
            "skin_contact_lots",
            int(row["id"]),
            code=row["code"],
            contact_days=contact_days,
            press_yield_l_per_kg=format_scaled(press_ml * 1000 // fruit_g, 1000),
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), pressed_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "pressed":
        raise TransitionError(f"lot {row['code']} is {row['status']}, not pressed")
    finished_on = on_date(args)
    override = optional_text(args.override)
    style = str(row["style"])
    colour = _centi(args.colour_a420, "colour-a420", maximum=300)
    if colour is None:
        raise ValidationError("colour-a420 is required")
    colour_low, colour_high = STYLE_COLOUR_X100[style]
    if not colour_low <= colour <= colour_high and not override:
        raise ValidationError(
            f"colour {format_scaled(colour, 100)} A420 is outside"
            f" the {style} band"
            f" {format_scaled(colour_low, 100)}-"
            f"{format_scaled(colour_high, 100)}; the glass does not"
            " match the declared style without an --override"
        )
    tannin = parse_scaled(args.tannin_mg_l, "tannin-mg-l", 1, minimum=0, maximum=5000)
    tannin_low, tannin_high = STYLE_TANNIN_MG_L[style]
    if not tannin_low <= tannin <= tannin_high and not override:
        raise ValidationError(
            f"tannin {tannin} mg/L is outside the {style} band"
            f" {tannin_low}-{tannin_high} mg/L; extraction does not"
            " match the declared style without an --override"
        )
    final_abv = _centi(args.final_abv_pct, "final-abv-pct", minimum=1, maximum=2000)
    if final_abv is None:
        raise ValidationError("final-abv-pct is required")
    potential = int(row["starting_brix_centi"]) * POTENTIAL_PER_BRIX_X1000 // 1000
    if abs(final_abv - potential) > ABV_TOLERANCE_CENTI and not override:
        raise ValidationError(
            f"starting Brix implies about"
            f" {format_scaled(potential, 100)}% potential alcohol,"
            f" not {format_scaled(final_abv, 100)}%; the"
            " fermentation arithmetic does not close -- check the"
            " analyses or record an --override"
        )
    residual = _centi(args.residual_sugar_g_l, "residual-sugar-g-l", maximum=50000)
    if residual is None:
        raise ValidationError("residual-sugar-g-l is required")
    if residual > DRY_CEILING_CENTI_G_L and not override:
        raise ValidationError(
            f"residual sugar {format_scaled(residual, 100)} g/L is"
            " not a dry skin-contact finish; sweetness here needs"
            " an --override"
        )
    so2_added = parse_scaled(
        args.so2_added_mg_l or "0", "so2-added-mg-l", 1, minimum=0, maximum=300
    )
    if int(row["natural_claim"]) and so2_added > 0 and not override:
        raise ValidationError(
            f"lot {row['code']} was declared natural but"
            f" {so2_added} mg/L of SO2 was added; the claim and"
            " the cellar record disagree -- drop the claim with"
            " an --override or do not add the SO2"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE skin_contact_lots SET status = 'finished',"
            " finished_on = ?, colour_a420_x100 = ?, tannin_mg_l = ?,"
            " final_abv_centi = ?, residual_sugar_centi_g_l = ?,"
            " so2_added_mg_l = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                finished_on.isoformat(),
                colour,
                tannin,
                final_abv,
                residual,
                so2_added,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.finish",
            "skin_contact_lots",
            int(row["id"]),
            code=row["code"],
            colour_a420=format_scaled(colour, 100),
            tannin_mg_l=tannin,
            so2_added_mg_l=so2_added,
            natural_claim=bool(row["natural_claim"]),
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), finished_on)}


def discard(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] in ("finished", "discarded"):
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; it cannot be" " discarded as a lot"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE skin_contact_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "skin_contact_lots",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"lot": lot_view(store, get_lot(store, args.code))}


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code"
        " FROM skin_contact_lots l"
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
                "contact_days": list(STYLE_DAYS[style]),
                "colour_a420": [
                    format_scaled(v, 100) for v in STYLE_COLOUR_X100[style]
                ],
                "tannin_mg_l": list(STYLE_TANNIN_MG_L[style]),
            }
            for style in STYLES
        },
        "must_l_per_kg": format_scaled(MUST_ML_PER_KG, 1000),
        "max_press_l_per_kg": format_scaled(MAX_PRESS_ML_PER_KG, 1000),
        "hot_reading_c": format_scaled(HOT_C_X10, 10),
        "cold_reading_c": format_scaled(COLD_C_X10, 10),
        "cap_stale_days": CAP_STALE_DAYS,
        "dry_ceiling_g_l": format_scaled(DRY_CEILING_CENTI_G_L, 100),
        "natural_claim": "no added SO2 recorded",
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code"
        " FROM skin_contact_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id"
        " ORDER BY l.started_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    macerating = [v for v in views if v["status"] == "macerating"]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        "macerating": len(macerating),
        "pressed": sum(1 for v in views if v["status"] == "pressed"),
        "finished": len(finished),
        "finished_by_style": {
            style: sum(1 for v in finished if v["style"] == style) for style in STYLES
        },
        "dry_cap_risk": [v for v in macerating if v["dry_cap_risk"]],
        "past_style_band": [
            v for v in macerating if v["contact_days"] > STYLE_DAYS[str(v["style"])][1]
        ],
        "macerating_lots": macerating,
        "finished_press_volume_l": format_scaled(
            sum(
                int(row["press_volume_ml"] or 0)
                for row in rows
                if row["status"] == "finished"
            ),
            1000,
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "skin-contact", help="skin-contact and orange wine maceration"
    ).add_subparsers(dest="skin_contact_command", required=True)
    p = top.add_parser("start", help="start white fruit on its skins")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--variety", required=True)
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--target-days", required=True)
    p.add_argument("--fruit-kg", required=True)
    p.add_argument("--starting-brix", required=True)
    p.add_argument("--natural", action="store_true", help="declare a natural claim")
    p.add_argument("--on", help="started YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("work", help="record cap management")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=WORK_KINDS)
    p.add_argument("--times", default="1")
    p.add_argument("--on", help="worked YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=work)
    p = top.add_parser("read", help="record a maceration reading")
    p.add_argument("code")
    p.add_argument("--temperature-c")
    p.add_argument("--brix")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("press", help="press off the skins")
    p.add_argument("code")
    p.add_argument("--press-volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a band")
    p.add_argument("--on", help="pressed YYYY-MM-DD")
    p.set_defaults(handler=press)
    p = top.add_parser("finish", help="finish against the declared style")
    p.add_argument("code")
    p.add_argument("--colour-a420", required=True)
    p.add_argument("--tannin-mg-l", required=True)
    p.add_argument("--final-abv-pct", required=True)
    p.add_argument("--residual-sugar-g-l", required=True)
    p.add_argument("--so2-added-mg-l")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list skin-contact lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--style", choices=STYLES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="style bands and ceilings")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="skin-contact lots across styles")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
