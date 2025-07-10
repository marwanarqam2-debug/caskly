"""Sake: polished rice, koji, and a ferment built in three additions.

Sake is brewed, not pressed, and its rules are unlike anything
else in the building:

* Grade is a polishing contract. The seimaibuai -- the share of
  the grain that remains after milling -- must sit in the band
  the grade claims: daiginjo at half the grain or less, ginjo
  under sixty, honjozo and junmai under seventy. Junmai also
  forbids added alcohol outright; the aruten grades may add
  it, but only up to a tenth of the rice weight.
* The mash is built, not pitched. Moto starter first, then the
  three additions of sandan shikomi -- hatsuzoe, nakazoe,
  tomezoe -- each a declared share of the total rice, in
  order, with the odori rest day after the first addition
  while the yeast multiply. The additions must sum to the
  rice that was declared; a moromi is an account, not a pile.
* Koji is a ratio, not an ingredient list: koji rice runs
  fifteen to twenty-five percent of the total, and total water
  (kyusui) runs near one hundred and twenty percent of the
  rice weight. Outside those ratios the parallel fermentation
  -- starch to sugar to alcohol in one tank -- does not hold.
* Temperature is graded too. Daiginjo moromi ferments cold and
  long, futsu warm and short; readings past the grade ceiling
  are flagged, and pressing before the grade's minimum days
  needs a recorded reason.
* Pressing splits the moromi into sake and kasu lees at a
  yield the rice predicts, and dilution (warimizu) then trades
  genshu strength for drinking strength by plain arithmetic:
  alcohol times volume is conserved, water makes up the rest.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_vessel
from caskly.common import entity_auditor, on_date, resolve_ref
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

LOT_STATUSES = ("building", "fermenting", "pressed", "finished", "discarded")
# Grade contract: (seimaibuai ceiling %, added alcohol allowed,
# moromi temperature ceiling C x10, minimum ferment days).
GRADES = {
    "daiginjo": (50, True, 100, 30),
    "ginjo": (60, True, 120, 25),
    "honjozo": (70, True, 150, 20),
    "junmai": (70, False, 150, 20),
    "futsu": (100, True, 180, 14),
}
STYLES = ("dry", "balanced", "sweet")
# Sake meter value (nihonshu-do) band per style, x10.
SMV_X10 = {
    "dry": (30, 100),
    "balanced": (-20, 30),
    "sweet": (-100, -20),
}
# The three additions, in order, with their share of total rice
# (percent band) -- moto is declared at start.
STAGES = ("hatsuzoe", "nakazoe", "tomezoe")
STAGE_SHARE_PCT = {
    "hatsuzoe": (10, 20),
    "nakazoe": (25, 38),
    "tomezoe": (40, 55),
}
MOTO_SHARE_PCT = (4, 10)
# Koji rice share of total rice, and total water over rice weight.
KOJI_SHARE_PCT = (15, 25)
KYUSUI_PCT = (105, 145)
# Added alcohol ceiling for aruten grades, percent of rice weight.
ARUTEN_CAP_PCT = 10
PRESS_METHODS = ("fune", "yabuta", "centrifuge")
# Kasu lees yield, percent of rice weight, and sake yield band
# in litres per kilogram of rice, x100.
KASU_YIELD_PCT = (15, 40)
SAKE_YIELD_X100 = (150, 280)
# Genshu alcohol band and drinking-strength band after dilution.
GENSHU_CENTI = (1500, 2100)
DILUTED_CENTI = (1200, 1700)
PASTEURISATIONS = ("nama", "hi-ire-once", "hi-ire-twice")
# Acidity (san-do) band at finish, x10.
ACIDITY_X10 = (8, 25)
# Final alcohol may drift this far from the dilution prediction.
ALCOHOL_TOLERANCE_CENTI = 50
VESSEL_KINDS = ("tank", "barrel", "cask")

_audit = entity_auditor("sake")


def share_pct(part_kg_x10: int, total_kg_x10: int) -> int:
    """A part's share of the whole, whole percent."""
    return part_kg_x10 * 100 // total_kg_x10


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM sake_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "sake lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM sake_events WHERE lot_id = ? ORDER BY event_on, id",
        (lot_id,),
    )


