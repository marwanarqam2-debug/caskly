"""Mead: honey and water, fermented like wine but fed like neither.

Mead is the oldest ferment in the building and the one most
likely to stall: honey is nearly pure sugar with almost no
nitrogen, so the yeast starve in the middle of plenty. The
record is the arithmetic that prevents that:

* A must is honey plus water. Honey is about eighty percent
  sugar and denser than water, so must volume is water plus
  honey over its density, sugar concentration follows, and
  potential alcohol is sugar over the seventeen grams per
  litre that make a percent. None of this is declared; all of
  it is derived from the two things actually weighed.
* Yeast have an alcohol tolerance, and tolerance decides
  sweetness: if potential alcohol exceeds tolerance, the
  ferment stops with the unfermented sugar still in the glass,
  and that predicted residue must not already overshoot the
  style -- a sweet mead is a plan, a stuck one is an accident
  with the same numbers.
* Nitrogen is scheduled, not sprinkled. The must's yeast
  assimilable nitrogen target scales with potential alcohol,
  each nutrient carries a declared nitrogen fraction, and
  additions belong in the first third of sugar depletion,
  while yeast are still building cells; nitrogen after that
  feeds spoilage organisms instead.
* Backsweetening is a recorded, stabilised event: honey added
  to a finished ferment will referment in bottle unless the
  mead is stabilised, and the sugar it adds is arithmetic --
  honey sugar over final volume -- checked against the style
  band before the honey goes in.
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

LOT_STATUSES = ("fermenting", "ageing", "finished", "discarded")
STYLES = ("dry", "semi-sweet", "sweet")
KINDS = ("traditional", "melomel", "metheglin", "braggot", "cyser")
HONEYS = ("wildflower", "orange-blossom", "acacia", "buckwheat", "heather")
VESSEL_KINDS = ("tank", "barrel", "cask")
# Residual sugar band per style, g/L x10.
SUGAR_X10 = {
    "dry": (0, 100),
    "semi-sweet": (100, 250),
    "sweet": (250, 500),
}
# Yeast alcohol tolerance, percent x100.
YEAST_TOLERANCE_CENTI = {
    "ec1118": 1800,
    "k1v1116": 1800,
    "d47": 1400,
    "71b": 1400,
}
# Honey: sugar fraction and density, per mille / kg per litre x100.
HONEY_SUGAR_PER_MILLE = 800
HONEY_DENSITY_X100 = 142
# Sugar consumed per percent of alcohol, g/L.
SUGAR_PER_ALCOHOL_G_L = 17
# YAN target per percent of potential alcohol, mg/L.
YAN_PER_ALCOHOL_MG_L = 20
# Nutrient nitrogen fraction, per mille by weight.
NUTRIENT_NITROGEN_PER_MILLE = {
    "dap": 210,
    "fermaid-k": 90,
    "fermaid-o": 40,
}
# Fermentation temperature band, degrees C x10.
FERMENT_C_X10 = (150, 250)
# Minimum ferment days before racking to ageing.
MIN_FERMENT_DAYS = 14
# YAN that must be in before racking, percent of target.
MIN_YAN_PCT = 70
STABILISERS = ("sorbate", "sterile-filter", "pasteurised")
# Minimum days from pitch to finish.
MIN_TOTAL_DAYS = 60
# Final alcohol may drift this far from prediction, centi.
ALCOHOL_TOLERANCE_CENTI = 100
# Volatile acidity ceiling at finish, g/L x100.
VA_CEILING_CENTI = 90
# Volume may fall this far under the accounted volume, percent.
VOLUME_LOSS_PCT = 5

_audit = entity_auditor("mead")


def must_arithmetic(honey_kg_x10: int, water_ml: int) -> dict[str, int]:
    """Derived must figures from the two weighed inputs.

    Honey volume is mass over density; sugar is the honey's
    sugar fraction spread over the whole must; potential
    alcohol is sugar over the grams-per-percent rule.
    """
    honey_ml = honey_kg_x10 * 100 * 100 // HONEY_DENSITY_X100
    must_ml = water_ml + honey_ml
    sugar_g = honey_kg_x10 * HONEY_SUGAR_PER_MILLE // 10
    sugar_x10 = sugar_g * 10000 // must_ml
    potential_centi = sugar_x10 * 10 // SUGAR_PER_ALCOHOL_G_L
    return {
        "must_volume_ml": must_ml,
        "sugar_x10": sugar_x10,
        "potential_alcohol_centi": potential_centi,
        "required_yan_mg_l": potential_centi * YAN_PER_ALCOHOL_MG_L // 100,
    }


def predicted_residual_x10(row: sqlite3.Row) -> int:
    """Sugar the yeast tolerance leaves behind, g/L x10."""
    tolerance = YEAST_TOLERANCE_CENTI[str(row["yeast"])]
    fermentable_x10 = tolerance * SUGAR_PER_ALCOHOL_G_L // 10
    return max(int(row["sugar_x10"]) - fermentable_x10, 0)


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM mead_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "mead lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM mead_events WHERE lot_id = ? ORDER BY event_on, id",
        (lot_id,),
    )


def yan_added_mg_l(store: Store, row: sqlite3.Row) -> int:
    """Nitrogen actually delivered, mg/L, from nutrient events."""
    total_mg = 0
    for event in _events(store, int(row["id"])):
        if event["kind"] != "nutrient":
            continue
        fraction = NUTRIENT_NITROGEN_PER_MILLE[str(event["nutrient"])]
        # grams x10 * per-mille -> milligrams of nitrogen x10.
        total_mg += int(event["nutrient_g_x10"]) * fraction // 10
    return total_mg * 1000 // int(row["must_volume_ml"])


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    started = parse_date(str(row["started_on"]))
    ageing = parse_date(str(row["ageing_on"])) if row["ageing_on"] else None
    finished = parse_date(str(row["finished_on"])) if row["finished_on"] else None
    yan = yan_added_mg_l(store, row)
    required = int(row["required_yan_mg_l"])
    brix = [int(e["brix_x10"]) for e in events if e["brix_x10"] is not None]
    return {
        "days_fermenting": max(((ageing or today) - started).days, 0),
        "days_ageing": (max(((finished or today) - ageing).days, 0) if ageing else 0),
        "predicted_residual_g_l": format_scaled(predicted_residual_x10(row), 10),
        "yan_added_mg_l": yan,
        "yan_pct_of_target": yan * 100 // required if required else 0,
        "latest_brix": format_scaled(brix[-1], 10) if brix else None,
        "hot_readings": sum(
            1
            for e in events
            if e["temperature_c_x10"] is not None
            and int(e["temperature_c_x10"]) > FERMENT_C_X10[1]
        ),
        "events": len(events),
    }


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("vessel_capacity_ml", None)
    for field, label, scale in (
        ("honey_kg_x10", "honey_kg", 10),
        ("water_ml", "water_l", 1000),
        ("must_volume_ml", "must_volume_l", 1000),
        ("sugar_x10", "sugar_g_l", 10),
        ("potential_alcohol_centi", "potential_alcohol_pct", 100),
        ("backsweeten_honey_kg_x10", "backsweeten_honey_kg", 10),
        ("backsweetened_volume_ml", "backsweetened_volume_l", 1000),
        ("backsweetened_sugar_x10", "backsweetened_sugar_g_l", 10),
        ("final_volume_ml", "final_volume_l", 1000),
        ("final_alcohol_centi", "final_alcohol_pct", 100),
        ("final_sugar_x10", "final_sugar_g_l", 10),
        ("final_va_centi_g_l", "final_va_g_l", 100),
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
            f"vessel {vessel['code']} is a {vessel['kind']}; mead"
            " ferments in tank or cask"
        )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it"
            " cannot hold a fermenting lot"
        )
    style = require_choice(args.style, "style", STYLES)
    kind = require_choice(args.kind, "kind", KINDS)
    honey = require_choice(args.honey, "honey", HONEYS)
    yeast = require_choice(args.yeast, "yeast", tuple(YEAST_TOLERANCE_CENTI))
    honey_kg_x10 = parse_scaled(args.honey_kg, "honey-kg", 10, minimum=1)
    water_ml = parse_scaled(args.water_l, "water-l", 1000, minimum=1)
    figures = must_arithmetic(honey_kg_x10, water_ml)
    if figures["must_volume_ml"] > int(vessel["capacity_ml"]):
        raise ValidationError(
            f"must {format_scaled(figures['must_volume_ml'], 1000)} L"
            f" (honey occupies volume too) does not fit vessel"
            f" {vessel['code']} at"
            f" {format_scaled(int(vessel['capacity_ml']), 1000)} L"
        )
    potential = figures["potential_alcohol_centi"]
    if potential < 800:
        raise ValidationError(
            f"potential alcohol {format_scaled(potential, 100)}% is"
            " hydromel territory; this cellar's mead starts at 8%"
        )
    tolerance = YEAST_TOLERANCE_CENTI[yeast]
    residual = max(figures["sugar_x10"] - tolerance * SUGAR_PER_ALCOHOL_G_L // 10, 0)
    if residual > SUGAR_X10[style][1]:
        raise ValidationError(
            f"{yeast} stops at {format_scaled(tolerance, 100)}%,"
            f" leaving {format_scaled(residual, 10)} g/L of sugar --"
            f" sweeter than a {style} may finish"
            f" ({format_scaled(SUGAR_X10[style][1], 10)} g/L); use a"
            " stronger yeast or less honey"
        )
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO mead_lots (code, vessel_id, vintage, style,"
                " kind, honey, yeast, honey_kg_x10, water_ml,"
                " must_volume_ml, sugar_x10, potential_alcohol_centi,"
                " required_yan_mg_l, started_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(vessel["id"]),
                    vintage,
                    style,
                    kind,
                    honey,
                    yeast,
                    honey_kg_x10,
                    water_ml,
                    figures["must_volume_ml"],
                    figures["sugar_x10"],
                    potential,
                    figures["required_yan_mg_l"],
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"mead lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "mead_lots",
            int(cur.lastrowid or 0),
            code=code,
            vessel=vessel["code"],
            style=style,
            kind=kind,
            potential_alcohol_pct=format_scaled(potential, 100),
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "fermenting":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; readings belong"
            " to a ferment still running"
        )
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the pitch")
    brix = (
        None if args.brix is None else parse_scaled(args.brix, "brix", 10, maximum=400)
    )
    temperature = (
        None
        if args.temperature_c is None
        else parse_scaled(args.temperature_c, "temperature-c", 10, maximum=400)
    )
    ph = (
        None
        if args.ph is None
        else parse_scaled(args.ph, "ph", 100, minimum=200, maximum=600)
    )
    if all(v is None for v in (brix, temperature, ph)):
        raise ValidationError("a reading must measure something")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO mead_events (lot_id, event_on, kind,"
                " brix_x10, temperature_c_x10, ph_x100, notes,"
                " created_at) VALUES (?, ?, 'reading', ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    brix,
                    temperature,
                    ph,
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
            store, args.actor, "lot.read", "mead_lots", int(row["id"]), code=row["code"]
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def feed(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "fermenting":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; nutrient belongs"
            " to a ferment still building yeast"
        )
    event_on = on_date(args)
    override = optional_text(args.override)
    nutrient = require_choice(
        args.nutrient, "nutrient", tuple(NUTRIENT_NITROGEN_PER_MILLE)
    )
    grams_x10 = parse_scaled(args.grams, "grams", 10, minimum=1)
    brix = parse_scaled(args.brix, "brix", 10, maximum=400)
    # Initial Brix is roughly sugar g/L over ten; additions after
    # the first third of depletion feed spoilage, not yeast.
    initial_brix_x10 = int(row["sugar_x10"]) // 10
    if brix * 3 < initial_brix_x10 * 2 and not override:
        raise ValidationError(
            f"at {format_scaled(brix, 10)} Brix the ferment is past"
            " the first third of sugar depletion; nitrogen now"
            " feeds spoilage organisms, not yeast -- record an"
            " --override"
        )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO mead_events (lot_id, event_on, kind,"
                " nutrient, nutrient_g_x10, brix_x10, notes,"
                " created_at) VALUES (?, ?, 'nutrient', ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    nutrient,
                    grams_x10,
                    brix,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"lot {row['code']} already has a nutrient addition"
                f" on {event_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.feed",
            "mead_lots",
            int(row["id"]),
            code=row["code"],
            nutrient=nutrient,
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def age(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "fermenting":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; only a fermenting"
            " lot racks to ageing"
        )
    ageing_on = on_date(args)
    override = optional_text(args.override)
    days = (ageing_on - parse_date(str(row["started_on"]))).days
    if days < MIN_FERMENT_DAYS and not override:
        raise ValidationError(
            f"{days} days fermenting is not a mead ferment; it needs"
            f" {MIN_FERMENT_DAYS} days -- record an --override"
        )
    state = lot_state(store, row, ageing_on)
    if int(state["yan_pct_of_target"]) < MIN_YAN_PCT and not override:
        raise ValidationError(
            f"nitrogen delivered is {state['yan_pct_of_target']}% of"
            f" the {row['required_yan_mg_l']} mg/L target; honey"
            " must is nitrogen-poor and an underfed ferment stalls"
            " -- record an --override"
        )
    brix = parse_scaled(args.brix, "brix", 10, maximum=400)
    residual_brix_x10 = predicted_residual_x10(row) // 10
    if brix > residual_brix_x10 + 10 and not override:
        raise ValidationError(
            f"still at {format_scaled(brix, 10)} Brix against a"
            f" predicted residue near"
            f" {format_scaled(residual_brix_x10, 10)} Brix; the"
            " ferment has not finished -- record an --override"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE mead_lots SET status = 'ageing', ageing_on = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (ageing_on.isoformat(), override or None, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.age",
            "mead_lots",
            int(row["id"]),
            code=row["code"],
            yan_pct_of_target=state["yan_pct_of_target"],
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), ageing_on)}


def backsweeten(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "ageing":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; backsweetening"
            " happens to an aged, finished ferment"
        )
    if row["backsweetened_on"]:
        raise TransitionError(
            f"lot {row['code']} was already backsweetened; sweetness" " is decided once"
        )
    sweetened_on = on_date(args)
    override = optional_text(args.override)
    stabiliser = require_choice(args.stabiliser, "stabiliser", STABILISERS)
    honey_kg_x10 = parse_scaled(args.honey_kg, "honey-kg", 10, minimum=1)
    current_ml = parse_scaled(
        args.current_volume_l, "current-volume-l", 1000, minimum=1
    )
    if current_ml > int(row["must_volume_ml"]):
        raise ValidationError("current volume exceeds the must that was pitched")
    honey_ml = honey_kg_x10 * 100 * 100 // HONEY_DENSITY_X100
    final_ml = current_ml + honey_ml
    if final_ml > int(row["vessel_capacity_ml"]):
        raise ValidationError(
            f"backsweetened volume {format_scaled(final_ml, 1000)} L"
            f" does not fit vessel {row['vessel_code']}"
        )
    added_sugar_x10 = honey_kg_x10 * HONEY_SUGAR_PER_MILLE // 10 * 10000 // final_ml
    total_sugar_x10 = predicted_residual_x10(row) + added_sugar_x10
    style = str(row["style"])
    low, high = SUGAR_X10[style]
    if not low <= total_sugar_x10 <= high and not override:
        raise ValidationError(
            f"backsweetening lands at"
            f" {format_scaled(total_sugar_x10, 10)} g/L, outside the"
            f" {style} band {format_scaled(low, 10)}-"
            f"{format_scaled(high, 10)} g/L -- record an --override"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE mead_lots SET backsweetened_on = ?,"
            " backsweeten_honey_kg_x10 = ?,"
            " backsweetened_volume_ml = ?,"
            " backsweetened_sugar_x10 = ?, stabiliser = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                sweetened_on.isoformat(),
                honey_kg_x10,
                final_ml,
                total_sugar_x10,
                stabiliser,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.backsweeten",
            "mead_lots",
            int(row["id"]),
            code=row["code"],
            stabiliser=stabiliser,
            sugar_g_l=format_scaled(total_sugar_x10, 10),
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), sweetened_on)}


def predicted_alcohol(row: sqlite3.Row) -> int:
    """Alcohol the must and yeast predict, centi percent.

    The lesser of potential and tolerance, diluted by any
    backsweetening honey volume.
    """
    alcohol = min(
        int(row["potential_alcohol_centi"]),
        YEAST_TOLERANCE_CENTI[str(row["yeast"])],
    )
    if row["backsweetened_volume_ml"]:
        honey_ml = (
            int(row["backsweeten_honey_kg_x10"]) * 100 * 100 // HONEY_DENSITY_X100
        )
        before_ml = int(row["backsweetened_volume_ml"]) - honey_ml
        alcohol = alcohol * before_ml // int(row["backsweetened_volume_ml"])
    return alcohol


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "ageing":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; only an ageing lot" " can finish"
        )
    finished_on = on_date(args)
    override = optional_text(args.override)
    style = str(row["style"])
    days = (finished_on - parse_date(str(row["started_on"]))).days
    if days < MIN_TOTAL_DAYS and not override:
        raise ValidationError(
            f"{days} days from pitch is young mead; it needs"
            f" {MIN_TOTAL_DAYS} days -- record an --override"
        )
    alcohol = parse_scaled(
        args.alcohol_pct, "alcohol-pct", 100, minimum=1, maximum=2500
    )
    predicted = predicted_alcohol(row)
    if abs(alcohol - predicted) > ALCOHOL_TOLERANCE_CENTI and not override:
        raise ValidationError(
            f"alcohol {format_scaled(alcohol, 100)}% is more than a"
            f" point from the {format_scaled(predicted, 100)}% the"
            " honey and yeast predict -- record an --override"
        )
    sugar = parse_scaled(args.sugar_g_l, "sugar-g-l", 10, maximum=6000)
    low, high = SUGAR_X10[style]
    if not low <= sugar <= high and not override:
        raise ValidationError(
            f"sugar {format_scaled(sugar, 10)} g/L is outside the"
            f" {style} band {format_scaled(low, 10)}-"
            f"{format_scaled(high, 10)} g/L without an --override"
        )
    va = parse_scaled(args.va_g_l, "va-g-l", 100, maximum=500)
    if va > VA_CEILING_CENTI and not override:
        raise ValidationError(
            f"volatile acidity {format_scaled(va, 100)} g/L is past"
            f" the {format_scaled(VA_CEILING_CENTI, 100)} g/L ceiling"
            " -- record an --override"
        )
    final_ml = parse_scaled(args.final_volume_l, "final-volume-l", 1000, minimum=1)
    accounted_ml = int(row["backsweetened_volume_ml"] or row["must_volume_ml"])
    if final_ml > accounted_ml:
        raise ValidationError(
            "final volume exceeds the accounted volume; mead only"
            " gains volume at backsweetening"
        )
    if final_ml * 100 < accounted_ml * (100 - VOLUME_LOSS_PCT) and not override:
        raise ValidationError(
            f"final volume {format_scaled(final_ml, 1000)} L lost"
            f" more than {VOLUME_LOSS_PCT}% to lees and racking --"
            " record an --override"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE mead_lots SET status = 'finished',"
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
            "mead_lots",
            int(row["id"]),
            code=row["code"],
            days=days,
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
            "UPDATE mead_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "mead_lots",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"lot": lot_view(store, get_lot(store, args.code))}


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM mead_lots l"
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
            style: {"sugar_g_l": [format_scaled(v, 10) for v in SUGAR_X10[style]]}
            for style in STYLES
        },
        "kinds": list(KINDS),
        "honeys": list(HONEYS),
        "yeast_tolerance_pct": {
            yeast: format_scaled(tolerance, 100)
            for yeast, tolerance in YEAST_TOLERANCE_CENTI.items()
        },
        "nutrient_nitrogen_per_mille": dict(NUTRIENT_NITROGEN_PER_MILLE),
        "yan_per_alcohol_mg_l": YAN_PER_ALCOHOL_MG_L,
        "stabilisers": list(STABILISERS),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM mead_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id"
        " ORDER BY l.started_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        "fermenting": sum(1 for v in views if v["status"] == "fermenting"),
        "ageing": sum(1 for v in views if v["status"] == "ageing"),
        "finished": len(finished),
        "finished_by_style": {
            style: sum(1 for v in finished if v["style"] == style) for style in STYLES
        },
        "underfed": [
            v
            for v in views
            if v["status"] == "fermenting" and int(v["yan_pct_of_target"]) < MIN_YAN_PCT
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
        "mead", help="honey wine: must arithmetic, nitrogen, backsweetening"
    ).add_subparsers(dest="mead_command", required=True)
    p = top.add_parser("start", help="pitch a honey must")
    p.add_argument("code")
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--kind", required=True, choices=KINDS)
    p.add_argument("--honey", required=True, choices=HONEYS)
    p.add_argument("--yeast", required=True, choices=tuple(YEAST_TOLERANCE_CENTI))
    p.add_argument("--honey-kg", required=True)
    p.add_argument("--water-l", required=True)
    p.add_argument("--on", help="pitched YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("read", help="record a ferment reading")
    p.add_argument("code")
    p.add_argument("--brix")
    p.add_argument("--temperature-c")
    p.add_argument("--ph")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("feed", help="add nutrient in the first third")
    p.add_argument("code")
    p.add_argument(
        "--nutrient", required=True, choices=tuple(NUTRIENT_NITROGEN_PER_MILLE)
    )
    p.add_argument("--grams", required=True)
    p.add_argument("--brix", required=True, help="current Brix at addition")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="fed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=feed)
    p = top.add_parser("age", help="rack to ageing when the ferment is done")
    p.add_argument("code")
    p.add_argument("--brix", required=True, help="final Brix at racking")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="racked YYYY-MM-DD")
    p.set_defaults(handler=age)
    p = top.add_parser("backsweeten", help="backsweeten a stabilised mead, once")
    p.add_argument("code")
    p.add_argument("--honey-kg", required=True)
    p.add_argument("--current-volume-l", required=True)
    p.add_argument("--stabiliser", required=True, choices=STABILISERS)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="backsweetened YYYY-MM-DD")
    p.set_defaults(handler=backsweeten)
    p = top.add_parser("finish", help="finish after ageing")
    p.add_argument("code")
    p.add_argument("--alcohol-pct", required=True)
    p.add_argument("--sugar-g-l", required=True)
    p.add_argument("--va-g-l", required=True)
    p.add_argument("--final-volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list mead lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--style", choices=STYLES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="styles, yeasts and nutrient fractions")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="mead across styles")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
