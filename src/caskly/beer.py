"""Beer: an estate brewery beside the winery, run on arithmetic.

The grist is a bill, not a heap: base malt carries the enzymes,
specialty malt and adjuncts have ceilings, a wheat beer is built
on wheat, and strike-water ratio plus mash temperature decide
how fermentable the wort can be -- a hot mash leaves dextrins
yeast cannot eat, so the expected attenuation band moves with
the rest. Bitterness is computed, not tasted into existence:
each kettle addition contributes IBU from weight, alpha-acid
percentage and a boil-time utilisation table. Original gravity
must agree with the malt extract and efficiency predicting it;
a hydrometer far from that prediction is a measurement error.
Pitching is a rate (cells per mL per degree Plato, roughly
double for a lager), readings track gravity drop and
attenuation, and a lager owes a warm diacetyl rest.
Carbonation is arithmetic both ways: priming sugar ferments to
a predictable CO2 volume over what the beer already holds,
force carbonation follows pressure and temperature, and the
package safety cap is never waivable. Finishing derives ABV
from the gravity drop and the label must match it. Overrides
exist only for style-band deviations, recorded with a reason,
never for arithmetic or label honesty.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any, NoReturn

from caskly.cellar import get_vessel
from caskly.common import entity_auditor, insert_row, on_date, resolve_ref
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

LOT_STATUSES = ("brewing", "fermenting", "conditioning", "finished", "discarded")
# Style contract, flat: OG milli, IBU, ABV centi, CO2 volumes x10 and
# attenuation pct bands (low, high each), then yeast types and
# clarities as comma lists.
STYLES: dict[str, tuple[Any, ...]] = {
    "pilsner": (1044, 1056, 25, 45, 440, 560, 24, 28, 75, 85, "lager", "bright"),
    "pale-ale": (1045, 1060, 30, 50, 450, 620, 23, 28, 72, 82, "ale", "bright,hazy"),
    "stout": (
        1040,
        1075,
        25,
        60,
        400,
        800,
        18,
        26,
        68,
        80,
        "ale",
        "bright,hazy,cloudy",
    ),
    "wheat": (1044, 1052, 8, 20, 430, 560, 25, 32, 72, 84, "wheat,ale", "hazy,cloudy"),
    "sour": (
        1036,
        1060,
        3,
        15,
        350,
        600,
        24,
        30,
        78,
        92,
        "sour-blend,ale",
        "bright,hazy,cloudy",
    ),
}
# Yeast contract, flat: pitch-rate band (million cells/mL/degP x100),
# fermentation temperature C x10 band, minimum ferment days.
YEASTS = {
    "ale": (50, 100, 160, 240, 5),
    "lager": (100, 200, 80, 140, 14),
    "wheat": (40, 80, 160, 240, 5),
    "sour-blend": (50, 150, 180, 280, 21),
}
CLARITIES = ("bright", "hazy", "cloudy")
PACKAGES = ("keg", "bottle", "can", "cask")
PACKAGE_CO2_CAP_X10 = {"keg": 35, "bottle": 30, "can": 32, "cask": 20}
CONDITION_METHODS = ("priming", "force")
CONDITION_MIN_DAYS = {"priming": 10, "force": 2}
BASE_MALT_MIN_PCT, SPECIALTY_MALT_MAX_PCT, ADJUNCT_MAX_PCT = 50, 40, 30
WHEAT_SHARE_PCT, WHEAT_SHARE_OTHER_MAX_PCT = (40, 70), 10
STRIKE_RATIO_X100 = (200, 400)  # litres of strike water per kg of grist
MASH_TEMP_C_X10, MASH_PH_X100, MASH_MINUTES = (620, 720), (520, 560), (30, 120)
CONVERSION_MIN_PCT, EVAPORATION_PCT_HOUR_X10 = 95, (40, 150)
EXTRACT_POINT_L_PER_KG = 308  # gravity point-litres at full extraction
EFFICIENCY_PCT, OG_TOLERANCE_POINTS_X10 = (55, 90), 60
# Kettle utilisation percent by boil minutes, flat pairs, linear between.
UTILISATION_PCT = (0, 2, 5, 5, 10, 8, 15, 11, 20, 13, 30, 16, 45, 19, 60, 21, 90, 23)
ALPHA_ACID_PCT_X10, DRY_HOP_MAX_G_L_X10 = (10, 200), 150
DIACETYL_REST_C_X10 = (150, 200)
# Priming: residual CO2 volumes x100 at 0 C falling per degree; each
# g/L of sugar ferments to 0.25 volumes. Force: solubility is CO2
# volumes x100 held at one atmosphere, by beer temperature C, flat pairs.
RESIDUAL_CO2_X100_AT_0C, RESIDUAL_CO2_X100_PER_C = 150, 3
PRIMING_CO2_X100_PER_G_L, ATMOSPHERE_KPA = 25, 101
CO2_SOLUBILITY_X100 = (
    0,
    160,
    2,
    148,
    4,
    137,
    6,
    127,
    8,
    118,
    10,
    110,
    12,
    102,
    15,
    93,
    20,
    82,
)
CO2_TOLERANCE_X100, LABEL_ABV_TOLERANCE_CENTI = 20, 30
FG_READING_TOLERANCE_POINTS, FINISH_YIELD_PCT = 2, (70, 100)
SOUR_FINAL_PH_X100_MAX = 390
VESSEL_KINDS = ("tank", "barrel", "cask")
_audit = entity_auditor("beer")
# Stored column : view label : scale, for lot_view.
_VIEW_FIELDS = (
    "batch_volume_ml:batch_volume_l:1000 base_malt_kg_x10:base_malt_kg:10"
    " specialty_malt_kg_x10:specialty_malt_kg:10 adjunct_kg_x10:adjunct_kg:10"
    " strike_water_ml:strike_water_l:1000 mash_temp_c_x10:mash_temp_c:10"
    " mash_ph_x100:mash_ph:100 pre_boil_ml:pre_boil_l:1000"
    " post_boil_ml:post_boil_l:1000 og_milli:original_gravity:1000"
    " pitch_temp_c_x10:pitch_temp_c:10 target_co2_x10:target_co2_volumes:10"
    " predicted_co2_x10:predicted_co2_volumes:10"
    " priming_sugar_g_l_x10:priming_sugar_g_l:10"
    " condition_temp_c_x10:condition_temp_c:10 fg_milli:final_gravity:1000"
    " final_volume_ml:final_volume_l:1000 label_abv_centi:label_abv_pct:100"
    " final_ph_x100:final_ph:100"
)


def _bad(message: str) -> NoReturn:
    raise ValidationError(message)


def _scaled(
    value: str, field: str, scale: int, lo: int | None = None, hi: int | None = None
) -> int:
    return parse_scaled(value, field, scale, minimum=lo, maximum=hi)


def _band(value: int, low: int, high: int, what: str, override: str = "") -> None:
    """A style/process band: crossing it needs a recorded reason."""
    if not low <= value <= high and not override:
        _bad(f"{what} -- record an --override")


def _interpolate(table: tuple[int, ...], at: int) -> int:
    """Linear interpolation over a flat (x, y, x, y, ...) table."""
    if at >= table[-2]:
        return table[-1]
    for i in range(0, len(table) - 2, 2):
        lo_x, lo_y, hi_x, hi_y = table[i : i + 4]
        if lo_x <= at <= hi_x:
            return lo_y + (hi_y - lo_y) * (at - lo_x) // (hi_x - lo_x)
    return table[1]  # pragma: no cover - tables start at zero


def utilisation_pct(boil_minutes: int) -> int:
    return _interpolate(UTILISATION_PCT, boil_minutes)


def ibu_x10(grams: int, alpha_pct_x10: int, boil_minutes: int, ml: int) -> int:
    """IBU x10 of one addition: mg alpha acid x utilisation / litres."""
    return grams * alpha_pct_x10 * utilisation_pct(boil_minutes) * 100 // ml


def predicted_og_points_x10(grist_kg_x10: int, eff_pct: int, ml: int) -> int:
    return grist_kg_x10 * EXTRACT_POINT_L_PER_KG * 10 * eff_pct // ml


def pitch_rate_x100(cells_billion: int, ml: int, og_milli: int) -> int:
    """Million cells per mL per degree Plato, x100 (Plato ~ points/4)."""
    return cells_billion * 400_000 // (ml * (og_milli - 1000))


def attenuation_pct(og_milli: int, gravity_milli: int) -> int:
    return (og_milli - gravity_milli) * 100 // (og_milli - 1000)


def derived_abv_centi(og_milli: int, fg_milli: int) -> int:
    """ABV centi percent from the gravity drop (points x 0.13125)."""
    return ((og_milli - fg_milli) * 13125 + 500) // 1000


def expected_attenuation(row: sqlite3.Row) -> tuple[int, int]:
    """Band the style and mash rest set: cool mash lifts, hot drops."""
    spec = STYLES[str(row["style"])]
    mash = int(row["mash_temp_c_x10"])
    shift = 3 if mash <= 650 else (-6 if mash >= 690 else 0)
    return (spec[8] + shift, min(spec[9] + shift, 95))


def priming_co2_x100(sugar_g_l_x10: int, beer_temp_c_x10: int) -> int:
    residual = RESIDUAL_CO2_X100_AT_0C - RESIDUAL_CO2_X100_PER_C * (
        beer_temp_c_x10 // 10
    )
    return residual + sugar_g_l_x10 * PRIMING_CO2_X100_PER_G_L // 10


def force_co2_x100(pressure_kpa: int, beer_temp_c_x10: int) -> int:
    solubility = _interpolate(CO2_SOLUBILITY_X100, beer_temp_c_x10 // 10)
    return (pressure_kpa + ATMOSPHERE_KPA) * solubility // ATMOSPHERE_KPA


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM beer_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "beer lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM beer_events WHERE lot_id = ?" " ORDER BY event_on, id", (lot_id,)
    )


def _grist_kg_x10(row: sqlite3.Row) -> int:
    return (
        int(row["base_malt_kg_x10"])
        + int(row["specialty_malt_kg_x10"])
        + int(row["adjunct_kg_x10"])
    )


def _override(row: sqlite3.Row, override: str) -> str | None:
    return override or (str(row["override_reason"]) if row["override_reason"] else None)


def _require_status(row: sqlite3.Row, statuses: tuple[str, ...], what: str) -> None:
    if row["status"] not in statuses:
        raise TransitionError(f"lot {row['code']} is {row['status']}; {what}")


def _not_before(day: date, floor: str | None, what: str) -> None:
    if floor and day < parse_date(floor):
        _bad(what)


def _add_event(
    store: Store, row: sqlite3.Row, on: date, kind: str, **columns: Any
) -> None:
    try:
        insert_row(
            store,
            "beer_events",
            lot_id=int(row["id"]),
            event_on=on.isoformat(),
            kind=kind,
            created_at=now_iso(),
            **columns,
        )
    except sqlite3.IntegrityError as exc:
        raise conflict_or_validation(
            exc, f"lot {row['code']} already has a {kind} on {on}"
        ) from exc


def _log(
    store: Store,
    args: argparse.Namespace,
    row: sqlite3.Row,
    action: str,
    **details: Any,
) -> None:
    _audit(
        store,
        args.actor,
        action,
        "beer_lots",
        int(row["id"]),
        code=row["code"],
        **details,
    )


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    readings = [e for e in events if e["kind"] == "reading"]
    kettle = [e for e in events if e["kind"] == "hop"]
    dry = [e for e in events if e["kind"] == "dry-hop"]
    pitched = parse_date(str(row["pitched_on"])) if row["pitched_on"] else None
    conditioned = (
        parse_date(str(row["conditioned_on"])) if row["conditioned_on"] else None
    )
    finished = parse_date(str(row["finished_on"])) if row["finished_on"] else None
    wort_ml = int(row["post_boil_ml"] or row["batch_volume_ml"])
    og = int(row["og_milli"]) if row["og_milli"] else None
    latest = int(readings[-1]["gravity_milli"]) if readings else None
    yeast = YEASTS[str(row["yeast_type"])] if row["yeast_type"] else None
    mash = int(row["mash_temp_c_x10"])
    return {
        "grist_kg": format_scaled(_grist_kg_x10(row), 10),
        "strike_ratio_l_kg": format_scaled(
            int(row["strike_water_ml"]) // _grist_kg_x10(row), 100
        ),
        "fermentability": "high"
        if mash <= 650
        else ("low" if mash >= 690 else "medium"),
        "expected_attenuation_pct": list(expected_attenuation(row)),
        "kettle_hop_additions": len(kettle),
        "predicted_ibu": format_scaled(sum(int(e["ibu_x10"] or 0) for e in kettle), 10),
        "dry_hop_g_l": format_scaled(
            sum(int(e["grams"] or 0) for e in dry) * 10000 // wort_ml, 10
        ),
        "diacetyl_rest_done": any(e["kind"] == "rest" for e in events),
        "readings": len(readings),
        "latest_gravity": (None if latest is None else format_scaled(latest, 1000)),
        "attenuation_pct": (
            None if og is None or latest is None else attenuation_pct(og, latest)
        ),
        "predicted_abv_pct": (
            None
            if og is None or latest is None
            else format_scaled(derived_abv_centi(og, latest), 100)
        ),
        "hot_readings": (
            0
            if yeast is None
            else sum(1 for e in readings if int(e["temperature_c_x10"]) > yeast[3])
        ),
        "days_fermenting": (
            max(((conditioned or today) - pitched).days, 0) if pitched else 0
        ),
        "days_conditioning": (
            max(((finished or today) - conditioned).days, 0) if conditioned else 0
        ),
        "events": len(events),
    }


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("vessel_capacity_ml", None)
    for spec in _VIEW_FIELDS.split():
        field, label, scale = spec.split(":")
        value = data.pop(field)
        data[label] = None if value is None else format_scaled(int(value), int(scale))
    data["derived_abv_pct"] = (
        format_scaled(
            derived_abv_centi(int(row["og_milli"]), int(row["fg_milli"])), 100
        )
        if row["og_milli"] and row["fg_milli"]
        else None
    )
    data.update(lot_state(store, row, as_of))
    return data


def _view(store: Store, code: str, on: date) -> dict[str, Any]:
    return {"lot": lot_view(store, get_lot(store, code), on)}


def start(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    vessel = get_vessel(store, args.vessel)
    if vessel["kind"] not in VESSEL_KINDS:
        _bad(
            f"vessel {vessel['code']} is a {vessel['kind']}; beer ferments"
            " in tank, barrel or cask"
        )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']};"
            " it cannot hold a fermenting lot"
        )
    style = require_choice(args.style, "style", tuple(STYLES))
    batch_ml = _scaled(args.batch_volume_l, "batch-volume-l", 1000, 1)
    if batch_ml > int(vessel["capacity_ml"]):
        _bad(
            f"batch {format_scaled(batch_ml, 1000)} L does not fit"
            f" vessel {vessel['code']}"
        )
    base = _scaled(args.base_malt_kg, "base-malt-kg", 10, 1)
    specialty = _scaled(args.specialty_malt_kg, "specialty-malt-kg", 10, 0)
    adjunct = _scaled(args.adjunct_kg, "adjunct-kg", 10, 0)
    grist = base + specialty + adjunct
    for share, limit, what in (
        (base * 100 // grist, BASE_MALT_MIN_PCT, "base malt under"),
        (specialty * 100 // grist, SPECIALTY_MALT_MAX_PCT, "specialty past"),
        (adjunct * 100 // grist, ADJUNCT_MAX_PCT, "adjuncts past"),
    ):
        if (what.endswith("under") and share < limit) or (
            what.endswith("past") and share > limit
        ):
            _bad(f"{what} {share}% of the grist against its {limit}% limit")
    wheat_pct = _scaled(args.wheat_pct, "wheat-pct", 1, 0, 100)
    if style == "wheat" and not WHEAT_SHARE_PCT[0] <= wheat_pct <= WHEAT_SHARE_PCT[1]:
        _bad(
            f"wheat is {wheat_pct}% of the grist; a wheat beer is built on"
            f" {WHEAT_SHARE_PCT[0]}-{WHEAT_SHARE_PCT[1]}% wheat malt"
        )
    if style != "wheat" and wheat_pct > WHEAT_SHARE_OTHER_MAX_PCT:
        _bad(
            f"wheat is {wheat_pct}% of the grist, past the"
            f" {WHEAT_SHARE_OTHER_MAX_PCT}% a {style} seasons with"
        )
    strike_ml = _scaled(args.strike_water_l, "strike-water-l", 1000, 1)
    ratio_x100 = strike_ml // grist
    if not STRIKE_RATIO_X100[0] <= ratio_x100 <= STRIKE_RATIO_X100[1]:
        _bad(
            f"strike water {format_scaled(ratio_x100, 100)} L/kg is outside"
            f" the {format_scaled(STRIKE_RATIO_X100[0], 100)}-"
            f"{format_scaled(STRIKE_RATIO_X100[1], 100)} mash band"
        )
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO beer_lots (code, vessel_id, style,"
                " batch_volume_ml, base_malt_kg_x10, specialty_malt_kg_x10,"
                " adjunct_kg_x10, wheat_pct, strike_water_ml, mash_temp_c_x10,"
                " mash_minutes, mash_ph_x100, started_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(vessel["id"]),
                    style,
                    batch_ml,
                    base,
                    specialty,
                    adjunct,
                    wheat_pct,
                    strike_ml,
                    _scaled(args.mash_temp_c, "mash-temp-c", 10, *MASH_TEMP_C_X10),
                    _scaled(args.mash_minutes, "mash-minutes", 1, *MASH_MINUTES),
                    None
                    if args.mash_ph is None
                    else _scaled(args.mash_ph, "mash-ph", 100, *MASH_PH_X100),
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"beer lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "beer_lots",
            int(cur.lastrowid or 0),
            code=code,
            vessel=vessel["code"],
            style=style,
            grist_kg=format_scaled(grist, 10),
        )
    return _view(store, code, started_on)


def hop(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _require_status(row, ("brewing",), "kettle hops belong to the boil")
    if row["boiled_on"]:
        raise TransitionError(f"lot {row['code']} is boiled; hop bill closed")
    event_on = on_date(args)
    _not_before(event_on, row["started_on"], "a hop cannot predate the mash")
    variety = require_text(args.variety, "variety")
    grams = _scaled(args.grams, "grams", 1, 1)
    alpha = _scaled(args.alpha_acid_pct, "alpha-acid-pct", 10, *ALPHA_ACID_PCT_X10)
    boil_minutes = _scaled(args.boil_minutes, "boil-minutes", 1, 0, 120)
    contribution = ibu_x10(grams, alpha, boil_minutes, int(row["batch_volume_ml"]))
    with store.write(args.actor):
        _add_event(
            store,
            row,
            event_on,
            "hop",
            variety=variety,
            grams=grams,
            alpha_acid_pct_x10=alpha,
            boil_minutes=boil_minutes,
            ibu_x10=contribution,
            notes=optional_text(args.notes),
        )
        _log(
            store,
            args,
            row,
            "lot.hop",
            variety=variety,
            ibu=format_scaled(contribution, 10),
        )
    return _view(store, args.code, event_on)


def boil(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _require_status(row, ("brewing",), "the boil precedes pitching")
    if row["boiled_on"]:
        raise TransitionError(f"lot {row['code']} was already boiled")
    boiled_on, override = on_date(args), optional_text(args.override)
    _not_before(boiled_on, row["started_on"], "the boil cannot predate the mash")
    conversion = _scaled(args.conversion_pct, "conversion-pct", 1, 0, 100)
    if conversion < CONVERSION_MIN_PCT:
        _bad(
            f"conversion {conversion}% is under the {CONVERSION_MIN_PCT}%"
            " before the boil; unconverted starch hazes the beer"
        )
    boil_minutes = _scaled(args.boil_minutes, "boil-minutes", 1, 15, 240)
    pre_ml = _scaled(args.pre_boil_volume_l, "pre-boil-volume-l", 1000, 1)
    post_ml = _scaled(args.post_boil_volume_l, "post-boil-volume-l", 1000, 1)
    if post_ml >= pre_ml:
        _bad("post-boil must sit under pre-boil; a boil evaporates")
    if post_ml > int(row["vessel_capacity_ml"]):
        _bad(
            f"post-boil {format_scaled(post_ml, 1000)} L does not fit"
            f" vessel {row['vessel_code']}"
        )
    evaporation_x10 = (pre_ml - post_ml) * 1000 * 60 // (pre_ml * boil_minutes)
    if (
        not EVAPORATION_PCT_HOUR_X10[0]
        <= evaporation_x10
        <= (EVAPORATION_PCT_HOUR_X10[1])
    ):
        _bad(
            f"evaporation {format_scaled(evaporation_x10, 10)}%/hour is"
            " outside the kettle band; check the volume readings"
        )
    efficiency = _scaled(args.efficiency_pct, "efficiency-pct", 1, *EFFICIENCY_PCT)
    og = _scaled(args.original_gravity, "original-gravity", 1000, 1001, 1120)
    predicted_x10 = predicted_og_points_x10(_grist_kg_x10(row), efficiency, post_ml)
    if abs((og - 1000) * 10 - predicted_x10) > OG_TOLERANCE_POINTS_X10:
        _bad(
            f"original gravity {format_scaled(og, 1000)} is {og - 1000}"
            f" points against the {format_scaled(predicted_x10, 10)} the"
            " malt predicts; a measurement error no override waives"
        )
    style, spec = str(row["style"]), STYLES[str(row["style"])]
    _band(
        og,
        spec[0],
        spec[1],
        f"original gravity {format_scaled(og, 1000)} is outside the"
        f" {style} band {format_scaled(spec[0], 1000)}-"
        f"{format_scaled(spec[1], 1000)}",
        override,
    )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE beer_lots SET boiled_on = ?, boil_minutes = ?,"
            " pre_boil_ml = ?, post_boil_ml = ?, conversion_pct = ?,"
            " efficiency_pct = ?, og_milli = ?, override_reason = ? WHERE id = ?",
            (
                boiled_on.isoformat(),
                boil_minutes,
                pre_ml,
                post_ml,
                conversion,
                efficiency,
                og,
                _override(row, override),
                int(row["id"]),
            ),
        )
        _log(
            store,
            args,
            row,
            "lot.boil",
            original_gravity=format_scaled(og, 1000),
            predicted_points=format_scaled(predicted_x10, 10),
            override=override or None,
        )
    return _view(store, args.code, boiled_on)


def pitch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _require_status(row, ("brewing",), "yeast pitches into boiled wort")
    if not row["boiled_on"]:
        raise TransitionError(f"lot {row['code']} is not boiled yet")
    pitched_on, override = on_date(args), optional_text(args.override)
    _not_before(pitched_on, row["boiled_on"], "pitching cannot predate the boil")
    if not any(e["kind"] == "hop" for e in _events(store, int(row["id"]))):
        _bad("no kettle hop addition recorded; unhopped wort is not beer")
    yeast_name = require_text(args.yeast, "yeast")
    yeast_type = require_choice(args.yeast_type, "yeast-type", tuple(YEASTS))
    style, spec = str(row["style"]), STYLES[str(row["style"])]
    if yeast_type not in spec[10].split(",") and not override:
        _bad(
            f"a {style} ferments with {spec[10]} yeast, not {yeast_type}"
            " -- record an --override"
        )
    cells = _scaled(args.cells_billion, "cells-billion", 1, 1)
    rate_x100 = pitch_rate_x100(cells, int(row["post_boil_ml"]), int(row["og_milli"]))
    yeast = YEASTS[yeast_type]
    _band(
        rate_x100,
        yeast[0],
        yeast[1],
        f"pitch rate {format_scaled(rate_x100, 100)} million cells/mL/degP"
        f" is outside the {yeast_type} band {format_scaled(yeast[0], 100)}-"
        f"{format_scaled(yeast[1], 100)}",
        override,
    )
    pitch_temp = _scaled(args.temperature_c, "temperature-c", 10, None, 400)
    _band(
        pitch_temp,
        yeast[2],
        yeast[3],
        f"pitching at {format_scaled(pitch_temp, 10)} C is outside the"
        f" {yeast_type} band {format_scaled(yeast[2], 10)}-"
        f"{format_scaled(yeast[3], 10)} C",
        override,
    )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE beer_lots SET status = 'fermenting', pitched_on = ?,"
            " yeast_name = ?, yeast_type = ?, pitch_cells_billion = ?,"
            " pitch_temp_c_x10 = ?, override_reason = ? WHERE id = ?",
            (
                pitched_on.isoformat(),
                yeast_name,
                yeast_type,
                cells,
                pitch_temp,
                _override(row, override),
                int(row["id"]),
            ),
        )
        _log(
            store,
            args,
            row,
            "lot.pitch",
            yeast=yeast_name,
            pitch_rate=format_scaled(rate_x100, 100),
            override=override or None,
        )
    return _view(store, args.code, pitched_on)


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _require_status(
        row,
        ("fermenting", "conditioning"),
        "readings belong to fermenting or conditioning beer",
    )
    event_on = on_date(args)
    _not_before(event_on, row["pitched_on"], "a reading cannot predate pitching")
    gravity = _scaled(args.gravity, "gravity", 1000, 990, 1120)
    if gravity > int(row["og_milli"]):
        _bad(
            f"gravity {format_scaled(gravity, 1000)} sits above the original"
            f" {format_scaled(int(row['og_milli']), 1000)}"
        )
    readings = [e for e in _events(store, int(row["id"])) if e["kind"] == "reading"]
    if readings and gravity > int(readings[-1]["gravity_milli"]) + (
        FG_READING_TOLERANCE_POINTS
    ):
        _bad(
            "gravity rose past the last reading; yeast does not put sugar"
            " back -- check the hydrometer"
        )
    with store.write(args.actor):
        _add_event(
            store,
            row,
            event_on,
            "reading",
            gravity_milli=gravity,
            temperature_c_x10=_scaled(
                args.temperature_c, "temperature-c", 10, None, 400
            ),
            ph_x100=(
                None if args.ph is None else _scaled(args.ph, "ph", 100, 200, 700)
            ),
            notes=optional_text(args.notes),
        )
        _log(
            store,
            args,
            row,
            "lot.read",
        )
    return _view(store, args.code, event_on)


def rest(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _require_status(
        row, ("fermenting",), "a diacetyl rest belongs to active fermentation"
    )
    if row["yeast_type"] != "lager":
        _bad("only a lager owes a diacetyl rest; ale cleans up warm")
    event_on = on_date(args)
    _not_before(event_on, row["pitched_on"], "a rest cannot predate pitching")
    temperature = _scaled(args.temperature_c, "temperature-c", 10, *DIACETYL_REST_C_X10)
    readings = [e for e in _events(store, int(row["id"])) if e["kind"] == "reading"]
    if (
        not readings
        or attenuation_pct(int(row["og_milli"]), int(readings[-1]["gravity_milli"]))
        < 50
    ):
        _bad(
            "attenuation is still under 50%; the yeast are not done making"
            " diacetyl, let alone cleaning it up"
        )
    with store.write(args.actor):
        _add_event(
            store,
            row,
            event_on,
            "rest",
            temperature_c_x10=temperature,
            notes=optional_text(args.notes),
        )
        _log(
            store,
            args,
            row,
            "lot.rest",
        )
    return _view(store, args.code, event_on)


def dry_hop(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _require_status(
        row,
        ("fermenting", "conditioning"),
        "dry hops go into fermenting or conditioning beer",
    )
    event_on = on_date(args)
    _not_before(event_on, row["pitched_on"], "dry hopping cannot predate pitching")
    variety = require_text(args.variety, "variety")
    grams = _scaled(args.grams, "grams", 1, 1)
    total = grams + sum(
        int(e["grams"] or 0)
        for e in _events(store, int(row["id"]))
        if e["kind"] == "dry-hop"
    )
    rate_x10 = total * 10000 // int(row["post_boil_ml"])
    if rate_x10 > DRY_HOP_MAX_G_L_X10:
        _bad(
            f"dry hopping reaches {format_scaled(rate_x10, 10)} g/L, past"
            f" the {format_scaled(DRY_HOP_MAX_G_L_X10, 10)} g/L ceiling"
        )
    with store.write(args.actor):
        _add_event(
            store,
            row,
            event_on,
            "dry-hop",
            variety=variety,
            grams=grams,
            notes=optional_text(args.notes),
        )
        _log(
            store,
            args,
            row,
            "lot.dry-hop",
            variety=variety,
            grams=grams,
        )
    return _view(store, args.code, event_on)


def condition(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _require_status(row, ("fermenting",), "conditioning follows fermentation")
    conditioned_on, override = on_date(args), optional_text(args.override)
    _not_before(
        conditioned_on, row["pitched_on"], "conditioning cannot predate pitching"
    )
    events = _events(store, int(row["id"]))
    readings = [e for e in events if e["kind"] == "reading"]
    if len(readings) < 2:
        _bad("gravity stability needs two readings before packaging")
    last, previous = readings[-1], readings[-2]
    gap = (
        parse_date(str(last["event_on"])) - parse_date(str(previous["event_on"]))
    ).days
    if gap < 2 or int(previous["gravity_milli"]) - int(last["gravity_milli"]) > 1:
        _bad(
            "gravity is not stable: last two readings must sit at least"
            " two days apart within one point, or the package referments"
        )
    attenuation = attenuation_pct(int(row["og_milli"]), int(last["gravity_milli"]))
    low_att, high_att = expected_attenuation(row)
    if attenuation < low_att - 5 and not override:
        _bad(
            f"attenuation {attenuation}% is well under the {low_att}-"
            f"{high_att}% band; stuck or unfinished -- record an --override"
        )
    yeast_type = str(row["yeast_type"])
    ferment_days = (conditioned_on - parse_date(str(row["pitched_on"]))).days
    if ferment_days < YEASTS[yeast_type][4] and not override:
        _bad(
            f"{ferment_days} days is short for a {yeast_type}; it needs"
            f" {YEASTS[yeast_type][4]} -- record an --override"
        )
    if (
        yeast_type == "lager"
        and not override
        and not any(e["kind"] == "rest" for e in events)
    ):
        _bad(
            "no diacetyl rest recorded; a lager conditioned cold keeps its"
            " butter -- rest it warm or record an --override"
        )
    method = require_choice(args.method, "method", CONDITION_METHODS)
    package = require_choice(args.package, "package", PACKAGES)
    target_x10 = _scaled(args.target_co2_volumes, "target-co2-volumes", 10, 5, 40)
    cap_x10 = PACKAGE_CO2_CAP_X10[package]
    if target_x10 > cap_x10:
        _bad(
            f"target {format_scaled(target_x10, 10)} volumes is past the"
            f" {format_scaled(cap_x10, 10)}-volume {package} safety cap;"
            " no override waives package safety"
        )
    style, spec = str(row["style"]), STYLES[str(row["style"])]
    _band(
        target_x10,
        spec[6],
        spec[7],
        f"target {format_scaled(target_x10, 10)} volumes is outside the"
        f" {style} band {format_scaled(spec[6], 10)}-"
        f"{format_scaled(spec[7], 10)}",
        override,
    )
    beer_temp = _scaled(args.temperature_c, "temperature-c", 10, 0, 300)
    sugar_x10: int | None = None
    pressure_kpa: int | None = None
    if method == "priming":
        if args.priming_sugar_g_l is None:
            _bad("priming needs --priming-sugar-g-l; the sugar is the gas")
        sugar_x10 = _scaled(args.priming_sugar_g_l, "priming-sugar-g-l", 10, 1, 200)
        predicted_x100 = priming_co2_x100(sugar_x10, beer_temp)
    else:
        if args.pressure_kpa is None:
            _bad("force carbonation needs --pressure-kpa at beer temperature")
        pressure_kpa = _scaled(args.pressure_kpa, "pressure-kpa", 1, 1, 400)
        predicted_x100 = force_co2_x100(pressure_kpa, beer_temp)
    if abs(predicted_x100 - target_x10 * 10) > CO2_TOLERANCE_X100:
        _bad(
            f"the {method} arithmetic predicts"
            f" {format_scaled(predicted_x100, 100)} volumes against the"
            f" {format_scaled(target_x10, 10)} target; carbonation sums"
            " are not waivable"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE beer_lots SET status = 'conditioning', conditioned_on = ?,"
            " condition_method = ?, package = ?, target_co2_x10 = ?,"
            " predicted_co2_x10 = ?, priming_sugar_g_l_x10 = ?,"
            " condition_pressure_kpa = ?, condition_temp_c_x10 = ?,"
            " override_reason = ? WHERE id = ?",
            (
                conditioned_on.isoformat(),
                method,
                package,
                target_x10,
                (predicted_x100 + 5) // 10,
                sugar_x10,
                pressure_kpa,
                beer_temp,
                _override(row, override),
                int(row["id"]),
            ),
        )
        _log(
            store,
            args,
            row,
            "lot.condition",
            method=method,
            package=package,
            predicted_co2=format_scaled(predicted_x100, 100),
            override=override or None,
        )
    return _view(store, args.code, conditioned_on)


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _require_status(row, ("conditioning",), "only conditioning beer finishes")
    finished_on, override = on_date(args), optional_text(args.override)
    _not_before(
        finished_on, row["conditioned_on"], "finishing cannot predate conditioning"
    )
    events = _events(store, int(row["id"]))
    dry = [e for e in events if e["kind"] == "dry-hop"]
    readings = [e for e in events if e["kind"] == "reading"]
    if dry:
        last_dry = parse_date(str(dry[-1]["event_on"]))
        if not any(
            (parse_date(str(e["event_on"])) - last_dry).days >= 2 for e in readings
        ):
            _bad(
                "dry hops restart fermentation (hop creep); a reading at"
                " least two days after the last dry hop must prove it settled"
            )
    conditioning_days = (finished_on - parse_date(str(row["conditioned_on"]))).days
    minimum = CONDITION_MIN_DAYS[str(row["condition_method"])]
    if conditioning_days < minimum and not override:
        _bad(
            f"{conditioning_days} days of {row['condition_method']}"
            f" conditioning is short of {minimum} -- record an --override"
        )
    og = int(row["og_milli"])
    fg = _scaled(args.final_gravity, "final-gravity", 1000, 990, 1120)
    if fg >= og:
        _bad(
            "final gravity must sit under the original; unfermented wort"
            " is not finished beer"
        )
    if readings and abs(fg - int(readings[-1]["gravity_milli"])) > (
        FG_READING_TOLERANCE_POINTS
    ):
        _bad(
            f"final gravity {format_scaled(fg, 1000)} disagrees with the"
            " last reading by more than two points; measure again"
        )
    style, spec = str(row["style"]), STYLES[str(row["style"])]
    attenuation = attenuation_pct(og, fg)
    low_att, high_att = expected_attenuation(row)
    _band(
        attenuation,
        low_att,
        high_att,
        f"attenuation {attenuation}% is outside the {low_att}-{high_att}%"
        f" the {style} and mash set",
        override,
    )
    abv_centi = derived_abv_centi(og, fg)
    _band(
        abv_centi,
        spec[4],
        spec[5],
        f"derived ABV {format_scaled(abv_centi, 100)}% is outside the"
        f" {style} band {format_scaled(spec[4], 100)}-"
        f"{format_scaled(spec[5], 100)}%",
        override,
    )
    label_abv = _scaled(args.label_abv_pct, "label-abv-pct", 100, 0, 2000)
    if abs(label_abv - abv_centi) > LABEL_ABV_TOLERANCE_CENTI:
        _bad(
            f"label ABV {format_scaled(label_abv, 100)}% drifts from the"
            f" {format_scaled(abv_centi, 100)}% the gravity drop derives;"
            " label honesty is not an override"
        )
    ibu_total_x10 = sum(int(e["ibu_x10"] or 0) for e in events if e["kind"] == "hop")
    _band(
        ibu_total_x10,
        spec[2] * 10,
        spec[3] * 10,
        f"predicted IBU {format_scaled(ibu_total_x10, 10)} is outside"
        f" the {style} band {spec[2]}-{spec[3]}",
        override,
    )
    clarity = require_choice(args.clarity, "clarity", CLARITIES)
    if clarity not in spec[11].split(",") and not override:
        _bad(f"a {style} pours {spec[11]}, not {clarity} -- record an --override")
    final_ph = (
        None
        if args.final_ph is None
        else _scaled(args.final_ph, "final-ph", 100, 200, 700)
    )
    if style == "sour":
        if final_ph is None:
            _bad("a sour finishes on its acidity; record --final-ph")
        if final_ph > SOUR_FINAL_PH_X100_MAX and not override:
            _bad(
                f"final pH {format_scaled(final_ph, 100)} is above the"
                f" {format_scaled(SOUR_FINAL_PH_X100_MAX, 100)} a sour"
                " claims -- record an --override"
            )
    final_ml = _scaled(args.final_volume_l, "final-volume-l", 1000, 1)
    yield_pct = final_ml * 100 // int(row["post_boil_ml"])
    if not FINISH_YIELD_PCT[0] <= yield_pct <= FINISH_YIELD_PCT[1]:
        _bad(
            f"final volume is {yield_pct}% of post-boil wort, outside the"
            f" {FINISH_YIELD_PCT[0]}-{FINISH_YIELD_PCT[1]}% losses explain"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE beer_lots SET status = 'finished', finished_on = ?,"
            " fg_milli = ?, final_volume_ml = ?, clarity = ?,"
            " label_abv_centi = ?, final_ph_x100 = ?, override_reason = ?"
            " WHERE id = ?",
            (
                finished_on.isoformat(),
                fg,
                final_ml,
                clarity,
                label_abv,
                final_ph,
                _override(row, override),
                int(row["id"]),
            ),
        )
        _log(
            store,
            args,
            row,
            "lot.finish",
            derived_abv=format_scaled(abv_centi, 100),
            ibu=format_scaled(ibu_total_x10, 10),
            override=override or None,
        )
    return _view(store, args.code, finished_on)


def discard(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _require_status(
        row, ("brewing", "fermenting", "conditioning"), "it cannot be discarded"
    )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE beer_lots SET status = 'discarded', discard_reason = ?"
            " WHERE id = ?",
            (reason, int(row["id"])),
        )
        _log(
            store,
            args,
            row,
            "lot.discard",
            reason=reason,
        )
    return {"lot": lot_view(store, get_lot(store, args.code))}


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM beer_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND l.status = ?"
        params.append(require_choice(args.status, "status", LOT_STATUSES))
    if args.style:
        sql += " AND l.style = ?"
        params.append(require_choice(args.style, "style", tuple(STYLES)))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY l.started_on DESC, l.id DESC", tuple(params))
    return {"lots": [lot_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    def pair(spec: tuple[Any, ...], at: int, scale: int) -> list[str]:
        return [format_scaled(spec[at], scale), format_scaled(spec[at + 1], scale)]

    return {
        "styles": {
            style: {
                "original_gravity": pair(spec, 0, 1000),
                "ibu": [spec[2], spec[3]],
                "abv_pct": pair(spec, 4, 100),
                "co2_volumes": pair(spec, 6, 10),
                "attenuation_pct": [spec[8], spec[9]],
                "yeast": spec[10].split(","),
                "clarity": spec[11].split(","),
            }
            for style, spec in STYLES.items()
        },
        "yeasts": {
            yeast: {
                "pitch_rate_million_ml_plato": pair(spec, 0, 100),
                "temperature_c": pair(spec, 2, 10),
                "minimum_ferment_days": spec[4],
            }
            for yeast, spec in YEASTS.items()
        },
        "packages": {
            package: {"co2_cap_volumes": format_scaled(cap, 10)}
            for package, cap in PACKAGE_CO2_CAP_X10.items()
        },
        "utilisation_pct_by_boil_minutes": {
            str(UTILISATION_PCT[i]): UTILISATION_PCT[i + 1]
            for i in range(0, len(UTILISATION_PCT), 2)
        },
        "strike_ratio_l_kg": [format_scaled(v, 100) for v in STRIKE_RATIO_X100],
        "condition_methods": list(CONDITION_METHODS),
        "clarities": list(CLARITIES),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM beer_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id ORDER BY l.started_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        **{
            status: sum(1 for v in views if v["status"] == status)
            for status in ("brewing", "fermenting", "conditioning")
        },
        "finished": len(finished),
        "finished_by_style": {
            style: sum(1 for v in finished if v["style"] == style) for style in STYLES
        },
        "lagers_awaiting_rest": [
            v["code"]
            for v in views
            if v["status"] == "fermenting"
            and v["yeast_type"] == "lager"
            and not v["diacetyl_rest_done"]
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


# Flag specs for register: "name!" is required, "name=KEY" takes its
# choices from _CHOICES, anything else is an optional value flag.
_CHOICES = {
    "STYLES": tuple(STYLES),
    "YEASTS": tuple(YEASTS),
    "METHODS": CONDITION_METHODS,
    "PACKAGES": PACKAGES,
    "CLARITIES": CLARITIES,
    "STATUSES": LOT_STATUSES,
}
_COMMANDS = (
    (
        "start",
        "declare a lot and mash in",
        start,
        "vessel! style!=STYLES batch-volume-l! base-malt-kg! specialty-malt-kg!"
        " adjunct-kg! wheat-pct! strike-water-l! mash-temp-c! mash-minutes!"
        " mash-ph on notes",
    ),
    (
        "hop",
        "record a kettle hop addition",
        hop,
        "variety! grams! alpha-acid-pct! boil-minutes! on notes",
    ),
    (
        "boil",
        "record the boil and original gravity",
        boil,
        "conversion-pct! boil-minutes! pre-boil-volume-l! post-boil-volume-l!"
        " efficiency-pct! original-gravity! override on",
    ),
    (
        "pitch",
        "pitch yeast into cooled wort",
        pitch,
        "yeast! yeast-type!=YEASTS cells-billion! temperature-c! override on",
    ),
    (
        "read",
        "record a fermentation reading",
        read,
        "gravity! temperature-c! ph on notes",
    ),
    ("rest", "warm diacetyl rest for a lager", rest, "temperature-c! on notes"),
    ("dry-hop", "dry hop fermenting beer", dry_hop, "variety! grams! on notes"),
    (
        "condition",
        "package and carbonate",
        condition,
        "method!=METHODS package!=PACKAGES target-co2-volumes! temperature-c!"
        " priming-sugar-g-l pressure-kpa override on",
    ),
    (
        "finish",
        "finish after conditioning",
        finish,
        "final-gravity! final-volume-l! clarity!=CLARITIES label-abv-pct!"
        " final-ph override on",
    ),
    ("discard", "discard a lot", discard, "reason!"),
    ("list", "list beer lots", list_lots, "status=STATUSES style=STYLES as-of"),
    ("kinds", "styles, yeasts and carbonation caps", kinds, ""),
    ("report", "beer across styles", report, "as-of"),
)


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "beer", help="beer: grist, kettle hops, pitch rate, carbonation"
    ).add_subparsers(dest="beer_command", required=True)
    for name, help_text, handler, flag_specs in _COMMANDS:
        parser = top.add_parser(name, help=help_text)
        if name not in ("list", "kinds", "report"):
            parser.add_argument("code")
        for spec in flag_specs.split():
            required = "!" in spec
            flag, _, choice_key = spec.partition("=")
            flag = flag.rstrip("!")
            parser.add_argument(
                f"--{flag}",
                required=required,
                choices=_CHOICES.get(choice_key) if choice_key else None,
                help="reason for crossing a style band" if flag == "override" else None,
            )
        parser.set_defaults(handler=handler)
