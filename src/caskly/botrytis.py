"""Botrytis and late-harvest sweet wine: noble rot, picked berry by berry.

The sweetest wines in the cellar are made by a fungus. Given ripe
white fruit, misty mornings and dry afternoons, Botrytis cinerea
perforates the skins, water escapes, and sugar, acid and glycerol
concentrate in the shrivelling berry -- noble rot. Given rain that
never lifts, the same fungus turns grey and rotten instead. The
discipline is therefore about telling the two apart and picking
only what has turned noble:

* A lot hangs on a block of white variety with a declared style
  and a target must Brix the style demands: late harvest hangs
  clean fruit to 24 Brix, noble rot waits for infection to carry
  the must past 28, and a selection of noble grains (SGN) holds
  out for 32. Declaring a target under the style floor is refused
  at registration, not discovered at the press.
* Readings track the infection itself: noble coverage percent,
  grey-rot percent, berry Brix, humidity and temperature. Grey
  rot past 15% is trouble counted by reading, two consecutive
  readings past it flag the lot for salvage picking, and Brix
  that falls between readings means rain is diluting what the
  fungus concentrated -- counted, never hidden.
* Picking is by passes (tries): pickers walk the rows again and
  again taking only the berries that have turned. A noble-rot
  lot needs at least three passes before pressing and an SGN lot
  five, because one pass through noble rot is a harvest, not a
  selection. Each pass records kilograms and its own Brix, so the
  picked weight and the weight-averaged must Brix are derived.
  A pass whose noble coverage sits under the style floor is
  refused without an override: clean fruit in a noble-rot lot is
  just late harvest wearing a borrowed name. Late harvest is the
  mirror rule -- passes must stay clean, noble coverage low.
* Pressing is gated on the arithmetic of shrivelled fruit: the
  press Brix must clear the style floor, and the yield ceiling
  falls as concentration rises (0.65 L/kg late harvest, 0.40
  noble rot, 0.30 SGN). A generous yield from noble fruit means
  unrotted berries or added water, and is refused.
* Finishing closes the sugar account. Residual sugar and alcohol
  must sit in the style bands, volatile acidity -- which botrytis
  itself produces -- under its higher ceiling, and the sugar
  that fermented (17 g/L per percent of alcohol) plus the sugar
  that remains must reconcile with the press Brix potential.
  Sweetness from nowhere needs an override that says so.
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

LOT_STATUSES = ("hanging", "pressed", "finished", "discarded")
STYLES = ("late_harvest", "noble_rot", "sgn")
# Must Brix floor at pressing, centi-Brix.
STYLE_BRIX_FLOOR_CENTI: dict[str, int] = {
    "late_harvest": 2400,
    "noble_rot": 2800,
    "sgn": 3200,
}
# Selective passes (tries) required before pressing.
STYLE_MIN_PASSES: dict[str, int] = {
    "late_harvest": 1,
    "noble_rot": 3,
    "sgn": 5,
}
# Noble coverage a pass must show, percent. Late harvest is the
# mirror: coverage must stay at or under its ceiling instead.
STYLE_NOBLE_FLOOR_PCT: dict[str, int] = {
    "late_harvest": 0,
    "noble_rot": 60,
    "sgn": 80,
}
LATE_HARVEST_NOBLE_CEILING_PCT = 30
# Press yield ceiling, millilitres per kilogram picked.
STYLE_YIELD_ML_PER_KG: dict[str, int] = {
    "late_harvest": 650,
    "noble_rot": 400,
    "sgn": 300,
}
# Residual sugar band at finishing, centi g/L.
STYLE_RS_CENTI_G_L: dict[str, tuple[int, int]] = {
    "late_harvest": (3000, 12000),
    "noble_rot": (8000, 22000),
    "sgn": (12000, 28000),
}
# Alcohol band at finishing, centi-percent.
STYLE_ABV_CENTI: dict[str, tuple[int, int]] = {
    "late_harvest": (900, 1400),
    "noble_rot": (1100, 1500),
    "sgn": (1100, 1500),
}
VESSEL_KINDS = ("tank", "barrel", "cask")
GREY_TROUBLE_PCT = 15
# Botrytis makes volatile acidity itself; the ceiling is higher
# than a dry wine's but it is still a ceiling.
VA_CEILING_CENTI_G_L = 120  # 1.20 g/L
# Sugar account tolerance: fermented plus residual sugar may sit
# this far from the press-Brix potential, centi g/L.
SUGAR_ACCOUNT_TOLERANCE_CENTI = 3000
# One Brix point is roughly 10 g/L of sugar in the must.
SUGAR_G_L_PER_BRIX_X10 = 100

_audit = entity_auditor("botrytis")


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
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM botrytis_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "botrytis lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM botrytis_events WHERE lot_id = ?" " ORDER BY event_on, id",
        (lot_id,),
    )


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    readings = [e for e in events if e["kind"] == "reading"]
    passes = [e for e in events if e["kind"] == "pass"]
    started = parse_date(str(row["started_on"]))
    finished = parse_date(str(row["finished_on"])) if row["finished_on"] else None
    style = str(row["style"])
    picked_g = sum(int(e["picked_g"] or 0) for e in passes)
    weighted_brix_centi = None
    if picked_g:
        weighted_brix_centi = (
            sum(int(e["picked_g"] or 0) * int(e["brix_centi"] or 0) for e in passes)
            // picked_g
        )
    grey = [int(e["grey_pct"]) for e in readings if e["grey_pct"] is not None]
    grey_streak = 0
    for pct in reversed(grey):
        if pct > GREY_TROUBLE_PCT:
            grey_streak += 1
        else:
            break
    brix_readings = [
        int(e["brix_centi"]) for e in readings if e["brix_centi"] is not None
    ]
    brix_falls = sum(
        1 for a, b in zip(brix_readings, brix_readings[1:], strict=False) if b < a
    )
    noble = [int(e["noble_pct"]) for e in readings if e["noble_pct"] is not None]
    humidities = [
        int(e["humidity_pct"]) for e in readings if e["humidity_pct"] is not None
    ]
    press_ml = row["press_volume_ml"]
    yield_ml_per_kg = None
    if press_ml is not None and picked_g:
        yield_ml_per_kg = int(press_ml) * 1000 // picked_g
    return {
        "days_hanging": max(((finished or today) - started).days, 0),
        "passes": len(passes),
        "min_passes": STYLE_MIN_PASSES[style],
        "passes_earned": bool(len(passes) >= STYLE_MIN_PASSES[style]),
        "picked_kg": format_scaled(picked_g, 1000),
        "weighted_brix": (
            None
            if weighted_brix_centi is None
            else format_scaled(weighted_brix_centi, 100)
        ),
        "latest_noble_pct": noble[-1] if noble else None,
        "latest_brix": (
            format_scaled(brix_readings[-1], 100) if brix_readings else None
        ),
        "grey_trouble_readings": sum(1 for g in grey if g > GREY_TROUBLE_PCT),
        "grey_streak": grey_streak,
        "salvage_pick_advised": bool(row["status"] == "hanging" and grey_streak >= 2),
        "brix_fall_readings": brix_falls,
        "mean_humidity_pct": (
            None
            if not humidities
            else format_scaled(sum(humidities) * 10 // len(humidities), 10)
        ),
        "press_yield_l_per_kg": (
            None if yield_ml_per_kg is None else format_scaled(yield_ml_per_kg, 1000)
        ),
        "events": len(events),
    }


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("vessel_capacity_ml", None)
    for field, label, scale in (
        ("target_brix_centi", "target_brix", 100),
        ("press_brix_centi", "press_brix", 100),
        ("press_volume_ml", "press_volume_l", 1000),
        ("final_volume_ml", "final_volume_l", 1000),
        ("final_abv_centi", "final_abv_pct", 100),
        ("final_rs_centi_g_l", "final_rs_g_l", 100),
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
            f"{variety['name']} is a {variety['color']} variety;"
            " noble rot sweet wine is made from white fruit -- red"
            " berries under botrytis are a fault, not a style"
        )
    vessel = get_vessel(store, args.vessel)
    if vessel["kind"] not in VESSEL_KINDS:
        raise ValidationError(
            f"vessel {vessel['code']} is a {vessel['kind']}; sweet"
            " must ferments in a tank, barrel or cask"
        )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it cannot"
            " receive pressed must"
        )
    style = require_choice(args.style, "style", STYLES)
    target_brix = _centi(args.target_brix, "target-brix", minimum=1, maximum=6000)
    if target_brix is None:
        raise ValidationError("target-brix is required")
    floor = STYLE_BRIX_FLOOR_CENTI[style]
    if target_brix < floor:
        raise ValidationError(
            f"target {format_scaled(target_brix, 100)} Brix is under"
            f" the {style} floor {format_scaled(floor, 100)} Brix;"
            " declaring it now would only rename the shortfall at"
            " the press"
        )
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO botrytis_lots (code, block_id, variety_id,"
                " vessel_id, vintage, style, target_brix_centi,"
                " started_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    int(variety["id"]),
                    int(vessel["id"]),
                    vintage,
                    style,
                    target_brix,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"botrytis lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "botrytis_lots",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            variety=variety["name"],
            vessel=vessel["code"],
            style=style,
            target_brix=format_scaled(target_brix, 100),
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def _hanging(store: Store, ref: str) -> sqlite3.Row:
    row = get_lot(store, ref)
    if row["status"] != "hanging":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; readings and"
            " passes belong to fruit still on the vine"
        )
    return row


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _hanging(store, args.code)
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the hanging")
    noble = (
        None
        if args.noble_pct is None
        else parse_scaled(args.noble_pct, "noble-pct", 1, minimum=0, maximum=100)
    )
    grey = (
        None
        if args.grey_pct is None
        else parse_scaled(args.grey_pct, "grey-pct", 1, minimum=0, maximum=100)
    )
    if noble is not None and grey is not None and noble + grey > 100:
        raise ValidationError(
            f"noble {noble}% plus grey {grey}% is past the whole"
            " bunch; the two rots share the same berries"
        )
    brix = _centi(args.brix, "brix", maximum=6000)
    humidity = (
        None
        if args.humidity_pct is None
        else parse_scaled(args.humidity_pct, "humidity-pct", 1, minimum=0, maximum=100)
    )
    temperature = (
        None
        if args.temperature_c is None
        else parse_scaled(
            args.temperature_c, "temperature-c", 10, minimum=-100, maximum=500
        )
    )
    if all(v is None for v in (noble, grey, brix, humidity, temperature)):
        raise ValidationError("a reading must measure something")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO botrytis_events (lot_id, event_on, kind,"
                " noble_pct, grey_pct, brix_centi, humidity_pct,"
                " temperature_c_x10, notes, created_at)"
                " VALUES (?, ?, 'reading', ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    noble,
                    grey,
                    brix,
                    humidity,
                    temperature,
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
            "botrytis_lots",
            int(row["id"]),
            code=row["code"],
            noble_pct=noble,
            grey_pct=grey,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def pick_pass(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _hanging(store, args.code)
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("a pass cannot predate the hanging")
    override = optional_text(args.override)
    style = str(row["style"])
    picked_g = parse_scaled(args.picked_kg, "picked-kg", 1000, minimum=1)
    brix = _centi(args.brix, "brix", minimum=1, maximum=6000)
    if brix is None:
        raise ValidationError("brix is required")
    noble = parse_scaled(args.noble_pct, "noble-pct", 1, minimum=0, maximum=100)
    if style == "late_harvest":
        if noble > LATE_HARVEST_NOBLE_CEILING_PCT and not override:
            raise ValidationError(
                f"noble coverage {noble}% is past the late-harvest"
                f" ceiling {LATE_HARVEST_NOBLE_CEILING_PCT}%; that"
                " fruit is noble rot now -- record an --override"
                " or start the lot under its true style"
            )
    elif noble < STYLE_NOBLE_FLOOR_PCT[style] and not override:
        raise ValidationError(
            f"noble coverage {noble}% is under the {style} floor"
            f" {STYLE_NOBLE_FLOOR_PCT[style]}%; clean fruit in a"
            " noble-rot lot is late harvest wearing a borrowed"
            " name -- wait for the fungus or record an --override"
        )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO botrytis_events (lot_id, event_on, kind,"
                " noble_pct, brix_centi, picked_g, notes, created_at)"
                " VALUES (?, ?, 'pass', ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    noble,
                    brix,
                    picked_g,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"lot {row['code']} already has a pass on" f" {event_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.pass",
            "botrytis_lots",
            int(row["id"]),
            code=row["code"],
            picked_kg=format_scaled(picked_g, 1000),
            brix=format_scaled(brix, 100),
            noble_pct=noble,
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def press(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _hanging(store, args.code)
    pressed_on = on_date(args)
    override = optional_text(args.override)
    style = str(row["style"])
    state = lot_state(store, row, pressed_on)
    if int(state["passes"]) < STYLE_MIN_PASSES[style] and not override:
        raise ValidationError(
            f"{state['passes']} pass(es) is not a {style} selection;"
            f" the style needs {STYLE_MIN_PASSES[style]} tries"
            " through the rows -- pressing early needs an"
            " --override recording why"
        )
    press_brix = _centi(args.press_brix, "press-brix", minimum=1, maximum=6000)
    if press_brix is None:
        raise ValidationError("press-brix is required")
    floor = STYLE_BRIX_FLOOR_CENTI[style]
    if press_brix < floor and not override:
        raise ValidationError(
            f"press Brix {format_scaled(press_brix, 100)} is under"
            f" the {style} floor {format_scaled(floor, 100)}; the"
            " fruit hung but never concentrated -- that press"
            " needs an --override"
        )
    volume_ml = parse_scaled(args.volume_l, "volume-l", 1000, minimum=1)
    if volume_ml > int(row["vessel_capacity_ml"]):
        raise ValidationError(
            f"{format_scaled(volume_ml, 1000)} L does not fit vessel"
            f" {row['vessel_code']} at"
            f" {format_scaled(int(row['vessel_capacity_ml']), 1000)} L"
        )
    picked_g = int(parse_scaled(str(state["picked_kg"]), "picked", 1000, minimum=0))
    if picked_g and not override:
        yield_ml_per_kg = volume_ml * 1000 // picked_g
        ceiling = STYLE_YIELD_ML_PER_KG[style]
        if yield_ml_per_kg > ceiling:
            raise ValidationError(
                f"yield {format_scaled(yield_ml_per_kg, 1000)} L/kg"
                f" is past the {style} ceiling"
                f" {format_scaled(ceiling, 1000)} L/kg; shrivelled"
                " fruit does not give generous juice -- unrotted"
                " berries or added water need an --override"
            )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE botrytis_lots SET status = 'pressed',"
            " pressed_on = ?, press_brix_centi = ?,"
            " press_volume_ml = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                pressed_on.isoformat(),
                press_brix,
                volume_ml,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.press",
            "botrytis_lots",
            int(row["id"]),
            code=row["code"],
            press_brix=format_scaled(press_brix, 100),
            volume_l=format_scaled(volume_ml, 1000),
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), pressed_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "pressed":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; only pressed must"
            " can finish fermenting"
        )
    finished_on = on_date(args)
    override = optional_text(args.override)
    style = str(row["style"])
    rs = _centi(args.residual_sugar_g_l, "residual-sugar-g-l", maximum=40000)
    if rs is None:
        raise ValidationError("residual-sugar-g-l is required")
    rs_low, rs_high = STYLE_RS_CENTI_G_L[style]
    if not rs_low <= rs <= rs_high and not override:
        raise ValidationError(
            f"residual sugar {format_scaled(rs, 100)} g/L is outside"
            f" the {style} band {format_scaled(rs_low, 100)}-"
            f"{format_scaled(rs_high, 100)} g/L without an"
            " --override"
        )
    final_abv = _centi(args.final_abv_pct, "final-abv-pct", minimum=1, maximum=2000)
    if final_abv is None:
        raise ValidationError("final-abv-pct is required")
    abv_low, abv_high = STYLE_ABV_CENTI[style]
    if not abv_low <= final_abv <= abv_high and not override:
        raise ValidationError(
            f"alcohol {format_scaled(final_abv, 100)}% is outside"
            f" the {style} band {format_scaled(abv_low, 100)}-"
            f"{format_scaled(abv_high, 100)}% without an --override"
        )
    va = _centi(args.va_g_l, "va-g-l", maximum=500)
    if va is None:
        raise ValidationError("va-g-l is required")
    if va > VA_CEILING_CENTI_G_L and not override:
        raise ValidationError(
            f"volatile acidity {format_scaled(va, 100)} g/L is past"
            " 1.20 g/L; botrytis makes some, but that much is"
            " vinegar in waiting -- record an --override"
        )
    final_ml = parse_scaled(args.final_volume_l, "final-volume-l", 1000, minimum=1)
    if final_ml > int(row["press_volume_ml"] or 0):
        raise ValidationError(
            "final volume exceeds the pressed volume; fermentation"
            " does not create wine"
        )
    if not override:
        # Sugar account: what fermented (17 g/L per %ABV) plus
        # what remains must reconcile with the press-Brix sugar.
        press_sugar_centi = (
            int(row["press_brix_centi"] or 0) * SUGAR_G_L_PER_BRIX_X10 // 10
        )
        accounted_centi = final_abv * 17 + rs
        if abs(accounted_centi - press_sugar_centi) > SUGAR_ACCOUNT_TOLERANCE_CENTI:
            raise ValidationError(
                f"sugar account does not close: fermented plus"
                f" residual is {format_scaled(accounted_centi, 100)}"
                f" g/L against press sugar"
                f" {format_scaled(press_sugar_centi, 100)} g/L --"
                " sweetness from nowhere needs an --override"
            )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE botrytis_lots SET status = 'finished',"
            " finished_on = ?, final_volume_ml = ?,"
            " final_abv_centi = ?, final_rs_centi_g_l = ?,"
            " final_va_centi_g_l = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                finished_on.isoformat(),
                final_ml,
                final_abv,
                rs,
                va,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.finish",
            "botrytis_lots",
            int(row["id"]),
            code=row["code"],
            residual_sugar_g_l=format_scaled(rs, 100),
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
            "UPDATE botrytis_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "botrytis_lots",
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
        " FROM botrytis_lots l"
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
                "brix_floor": format_scaled(STYLE_BRIX_FLOOR_CENTI[style], 100),
                "min_passes": STYLE_MIN_PASSES[style],
                "noble_floor_pct": STYLE_NOBLE_FLOOR_PCT[style],
                "yield_ceiling_l_per_kg": format_scaled(
                    STYLE_YIELD_ML_PER_KG[style], 1000
                ),
                "residual_sugar_g_l": [
                    format_scaled(v, 100) for v in STYLE_RS_CENTI_G_L[style]
                ],
                "abv_pct": [format_scaled(v, 100) for v in STYLE_ABV_CENTI[style]],
            }
            for style in STYLES
        },
        "grey_trouble_pct": GREY_TROUBLE_PCT,
        "va_ceiling_g_l": format_scaled(VA_CEILING_CENTI_G_L, 100),
        "late_harvest_noble_ceiling_pct": LATE_HARVEST_NOBLE_CEILING_PCT,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM botrytis_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id"
        " ORDER BY l.started_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    hanging = [v for v in views if v["status"] == "hanging"]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        "hanging": len(hanging),
        "pressed": sum(1 for v in views if v["status"] == "pressed"),
        "finished": len(finished),
        "finished_by_style": {
            style: sum(1 for v in finished if v["style"] == style) for style in STYLES
        },
        "salvage_pick_advised": [v for v in hanging if v["salvage_pick_advised"]],
        "hanging_lots": hanging,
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
        "botrytis", help="noble rot and late-harvest sweet wine"
    ).add_subparsers(dest="botrytis_command", required=True)
    p = top.add_parser("start", help="hang white fruit for a sweet style")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--variety", required=True)
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--target-brix", required=True)
    p.add_argument("--on", help="hanging from YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("read", help="record an infection reading")
    p.add_argument("code")
    p.add_argument("--noble-pct")
    p.add_argument("--grey-pct")
    p.add_argument("--brix")
    p.add_argument("--humidity-pct")
    p.add_argument("--temperature-c")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("pass", help="record a selective picking pass")
    p.add_argument("code")
    p.add_argument("--picked-kg", required=True)
    p.add_argument("--brix", required=True)
    p.add_argument("--noble-pct", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="picked YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=pick_pass)
    p = top.add_parser("press", help="press the selected fruit")
    p.add_argument("code")
    p.add_argument("--press-brix", required=True)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="pressed YYYY-MM-DD")
    p.set_defaults(handler=press)
    p = top.add_parser("finish", help="finish against the sugar account")
    p.add_argument("code")
    p.add_argument("--residual-sugar-g-l", required=True)
    p.add_argument("--final-abv-pct", required=True)
    p.add_argument("--va-g-l", required=True)
    p.add_argument("--final-volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list botrytis lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--style", choices=STYLES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="style floors, passes and bands")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="botrytis lots across styles")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
