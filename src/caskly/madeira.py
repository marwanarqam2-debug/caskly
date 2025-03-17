"""Madeira: fortified wine cooked by heat, on purpose.

Madeira is the one wine that is deliberately heated and oxidised
until damage becomes character. What can be recorded honestly is
the fortification arithmetic and the calendar of heat:

* A lot ferments from must whose initial sugar is known. Style is
  a residual-sugar contract -- sercial driest, then verdelho,
  boal, malvasia sweetest -- and fortification is the moment the
  contract is kept: grape spirit stops the ferment at the sugar
  the style promised. Fortifying late cannot un-ferment sugar,
  and fortifying early leaves a sweet wine calling itself dry.
* The spirit addition is arithmetic, checked before it is
  accepted: final alcohol is the volume-weighted mean of wine
  and spirit and must land in the fortified band. The declared
  wine alcohol is cross-checked against the sugar that vanished
  -- roughly seventeen grams per litre of sugar make one percent
  of alcohol -- so a lot cannot claim both a sweet residue and a
  strong wine from the same must.
* Then heat, by one of two routes. Estufagem holds the wine in
  the estufa at forty-five to fifty degrees for at least ninety
  days. Canteiro skips the tank and ages in cask in a warm loft,
  slower and dearer. Either way the wine then ages at least two
  years from fortification before it may finish.
* Heat costs volume: the angel's share is larger in a hot loft
  than a cold cellar, and evaporation concentrates what remains,
  so final sugar may sit a little above the fortification
  residue but never below it by much, and final alcohol must
  still match the fortification prediction.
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

LOT_STATUSES = ("fermenting", "fortified", "heating", "ageing", "finished", "discarded")
STYLES = ("sercial", "verdelho", "boal", "malvasia")
ROUTES = ("estufagem", "canteiro")
# Estufa tanks and ageing casks; never a bin or amphora.
VESSEL_KINDS = ("tank", "barrel", "cask")
# Residual sugar band per style, g/L x10.
SUGAR_X10 = {
    "sercial": (300, 650),
    "verdelho": (650, 850),
    "boal": (850, 1100),
    "malvasia": (1100, 1600),
}
# Fortified alcohol band, percent x100.
ALCOHOL_CENTI = (1700, 2200)
# Grape spirit strength band, percent x100.
SPIRIT_CENTI = (7000, 9600)
# Sugar consumed per percent of alcohol made, g/L.
SUGAR_PER_ALCOHOL_G_L = 17
# Declared wine alcohol may drift this far from the sugar account.
WINE_ALCOHOL_TOLERANCE_CENTI = 150
# Fermentation is stopped within this many days of crush.
MAX_FERMENT_DAYS = 30
# Estufagem: temperature band (C x10) and minimum days of heat.
ESTUFA_C_X10 = (450, 500)
MIN_HEATING_DAYS = 90
# Ageing from fortification before finishing, days (two years).
MIN_AGEING_DAYS = 730
# Reading temperature bands by phase, C x10. Canteiro ageing is
# warm-loft heat; estufagem ageing after the tank is cellar heat.
PHASE_C_X10 = {
    "fermenting": (180, 300),
    "heating": ESTUFA_C_X10,
    "ageing-canteiro": (250, 400),
    "ageing-estufagem": (150, 300),
}
# Volatile acidity ceiling at finish, g/L x100.
VA_CEILING_CENTI = 120
# Final alcohol may drift this far from the fortification mean.
ALCOHOL_TOLERANCE_CENTI = 50
# Evaporation allowance: base percent plus per full year aged.
EVAPORATION_BASE_PCT = {"estufagem": 8, "canteiro": 5}
EVAPORATION_PER_YEAR_PCT = 3

_audit = entity_auditor("madeira")


def _required(value: str | None, field: str, scale: int, **kw: int) -> int:
    if value is None:
        raise ValidationError(f"{field} is required")
    return parse_scaled(value, field, scale, **kw)


def predicted_alcohol(row: sqlite3.Row) -> int | None:
    """Volume-weighted alcohol at fortification, centi percent."""
    if row["fortified_volume_ml"] is None:
        return None
    wine = int(row["wine_volume_ml"]) * int(row["wine_alcohol_centi"])
    spirit = int(row["spirit_volume_ml"]) * int(row["spirit_alcohol_centi"])
    return (wine + spirit) // int(row["fortified_volume_ml"])


def evaporation_ceiling_pct(row: sqlite3.Row, finished_on: date) -> int:
    """Angel's-share allowance, percent of the fortified volume."""
    fortified = parse_date(str(row["fortified_on"]))
    years = max((finished_on - fortified).days // 365, 0)
    return EVAPORATION_BASE_PCT[str(row["route"])] + EVAPORATION_PER_YEAR_PCT * years


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM madeira_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "madeira lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM madeira_events WHERE lot_id = ? ORDER BY event_on, id",
        (lot_id,),
    )