def stage_rice(store: Store, row: sqlite3.Row) -> dict[str, int]:
    """Rice actually added per stage, kg x10."""
    added = {stage: 0 for stage in STAGES}
    for event in _events(store, int(row["id"])):
        if event["kind"] == "addition":
            added[str(event["stage"])] += int(event["rice_kg_x10"])
    return added


def predicted_alcohol(row: sqlite3.Row) -> int | None:
    """Alcohol after dilution arithmetic, centi percent.

    Genshu alcohol times pressed volume, spread over the
    diluted volume; before pressing there is nothing to predict.
    """
    if row["genshu_alcohol_centi"] is None:
        return None
    alcohol = int(row["genshu_alcohol_centi"])
    if row["diluted_volume_ml"]:
        alcohol = (
            alcohol * int(row["pressed_volume_ml"]) // int(row["diluted_volume_ml"])
        )
    return alcohol


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    started = parse_date(str(row["started_on"]))
    pressed = parse_date(str(row["pressed_on"])) if row["pressed_on"] else None
    finished = parse_date(str(row["finished_on"])) if row["finished_on"] else None
    added = stage_rice(store, row)
    total = int(row["rice_kg_x10"])
    in_mash = int(row["moto_rice_kg_x10"]) + sum(added.values())
    ceiling = GRADES[str(row["grade"])][2]
    predicted = predicted_alcohol(row)
    return {
        "days_fermenting": max(((pressed or today) - started).days, 0),
        "days_pressed": (
            max(((finished or today) - pressed).days, 0) if pressed else 0
        ),
        "rice_in_mash_kg": format_scaled(in_mash, 10),
        "rice_in_mash_pct": share_pct(in_mash, total),
        "stages_added": [stage for stage in STAGES if added[stage] > 0],
        "predicted_alcohol_pct": (
            None if predicted is None else format_scaled(predicted, 100)
        ),
        "hot_readings": sum(
            1
            for e in events
            if e["temperature_c_x10"] is not None
            and int(e["temperature_c_x10"]) > ceiling
        ),
        "events": len(events),
    }


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("vessel_capacity_ml", None)
    for field, label, scale in (
        ("rice_kg_x10", "rice_kg", 10),
        ("koji_rice_kg_x10", "koji_rice_kg", 10),
        ("moto_rice_kg_x10", "moto_rice_kg", 10),
        ("water_ml", "water_l", 1000),
        ("added_alcohol_ml", "added_alcohol_l", 1000),
        ("pressed_volume_ml", "pressed_volume_l", 1000),
        ("kasu_kg_x10", "kasu_kg", 10),
        ("genshu_alcohol_centi", "genshu_alcohol_pct", 100),
        ("dilution_water_ml", "dilution_water_l", 1000),
        ("diluted_volume_ml", "diluted_volume_l", 1000),
        ("final_volume_ml", "final_volume_l", 1000),
        ("final_alcohol_centi", "final_alcohol_pct", 100),
        ("final_smv_x10", "final_smv", 10),
        ("final_acidity_x10", "final_acidity", 10),
    ):
        value = data.pop(field)
        data[label] = None if value is None else format_scaled(int(value), scale)
    data.update(lot_state(store, row, as_of))
    return data


