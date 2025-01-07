"""Petillant naturel: the ancestral method, bottled mid-ferment.

Pet-nat is the oldest sparkling wine there is: the wine is
bottled before fermentation finishes, and the sugar still in it
ferments in the sealed bottle, trapping its own carbon dioxide.
There is no tirage, no dosage and no second fermentation to hide
behind -- the pressure in the glass was decided on bottling day
by how much sugar was left, so this module keeps that arithmetic
honest:

* A lot ferments in a real cellar vessel from a named block and
  variety, with a declared style band for the finished pressure
  -- gentle (1.0-2.0 bar), classic (2.0-3.5) or full (3.5-5.0)
  -- and a bottle whose rated pressure is recorded before any
  wine goes into it. The target pressure must sit inside the
  style band.
* Fermentation readings track temperature and Brix; Brix may not
  climb while the yeast is working, and hot readings past 24 C
  are counted, because a warm ferment races through the bottling
  window and cooks the fruit character pet-nat is sold on.
* Bottling is gated on residual sugar, because sugar is
  pressure: about 4 g/L fermented in bottle makes 1 bar of CO2,
  and about 17 g/L makes 1% alcohol. The predicted pressure
  must land in the declared style band (an override records a
  deliberate miss), must never exceed the bottle rating -- that
  one has no override, glass does not negotiate -- and sugar
  under 4 g/L is refused outright: under a bar is a still wine
  with a crown cap on it. Bottles filled times bottle size must
  reconcile with the volume bottled, leaving only filling loss.
* After bottling, aphrometer checks record the pressure the
  bottles actually reached. A check past the bottle rating is
  an incident, not a data point; pressure that falls more than
  half a bar between checks after the peak means leaking
  closures or refermentation trouble and is flagged.
* Disgorging is optional and recorded honestly: ancestral wine
  is usually sold on its sediment, so an undisgorged release
  declares the sediment, while a disgorged lot records its
  volume loss and may not quietly take a dosage -- added sugar
  at disgorgement is the traditional method wearing ancestral
  clothes, and needs an override naming it.
* Finishing closes the arithmetic: final alcohol must match
  the alcohol at bottling plus what the residual sugar could
  make, the measured pressure must sit in the style band, and
  the wine is dry unless an override says otherwise.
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

LOT_STATUSES = ("fermenting", "bottled", "disgorged", "finished", "discarded")
STYLES = ("gentle", "classic", "full")
# Finished pressure band per style, bar x100.
STYLE_PRESSURE_X100: dict[str, tuple[int, int]] = {
    "gentle": (100, 200),
    "classic": (200, 350),
    "full": (350, 500),
}
CLOSURES = ("crown", "cork", "agglomerate")
# Residual sugar that makes one bar of CO2 in bottle, centi-g/L.
SUGAR_PER_BAR_CENTI = 400
# Residual sugar that makes one percent of alcohol, centi-g/L.
SUGAR_PER_ABV_CENTI = 1700
# Under this much sugar the wine cannot sparkle, centi-g/L.
MIN_BOTTLING_SUGAR_CENTI = 400
# Absolute ceiling: past this the bottles are ordnance, centi-g/L.
MAX_BOTTLING_SUGAR_CENTI = 2400
BRIX_RISE_TOLERANCE_CENTI = 50
HOT_C_X10 = 240  # past 24 C the bottling window races away
# Filling loss allowed between volume bottled and bottles filled.
MAX_FILL_LOSS_PCT_X10 = 30  # 3.0%
# Pressure fall between checks that means leaking closures, bar x100.
LEAK_FALL_X100 = 50
ABV_TOLERANCE_CENTI = 80
DRY_CEILING_CENTI_G_L = 600  # 6.00 g/L residual sugar
# Disgorging loss sanity ceiling, percent x10.
MAX_DISGORGE_LOSS_PCT_X10 = 100  # 10.0%

_audit = entity_auditor("petnat")


def _centi(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=minimum, maximum=maximum)


def predicted_pressure_x100(sugar_centi: int) -> int:
    """Bar x100 the residual sugar will make if it all ferments."""
    return sugar_centi * 100 // SUGAR_PER_BAR_CENTI


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code"
        " FROM petnat_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "pet-nat lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM petnat_events WHERE lot_id = ? ORDER BY event_on, id",
        (lot_id,),
    )


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    readings = [e for e in events if e["kind"] == "reading"]
    checks = [e for e in events if e["kind"] == "pressure_check"]
    started = parse_date(str(row["started_on"]))
    bottled = parse_date(str(row["bottled_on"])) if row["bottled_on"] else None
    style = str(row["style"])
    low, high = STYLE_PRESSURE_X100[style]
    sugar = row["bottling_sugar_centi_g_l"]
    predicted = None if sugar is None else predicted_pressure_x100(int(sugar))
    pressures = [
        int(e["pressure_bar_x100"])
        for e in checks
        if e["pressure_bar_x100"] is not None
    ]
    peak = max(pressures) if pressures else None
    latest_pressure = pressures[-1] if pressures else None
    rating = int(row["bottle_rating_bar_x100"])
    bottles = row["bottles_filled"]
    bottled_ml = row["bottled_volume_ml"]
    fill_loss_pct = None
    if bottles is not None and bottled_ml:
        filled_ml = int(bottles) * int(row["bottle_ml"])
        fill_loss_pct = format_scaled(
            (int(bottled_ml) - filled_ml) * 1000 // int(bottled_ml), 10
        )
    return {
        "ferment_days": max(((bottled or today) - started).days, 0),
        "days_in_bottle": (None if bottled is None else max((today - bottled).days, 0)),
        "style_pressure_band_bar": [
            format_scaled(low, 100),
            format_scaled(high, 100),
        ],
        "predicted_pressure_bar": (
            None if predicted is None else format_scaled(predicted, 100)
        ),
        "predicted_in_band": (
            None if predicted is None else bool(low <= predicted <= high)
        ),
        "rating_headroom_bar": (
            None if predicted is None else format_scaled(rating - predicted, 100)
        ),
        "latest_brix": (
            None
            if not readings or readings[-1]["brix_centi"] is None
            else format_scaled(int(readings[-1]["brix_centi"]), 100)
        ),
        "hot_readings": sum(
            1
            for e in readings
            if e["temperature_c_x10"] is not None
            and int(e["temperature_c_x10"]) > HOT_C_X10
        ),
        "pressure_checks": len(checks),
        "peak_pressure_bar": (None if peak is None else format_scaled(peak, 100)),
        "latest_pressure_bar": (
            None if latest_pressure is None else format_scaled(latest_pressure, 100)
        ),
        "leak_suspected": bool(
            peak is not None
            and latest_pressure is not None
            and peak - latest_pressure > LEAK_FALL_X100
        ),
        "overpressure_risk": bool(
            latest_pressure is not None and latest_pressure * 10 > rating * 9
        ),
        "fill_loss_pct": fill_loss_pct,
        "events": len(events),
    }


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    for field, label, scale in (
        ("starting_brix_centi", "starting_brix", 100),
        ("target_pressure_bar_x100", "target_pressure_bar", 100),
        ("bottle_rating_bar_x100", "bottle_rating_bar", 100),
        ("bottling_sugar_centi_g_l", "bottling_sugar_g_l", 100),
        ("abv_at_bottling_centi", "abv_at_bottling_pct", 100),
        ("bottled_volume_ml", "bottled_volume_l", 1000),
        ("dosage_centi_g_l", "dosage_g_l", 100),
        ("final_abv_centi", "final_abv_pct", 100),
        ("residual_sugar_centi_g_l", "residual_sugar_g_l", 100),
        ("final_pressure_bar_x100", "final_pressure_bar", 100),
    ):
        value = data.pop(field)
        data[label] = None if value is None else format_scaled(int(value), scale)
    data["sediment_declared"] = bool(data["sediment_declared"])
    data.update(lot_state(store, row, as_of))
    return data


def start(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired")
    variety = get_variety(store, args.variety)
    vessel = get_vessel(store, args.vessel)
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it cannot"
            " hold a ferment"
        )
    style = require_choice(args.style, "style", STYLES)
    target = _centi(args.target_pressure_bar, "target-pressure-bar", maximum=800)
    if target is None:
        raise ValidationError("target-pressure-bar is required")
    low, high = STYLE_PRESSURE_X100[style]
    if not low <= target <= high:
        raise ValidationError(
            f"{style} pet-nat finishes at {format_scaled(low, 100)}-"
            f"{format_scaled(high, 100)} bar; a target of"
            f" {format_scaled(target, 100)} bar is a different style"
        )
    rating = _centi(args.bottle_rating_bar, "bottle-rating-bar", maximum=1200)
    if rating is None:
        raise ValidationError("bottle-rating-bar is required")
    if rating < target:
        raise ValidationError(
            f"bottles rated {format_scaled(rating, 100)} bar cannot"
            f" hold a {format_scaled(target, 100)} bar target; the"
            " glass is chosen before the wine, not after"
        )
    bottle_ml = parse_scaled(args.bottle_ml, "bottle-ml", 1, minimum=100, maximum=3000)
    closure = require_choice(args.closure, "closure", CLOSURES)
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    starting_brix = _centi(args.starting_brix, "starting-brix", minimum=1, maximum=4000)
    if starting_brix is None:
        raise ValidationError("starting-brix is required")
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO petnat_lots (code, block_id, variety_id,"
                " vessel_id, vintage, style, target_pressure_bar_x100,"
                " bottle_ml, bottle_rating_bar_x100, closure,"
                " starting_brix_centi, started_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    int(variety["id"]),
                    int(vessel["id"]),
                    vintage,
                    style,
                    target,
                    bottle_ml,
                    rating,
                    closure,
                    starting_brix,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"pet-nat lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "petnat_lots",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            variety=variety["name"],
            vessel=vessel["code"],
            style=style,
            target_pressure_bar=format_scaled(target, 100),
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "fermenting":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; ferment readings"
            " belong to wine still in the vessel"
        )
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the ferment")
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
            f" {format_scaled(brix, 100)}; a ferment consumes sugar,"
            " it does not make it -- check the sample"
        )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO petnat_events (lot_id, event_on, kind,"
                " temperature_c_x10, brix_centi, notes, created_at)"
                " VALUES (?, ?, 'reading', ?, ?, ?, ?)",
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
            "petnat_lots",
            int(row["id"]),
            code=row["code"],
            brix=None if brix is None else format_scaled(brix, 100),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def bottle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "fermenting":
        raise TransitionError(f"lot {row['code']} is {row['status']}, not fermenting")
    bottled_on = on_date(args)
    if bottled_on < parse_date(str(row["started_on"])):
        raise ValidationError("bottling cannot predate the ferment")
    override = optional_text(args.override)
    sugar = _centi(args.residual_sugar_g_l, "residual-sugar-g-l", maximum=10000)
    if sugar is None:
        raise ValidationError("residual-sugar-g-l is required")
    if sugar < MIN_BOTTLING_SUGAR_CENTI:
        raise ValidationError(
            f"{format_scaled(sugar, 100)} g/L of sugar makes under"
            " 1 bar; that is a still wine with a crown cap, not"
            " pet-nat -- the bottling window has closed"
        )
    if sugar > MAX_BOTTLING_SUGAR_CENTI:
        raise ValidationError(
            f"{format_scaled(sugar, 100)} g/L of sugar would make"
            f" about {format_scaled(predicted_pressure_x100(sugar), 100)}"
            " bar; past 24 g/L the bottles are ordnance, whatever"
            " the glass claims"
        )
    predicted = predicted_pressure_x100(sugar)
    rating = int(row["bottle_rating_bar_x100"])
    if predicted > rating:
        raise ValidationError(
            f"{format_scaled(sugar, 100)} g/L of sugar predicts"
            f" {format_scaled(predicted, 100)} bar in bottles rated"
            f" {format_scaled(rating, 100)} bar; glass does not"
            " negotiate and this has no override"
        )
    style = str(row["style"])
    low, high = STYLE_PRESSURE_X100[style]
    if not low <= predicted <= high and not override:
        raise ValidationError(
            f"predicted {format_scaled(predicted, 100)} bar is"
            f" outside the {style} band {format_scaled(low, 100)}-"
            f"{format_scaled(high, 100)} bar; bottling now needs an"
            " --override naming the style it becomes"
        )
    abv_now = _centi(args.abv_pct, "abv-pct", minimum=1, maximum=2000)
    if abv_now is None:
        raise ValidationError("abv-pct is required")
    final_abv = abv_now + sugar * 100 // SUGAR_PER_ABV_CENTI
    if final_abv > 1450 and not override:
        raise ValidationError(
            f"bottling at {format_scaled(abv_now, 100)}% with"
            f" {format_scaled(sugar, 100)} g/L left finishes near"
            f" {format_scaled(final_abv, 100)}%; pet-nat that strong"
            " needs an --override"
        )
    volume_ml = parse_scaled(args.volume_l, "volume-l", 1000, minimum=1)
    bottles = parse_scaled(args.bottles, "bottles", 1, minimum=1, maximum=1000000)
    filled_ml = bottles * int(row["bottle_ml"])
    if filled_ml > volume_ml:
        raise ValidationError(
            f"{bottles} bottles of {row['bottle_ml']} ml need"
            f" {format_scaled(filled_ml, 1000)} L; only"
            f" {format_scaled(volume_ml, 1000)} L was bottled"
        )
    loss_pct_x10 = (volume_ml - filled_ml) * 1000 // volume_ml
    if loss_pct_x10 > MAX_FILL_LOSS_PCT_X10 and not override:
        raise ValidationError(
            f"filling loss {format_scaled(loss_pct_x10, 10)}% is past"
            " 3.0%; that much wine went somewhere -- record an"
            " --override saying where"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE petnat_lots SET status = 'bottled', bottled_on = ?,"
            " bottling_sugar_centi_g_l = ?, abv_at_bottling_centi = ?,"
            " bottled_volume_ml = ?, bottles_filled = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                bottled_on.isoformat(),
                sugar,
                abv_now,
                volume_ml,
                bottles,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.bottle",
            "petnat_lots",
            int(row["id"]),
            code=row["code"],
            residual_sugar_g_l=format_scaled(sugar, 100),
            predicted_pressure_bar=format_scaled(predicted, 100),
            bottles=bottles,
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), bottled_on)}


def check(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] not in ("bottled", "disgorged"):
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; pressure checks"
            " belong to sealed bottles"
        )
    event_on = on_date(args)
    if row["bottled_on"] and event_on < parse_date(str(row["bottled_on"])):
        raise ValidationError("a pressure check cannot predate bottling")
    pressure = _centi(args.pressure_bar, "pressure-bar", maximum=1200)
    if pressure is None:
        raise ValidationError("pressure-bar is required")
    rating = int(row["bottle_rating_bar_x100"])
    if pressure > rating:
        raise ValidationError(
            f"measured {format_scaled(pressure, 100)} bar in bottles"
            f" rated {format_scaled(rating, 100)} bar is an incident,"
            " not a data point -- quarantine the lot and discard it"
            " with the reason recorded"
        )
    temperature = (
        None
        if args.temperature_c is None
        else parse_scaled(
            args.temperature_c, "temperature-c", 10, minimum=-100, maximum=500
        )
    )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO petnat_events (lot_id, event_on, kind,"
                " temperature_c_x10, pressure_bar_x100, notes,"
                " created_at) VALUES (?, ?, 'pressure_check', ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    temperature,
                    pressure,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"lot {row['code']} already has a pressure check on"
                f" {event_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.check",
            "petnat_lots",
            int(row["id"]),
            code=row["code"],
            pressure_bar=format_scaled(pressure, 100),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def disgorge(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "bottled":
        raise TransitionError(f"lot {row['code']} is {row['status']}, not bottled")
    disgorged_on = on_date(args)
    if row["bottled_on"] and disgorged_on < parse_date(str(row["bottled_on"])):
        raise ValidationError("disgorging cannot predate bottling")
    override = optional_text(args.override)
    loss_pct_x10 = parse_scaled(args.loss_pct, "loss-pct", 10, minimum=0, maximum=1000)
    if loss_pct_x10 > MAX_DISGORGE_LOSS_PCT_X10 and not override:
        raise ValidationError(
            f"disgorging loss {format_scaled(loss_pct_x10, 10)}% is"
            " past 10.0%; that is gushing, not disgorging -- record"
            " an --override"
        )
    dosage = _centi(args.dosage_g_l or "0", "dosage-g-l", maximum=10000)
    if dosage is None:
        dosage = 0
    if dosage > 0 and not override:
        raise ValidationError(
            f"a dosage of {format_scaled(dosage, 100)} g/L at"
            " disgorgement is the traditional method wearing"
            " ancestral clothes; it needs an --override naming it"
        )
    bottles_after = parse_scaled(
        args.bottles_after, "bottles-after", 1, minimum=0, maximum=1000000
    )
    if row["bottles_filled"] is not None and bottles_after > int(row["bottles_filled"]):
        raise ValidationError(
            f"{bottles_after} bottles after disgorging from"
            f" {row['bottles_filled']} filled; disgorging does not"
            " create bottles"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE petnat_lots SET status = 'disgorged',"
            " disgorged_on = ?, disgorge_loss_pct_x10 = ?,"
            " dosage_centi_g_l = ?, bottles_after_disgorge = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                disgorged_on.isoformat(),
                loss_pct_x10,
                dosage,
                bottles_after,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.disgorge",
            "petnat_lots",
            int(row["id"]),
            code=row["code"],
            loss_pct=format_scaled(loss_pct_x10, 10),
            dosage_g_l=format_scaled(dosage, 100),
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), disgorged_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] not in ("bottled", "disgorged"):
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; only bottled wine" " can finish"
        )
    finished_on = on_date(args)
    override = optional_text(args.override)
    sediment = bool(args.sediment)
    if row["status"] == "bottled" and not sediment and not override:
        raise ValidationError(
            "an undisgorged ancestral wine is sold on its sediment;"
            " declare it with --sediment or record an --override"
            " explaining the clarity"
        )
    final_abv = _centi(args.final_abv_pct, "final-abv-pct", minimum=1, maximum=2000)
    if final_abv is None:
        raise ValidationError("final-abv-pct is required")
    sugar = int(row["bottling_sugar_centi_g_l"] or 0)
    expected = int(row["abv_at_bottling_centi"] or 0) + (
        sugar * 100 // SUGAR_PER_ABV_CENTI
    )
    if abs(final_abv - expected) > ABV_TOLERANCE_CENTI and not override:
        raise ValidationError(
            f"bottling alcohol plus {format_scaled(sugar, 100)} g/L"
            f" of sugar implies about {format_scaled(expected, 100)}%,"
            f" not {format_scaled(final_abv, 100)}%; the arithmetic"
            " does not close -- check the analyses or record an"
            " --override"
        )
    residual = _centi(args.residual_sugar_g_l, "residual-sugar-g-l", maximum=10000)
    if residual is None:
        raise ValidationError("residual-sugar-g-l is required")
    if residual > DRY_CEILING_CENTI_G_L and not override:
        raise ValidationError(
            f"residual sugar {format_scaled(residual, 100)} g/L means"
            " the bottle ferment stalled sweet; that finish needs"
            " an --override"
        )
    pressure = _centi(args.pressure_bar, "pressure-bar", maximum=1200)
    if pressure is None:
        raise ValidationError("pressure-bar is required")
    style = str(row["style"])
    low, high = STYLE_PRESSURE_X100[style]
    if not low <= pressure <= high and not override:
        raise ValidationError(
            f"measured {format_scaled(pressure, 100)} bar is outside"
            f" the {style} band {format_scaled(low, 100)}-"
            f"{format_scaled(high, 100)} bar; the glass does not"
            " match the declared style without an --override"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE petnat_lots SET status = 'finished',"
            " finished_on = ?, final_abv_centi = ?,"
            " residual_sugar_centi_g_l = ?,"
            " final_pressure_bar_x100 = ?, sediment_declared = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                finished_on.isoformat(),
                final_abv,
                residual,
                pressure,
                int(sediment),
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.finish",
            "petnat_lots",
            int(row["id"]),
            code=row["code"],
            final_abv_pct=format_scaled(final_abv, 100),
            pressure_bar=format_scaled(pressure, 100),
            sediment_declared=sediment,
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
            "UPDATE petnat_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "petnat_lots",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"lot": lot_view(store, get_lot(store, args.code))}


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code"
        " FROM petnat_lots l"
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
                "pressure_bar": [
                    format_scaled(v, 100) for v in STYLE_PRESSURE_X100[style]
                ],
                "bottling_sugar_g_l": [
                    format_scaled(
                        STYLE_PRESSURE_X100[style][0] * SUGAR_PER_BAR_CENTI // 100,
                        100,
                    ),
                    format_scaled(
                        STYLE_PRESSURE_X100[style][1] * SUGAR_PER_BAR_CENTI // 100,
                        100,
                    ),
                ],
            }
            for style in STYLES
        },
        "sugar_per_bar_g_l": format_scaled(SUGAR_PER_BAR_CENTI, 100),
        "sugar_per_abv_g_l": format_scaled(SUGAR_PER_ABV_CENTI, 100),
        "min_bottling_sugar_g_l": format_scaled(MIN_BOTTLING_SUGAR_CENTI, 100),
        "max_bottling_sugar_g_l": format_scaled(MAX_BOTTLING_SUGAR_CENTI, 100),
        "closures": list(CLOSURES),
        "dry_ceiling_g_l": format_scaled(DRY_CEILING_CENTI_G_L, 100),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code"
        " FROM petnat_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id"
        " ORDER BY l.started_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    bottled = [v for v in views if v["status"] in ("bottled", "disgorged")]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        "fermenting": sum(1 for v in views if v["status"] == "fermenting"),
        "bottled": len(bottled),
        "finished": len(finished),
        "finished_by_style": {
            style: sum(1 for v in finished if v["style"] == style) for style in STYLES
        },
        "overpressure_risk": [v for v in bottled if v["overpressure_risk"]],
        "leak_suspected": [v for v in bottled if v["leak_suspected"]],
        "bottles_in_cellar": sum(
            int(v["bottles_after_disgorge"] or v["bottles_filled"] or 0)
            for v in bottled
        ),
        "finished_bottles": sum(
            int(v["bottles_after_disgorge"] or v["bottles_filled"] or 0)
            for v in finished
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "petnat", help="petillant naturel, the ancestral method"
    ).add_subparsers(dest="petnat_command", required=True)
    p = top.add_parser("start", help="start a ferment destined for the bottle")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--variety", required=True)
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--target-pressure-bar", required=True)
    p.add_argument("--bottle-ml", required=True)
    p.add_argument("--bottle-rating-bar", required=True)
    p.add_argument("--closure", required=True, choices=CLOSURES)
    p.add_argument("--starting-brix", required=True)
    p.add_argument("--on", help="started YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("read", help="record a ferment reading")
    p.add_argument("code")
    p.add_argument("--temperature-c")
    p.add_argument("--brix")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("bottle", help="bottle mid-ferment on residual sugar")
    p.add_argument("code")
    p.add_argument("--residual-sugar-g-l", required=True)
    p.add_argument("--abv-pct", required=True)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--bottles", required=True)
    p.add_argument("--override", help="recorded reason for crossing a band")
    p.add_argument("--on", help="bottled YYYY-MM-DD")
    p.set_defaults(handler=bottle)
    p = top.add_parser("check", help="record an aphrometer pressure check")
    p.add_argument("code")
    p.add_argument("--pressure-bar", required=True)
    p.add_argument("--temperature-c")
    p.add_argument("--on", help="checked YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=check)
    p = top.add_parser("disgorge", help="disgorge the sediment, no dosage")
    p.add_argument("code")
    p.add_argument("--loss-pct", required=True)
    p.add_argument("--bottles-after", required=True)
    p.add_argument("--dosage-g-l")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="disgorged YYYY-MM-DD")
    p.set_defaults(handler=disgorge)
    p = top.add_parser("finish", help="finish against the declared style")
    p.add_argument("code")
    p.add_argument("--final-abv-pct", required=True)
    p.add_argument("--residual-sugar-g-l", required=True)
    p.add_argument("--pressure-bar", required=True)
    p.add_argument("--sediment", action="store_true", help="declare the sediment")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list pet-nat lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--style", choices=STYLES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="style bands and sugar arithmetic")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="pet-nat lots across styles")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