def _phase_band(row: sqlite3.Row, phase: str) -> tuple[int, int]:
    if phase == "ageing":
        return PHASE_C_X10[f"ageing-{row['route']}"]
    return PHASE_C_X10[phase]


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    started = parse_date(str(row["started_on"]))
    fortified = parse_date(str(row["fortified_on"])) if row["fortified_on"] else None
    heating = parse_date(str(row["heating_on"])) if row["heating_on"] else None
    ageing = parse_date(str(row["ageing_on"])) if row["ageing_on"] else None
    finished = parse_date(str(row["finished_on"])) if row["finished_on"] else None
    predicted = predicted_alcohol(row)
    temperatures = [
        int(e["temperature_c_x10"])
        for e in events
        if e["temperature_c_x10"] is not None
    ]
    return {
        "days_fermenting": max(((fortified or today) - started).days, 0),
        "days_heating": (max(((ageing or today) - heating).days, 0) if heating else 0),
        "days_since_fortified": (
            max(((finished or today) - fortified).days, 0) if fortified else 0
        ),
        "predicted_alcohol_pct": (
            None if predicted is None else format_scaled(predicted, 100)
        ),
        "latest_temperature_c": (
            format_scaled(temperatures[-1], 10) if temperatures else None
        ),
        "out_of_band_readings": sum(
            1
            for e in events
            if e["temperature_c_x10"] is not None
            and not (
                _phase_band(row, str(e["phase"]))[0]
                <= int(e["temperature_c_x10"])
                <= _phase_band(row, str(e["phase"]))[1]
            )
        ),
        "events": len(events),
    }


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("vessel_capacity_ml", None)
    for field, label, scale in (
        ("must_volume_ml", "must_volume_l", 1000),
        ("initial_sugar_x10", "initial_sugar_g_l", 10),
        ("wine_volume_ml", "wine_volume_l", 1000),
        ("wine_alcohol_centi", "wine_alcohol_pct", 100),
        ("residual_sugar_x10", "residual_sugar_g_l", 10),
        ("spirit_volume_ml", "spirit_volume_l", 1000),
        ("spirit_alcohol_centi", "spirit_alcohol_pct", 100),
        ("fortified_volume_ml", "fortified_volume_l", 1000),
        ("heating_temperature_c_x10", "heating_temperature_c", 10),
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
            f"vessel {vessel['code']} is a {vessel['kind']}; madeira"
            " ferments and ages in tank or cask"
        )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it"
            " cannot hold a fermenting lot"
        )
    style = require_choice(args.style, "style", STYLES)
    route = require_choice(args.route, "route", ROUTES)
    must_ml = parse_scaled(args.must_volume_l, "must-volume-l", 1000, minimum=1)
    if must_ml > int(vessel["capacity_ml"]):
        raise ValidationError(
            f"must {format_scaled(must_ml, 1000)} L does not fit"
            f" vessel {vessel['code']} at"
            f" {format_scaled(int(vessel['capacity_ml']), 1000)} L"
        )
    initial_sugar = _required(
        args.initial_sugar_g_l, "initial-sugar-g-l", 10, minimum=1500, maximum=3200
    )
    # The must must hold enough sugar to leave the style residue
    # and still ferment some alcohol before the spirit arrives.
    if initial_sugar < SUGAR_X10[style][1] + 800:
        raise ValidationError(
            f"must at {format_scaled(initial_sugar, 10)} g/L cannot"
            f" ferment and still leave a {style} residue of"
            f" {format_scaled(SUGAR_X10[style][1], 10)} g/L and ferment"
        )
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO madeira_lots (code, vessel_id, vintage,"
                " style, route, must_volume_ml, initial_sugar_x10,"
                " started_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(vessel["id"]),
                    vintage,
                    style,
                    route,
                    must_ml,
                    initial_sugar,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"madeira lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "madeira_lots",
            int(cur.lastrowid or 0),
            code=code,
            vessel=vessel["code"],
            style=style,
            route=route,
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] not in ("fermenting", "heating", "ageing"):
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; readings belong"
            " to a ferment, a heating tank or an ageing cask"
        )
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the ferment")
    temperature = (
        None
        if args.temperature_c is None
        else parse_scaled(args.temperature_c, "temperature-c", 10, maximum=700)
    )
    sugar = (
        None
        if args.sugar_g_l is None
        else parse_scaled(args.sugar_g_l, "sugar-g-l", 10, maximum=3200)
    )
    va = (
        None
        if args.va_g_l is None
        else parse_scaled(args.va_g_l, "va-g-l", 100, maximum=500)
    )
    if all(v is None for v in (temperature, sugar, va)):
        raise ValidationError("a reading must measure something")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO madeira_events (lot_id, event_on, kind,"
                " phase, temperature_c_x10, sugar_x10, va_centi_g_l,"
                " notes, created_at)"
                " VALUES (?, ?, 'reading', ?, ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    row["status"],
                    temperature,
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
            "madeira_lots",
            int(row["id"]),
            code=row["code"],
            phase=row["status"],
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def fortify(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "fermenting":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; fortification"
            " stops a ferment, once"
        )
    fortified_on = on_date(args)
    override = optional_text(args.override)
    style = str(row["style"])
    days = (fortified_on - parse_date(str(row["started_on"]))).days
    if not 0 <= days <= MAX_FERMENT_DAYS and not override:
        raise ValidationError(
            f"{days} days fermenting is past the fortification"
            f" window of {MAX_FERMENT_DAYS} days; the sugar the"
            " style promised is gone -- record an --override"
        )
    wine_ml = parse_scaled(args.wine_volume_l, "wine-volume-l", 1000, minimum=1)
    if wine_ml > int(row["must_volume_ml"]):
        raise ValidationError(
            "wine volume exceeds the must that went in; fermentation"
            " does not create volume"
        )
    residual = _required(
        args.residual_sugar_g_l, "residual-sugar-g-l", 10, maximum=3200
    )
    low, high = SUGAR_X10[style]
    if not low <= residual <= high and not override:
        raise ValidationError(
            f"residual sugar {format_scaled(residual, 10)} g/L is"
            f" outside the {style} band {format_scaled(low, 10)}-"
            f"{format_scaled(high, 10)} g/L; the spirit stops the"
            " ferment at the sugar the style promised -- record"
            " an --override"
        )
    if residual >= int(row["initial_sugar_x10"]):
        raise ValidationError(
            "residual sugar is not under the must sugar; nothing"
            " fermented, so there is no wine to fortify"
        )
    wine_alcohol = _required(
        args.wine_alcohol_pct, "wine-alcohol-pct", 100, minimum=1, maximum=2000
    )
    consumed_x10 = int(row["initial_sugar_x10"]) - residual
    implied = consumed_x10 * 10 // SUGAR_PER_ALCOHOL_G_L
    if abs(wine_alcohol - implied) > WINE_ALCOHOL_TOLERANCE_CENTI and not override:
        raise ValidationError(
            f"wine at {format_scaled(wine_alcohol, 100)}% does not"
            f" match the {format_scaled(consumed_x10, 10)} g/L of"
            f" sugar that vanished (about"
            f" {format_scaled(implied, 100)}% at"
            f" {SUGAR_PER_ALCOHOL_G_L} g/L per percent) -- record"
            " an --override"
        )
    spirit_ml = parse_scaled(args.spirit_volume_l, "spirit-volume-l", 1000, minimum=1)
    spirit_alcohol = _required(
        args.spirit_alcohol_pct,
        "spirit-alcohol-pct",
        100,
        minimum=SPIRIT_CENTI[0],
        maximum=SPIRIT_CENTI[1],
    )
    fortified_ml = wine_ml + spirit_ml
    if fortified_ml > int(row["vessel_capacity_ml"]):
        raise ValidationError(
            f"fortified volume {format_scaled(fortified_ml, 1000)} L"
            f" does not fit vessel {row['vessel_code']} at"
            f" {format_scaled(int(row['vessel_capacity_ml']), 1000)} L"
        )
    predicted = (wine_ml * wine_alcohol + spirit_ml * spirit_alcohol) // fortified_ml
    if not ALCOHOL_CENTI[0] <= predicted <= ALCOHOL_CENTI[1] and not override:
        raise ValidationError(
            f"fortification lands at {format_scaled(predicted, 100)}%,"
            f" outside the madeira band"
            f" {format_scaled(ALCOHOL_CENTI[0], 100)}-"
            f"{format_scaled(ALCOHOL_CENTI[1], 100)}%; fix the spirit"
            " measure now -- record an --override"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE madeira_lots SET status = 'fortified',"
            " fortified_on = ?, wine_volume_ml = ?,"
            " wine_alcohol_centi = ?, residual_sugar_x10 = ?,"
            " spirit_volume_ml = ?, spirit_alcohol_centi = ?,"
            " fortified_volume_ml = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                fortified_on.isoformat(),
                wine_ml,
                wine_alcohol,
                residual,
                spirit_ml,
                spirit_alcohol,
                fortified_ml,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.fortify",
            "madeira_lots",
            int(row["id"]),
            code=row["code"],
            predicted_alcohol_pct=format_scaled(predicted, 100),
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), fortified_on)}