def start(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    vessel = get_vessel(store, args.vessel)
    if vessel["kind"] not in VESSEL_KINDS:
        raise ValidationError(
            f"vessel {vessel['code']} is a {vessel['kind']}; moromi"
            " ferments in tank, barrel or cask"
        )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it"
            " cannot hold a fermenting lot"
        )
    grade = require_choice(args.grade, "grade", tuple(GRADES))
    style = require_choice(args.style, "style", STYLES)
    seimaibuai = parse_scaled(
        args.seimaibuai_pct, "seimaibuai-pct", 1, minimum=20, maximum=100
    )
    ceiling = GRADES[grade][0]
    if seimaibuai > ceiling:
        raise ValidationError(
            f"seimaibuai {seimaibuai}% is past the {ceiling}% ceiling"
            f" a {grade} may claim; polish further or grade honestly"
        )
    rice_kg_x10 = parse_scaled(args.rice_kg, "rice-kg", 10, minimum=1)
    koji_kg_x10 = parse_scaled(args.koji_rice_kg, "koji-rice-kg", 10, minimum=1)
    koji_share = share_pct(koji_kg_x10, rice_kg_x10)
    if not KOJI_SHARE_PCT[0] <= koji_share <= KOJI_SHARE_PCT[1]:
        raise ValidationError(
            f"koji rice is {koji_share}% of the total, outside the"
            f" {KOJI_SHARE_PCT[0]}-{KOJI_SHARE_PCT[1]}% the parallel"
            " fermentation needs"
        )
    moto_kg_x10 = parse_scaled(args.moto_rice_kg, "moto-rice-kg", 10, minimum=1)
    moto_share = share_pct(moto_kg_x10, rice_kg_x10)
    if not MOTO_SHARE_PCT[0] <= moto_share <= MOTO_SHARE_PCT[1]:
        raise ValidationError(
            f"moto rice is {moto_share}% of the total, outside the"
            f" {MOTO_SHARE_PCT[0]}-{MOTO_SHARE_PCT[1]}% a starter"
            " is built on"
        )
    water_ml = parse_scaled(args.water_l, "water-l", 1000, minimum=1)
    kyusui = water_ml * 100 // (rice_kg_x10 * 100)
    if not KYUSUI_PCT[0] <= kyusui <= KYUSUI_PCT[1]:
        raise ValidationError(
            f"total water is {kyusui}% of the rice weight, outside"
            f" the {KYUSUI_PCT[0]}-{KYUSUI_PCT[1]}% kyusui band;"
            " the mash would be soup or porridge"
        )
    if water_ml > int(vessel["capacity_ml"]):
        raise ValidationError(
            f"water alone, {format_scaled(water_ml, 1000)} L, does"
            f" not fit vessel {vessel['code']}"
        )
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO sake_lots (code, vessel_id, vintage, grade,"
                " style, seimaibuai_pct, rice_kg_x10, koji_rice_kg_x10,"
                " moto_rice_kg_x10, water_ml, started_on, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?)",
                (
                    code,
                    int(vessel["id"]),
                    vintage,
                    grade,
                    style,
                    seimaibuai,
                    rice_kg_x10,
                    koji_kg_x10,
                    moto_kg_x10,
                    water_ml,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"sake lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "sake_lots",
            int(cur.lastrowid or 0),
            code=code,
            vessel=vessel["code"],
            grade=grade,
            seimaibuai_pct=seimaibuai,
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] not in ("building", "fermenting"):
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; additions belong"
            " to a mash still being built"
        )
    stage = require_choice(args.stage, "stage", STAGES)
    added = stage_rice(store, row)
    expected = next((s for s in STAGES if added[s] == 0), None)
    if stage != expected:
        raise TransitionError(
            f"lot {row['code']} expects {expected or 'no further'}"
            f" next, not {stage}; sandan shikomi goes in order"
        )
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("an addition cannot predate the moto")
    events = _events(store, int(row["id"]))
    additions = [e for e in events if e["kind"] == "addition"]
    if stage == "nakazoe" and additions:
        hatsuzoe_on = parse_date(str(additions[-1]["event_on"]))
        if (event_on - hatsuzoe_on).days < 2:
            raise ValidationError(
                "nakazoe follows the odori rest: at least two days"
                " after hatsuzoe while the yeast multiply"
            )
    if additions and event_on <= parse_date(str(additions[-1]["event_on"])):
        raise ValidationError("each addition gets its own day")
    rice_kg_x10 = parse_scaled(args.rice_kg, "rice-kg", 10, minimum=1)
    total = int(row["rice_kg_x10"])
    share = share_pct(rice_kg_x10, total)
    low, high = STAGE_SHARE_PCT[stage]
    if not low <= share <= high:
        raise ValidationError(
            f"{stage} at {share}% of the rice is outside its"
            f" {low}-{high}% share of the build"
        )
    in_mash = int(row["moto_rice_kg_x10"]) + sum(added.values()) + rice_kg_x10
    if in_mash > total:
        raise ValidationError(
            "the additions overshoot the declared rice; a moromi"
            " is an account, not a pile"
        )
    if stage == "tomezoe" and in_mash != total:
        raise ValidationError(
            f"tomezoe closes the build at"
            f" {format_scaled(in_mash, 10)} kg against"
            f" {format_scaled(total, 10)} kg declared; the account"
            " must balance exactly"
        )
    status = "fermenting" if stage == "tomezoe" else "building"
    with store.write(args.actor):
        store.conn.execute(
            "INSERT INTO sake_events (lot_id, event_on, kind, stage,"
            " rice_kg_x10, notes, created_at)"
            " VALUES (?, ?, 'addition', ?, ?, ?, ?)",
            (
                int(row["id"]),
                event_on.isoformat(),
                stage,
                rice_kg_x10,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        store.conn.execute(
            "UPDATE sake_lots SET status = ? WHERE id = ?",
            (status, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.add",
            "sake_lots",
            int(row["id"]),
            code=row["code"],
            stage=stage,
            rice_kg=format_scaled(rice_kg_x10, 10),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] not in ("building", "fermenting"):
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; readings belong"
            " to a moromi still fermenting"
        )
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the moto")
    temperature = parse_scaled(args.temperature_c, "temperature-c", 10, maximum=400)
    baume = (
        None
        if args.baume is None
        else parse_scaled(args.baume, "baume", 10, maximum=200)
    )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO sake_events (lot_id, event_on, kind,"
                " temperature_c_x10, baume_x10, notes, created_at)"
                " VALUES (?, ?, 'reading', ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    temperature,
                    baume,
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
            store, args.actor, "lot.read", "sake_lots", int(row["id"]), code=row["code"]
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def press(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "fermenting":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; only a built,"
            " fermenting moromi can be pressed"
        )
    pressed_on = on_date(args)
    override = optional_text(args.override)
    grade = str(row["grade"])
    days = (pressed_on - parse_date(str(row["started_on"]))).days
    minimum = GRADES[grade][3]
    if days < minimum and not override:
        raise ValidationError(
            f"{days} days is short for {grade}; it needs {minimum}"
            " days of cold ferment -- record an --override"
        )
    method = require_choice(args.method, "method", PRESS_METHODS)
    volume_ml = parse_scaled(args.volume_l, "volume-l", 1000, minimum=1)
    rice_kg_x10 = int(row["rice_kg_x10"])
    yield_x100 = volume_ml // rice_kg_x10
    if not SAKE_YIELD_X100[0] <= yield_x100 <= SAKE_YIELD_X100[1]:
        raise ValidationError(
            f"yield {format_scaled(yield_x100, 100)} L per kg of"
            f" rice is outside the"
            f" {format_scaled(SAKE_YIELD_X100[0], 100)}-"
            f"{format_scaled(SAKE_YIELD_X100[1], 100)} band the"
            " rice and water predict"
        )
    kasu_kg_x10 = parse_scaled(args.kasu_kg, "kasu-kg", 10, minimum=1)
    kasu_pct = share_pct(kasu_kg_x10, rice_kg_x10)
    if not KASU_YIELD_PCT[0] <= kasu_pct <= KASU_YIELD_PCT[1]:
        raise ValidationError(
            f"kasu at {kasu_pct}% of the rice weight is outside"
            f" the {KASU_YIELD_PCT[0]}-{KASU_YIELD_PCT[1]}% pressing"
            " leaves behind"
        )
    genshu = parse_scaled(
        args.genshu_alcohol_pct,
        "genshu-alcohol-pct",
        100,
        minimum=1,
        maximum=2500,
    )
    if not GENSHU_CENTI[0] <= genshu <= GENSHU_CENTI[1]:
        raise ValidationError(
            f"genshu alcohol {format_scaled(genshu, 100)}% is"
            f" outside the {format_scaled(GENSHU_CENTI[0], 100)}-"
            f"{format_scaled(GENSHU_CENTI[1], 100)}% an undiluted"
            " moromi reaches"
        )
    added_alcohol_ml = 0
    if args.added_alcohol_l is not None:
        added_alcohol_ml = parse_scaled(
            args.added_alcohol_l, "added-alcohol-l", 1000, minimum=1
        )
        if not GRADES[grade][1]:
            raise ValidationError(
                f"{grade} forbids added alcohol outright; that is"
                " what the name means"
            )
        cap_ml = rice_kg_x10 * 100 * ARUTEN_CAP_PCT // 100
        if added_alcohol_ml > cap_ml:
            raise ValidationError(
                f"added alcohol {format_scaled(added_alcohol_ml, 1000)}"
                f" L is past the {ARUTEN_CAP_PCT}% of rice weight an"
                " aruten grade may add"
            )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE sake_lots SET status = 'pressed', pressed_on = ?,"
            " press_method = ?, pressed_volume_ml = ?,"
            " kasu_kg_x10 = ?, genshu_alcohol_centi = ?,"
            " added_alcohol_ml = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                pressed_on.isoformat(),
                method,
                volume_ml,
                kasu_kg_x10,
                genshu,
                added_alcohol_ml or None,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.press",
            "sake_lots",
            int(row["id"]),
            code=row["code"],
            method=method,
            days=days,
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), pressed_on)}


