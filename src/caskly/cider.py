"""Cider and perry: orchard fruit fermented on its own balance.

Cider is not wine with apples. The juice arrives with its
structure already decided by the fruit class -- tannin and acid
in four combinations -- and every later choice is constrained
by that starting balance:

* Fruit class is a contract. Bittersweet fruit carries tannin
  without acid, sharp fruit acid without tannin, bittersharp
  both, sweet neither; the pressed juice's measured tannin and
  titratable acidity must actually sit in the class band, or
  the blend on paper is not the juice in the tank.
* Potential alcohol is arithmetic, not a hope: Brix is roughly
  ten grams of sugar per litre per degree, and seventeen grams
  per litre make a percent of alcohol. Chaptalisation may top
  that up, but only so far -- sugar added past the cap makes a
  different drink wearing cider's name, and dissolved sugar
  occupies volume the vessel must have.
* Keeving starves the yeast on purpose. Calcium and pectin
  methylesterase drop a pectic gel cap that takes nitrogen
  with it, the ferment crawls, and sugar survives into the
  glass. That retained sugar is declared up front, must land
  in the style band, and the alcohol prediction is recomputed
  from what will actually ferment.
* Malolactic conversion trades malic sharpness for lactic
  softness at a known exchange rate: each gram per litre of
  malic converted lowers titratable acidity by about half a
  gram, and the pH must rise as it does so.
* Carbonation is sugar arithmetic too. A volume of CO2 costs
  roughly four grams per litre of priming sugar beyond what
  the cellar already holds dissolved, and a sorbate-stabilised
  cider cannot bottle-condition -- the yeast that would make
  the gas is the yeast the stabiliser stopped.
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
FRUITS = ("apple", "perry", "mixed")
STYLES = ("dry", "medium", "sweet")
# Residual sugar band per style, g/L x10.
SUGAR_X10 = {
    "dry": (0, 100),
    "medium": (100, 300),
    "sweet": (300, 800),
}
# Fruit class contract: (tannin g/L x100, titratable acidity g/L x10).
FRUIT_CLASSES = {
    "bittersweet": ((150, 400), (10, 45)),
    "bittersharp": ((150, 400), (45, 100)),
    "sharp": ((0, 150), (45, 120)),
    "sweet": ((0, 150), (10, 45)),
}
CARBONATIONS = ("still", "petillant", "sparkling")
# Dissolved CO2 band per carbonation, volumes x10.
CO2_VOL_X10 = {
    "still": (0, 10),
    "petillant": (10, 25),
    "sparkling": (25, 60),
}
CARBONATE_METHODS = ("bottle-conditioned", "force")
STABILISERS = ("sorbate", "sterile-filter", "pasteurised")
VESSEL_KINDS = ("tank", "barrel", "cask")
# Sugar consumed per percent of alcohol, g/L.
SUGAR_PER_ALCOHOL_G_L = 17
# Potential alcohol a cider may claim, centi percent.
POTENTIAL_CENTI = (350, 1000)
# Chaptalisation may add at most this much potential, centi.
CHAPTALISE_CAP_CENTI = 200
# Dissolved sugar occupies about this many ml per kilogram.
SUGAR_VOLUME_ML_PER_KG = 630
# Keeving must start within this many days of pressing, and the
# juice pH must be at or under this for the gel cap to form.
KEEVE_WINDOW_DAYS = 3
KEEVE_PH_MAX_X100 = 380
# Juice above this pH is a microbial invitation.
HIGH_PH_X100 = 380
# Fermentation temperature band, degrees C x10; cider ferments cool.
FERMENT_C_X10 = (100, 200)
# Minimum ferment days before racking to ageing.
MIN_FERMENT_DAYS = 21
# Malic converted lowers TA by this fraction (per mille).
MLF_TA_PER_MILLE = 500
# Apple concentrate: sugar fraction per mille, density kg/L x100.
CONCENTRATE_SUGAR_PER_MILLE = 650
CONCENTRATE_DENSITY_X100 = 132
# CO2 already dissolved after a cellar ferment, volumes x10, and
# priming sugar per extra volume, g/L.
RESIDUAL_CO2_X10 = 8
PRIMING_SUGAR_G_L_PER_VOL = 4
# Minimum days from pressing to finish; keeved lots crawl longer.
MIN_TOTAL_DAYS = 45
MIN_KEEVED_DAYS = 90
# Final alcohol may drift this far from prediction, centi.
ALCOHOL_TOLERANCE_CENTI = 70
# Volatile acidity ceiling at finish, g/L x100.
VA_CEILING_CENTI = 100
# Final acidity floor, g/L x10; below it the cider is flabby.
TA_FLOOR_X10 = 15
# Volume may fall this far under the accounted volume, percent.
VOLUME_LOSS_PCT = 6

_audit = entity_auditor("cider")


def potential_centi(brix_x10: int) -> int:
    """Potential alcohol from Brix: sugar over the 17 g/L rule."""
    return brix_x10 * 100 // SUGAR_PER_ALCOHOL_G_L


def predicted_residual_x10(row: sqlite3.Row) -> int:
    """Sugar expected to survive: the keeved declaration, else none."""
    if row["keeved_residual_x10"] is not None:
        return int(row["keeved_residual_x10"])
    return 0


def predicted_alcohol(row: sqlite3.Row) -> int:
    """Alcohol the juice, keeving and backsweetening predict.

    A keeved lot ferments only the sugar above its retained
    residue; backsweetening concentrate then dilutes whatever
    alcohol was made by the volume it adds.
    """
    if row["keeved_residual_x10"] is not None:
        fermentable_x10 = int(row["sugar_x10"]) - int(row["keeved_residual_x10"])
        alcohol = fermentable_x10 * 10 // SUGAR_PER_ALCOHOL_G_L
        alcohol += int(row["chaptalised_centi"])
    else:
        alcohol = int(row["potential_alcohol_centi"])
    if row["backsweetened_volume_ml"]:
        concentrate_ml = (
            int(row["backsweeten_concentrate_kg_x10"])
            * 100
            * 100
            // CONCENTRATE_DENSITY_X100
        )
        before_ml = int(row["backsweetened_volume_ml"]) - concentrate_ml
        alcohol = alcohol * before_ml // int(row["backsweetened_volume_ml"])
    return alcohol


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM cider_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "cider lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM cider_events WHERE lot_id = ? ORDER BY event_on, id",
        (lot_id,),
    )


def accounted_volume_ml(row: sqlite3.Row) -> int:
    """Volume the record accounts for, before lees and racking losses."""
    if row["backsweetened_volume_ml"]:
        return int(row["backsweetened_volume_ml"])
    return int(row["juice_volume_ml"]) + int(row["chaptalise_volume_ml"])


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    pressed = parse_date(str(row["pressed_on"]))
    ageing = parse_date(str(row["ageing_on"])) if row["ageing_on"] else None
    finished = parse_date(str(row["finished_on"])) if row["finished_on"] else None
    brix = [int(e["brix_x10"]) for e in events if e["brix_x10"] is not None]
    return {
        "days_fermenting": max(((ageing or today) - pressed).days, 0),
        "days_ageing": (max(((finished or today) - ageing).days, 0) if ageing else 0),
        "keeved": row["keeved_on"] is not None,
        "predicted_residual_g_l": format_scaled(predicted_residual_x10(row), 10),
        "predicted_alcohol_pct": format_scaled(predicted_alcohol(row), 100),
        "accounted_volume_l": format_scaled(accounted_volume_ml(row), 1000),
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
        ("juice_volume_ml", "juice_volume_l", 1000),
        ("brix_x10", "brix", 10),
        ("ph_x100", "ph", 100),
        ("ta_x10", "ta_g_l", 10),
        ("tannin_x100", "tannin_g_l", 100),
        ("sugar_x10", "sugar_g_l", 10),
        ("potential_alcohol_centi", "potential_alcohol_pct", 100),
        ("chaptalised_centi", "chaptalised_pct", 100),
        ("chaptalise_volume_ml", "chaptalise_volume_l", 1000),
        ("keeve_cacl2_g_x10", "keeve_cacl2_g", 10),
        ("keeve_pme_ml", "keeve_pme_ml", 1),
        ("keeved_residual_x10", "keeved_residual_g_l", 10),
        ("mlf_malic_before_x10", "mlf_malic_before_g_l", 10),
        ("mlf_malic_after_x10", "mlf_malic_after_g_l", 10),
        ("mlf_predicted_ta_x10", "mlf_predicted_ta_g_l", 10),
        ("backsweeten_concentrate_kg_x10", "backsweeten_concentrate_kg", 10),
        ("backsweetened_volume_ml", "backsweetened_volume_l", 1000),
        ("backsweetened_sugar_x10", "backsweetened_sugar_g_l", 10),
        ("carbonate_vol_x10", "carbonate_vol", 10),
        ("priming_sugar_g", "priming_sugar_g", 1),
        ("final_volume_ml", "final_volume_l", 1000),
        ("final_alcohol_centi", "final_alcohol_pct", 100),
        ("final_sugar_x10", "final_sugar_g_l", 10),
        ("final_ta_x10", "final_ta_g_l", 10),
        ("final_va_centi_g_l", "final_va_g_l", 100),
    ):
        value = data.pop(field)
        data[label] = None if value is None else format_scaled(int(value), scale)
    data.update(lot_state(store, row, as_of))
    return data


def press(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    vessel = get_vessel(store, args.vessel)
    if vessel["kind"] not in VESSEL_KINDS:
        raise ValidationError(
            f"vessel {vessel['code']} is a {vessel['kind']}; cider"
            " ferments in tank, barrel or cask"
        )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it"
            " cannot hold a fermenting lot"
        )
    fruit = require_choice(args.fruit, "fruit", FRUITS)
    fruit_class = require_choice(args.fruit_class, "fruit-class", tuple(FRUIT_CLASSES))
    style = require_choice(args.style, "style", STYLES)
    carbonation = require_choice(args.carbonation, "carbonation", CARBONATIONS)
    juice_ml = parse_scaled(args.juice_volume_l, "juice-volume-l", 1000, minimum=1)
    if juice_ml > int(vessel["capacity_ml"]):
        raise ValidationError(
            f"juice {format_scaled(juice_ml, 1000)} L does not fit"
            f" vessel {vessel['code']} at"
            f" {format_scaled(int(vessel['capacity_ml']), 1000)} L"
        )
    brix_x10 = parse_scaled(args.brix, "brix", 10, minimum=1, maximum=300)
    ph_x100 = parse_scaled(args.ph, "ph", 100, minimum=250, maximum=450)
    ta_x10 = parse_scaled(args.ta_g_l, "ta-g-l", 10, minimum=1, maximum=200)
    tannin_x100 = parse_scaled(args.tannin_g_l, "tannin-g-l", 100, maximum=600)
    (tannin_band, ta_band) = FRUIT_CLASSES[fruit_class]
    if not tannin_band[0] <= tannin_x100 <= tannin_band[1]:
        raise ValidationError(
            f"tannin {format_scaled(tannin_x100, 100)} g/L is outside"
            f" the {fruit_class} band"
            f" {format_scaled(tannin_band[0], 100)}-"
            f"{format_scaled(tannin_band[1], 100)} g/L; the blend on"
            " paper is not the juice in the tank"
        )
    if not ta_band[0] <= ta_x10 <= ta_band[1]:
        raise ValidationError(
            f"acidity {format_scaled(ta_x10, 10)} g/L is outside the"
            f" {fruit_class} band {format_scaled(ta_band[0], 10)}-"
            f"{format_scaled(ta_band[1], 10)} g/L"
        )
    override = optional_text(args.override)
    if ph_x100 > HIGH_PH_X100 and not override:
        raise ValidationError(
            f"juice pH {format_scaled(ph_x100, 100)} is past"
            f" {format_scaled(HIGH_PH_X100, 100)}; high-pH cider"
            " invites spoilage organisms -- record an --override"
        )
    potential = potential_centi(brix_x10)
    if not POTENTIAL_CENTI[0] <= potential <= POTENTIAL_CENTI[1]:
        raise ValidationError(
            f"potential alcohol {format_scaled(potential, 100)}% from"
            f" {format_scaled(brix_x10, 10)} Brix is outside the"
            f" {format_scaled(POTENTIAL_CENTI[0], 100)}-"
            f"{format_scaled(POTENTIAL_CENTI[1], 100)}% a cider may claim"
        )
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    pressed_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO cider_lots (code, vessel_id, vintage, fruit,"
                " fruit_class, style, carbonation, juice_volume_ml,"
                " brix_x10, ph_x100, ta_x10, tannin_x100, sugar_x10,"
                " potential_alcohol_centi, pressed_on, override_reason,"
                " notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?)",
                (
                    code,
                    int(vessel["id"]),
                    vintage,
                    fruit,
                    fruit_class,
                    style,
                    carbonation,
                    juice_ml,
                    brix_x10,
                    ph_x100,
                    ta_x10,
                    tannin_x100,
                    brix_x10 * 10,
                    potential,
                    pressed_on.isoformat(),
                    override or None,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"cider lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.press",
            "cider_lots",
            int(cur.lastrowid or 0),
            code=code,
            vessel=vessel["code"],
            fruit=fruit,
            fruit_class=fruit_class,
            style=style,
            potential_alcohol_pct=format_scaled(potential, 100),
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, code), pressed_on)}


def keeve(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "fermenting":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; keeving happens"
            " to juice, before the ferment takes hold"
        )
    if row["keeved_on"]:
        raise TransitionError(
            f"lot {row['code']} was already keeved; the cap forms once"
        )
    keeved_on = on_date(args)
    days = (keeved_on - parse_date(str(row["pressed_on"]))).days
    if days < 0 or days > KEEVE_WINDOW_DAYS:
        raise ValidationError(
            f"keeving {days} days after pressing is too late; the"
            f" gel cap must form within {KEEVE_WINDOW_DAYS} days,"
            " before fermentation strips the pectin"
        )
    if int(row["ph_x100"]) > KEEVE_PH_MAX_X100:
        raise ValidationError(
            f"juice pH {format_scaled(int(row['ph_x100']), 100)} is"
            " too high for a keeve cap to form and rise"
        )
    cacl2_g_x10 = parse_scaled(args.cacl2_g, "cacl2-g", 10, minimum=1)
    pme_ml = parse_scaled(args.pme_ml, "pme-ml", 1, minimum=1)
    residual_x10 = parse_scaled(args.residual_sugar_g_l, "residual-sugar-g-l", 10)
    style = str(row["style"])
    low, high = SUGAR_X10[style]
    if not low <= residual_x10 <= high:
        raise ValidationError(
            f"retained sugar {format_scaled(residual_x10, 10)} g/L is"
            f" outside the {style} band {format_scaled(low, 10)}-"
            f"{format_scaled(high, 10)} g/L the keeve is meant to land in"
        )
    if residual_x10 >= int(row["sugar_x10"]):
        raise ValidationError(
            "retained sugar meets the whole juice sugar; a keeve"
            " slows a ferment, it does not stop it outright"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE cider_lots SET keeved_on = ?, keeve_cacl2_g_x10 = ?,"
            " keeve_pme_ml = ?, keeved_residual_x10 = ? WHERE id = ?",
            (
                keeved_on.isoformat(),
                cacl2_g_x10,
                pme_ml,
                residual_x10,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.keeve",
            "cider_lots",
            int(row["id"]),
            code=row["code"],
            residual_sugar_g_l=format_scaled(residual_x10, 10),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), keeved_on)}


def chaptalise(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "fermenting":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; sugar belongs to"
            " a ferment still running"
        )
    event_on = on_date(args)
    if event_on < parse_date(str(row["pressed_on"])):
        raise ValidationError("chaptalisation cannot predate the pressing")
    override = optional_text(args.override)
    sugar_kg_x10 = parse_scaled(args.sugar_kg, "sugar-kg", 10, minimum=1)
    volume_ml = accounted_volume_ml(row)
    added_centi = sugar_kg_x10 * 100 * 1000 * 100 // (volume_ml * SUGAR_PER_ALCOHOL_G_L)
    cumulative = int(row["chaptalised_centi"]) + added_centi
    if cumulative > CHAPTALISE_CAP_CENTI and not override:
        raise ValidationError(
            f"chaptalisation would reach"
            f" {format_scaled(cumulative, 100)}% of added potential,"
            f" past the {format_scaled(CHAPTALISE_CAP_CENTI, 100)}%"
            " cap; more sugar makes a different drink -- record an"
            " --override"
        )
    new_potential = int(row["potential_alcohol_centi"]) + added_centi
    if new_potential > POTENTIAL_CENTI[1] and not override:
        raise ValidationError(
            f"potential alcohol would reach"
            f" {format_scaled(new_potential, 100)}%, past the"
            f" {format_scaled(POTENTIAL_CENTI[1], 100)}% a cider may"
            " claim -- record an --override"
        )
    added_volume_ml = sugar_kg_x10 * SUGAR_VOLUME_ML_PER_KG // 10
    if volume_ml + added_volume_ml > int(row["vessel_capacity_ml"]):
        raise ValidationError(
            "dissolved sugar occupies volume too; the lot would"
            f" overflow vessel {row['vessel_code']}"
        )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO cider_events (lot_id, event_on, kind,"
                " sugar_kg_x10, notes, created_at)"
                " VALUES (?, ?, 'chaptalise', ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    sugar_kg_x10,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"lot {row['code']} already has a chaptalisation on"
                f" {event_on.isoformat()}",
            ) from exc
        store.conn.execute(
            "UPDATE cider_lots SET potential_alcohol_centi = ?,"
            " chaptalised_centi = ?, chaptalise_volume_ml ="
            " chaptalise_volume_ml + ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                new_potential,
                cumulative,
                added_volume_ml,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.chaptalise",
            "cider_lots",
            int(row["id"]),
            code=row["code"],
            added_potential_pct=format_scaled(added_centi, 100),
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "fermenting":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; readings belong"
            " to a ferment still running"
        )
    event_on = on_date(args)
    if event_on < parse_date(str(row["pressed_on"])):
        raise ValidationError("a reading cannot predate the pressing")
    brix = (
        None if args.brix is None else parse_scaled(args.brix, "brix", 10, maximum=300)
    )
    temperature = (
        None
        if args.temperature_c is None
        else parse_scaled(args.temperature_c, "temperature-c", 10, maximum=400)
    )
    ph = (
        None
        if args.ph is None
        else parse_scaled(args.ph, "ph", 100, minimum=250, maximum=450)
    )
    if all(v is None for v in (brix, temperature, ph)):
        raise ValidationError("a reading must measure something")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO cider_events (lot_id, event_on, kind,"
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
            store,
            args.actor,
            "lot.read",
            "cider_lots",
            int(row["id"]),
            code=row["code"],
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def rack(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "fermenting":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; only a fermenting"
            " lot racks to ageing"
        )
    ageing_on = on_date(args)
    override = optional_text(args.override)
    days = (ageing_on - parse_date(str(row["pressed_on"]))).days
    if days < MIN_FERMENT_DAYS and not override:
        raise ValidationError(
            f"{days} days fermenting is not a cider ferment; it"
            f" needs {MIN_FERMENT_DAYS} days -- record an --override"
        )
    brix = parse_scaled(args.brix, "brix", 10, maximum=300)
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
            "UPDATE cider_lots SET status = 'ageing', ageing_on = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (ageing_on.isoformat(), override or None, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.rack",
            "cider_lots",
            int(row["id"]),
            code=row["code"],
            days=days,
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), ageing_on)}


def mlf(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "ageing":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; malolactic"
            " conversion follows the alcoholic ferment"
        )
    if row["mlf_on"]:
        raise TransitionError(
            f"lot {row['code']} already went through malolactic"
            " conversion; the malic is spent"
        )
    mlf_on = on_date(args)
    malic_before = parse_scaled(
        args.malic_before_g_l, "malic-before-g-l", 10, minimum=1
    )
    malic_after = parse_scaled(args.malic_after_g_l, "malic-after-g-l", 10)
    if malic_after >= malic_before:
        raise ValidationError(
            "malic acid did not fall; that is not a conversion,"
            " whatever the calendar says"
        )
    ph_before = parse_scaled(args.ph_before, "ph-before", 100, minimum=250, maximum=450)
    ph_after = parse_scaled(args.ph_after, "ph-after", 100, minimum=250, maximum=450)
    if ph_after <= ph_before:
        raise ValidationError(
            "pH must rise as malic converts to lactic; a falling pH"
            " means something else is growing in there"
        )
    converted = malic_before - malic_after
    predicted_ta = int(row["ta_x10"]) - converted * MLF_TA_PER_MILLE // 1000
    if predicted_ta < 1:
        raise ValidationError(
            "the conversion would erase the acidity altogether;"
            " the malic figures cannot both be true of this juice"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE cider_lots SET mlf_on = ?, mlf_malic_before_x10 = ?,"
            " mlf_malic_after_x10 = ?, mlf_predicted_ta_x10 = ?"
            " WHERE id = ?",
            (
                mlf_on.isoformat(),
                malic_before,
                malic_after,
                predicted_ta,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.mlf",
            "cider_lots",
            int(row["id"]),
            code=row["code"],
            predicted_ta_g_l=format_scaled(predicted_ta, 10),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), mlf_on)}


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
    concentrate_kg_x10 = parse_scaled(
        args.concentrate_kg, "concentrate-kg", 10, minimum=1
    )
    current_ml = parse_scaled(
        args.current_volume_l, "current-volume-l", 1000, minimum=1
    )
    if current_ml > accounted_volume_ml(row):
        raise ValidationError("current volume exceeds the accounted volume")
    concentrate_ml = concentrate_kg_x10 * 100 * 100 // CONCENTRATE_DENSITY_X100
    final_ml = current_ml + concentrate_ml
    if final_ml > int(row["vessel_capacity_ml"]):
        raise ValidationError(
            f"backsweetened volume {format_scaled(final_ml, 1000)} L"
            f" does not fit vessel {row['vessel_code']}"
        )
    added_sugar_x10 = (
        concentrate_kg_x10 * CONCENTRATE_SUGAR_PER_MILLE // 10 * 10000 // final_ml
    )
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
            "UPDATE cider_lots SET backsweetened_on = ?,"
            " backsweeten_concentrate_kg_x10 = ?,"
            " backsweetened_volume_ml = ?,"
            " backsweetened_sugar_x10 = ?, stabiliser = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                sweetened_on.isoformat(),
                concentrate_kg_x10,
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
            "cider_lots",
            int(row["id"]),
            code=row["code"],
            stabiliser=stabiliser,
            sugar_g_l=format_scaled(total_sugar_x10, 10),
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), sweetened_on)}


def carbonate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "ageing":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; carbonation is"
            " decided on an aged cider, before bottling"
        )
    carbonation = str(row["carbonation"])
    if carbonation == "still":
        raise TransitionError(
            f"lot {row['code']} was pressed as still; carbonating it"
            " now changes the drink that was declared"
        )
    if row["carbonated_on"]:
        raise TransitionError(
            f"lot {row['code']} was already carbonated; gas is" " decided once"
        )
    carbonated_on = on_date(args)
    method = require_choice(args.method, "method", CARBONATE_METHODS)
    vol_x10 = parse_scaled(args.volumes, "volumes", 10, minimum=1, maximum=60)
    low, high = CO2_VOL_X10[carbonation]
    if not low <= vol_x10 <= high:
        raise ValidationError(
            f"{format_scaled(vol_x10, 10)} volumes is outside the"
            f" {carbonation} band {format_scaled(low, 10)}-"
            f"{format_scaled(high, 10)} volumes"
        )
    if method == "bottle-conditioned" and row["stabiliser"] == "sorbate":
        raise ValidationError(
            "a sorbate-stabilised cider cannot bottle-condition;"
            " the yeast that would make the gas is the yeast the"
            " stabiliser stopped -- force-carbonate instead"
        )
    priming_g = 0
    if method == "bottle-conditioned":
        extra_x10 = max(vol_x10 - RESIDUAL_CO2_X10, 0)
        priming_g = (
            extra_x10
            * PRIMING_SUGAR_G_L_PER_VOL
            * accounted_volume_ml(row)
            // (10 * 1000)
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE cider_lots SET carbonated_on = ?,"
            " carbonate_method = ?, carbonate_vol_x10 = ?,"
            " priming_sugar_g = ? WHERE id = ?",
            (carbonated_on.isoformat(), method, vol_x10, priming_g, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.carbonate",
            "cider_lots",
            int(row["id"]),
            code=row["code"],
            method=method,
            volumes=format_scaled(vol_x10, 10),
            priming_sugar_g=priming_g,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), carbonated_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "ageing":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; only an ageing lot" " can finish"
        )
    finished_on = on_date(args)
    override = optional_text(args.override)
    style = str(row["style"])
    days = (finished_on - parse_date(str(row["pressed_on"]))).days
    minimum = MIN_KEEVED_DAYS if row["keeved_on"] else MIN_TOTAL_DAYS
    if days < minimum and not override:
        raise ValidationError(
            f"{days} days from pressing is young cider; it needs"
            f" {minimum} days -- record an --override"
        )
    if str(row["carbonation"]) != "still" and not row["carbonated_on"] and not override:
        raise ValidationError(
            f"lot {row['code']} was declared {row['carbonation']} but"
            " never carbonated -- record an --override"
        )
    alcohol = parse_scaled(
        args.alcohol_pct, "alcohol-pct", 100, minimum=1, maximum=1500
    )
    predicted = predicted_alcohol(row)
    if abs(alcohol - predicted) > ALCOHOL_TOLERANCE_CENTI and not override:
        raise ValidationError(
            f"alcohol {format_scaled(alcohol, 100)}% is more than"
            f" {format_scaled(ALCOHOL_TOLERANCE_CENTI, 100)} points"
            f" from the {format_scaled(predicted, 100)}% the juice"
            " predicts -- record an --override"
        )
    sugar = parse_scaled(args.sugar_g_l, "sugar-g-l", 10, maximum=1000)
    low, high = SUGAR_X10[style]
    if not low <= sugar <= high and not override:
        raise ValidationError(
            f"sugar {format_scaled(sugar, 10)} g/L is outside the"
            f" {style} band {format_scaled(low, 10)}-"
            f"{format_scaled(high, 10)} g/L without an --override"
        )
    ta = parse_scaled(args.ta_g_l, "ta-g-l", 10, minimum=1, maximum=200)
    if ta < TA_FLOOR_X10 and not override:
        raise ValidationError(
            f"acidity {format_scaled(ta, 10)} g/L is under the"
            f" {format_scaled(TA_FLOOR_X10, 10)} g/L floor; the"
            " cider will taste flabby -- record an --override"
        )
    va = parse_scaled(args.va_g_l, "va-g-l", 100, maximum=500)
    if va > VA_CEILING_CENTI and not override:
        raise ValidationError(
            f"volatile acidity {format_scaled(va, 100)} g/L is past"
            f" the {format_scaled(VA_CEILING_CENTI, 100)} g/L ceiling"
            " -- record an --override"
        )
    final_ml = parse_scaled(args.final_volume_l, "final-volume-l", 1000, minimum=1)
    accounted_ml = accounted_volume_ml(row)
    if final_ml > accounted_ml:
        raise ValidationError(
            "final volume exceeds the accounted volume; cider only"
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
            "UPDATE cider_lots SET status = 'finished',"
            " finished_on = ?, final_volume_ml = ?,"
            " final_alcohol_centi = ?, final_sugar_x10 = ?,"
            " final_ta_x10 = ?, final_va_centi_g_l = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                finished_on.isoformat(),
                final_ml,
                alcohol,
                sugar,
                ta,
                va,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.finish",
            "cider_lots",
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
            "UPDATE cider_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "cider_lots",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"lot": lot_view(store, get_lot(store, args.code))}


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM cider_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND l.status = ?"
        params.append(require_choice(args.status, "status", LOT_STATUSES))
    if args.style:
        sql += " AND l.style = ?"
        params.append(require_choice(args.style, "style", STYLES))
    if args.fruit:
        sql += " AND l.fruit = ?"
        params.append(require_choice(args.fruit, "fruit", FRUITS))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY l.pressed_on DESC, l.id DESC", tuple(params))
    return {"lots": [lot_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "fruits": list(FRUITS),
        "fruit_classes": {
            name: {
                "tannin_g_l": [format_scaled(v, 100) for v in bands[0]],
                "ta_g_l": [format_scaled(v, 10) for v in bands[1]],
            }
            for name, bands in FRUIT_CLASSES.items()
        },
        "styles": {
            style: {"sugar_g_l": [format_scaled(v, 10) for v in SUGAR_X10[style]]}
            for style in STYLES
        },
        "carbonations": {
            name: {"co2_volumes": [format_scaled(v, 10) for v in CO2_VOL_X10[name]]}
            for name in CARBONATIONS
        },
        "potential_alcohol_pct": [format_scaled(v, 100) for v in POTENTIAL_CENTI],
        "chaptalise_cap_pct": format_scaled(CHAPTALISE_CAP_CENTI, 100),
        "stabilisers": list(STABILISERS),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM cider_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id"
        " ORDER BY l.pressed_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        "fermenting": sum(1 for v in views if v["status"] == "fermenting"),
        "ageing": sum(1 for v in views if v["status"] == "ageing"),
        "finished": len(finished),
        "keeved": sum(1 for v in views if v["keeved"]),
        "finished_by_style": {
            style: sum(1 for v in finished if v["style"] == style) for style in STYLES
        },
        "finished_by_fruit": {
            fruit: sum(1 for v in finished if v["fruit"] == fruit) for fruit in FRUITS
        },
        "hot": [
            v
            for v in views
            if v["status"] == "fermenting" and int(v["hot_readings"]) > 0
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
        "cider", help="cider and perry: fruit class, keeving, carbonation"
    ).add_subparsers(dest="cider_command", required=True)
    p = top.add_parser("press", help="press juice into a vessel")
    p.add_argument("code")
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--fruit", required=True, choices=FRUITS)
    p.add_argument("--fruit-class", required=True, choices=tuple(FRUIT_CLASSES))
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--carbonation", required=True, choices=CARBONATIONS)
    p.add_argument("--juice-volume-l", required=True)
    p.add_argument("--brix", required=True)
    p.add_argument("--ph", required=True)
    p.add_argument("--ta-g-l", required=True)
    p.add_argument("--tannin-g-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="pressed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=press)
    p = top.add_parser("keeve", help="keeve the juice to retain sugar")
    p.add_argument("code")
    p.add_argument("--cacl2-g", required=True)
    p.add_argument("--pme-ml", required=True)
    p.add_argument("--residual-sugar-g-l", required=True)
    p.add_argument("--on", help="keeved YYYY-MM-DD")
    p.set_defaults(handler=keeve)
    p = top.add_parser("chaptalise", help="add sugar within the cap")
    p.add_argument("code")
    p.add_argument("--sugar-kg", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="chaptalised YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=chaptalise)
    p = top.add_parser("read", help="record a ferment reading")
    p.add_argument("code")
    p.add_argument("--brix")
    p.add_argument("--temperature-c")
    p.add_argument("--ph")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("rack", help="rack to ageing when the ferment is done")
    p.add_argument("code")
    p.add_argument("--brix", required=True, help="final Brix at racking")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="racked YYYY-MM-DD")
    p.set_defaults(handler=rack)
    p = top.add_parser("mlf", help="record malolactic conversion")
    p.add_argument("code")
    p.add_argument("--malic-before-g-l", required=True)
    p.add_argument("--malic-after-g-l", required=True)
    p.add_argument("--ph-before", required=True)
    p.add_argument("--ph-after", required=True)
    p.add_argument("--on", help="converted YYYY-MM-DD")
    p.set_defaults(handler=mlf)
    p = top.add_parser("backsweeten", help="backsweeten a stabilised cider, once")
    p.add_argument("code")
    p.add_argument("--concentrate-kg", required=True)
    p.add_argument("--current-volume-l", required=True)
    p.add_argument("--stabiliser", required=True, choices=STABILISERS)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="backsweetened YYYY-MM-DD")
    p.set_defaults(handler=backsweeten)
    p = top.add_parser("carbonate", help="carbonate to the declared class")
    p.add_argument("code")
    p.add_argument("--method", required=True, choices=CARBONATE_METHODS)
    p.add_argument("--volumes", required=True, help="target CO2 volumes")
    p.add_argument("--on", help="carbonated YYYY-MM-DD")
    p.set_defaults(handler=carbonate)
    p = top.add_parser("finish", help="finish after ageing")
    p.add_argument("code")
    p.add_argument("--alcohol-pct", required=True)
    p.add_argument("--sugar-g-l", required=True)
    p.add_argument("--ta-g-l", required=True)
    p.add_argument("--va-g-l", required=True)
    p.add_argument("--final-volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list cider lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--style", choices=STYLES)
    p.add_argument("--fruit", choices=FRUITS)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="fruit classes, styles and carbonation")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="cider across styles and fruit")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