def heat(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "fortified":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; only a fortified"
            " lot enters the estufa"
        )
    if row["route"] != "estufagem":
        raise TransitionError(
            f"lot {row['code']} is canteiro; it ages in the warm"
            " loft and never sees the estufa tank"
        )
    heating_on = on_date(args)
    temperature = _required(args.temperature_c, "temperature-c", 10, maximum=700)
    if not ESTUFA_C_X10[0] <= temperature <= ESTUFA_C_X10[1]:
        raise ValidationError(
            f"estufa at {format_scaled(temperature, 10)} C is outside"
            f" {format_scaled(ESTUFA_C_X10[0], 10)}-"
            f"{format_scaled(ESTUFA_C_X10[1], 10)} C; cooler is"
            " storage, hotter is cooking"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE madeira_lots SET status = 'heating', heating_on = ?,"
            " heating_temperature_c_x10 = ? WHERE id = ?",
            (heating_on.isoformat(), temperature, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.heat",
            "madeira_lots",
            int(row["id"]),
            code=row["code"],
            temperature_c=format_scaled(temperature, 10),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), heating_on)}


def age(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    ageing_on = on_date(args)
    override = optional_text(args.override)
    if row["status"] == "heating":
        days = (ageing_on - parse_date(str(row["heating_on"]))).days
        if days < MIN_HEATING_DAYS and not override:
            raise ValidationError(
                f"{days} days in the estufa is not estufagem; the"
                f" heat needs {MIN_HEATING_DAYS} days -- record an"
                " --override"
            )
    elif row["status"] == "fortified" and row["route"] == "canteiro":
        pass
    elif row["status"] == "fortified":
        raise TransitionError(
            f"lot {row['code']} is estufagem; it heats before it ages"
        )
    else:
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; it cannot move"
            " to ageing from there"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE madeira_lots SET status = 'ageing', ageing_on = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (ageing_on.isoformat(), override or None, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.age",
            "madeira_lots",
            int(row["id"]),
            code=row["code"],
            route=row["route"],
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), ageing_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "ageing":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; only an aged lot" " can finish"
        )
    finished_on = on_date(args)
    override = optional_text(args.override)
    style = str(row["style"])
    aged_days = (finished_on - parse_date(str(row["fortified_on"]))).days
    if aged_days < MIN_AGEING_DAYS and not override:
        raise ValidationError(
            f"{aged_days} days since fortification is not madeira;"
            f" the wine ages {MIN_AGEING_DAYS} days -- record an"
            " --override"
        )
    alcohol = _required(args.alcohol_pct, "alcohol-pct", 100, minimum=1, maximum=3000)
    if not ALCOHOL_CENTI[0] <= alcohol <= ALCOHOL_CENTI[1] and not override:
        raise ValidationError(
            f"alcohol {format_scaled(alcohol, 100)}% is outside the"
            f" madeira band {format_scaled(ALCOHOL_CENTI[0], 100)}-"
            f"{format_scaled(ALCOHOL_CENTI[1], 100)}% without an"
            " --override"
        )
    predicted = predicted_alcohol(row)
    if (
        predicted is not None
        and abs(alcohol - predicted) > ALCOHOL_TOLERANCE_CENTI
        and not override
    ):
        raise ValidationError(
            f"alcohol {format_scaled(alcohol, 100)}% is more than"
            " half a point from the fortification mean"
            f" {format_scaled(predicted, 100)}% -- record an"
            " --override"
        )
    sugar = _required(args.sugar_g_l, "sugar-g-l", 10, maximum=3200)
    low, high = SUGAR_X10[style]
    if not low <= sugar <= high and not override:
        raise ValidationError(
            f"sugar {format_scaled(sugar, 10)} g/L is outside the"
            f" {style} band {format_scaled(low, 10)}-"
            f"{format_scaled(high, 10)} g/L without an --override"
        )
    residual = int(row["residual_sugar_x10"] or 0)
    if not residual * 9 // 10 <= sugar <= residual * 11 // 10 and not override:
        raise ValidationError(
            f"sugar {format_scaled(sugar, 10)} g/L against a"
            f" fortification residue of {format_scaled(residual, 10)}"
            " g/L; evaporation concentrates a little, it does not"
            " sweeten or dry the wine -- record an --override"
        )
    va = _required(args.va_g_l, "va-g-l", 100, maximum=500)
    if va > VA_CEILING_CENTI and not override:
        raise ValidationError(
            f"volatile acidity {format_scaled(va, 100)} g/L is past"
            f" the {format_scaled(VA_CEILING_CENTI, 100)} g/L ceiling;"
            " heat forgives oxidation, not vinegar -- record an"
            " --override"
        )
    final_ml = parse_scaled(args.final_volume_l, "final-volume-l", 1000, minimum=1)
    fortified_ml = int(row["fortified_volume_ml"] or 0)
    if final_ml > fortified_ml:
        raise ValidationError(
            "final volume exceeds the fortified volume; madeira only"
            " ever loses volume to the heat"
        )
    ceiling = evaporation_ceiling_pct(row, finished_on)
    if final_ml * 100 < fortified_ml * (100 - ceiling) and not override:
        raise ValidationError(
            f"final volume {format_scaled(final_ml, 1000)} L lost"
            f" more than the {ceiling}% angel's share a"
            f" {row['route']} lot may claim -- record an --override"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE madeira_lots SET status = 'finished',"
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
            "madeira_lots",
            int(row["id"]),
            code=row["code"],
            aged_days=aged_days,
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
            "UPDATE madeira_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "madeira_lots",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"lot": lot_view(store, get_lot(store, args.code))}


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM madeira_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND l.status = ?"
        params.append(require_choice(args.status, "status", LOT_STATUSES))
    if args.style:
        sql += " AND l.style = ?"
        params.append(require_choice(args.style, "style", STYLES))
    if args.route:
        sql += " AND l.route = ?"
        params.append(require_choice(args.route, "route", ROUTES))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY l.started_on DESC, l.id DESC", tuple(params))
    return {"lots": [lot_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "styles": {
            style: {"sugar_g_l": [format_scaled(v, 10) for v in SUGAR_X10[style]]}
            for style in STYLES
        },
        "routes": list(ROUTES),
        "alcohol_pct": [format_scaled(v, 100) for v in ALCOHOL_CENTI],
        "spirit_pct": [format_scaled(v, 100) for v in SPIRIT_CENTI],
        "sugar_per_alcohol_g_l": SUGAR_PER_ALCOHOL_G_L,
        "estufa_c": [format_scaled(v, 10) for v in ESTUFA_C_X10],
        "min_heating_days": MIN_HEATING_DAYS,
        "min_ageing_days": MIN_AGEING_DAYS,
        "va_ceiling_g_l": format_scaled(VA_CEILING_CENTI, 100),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM madeira_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id"
        " ORDER BY l.started_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        "fermenting": sum(1 for v in views if v["status"] == "fermenting"),
        "heating": sum(1 for v in views if v["status"] == "heating"),
        "ageing": sum(1 for v in views if v["status"] == "ageing"),
        "finished": len(finished),
        "finished_by_route": {
            route: sum(1 for v in finished if v["route"] == route) for route in ROUTES
        },
        "finished_by_style": {
            style: sum(1 for v in finished if v["style"] == style) for style in STYLES
        },
        "out_of_band": [v for v in views if int(v["out_of_band_readings"]) > 0],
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
        "madeira", help="fortified wine heated by estufagem or canteiro"
    ).add_subparsers(dest="madeira_command", required=True)
    p = top.add_parser("start", help="start a ferment destined for fortification")
    p.add_argument("code")
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--route", required=True, choices=ROUTES)
    p.add_argument("--must-volume-l", required=True)
    p.add_argument("--initial-sugar-g-l", required=True)
    p.add_argument("--on", help="ferment started YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("read", help="record a phase reading")
    p.add_argument("code")
    p.add_argument("--temperature-c")
    p.add_argument("--sugar-g-l")
    p.add_argument("--va-g-l")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("fortify", help="stop the ferment with grape spirit")
    p.add_argument("code")
    p.add_argument("--wine-volume-l", required=True)
    p.add_argument("--wine-alcohol-pct", required=True)
    p.add_argument("--residual-sugar-g-l", required=True)
    p.add_argument("--spirit-volume-l", required=True)
    p.add_argument("--spirit-alcohol-pct", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="fortified YYYY-MM-DD")
    p.set_defaults(handler=fortify)
    p = top.add_parser("heat", help="enter the estufa (estufagem only)")
    p.add_argument("code")
    p.add_argument("--temperature-c", required=True)
    p.add_argument("--on", help="heating started YYYY-MM-DD")
    p.set_defaults(handler=heat)
    p = top.add_parser("age", help="move to ageing after heat or as canteiro")
    p.add_argument("code")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="ageing started YYYY-MM-DD")
    p.set_defaults(handler=age)
    p = top.add_parser("finish", help="finish after two years from fortification")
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
    p = top.add_parser("list", help="list madeira lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--style", choices=STYLES)
    p.add_argument("--route", choices=ROUTES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="styles, routes and heat calendars")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="madeira across routes and styles")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
