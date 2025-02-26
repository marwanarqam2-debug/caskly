"""Piquette: the second drink pressed from spent pomace.

Piquette is what the cellar hands make for themselves. After the
wine is pressed off, the pomace still holds sugar and flavour;
rehydrated with water and left to macerate and ferment again, it
gives a thin, lively, low-alcohol drink that was the harvest
crew's ration long before it was a fashionable bottle. The rules
are the rules of making something honest out of what is left:

* A lot starts from a block and variety, in a tank, barrel or
  cask, with the pomace mass, the water added and the Brix of
  the rehydrated must recorded. Pomace colour follows the fruit:
  red pomace from red varieties, white from white, and rose from
  either -- a blush piquette off red skins or white skins with a
  whisper of colour both pour pink, but red pomace never came
  off a white grape.
* The arithmetic is checked on day one. Predicted alcohol is the
  rehydration sugar fermented out -- roughly seventeen grams per
  litre for each point of alcohol -- and it must land in the low
  band that makes piquette piquette: past nine and a half percent
  it is wine wearing a false name, under three and a half it is
  flavoured water. The water-to-pomace ratio is banded too: too
  little water leaves sugar locked in the skins, too much drowns
  what little the pomace had left to give.
* Maceration is a calendar with two ends. Under a week the water
  has not taken the pomace's measure; past forty-five days on
  skins at low alcohol, acetobacter wins and the lot is on its
  way to vinegar. Readings track Brix falling as the second
  fermentation works, temperature, volatile acidity and volume.
* Finishing judges the calendar, then the measured alcohol
  against the band and against the day-one prediction, volatile
  acidity against its ceiling, residual sugar against dryness,
  and final volume against what water plus pomace liquid could
  ever have yielded. Pressing does not create piquette.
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

LOT_STATUSES = ("macerating", "finished", "discarded")
COLOURS = ("red", "white", "rose")
# Pomace colours a variety colour can honestly give.
VARIETY_COLOURS: dict[str, tuple[str, ...]] = {
    "red": ("red", "rose"),
    "white": ("white", "rose"),
    "rose": ("rose",),
}
VESSEL_KINDS = ("tank", "barrel", "cask")
# Predicted and final alcohol band, centi-percent.
ABV_CENTI = (350, 950)
# Water added per kilo of pomace, litres x10.
WATER_RATIO_X10 = (8, 25)
# Maceration calendar, days.
MACERATION_DAYS = (7, 45)
VA_CEILING_CENTI_G_L = 90  # 0.90 g/L
# Piquette finishes dry: residual sugar ceiling, centi g/L.
RS_CEILING_CENTI_G_L = 800
# Finish alcohol may drift this far from the day-one prediction.
ABV_DRIFT_TOLERANCE_CENTI = 150
HOT_C_X10 = 280
# Pressed pomace gives back about 0.35 L of liquid per kilo.
POMACE_LIQUID_ML_PER_G_X100 = 35
# Wet pomace bulks about 0.9 L per kilo in the vessel.
POMACE_BULK_ML_PER_G_X10 = 9

_audit = entity_auditor("piquette")


def _centi(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=minimum, maximum=maximum)


def predicted(row: sqlite3.Row) -> tuple[int, int, int]:
    """Day-one arithmetic: (ratio_x10, abv_centi, liquid_ml).

    Ratio is litres of water per kilo of pomace x10, alcohol is
    the rehydration sugar fermented out at roughly 17 g/L per
    point, and liquid is the most the press could ever yield:
    the water added plus what the pomace itself gives back.
    """
    pomace_g = int(row["pomace_mass_g"])
    water_ml = int(row["water_volume_ml"])
    ratio_x10 = water_ml * 10 // pomace_g
    # One Brix point is roughly 10 g/L of sugar.
    sugar_centi_g_l = int(row["must_brix_centi"]) * 10
    abv_centi = sugar_centi_g_l // 17
    liquid_ml = water_ml + pomace_g * POMACE_LIQUID_ML_PER_G_X100 // 100
    return ratio_x10, abv_centi, liquid_ml


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM piquette_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "piquette lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM piquette_events WHERE lot_id = ? ORDER BY event_on, id",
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
    ratio_x10, abv_centi, liquid_ml = predicted(row)
    measured = [int(e["volume_ml"]) for e in events if e["volume_ml"] is not None]
    brix_readings = [
        int(e["brix_centi"]) for e in events if e["brix_centi"] is not None
    ]
    return {
        "days_macerating": days,
        "min_days": MACERATION_DAYS[0],
        "max_days": MACERATION_DAYS[1],
        "calendar_earned": bool(MACERATION_DAYS[0] <= days <= MACERATION_DAYS[1]),
        "water_ratio_l_per_kg": format_scaled(ratio_x10, 10),
        "predicted_abv_pct": format_scaled(abv_centi, 100),
        "liquid_estimate_l": format_scaled(liquid_ml, 1000),
        "current_volume_l": (format_scaled(measured[-1], 1000) if measured else None),
        "latest_brix": (
            format_scaled(brix_readings[-1], 100) if brix_readings else None
        ),
        "brix_rises": sum(
            1
            for earlier, later in zip(brix_readings, brix_readings[1:], strict=False)
            if later > earlier
        ),
        "acetic_readings": sum(
            1
            for e in events
            if e["va_centi_g_l"] is not None
            and int(e["va_centi_g_l"]) > VA_CEILING_CENTI_G_L
        ),
        "hot_readings": sum(
            1
            for e in events
            if e["temperature_c_x10"] is not None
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
        ("pomace_mass_g", "pomace_mass_kg", 1000),
        ("water_volume_ml", "water_volume_l", 1000),
        ("must_brix_centi", "must_brix", 100),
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
    vessel = get_vessel(store, args.vessel)
    if vessel["kind"] not in VESSEL_KINDS:
        raise ValidationError(
            f"vessel {vessel['code']} is a {vessel['kind']}; piquette"
            " macerates in a tank, barrel or cask"
        )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it cannot"
            " hold a macerating lot"
        )
    colour = require_choice(args.colour, "colour", COLOURS)
    variety_colour = str(variety["color"])
    if colour not in VARIETY_COLOURS.get(variety_colour, ()):
        raise ValidationError(
            f"{colour} pomace does not come off {variety['name']}, a"
            f" {variety_colour} variety; it can give"
            f" {' or '.join(VARIETY_COLOURS.get(variety_colour, ()))}"
            " pomace"
        )
    pomace_g = parse_scaled(args.pomace_mass_kg, "pomace-mass-kg", 1000, minimum=1)
    water_ml = parse_scaled(args.water_volume_l, "water-volume-l", 1000, minimum=1)
    must_brix = _centi(args.must_brix, "must-brix", minimum=1, maximum=3000)
    if must_brix is None:
        raise ValidationError("must-brix is required")
    bulk_ml = water_ml + pomace_g * POMACE_BULK_ML_PER_G_X10 // 10
    if bulk_ml > int(vessel["capacity_ml"]):
        raise ValidationError(
            f"water and pomace bulk {format_scaled(bulk_ml, 1000)} L"
            f" does not fit vessel {vessel['code']} at"
            f" {format_scaled(int(vessel['capacity_ml']), 1000)} L"
        )
    ratio_x10 = water_ml * 10 // pomace_g
    low_ratio, high_ratio = WATER_RATIO_X10
    if not low_ratio <= ratio_x10 <= high_ratio:
        raise ValidationError(
            f"water ratio {format_scaled(ratio_x10, 10)} L/kg is"
            f" outside {format_scaled(low_ratio, 10)}-"
            f"{format_scaled(high_ratio, 10)} L/kg; too little water"
            " leaves the sugar locked in the skins, too much drowns"
            " what the pomace had left"
        )
    abv_centi = must_brix * 10 // 17
    abv_low, abv_high = ABV_CENTI
    if not abv_low <= abv_centi <= abv_high:
        raise ValidationError(
            f"predicted alcohol {format_scaled(abv_centi, 100)}% is"
            f" outside the piquette band {format_scaled(abv_low, 100)}-"
            f"{format_scaled(abv_high, 100)}%; past the top it is wine"
            " wearing a false name, under the floor it is flavoured"
            " water"
        )
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO piquette_lots (code, block_id, variety_id,"
                " vessel_id, vintage, colour, pomace_mass_g,"
                " water_volume_ml, must_brix_centi, started_on, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    int(variety["id"]),
                    int(vessel["id"]),
                    vintage,
                    colour,
                    pomace_g,
                    water_ml,
                    must_brix,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"piquette lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "piquette_lots",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            variety=variety["name"],
            vessel=vessel["code"],
            colour=colour,
            predicted_abv_pct=format_scaled(abv_centi, 100),
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def _macerating(store: Store, ref: str) -> sqlite3.Row:
    row = get_lot(store, ref)
    if row["status"] != "macerating":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; readings belong"
            " to piquette still macerating"
        )
    return row


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _macerating(store, args.code)
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the rehydration")
    brix = _centi(args.brix, "brix", maximum=3000)
    va = _centi(args.va_g_l, "va-g-l", maximum=500)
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
    if all(v is None for v in (brix, va, temperature, volume_ml)):
        raise ValidationError("a reading must measure something")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO piquette_events (lot_id, event_on, kind,"
                " brix_centi, va_centi_g_l, temperature_c_x10,"
                " volume_ml, notes, created_at)"
                " VALUES (?, ?, 'reading', ?, ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    brix,
                    va,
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
            "piquette_lots",
            int(row["id"]),
            code=row["code"],
            brix=None if brix is None else format_scaled(brix, 100),
            va_g_l=None if va is None else format_scaled(va, 100),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _macerating(store, args.code)
    finished_on = on_date(args)
    override = optional_text(args.override)
    days = (finished_on - parse_date(str(row["started_on"]))).days
    if days < MACERATION_DAYS[0] and not override:
        raise ValidationError(
            f"{days} days is not maceration; piquette needs"
            f" {MACERATION_DAYS[0]} days on the pomace -- finishing"
            " early needs an --override recording why"
        )
    if days > MACERATION_DAYS[1] and not override:
        raise ValidationError(
            f"{days} days on skins at low alcohol is vinegar's"
            f" calendar, past the {MACERATION_DAYS[1]} day ceiling"
            " -- record an --override"
        )
    final_abv = _centi(args.final_abv_pct, "final-abv-pct", minimum=1, maximum=2000)
    if final_abv is None:
        raise ValidationError("final-abv-pct is required")
    abv_low, abv_high = ABV_CENTI
    if not abv_low <= final_abv <= abv_high and not override:
        raise ValidationError(
            f"alcohol {format_scaled(final_abv, 100)}% is outside"
            f" the piquette band {format_scaled(abv_low, 100)}-"
            f"{format_scaled(abv_high, 100)}% without an --override"
        )
    _, predicted_abv, liquid_ml = predicted(row)
    if abs(final_abv - predicted_abv) > ABV_DRIFT_TOLERANCE_CENTI and not override:
        raise ValidationError(
            f"final alcohol {format_scaled(final_abv, 100)}% is more"
            " than 1.5 points from the rehydration prediction"
            f" {format_scaled(predicted_abv, 100)}%; the pomace"
            " recorded is not the pomace in the tank -- record an"
            " --override"
        )
    rs = _centi(args.residual_sugar_g_l, "residual-sugar-g-l", maximum=40000)
    if rs is None:
        raise ValidationError("residual-sugar-g-l is required")
    if rs > RS_CEILING_CENTI_G_L and not override:
        raise ValidationError(
            f"residual sugar {format_scaled(rs, 100)} g/L is past"
            " the 8 g/L dryness ceiling; sweet piquette is a"
            " refermentation waiting for a bottle -- record an"
            " --override"
        )
    va = _centi(args.va_g_l, "va-g-l", maximum=500)
    if va is None:
        raise ValidationError("va-g-l is required")
    if va > VA_CEILING_CENTI_G_L and not override:
        raise ValidationError(
            f"volatile acidity {format_scaled(va, 100)} g/L is past"
            " 0.90 g/L; the acetobacter got there first -- record"
            " an --override"
        )
    final_ml = parse_scaled(args.final_volume_l, "final-volume-l", 1000, minimum=1)
    if final_ml > liquid_ml:
        raise ValidationError(
            f"final volume {format_scaled(final_ml, 1000)} L exceeds"
            f" the {format_scaled(liquid_ml, 1000)} L the water and"
            " pomace could ever yield; pressing does not create"
            " piquette"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE piquette_lots SET status = 'finished',"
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
            "piquette_lots",
            int(row["id"]),
            code=row["code"],
            days_macerating=days,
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
            "UPDATE piquette_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "piquette_lots",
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
        " FROM piquette_lots l"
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
        "abv_pct": [format_scaled(v, 100) for v in ABV_CENTI],
        "water_ratio_l_per_kg": [format_scaled(v, 10) for v in WATER_RATIO_X10],
        "maceration_days": list(MACERATION_DAYS),
        "va_ceiling_g_l": format_scaled(VA_CEILING_CENTI_G_L, 100),
        "residual_sugar_ceiling_g_l": format_scaled(RS_CEILING_CENTI_G_L, 100),
        "abv_drift_tolerance_pct": format_scaled(ABV_DRIFT_TOLERANCE_CENTI, 100),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM piquette_lots l"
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
        "finished": len(finished),
        "finished_by_colour": {
            colour: sum(1 for v in finished if v["colour"] == colour)
            for colour in COLOURS
        },
        "ready_to_press": [v for v in macerating if v["calendar_earned"]],
        "overdue": [
            v for v in macerating if int(v["days_macerating"]) > MACERATION_DAYS[1]
        ],
        "macerating_lots": macerating,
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
        "piquette", help="second drink from rehydrated pomace"
    ).add_subparsers(dest="piquette_command", required=True)
    p = top.add_parser("start", help="rehydrate pressed pomace")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--variety", required=True)
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--colour", required=True, choices=COLOURS)
    p.add_argument("--pomace-mass-kg", required=True)
    p.add_argument("--water-volume-l", required=True)
    p.add_argument("--must-brix", required=True)
    p.add_argument("--on", help="rehydrated YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("read", help="record a maceration reading")
    p.add_argument("code")
    p.add_argument("--brix")
    p.add_argument("--va-g-l")
    p.add_argument("--temperature-c")
    p.add_argument("--volume-l")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("finish", help="press and finish against the rules")
    p.add_argument("code")
    p.add_argument("--final-abv-pct", required=True)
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
    p = top.add_parser("list", help="list piquette lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--colour", choices=COLOURS)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="colours, bands and calendars")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="piquette lots across colours")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
