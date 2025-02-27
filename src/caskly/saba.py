"""Saba: grape must cooked down to a dark, sweet syrup.

Saba -- mosto cotto -- is must reduced by evaporation over a slow
fire until it pours like molasses: the sweetener of the Roman
kitchen and still the glaze on a wedge of aged cheese. No sugar
is added and none is created; water leaves and everything else
stays, which makes saba an arithmetic problem before it is a
recipe:

* A lot starts from a block and variety, in a tank standing in
  for the cooking kettle, with the must volume, starting Brix
  and declared target Brix recorded. Starting Brix has a floor
  and a ceiling -- thin must cooks forever, must already past
  thirty-two is somebody else's syrup -- and the target sits in
  the band where saba pours thick but not burnt. Colour follows
  the fruit: white saba from white varieties, red from red, rose
  from either, though the fire darkens them all toward amber.
* The reduction is predicted on day one. Sugar is conserved, so
  predicted final volume is must volume times starting Brix over
  target Brix, and the reduction ratio that implies is banded:
  under two and a half to one it is concentrated must, past five
  to one the fire has taken flavour with the water.
* Cooking is readings, not hope: temperature in the simmer band,
  Brix climbing, volume falling. Past a hundred and two degrees
  the sugars scorch and the reading flags it; Brix that falls or
  volume that rises between readings means water went back into
  a kettle that is supposed to be losing it.
* Finishing judges the cook first -- hours at the fire, because
  saba rushed is saba scorched -- then final Brix against the
  band and against the declared target, final volume against the
  day-one prediction, and volatile acidity near zero, because a
  syrup that fermented on the way was never cooked at all.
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

LOT_STATUSES = ("cooking", "finished", "discarded")
COLOURS = ("red", "white", "rose")
# Saba colours a variety colour can honestly give.
VARIETY_COLOURS: dict[str, tuple[str, ...]] = {
    "red": ("red", "rose"),
    "white": ("white", "rose"),
    "rose": ("rose",),
}
# The kettle is modelled as a tank; saba does not cook in wood.
VESSEL_KINDS = ("tank",)
# Starting must Brix band, centi.
START_BRIX_CENTI = (1500, 3200)
# Target syrup Brix band, centi.
TARGET_BRIX_CENTI = (6200, 7800)
# Predicted reduction ratio band, x10.
REDUCTION_RATIO_X10 = (25, 50)
# Simmer band, degrees C x10; past the top the sugars scorch.
SIMMER_C_X10 = (850, 1020)
# Minimum hours at the fire, x10.
MIN_COOK_HOURS_X10 = 60
# Final Brix may land this far from the declared target, centi.
BRIX_TOLERANCE_CENTI = 300
# Final volume may drift this far from the prediction, percent.
VOLUME_DRIFT_PCT = 15
# A syrup that fermented was never cooked: VA ceiling, centi g/L.
VA_CEILING_CENTI_G_L = 40

_audit = entity_auditor("saba")


def _centi(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=minimum, maximum=maximum)


def predicted(row: sqlite3.Row) -> tuple[int, int]:
    """Reduction arithmetic: (final_ml, ratio_x10).

    Sugar is conserved through the cook, so the syrup that
    remains is the must volume scaled by starting over target
    Brix, and the ratio is how many litres of must stand behind
    each litre of saba.
    """
    must_ml = int(row["must_volume_ml"])
    final_ml = must_ml * int(row["start_brix_centi"]) // int(row["target_brix_centi"])
    ratio_x10 = must_ml * 10 // final_ml if final_ml else 0
    return final_ml, ratio_x10


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM saba_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "saba lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM saba_events WHERE lot_id = ? ORDER BY event_on, id",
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
    final_ml, ratio_x10 = predicted(row)
    volumes = [int(e["volume_ml"]) for e in events if e["volume_ml"] is not None]
    brix_readings = [
        int(e["brix_centi"]) for e in events if e["brix_centi"] is not None
    ]
    return {
        "days_cooking": days,
        "predicted_final_volume_l": format_scaled(final_ml, 1000),
        "reduction_ratio": format_scaled(ratio_x10, 10),
        "current_volume_l": (format_scaled(volumes[-1], 1000) if volumes else None),
        "latest_brix": (
            format_scaled(brix_readings[-1], 100) if brix_readings else None
        ),
        "scorch_readings": sum(
            1
            for e in events
            if e["temperature_c_x10"] is not None
            and int(e["temperature_c_x10"]) > SIMMER_C_X10[1]
        ),
        "brix_regressions": sum(
            1
            for earlier, later in zip(brix_readings, brix_readings[1:], strict=False)
            if later < earlier
        ),
        "volume_rises": sum(
            1
            for earlier, later in zip(volumes, volumes[1:], strict=False)
            if later > earlier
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
        ("start_brix_centi", "start_brix", 100),
        ("target_brix_centi", "target_brix", 100),
        ("cook_hours_x10", "cook_hours", 10),
        ("final_volume_ml", "final_volume_l", 1000),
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
            f"vessel {vessel['code']} is a {vessel['kind']}; saba"
            " cooks in a tank standing in for the kettle, never"
            " in wood"
        )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it cannot"
            " hold a cooking lot"
        )
    colour = require_choice(args.colour, "colour", COLOURS)
    variety_colour = str(variety["color"])
    if colour not in VARIETY_COLOURS.get(variety_colour, ()):
        raise ValidationError(
            f"{colour} saba does not come off {variety['name']}, a"
            f" {variety_colour} variety; it can give"
            f" {' or '.join(VARIETY_COLOURS.get(variety_colour, ()))}"
            " saba"
        )
    must_ml = parse_scaled(args.must_volume_l, "must-volume-l", 1000, minimum=1)
    start_brix = _centi(args.start_brix, "start-brix", minimum=1, maximum=6000)
    if start_brix is None:
        raise ValidationError("start-brix is required")
    if not START_BRIX_CENTI[0] <= start_brix <= START_BRIX_CENTI[1]:
        raise ValidationError(
            f"starting Brix {format_scaled(start_brix, 100)} is"
            f" outside {format_scaled(START_BRIX_CENTI[0], 100)}-"
            f"{format_scaled(START_BRIX_CENTI[1], 100)}; thin must"
            " cooks forever and richer must is somebody else's"
            " syrup"
        )
    target_brix = _centi(args.target_brix, "target-brix", minimum=1, maximum=9000)
    if target_brix is None:
        raise ValidationError("target-brix is required")
    if not TARGET_BRIX_CENTI[0] <= target_brix <= TARGET_BRIX_CENTI[1]:
        raise ValidationError(
            f"target Brix {format_scaled(target_brix, 100)} is"
            f" outside {format_scaled(TARGET_BRIX_CENTI[0], 100)}-"
            f"{format_scaled(TARGET_BRIX_CENTI[1], 100)}; under the"
            " band it will not keep, past it the fire is making"
            " caramel, not saba"
        )
    if must_ml > int(vessel["capacity_ml"]):
        raise ValidationError(
            f"must {format_scaled(must_ml, 1000)} L does not fit"
            f" vessel {vessel['code']} at"
            f" {format_scaled(int(vessel['capacity_ml']), 1000)} L"
        )
    final_ml = must_ml * start_brix // target_brix
    ratio_x10 = must_ml * 10 // final_ml if final_ml else 0
    if not REDUCTION_RATIO_X10[0] <= ratio_x10 <= REDUCTION_RATIO_X10[1]:
        raise ValidationError(
            f"predicted reduction {format_scaled(ratio_x10, 10)}x is"
            f" outside {format_scaled(REDUCTION_RATIO_X10[0], 10)}-"
            f"{format_scaled(REDUCTION_RATIO_X10[1], 10)}x; under the"
            " band it is concentrated must, past it the fire takes"
            " flavour with the water"
        )
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO saba_lots (code, block_id, variety_id,"
                " vessel_id, vintage, colour, must_volume_ml,"
                " start_brix_centi, target_brix_centi, started_on,"
                " notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    int(variety["id"]),
                    int(vessel["id"]),
                    vintage,
                    colour,
                    must_ml,
                    start_brix,
                    target_brix,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"saba lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "saba_lots",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            variety=variety["name"],
            vessel=vessel["code"],
            colour=colour,
            predicted_final_volume_l=format_scaled(final_ml, 1000),
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def _cooking(store: Store, ref: str) -> sqlite3.Row:
    row = get_lot(store, ref)
    if row["status"] != "cooking":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; readings belong"
            " to saba still cooking"
        )
    return row


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _cooking(store, args.code)
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the firing")
    brix = _centi(args.brix, "brix", maximum=9000)
    temperature = (
        None
        if args.temperature_c is None
        else parse_scaled(
            args.temperature_c, "temperature-c", 10, minimum=1, maximum=1200
        )
    )
    volume_ml = (
        None
        if args.volume_l is None
        else parse_scaled(args.volume_l, "volume-l", 1000, minimum=1)
    )
    if volume_ml is not None and volume_ml > int(row["must_volume_ml"]):
        raise ValidationError(
            "measured volume exceeds the must that went into the"
            " kettle; evaporation only takes away"
        )
    if all(v is None for v in (brix, temperature, volume_ml)):
        raise ValidationError("a reading must measure something")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO saba_events (lot_id, event_on, kind,"
                " brix_centi, temperature_c_x10, volume_ml, notes,"
                " created_at) VALUES (?, ?, 'reading', ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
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
            "saba_lots",
            int(row["id"]),
            code=row["code"],
            brix=None if brix is None else format_scaled(brix, 100),
            temperature_c=(
                None if temperature is None else format_scaled(temperature, 10)
            ),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _cooking(store, args.code)
    finished_on = on_date(args)
    override = optional_text(args.override)
    cook_hours = parse_scaled(
        args.cook_hours, "cook-hours", 10, minimum=1, maximum=1000
    )
    if cook_hours < MIN_COOK_HOURS_X10 and not override:
        raise ValidationError(
            f"{format_scaled(cook_hours, 10)} hours at the fire is"
            " not a cook; saba needs"
            f" {format_scaled(MIN_COOK_HOURS_X10, 10)} hours and"
            " rushed saba is scorched saba -- record an --override"
        )
    final_brix = _centi(args.final_brix, "final-brix", minimum=1, maximum=9000)
    if final_brix is None:
        raise ValidationError("final-brix is required")
    if not TARGET_BRIX_CENTI[0] <= final_brix <= TARGET_BRIX_CENTI[1] and not override:
        raise ValidationError(
            f"final Brix {format_scaled(final_brix, 100)} is outside"
            f" the saba band {format_scaled(TARGET_BRIX_CENTI[0], 100)}-"
            f"{format_scaled(TARGET_BRIX_CENTI[1], 100)} without an"
            " --override"
        )
    target_brix = int(row["target_brix_centi"])
    if abs(final_brix - target_brix) > BRIX_TOLERANCE_CENTI and not override:
        raise ValidationError(
            f"final Brix {format_scaled(final_brix, 100)} is more"
            " than 3 points from the declared target"
            f" {format_scaled(target_brix, 100)}; the kettle was"
            " aimed at a different syrup -- record an --override"
        )
    va = _centi(args.va_g_l, "va-g-l", maximum=500)
    if va is None:
        raise ValidationError("va-g-l is required")
    if va > VA_CEILING_CENTI_G_L and not override:
        raise ValidationError(
            f"volatile acidity {format_scaled(va, 100)} g/L is past"
            " 0.40 g/L; this syrup fermented on the way and was"
            " never cooked at all -- record an --override"
        )
    final_ml = parse_scaled(args.final_volume_l, "final-volume-l", 1000, minimum=1)
    if final_ml >= int(row["must_volume_ml"]):
        raise ValidationError(
            "final volume is not under the must that went in;"
            " evaporation only takes away"
        )
    predicted_ml, _ = predicted(row)
    if abs(final_ml - predicted_ml) * 100 > predicted_ml * VOLUME_DRIFT_PCT and (
        not override
    ):
        raise ValidationError(
            f"final volume {format_scaled(final_ml, 1000)} L is more"
            f" than {VOLUME_DRIFT_PCT}% from the day-one prediction"
            f" {format_scaled(predicted_ml, 1000)} L; sugar is"
            " conserved, so the must recorded is not the must"
            " cooked -- record an --override"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE saba_lots SET status = 'finished',"
            " finished_on = ?, cook_hours_x10 = ?,"
            " final_volume_ml = ?, final_brix_centi = ?,"
            " final_va_centi_g_l = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                finished_on.isoformat(),
                cook_hours,
                final_ml,
                final_brix,
                va,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.finish",
            "saba_lots",
            int(row["id"]),
            code=row["code"],
            cook_hours=format_scaled(cook_hours, 10),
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
            "UPDATE saba_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "saba_lots",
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
        " FROM saba_lots l"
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
        "start_brix": [format_scaled(v, 100) for v in START_BRIX_CENTI],
        "target_brix": [format_scaled(v, 100) for v in TARGET_BRIX_CENTI],
        "reduction_ratio": [format_scaled(v, 10) for v in REDUCTION_RATIO_X10],
        "simmer_c": [format_scaled(v, 10) for v in SIMMER_C_X10],
        "min_cook_hours": format_scaled(MIN_COOK_HOURS_X10, 10),
        "brix_tolerance": format_scaled(BRIX_TOLERANCE_CENTI, 100),
        "volume_drift_pct": VOLUME_DRIFT_PCT,
        "va_ceiling_g_l": format_scaled(VA_CEILING_CENTI_G_L, 100),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM saba_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id"
        " ORDER BY l.started_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    cooking = [v for v in views if v["status"] == "cooking"]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        "cooking": len(cooking),
        "finished": len(finished),
        "finished_by_colour": {
            colour: sum(1 for v in finished if v["colour"] == colour)
            for colour in COLOURS
        },
        "scorched": [v for v in cooking if int(v["scorch_readings"]) > 0],
        "cooking_lots": cooking,
        "finished_volume_l": format_scaled(
            sum(
                int(row["final_volume_ml"] or 0)
                for row in rows
                if row["status"] == "finished"
            ),
            1000,
        ),
        "must_cooked_l": format_scaled(
            sum(
                int(row["must_volume_ml"])
                for row in rows
                if row["status"] == "finished"
            ),
            1000,
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "saba", help="must cooked down to syrup by evaporation"
    ).add_subparsers(dest="saba_command", required=True)
    p = top.add_parser("start", help="fire the kettle on fresh must")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--variety", required=True)
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--colour", required=True, choices=COLOURS)
    p.add_argument("--must-volume-l", required=True)
    p.add_argument("--start-brix", required=True)
    p.add_argument("--target-brix", required=True)
    p.add_argument("--on", help="fired YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("read", help="record a cooking reading")
    p.add_argument("code")
    p.add_argument("--brix")
    p.add_argument("--temperature-c")
    p.add_argument("--volume-l")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("finish", help="finish against target and prediction")
    p.add_argument("code")
    p.add_argument("--cook-hours", required=True)
    p.add_argument("--final-brix", required=True)
    p.add_argument("--va-g-l", required=True)
    p.add_argument("--final-volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list saba lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--colour", choices=COLOURS)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="colours, Brix bands and ratios")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="saba lots across colours")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