def dilute(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "pressed":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; warimizu follows" " pressing"
        )
    if row["diluted_on"]:
        raise TransitionError(
            f"lot {row['code']} was already diluted; strength is" " decided once"
        )
    diluted_on = on_date(args)
    target = parse_scaled(
        args.target_alcohol_pct,
        "target-alcohol-pct",
        100,
        minimum=1,
        maximum=2500,
    )
    if not DILUTED_CENTI[0] <= target <= DILUTED_CENTI[1]:
        raise ValidationError(
            f"target {format_scaled(target, 100)}% is outside the"
            f" {format_scaled(DILUTED_CENTI[0], 100)}-"
            f"{format_scaled(DILUTED_CENTI[1], 100)}% drinking"
            " strength band"
        )
    genshu = int(row["genshu_alcohol_centi"])
    if target >= genshu:
        raise ValidationError(
            "dilution cannot raise the alcohol; the target must"
            " sit under the genshu strength"
        )
    pressed_ml = int(row["pressed_volume_ml"])
    diluted_ml = pressed_ml * genshu // target
    water_ml = diluted_ml - pressed_ml
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE sake_lots SET diluted_on = ?,"
            " dilution_water_ml = ?, diluted_volume_ml = ?"
            " WHERE id = ?",
            (diluted_on.isoformat(), water_ml, diluted_ml, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.dilute",
            "sake_lots",
            int(row["id"]),
            code=row["code"],
            target_alcohol_pct=format_scaled(target, 100),
            water_l=format_scaled(water_ml, 1000),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), diluted_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "pressed":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; only a pressed" " lot can finish"
        )
    finished_on = on_date(args)
    override = optional_text(args.override)
    pasteurisation = require_choice(
        args.pasteurisation, "pasteurisation", PASTEURISATIONS
    )
    alcohol = parse_scaled(
        args.alcohol_pct, "alcohol-pct", 100, minimum=1, maximum=2500
    )
    predicted = predicted_alcohol(row)
    if (
        predicted is not None
        and abs(alcohol - predicted) > ALCOHOL_TOLERANCE_CENTI
        and not override
    ):
        raise ValidationError(
            f"alcohol {format_scaled(alcohol, 100)}% drifts from"
            f" the {format_scaled(predicted, 100)}% the genshu and"
            " dilution predict -- record an --override"
        )
    smv = parse_scaled(args.smv, "smv", 10, minimum=-100, maximum=100)
    style = str(row["style"])
    low, high = SMV_X10[style]
    if not low <= smv <= high and not override:
        raise ValidationError(
            f"sake meter value {format_scaled(smv, 10)} is outside"
            f" the {style} band {format_scaled(low, 10)} to"
            f" {format_scaled(high, 10)} -- record an --override"
        )
    acidity = parse_scaled(args.acidity, "acidity", 10, minimum=1, maximum=50)
    if not ACIDITY_X10[0] <= acidity <= ACIDITY_X10[1] and not override:
        raise ValidationError(
            f"acidity {format_scaled(acidity, 10)} is outside the"
            f" {format_scaled(ACIDITY_X10[0], 10)}-"
            f"{format_scaled(ACIDITY_X10[1], 10)} band -- record an"
            " --override"
        )
    final_ml = parse_scaled(args.final_volume_l, "final-volume-l", 1000, minimum=1)
    accounted_ml = int(row["diluted_volume_ml"] or row["pressed_volume_ml"])
    if final_ml > accounted_ml:
        raise ValidationError(
            "final volume exceeds the accounted volume; sake only"
            " gains volume at dilution"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE sake_lots SET status = 'finished',"
            " finished_on = ?, pasteurisation = ?,"
            " final_volume_ml = ?, final_alcohol_centi = ?,"
            " final_smv_x10 = ?, final_acidity_x10 = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                finished_on.isoformat(),
                pasteurisation,
                final_ml,
                alcohol,
                smv,
                acidity,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.finish",
            "sake_lots",
            int(row["id"]),
            code=row["code"],
            pasteurisation=pasteurisation,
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
            "UPDATE sake_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "sake_lots",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"lot": lot_view(store, get_lot(store, args.code))}


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM sake_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND l.status = ?"
        params.append(require_choice(args.status, "status", LOT_STATUSES))
    if args.grade:
        sql += " AND l.grade = ?"
        params.append(require_choice(args.grade, "grade", tuple(GRADES)))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY l.started_on DESC, l.id DESC", tuple(params))
    return {"lots": [lot_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "grades": {
            grade: {
                "seimaibuai_ceiling_pct": spec[0],
                "added_alcohol_allowed": spec[1],
                "moromi_ceiling_c": format_scaled(spec[2], 10),
                "minimum_ferment_days": spec[3],
            }
            for grade, spec in GRADES.items()
        },
        "styles": {
            style: {"smv": [format_scaled(v, 10) for v in SMV_X10[style]]}
            for style in STYLES
        },
        "stages": {
            stage: {"rice_share_pct": list(STAGE_SHARE_PCT[stage])} for stage in STAGES
        },
        "koji_share_pct": list(KOJI_SHARE_PCT),
        "kyusui_pct": list(KYUSUI_PCT),
        "press_methods": list(PRESS_METHODS),
        "pasteurisations": list(PASTEURISATIONS),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM sake_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id"
        " ORDER BY l.started_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        "building": sum(1 for v in views if v["status"] == "building"),
        "fermenting": sum(1 for v in views if v["status"] == "fermenting"),
        "pressed": sum(1 for v in views if v["status"] == "pressed"),
        "finished": len(finished),
        "finished_by_grade": {
            grade: sum(1 for v in finished if v["grade"] == grade) for grade in GRADES
        },
        "hot": [
            v
            for v in views
            if v["status"] in ("building", "fermenting") and int(v["hot_readings"]) > 0
        ],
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
        "sake", help="sake: polishing grades, sandan shikomi, warimizu"
    ).add_subparsers(dest="sake_command", required=True)
    p = top.add_parser("start", help="declare a lot and build the moto")
    p.add_argument("code")
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--grade", required=True, choices=tuple(GRADES))
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--seimaibuai-pct", required=True)
    p.add_argument("--rice-kg", required=True)
    p.add_argument("--koji-rice-kg", required=True)
    p.add_argument("--moto-rice-kg", required=True)
    p.add_argument("--water-l", required=True)
    p.add_argument("--on", help="moto started YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("add", help="add a sandan shikomi stage")
    p.add_argument("code")
    p.add_argument("--stage", required=True, choices=STAGES)
    p.add_argument("--rice-kg", required=True)
    p.add_argument("--on", help="added YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add)
    p = top.add_parser("read", help="record a moromi reading")
    p.add_argument("code")
    p.add_argument("--temperature-c", required=True)
    p.add_argument("--baume")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("press", help="press the moromi")
    p.add_argument("code")
    p.add_argument("--method", required=True, choices=PRESS_METHODS)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--kasu-kg", required=True)
    p.add_argument("--genshu-alcohol-pct", required=True)
    p.add_argument("--added-alcohol-l")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="pressed YYYY-MM-DD")
    p.set_defaults(handler=press)
    p = top.add_parser("dilute", help="warimizu to drinking strength")
    p.add_argument("code")
    p.add_argument("--target-alcohol-pct", required=True)
    p.add_argument("--on", help="diluted YYYY-MM-DD")
    p.set_defaults(handler=dilute)
    p = top.add_parser("finish", help="finish after pressing")
    p.add_argument("code")
    p.add_argument("--pasteurisation", required=True, choices=PASTEURISATIONS)
    p.add_argument("--alcohol-pct", required=True)
    p.add_argument("--smv", required=True, help="sake meter value")
    p.add_argument("--acidity", required=True)
    p.add_argument("--final-volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list sake lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--grade", choices=tuple(GRADES))
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="grades, stages and ratios")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="sake across grades")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
