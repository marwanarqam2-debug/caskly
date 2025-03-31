"""Cold soak: must held cold before fermentation is allowed.

A cold soak (pre-fermentation maceration) keeps crushed grapes
cold enough that yeast cannot start, while water -- not alcohol
-- does the extracting: colour and aroma precursors come out of
the skins without the harsh tannin alcohol would pull. The
whole technique is a held breath, and the record is about not
letting it slip:

* The soak starts cold, in a tank, for a declared purpose:
  colour for reds, aroma for whites, texture between. Purpose
  bands the calendar -- aroma is days, colour is the better
  part of a week -- because extraction that helps on day three
  is spoilage risk by day ten.
* Sulphur dioxide at crush only protects in its molecular form,
  and the molecular fraction collapses as pH rises:
  molecular SO2 is free SO2 over one plus ten to the
  (pH - 1.81). A dose that protects a pH 3.3 must is nearly
  homeopathic at pH 3.9, so the molecular figure -- not the
  dose -- is what is banded at the start.
* Readings watch the two failure modes: temperature creeping
  out of the cold band, which invites wild yeast and acetic
  bacteria into an unprotected must, and anthocyanin that stops
  climbing or falls, which means the skins have given what
  they had. A colour soak must show the colour actually gained.
* Inoculation ends the soak deliberately: the must is warmed
  into the fermentation band -- a real rise from soak
  temperature, not a nudge -- and pitched. Handover then
  requires proof the ferment actually started: Brix falling
  within days, volatile acidity still low, volume accounted.
"""

from __future__ import annotations

import argparse
import math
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

LOT_STATUSES = ("soaking", "inoculated", "finished", "discarded")
PURPOSES = ("colour", "aroma", "texture")
YEASTS = ("rc212", "d254", "ec1118", "qa23", "bm45")
# A soak is held in a jacketed tank; skins do not soak in wood.
VESSEL_KINDS = ("tank",)
# Soak calendar per purpose, days.
SOAK_DAYS = {
    "colour": (3, 10),
    "aroma": (1, 5),
    "texture": (2, 7),
}
# Cold band for the soak, degrees C x10.
COLD_C_X10 = (40, 120)
# Free SO2 dose at crush, mg/L x10.
FREE_SO2_X10 = (200, 600)
# Must pH band, x100.
PH_X100 = (300, 400)
# Molecular SO2 band, mg/L x100: the form that actually protects.
MOLECULAR_SO2_X100 = (40, 100)
# pKa of sulphurous acid's first dissociation.
SO2_PKA = 1.81
# Inoculation temperature band, degrees C x10, and the minimum
# rise from the soak temperature that counts as warming.
INOCULATION_C_X10 = (160, 240)
MIN_WARMING_RISE_C_X10 = 50
# Warm readings tolerated before spoilage risk needs an override.
MAX_WARM_READINGS = 1
# Volatile acidity ceilings, g/L x100: at inoculation, at handover.
VA_INOCULATION_CENTI = 60
VA_FINISH_CENTI = 90
# Colour soak must gain at least this much anthocyanin, percent.
MIN_COLOUR_GAIN_PCT = 20
# Handover: days after inoculation, and Brix that must have fallen.
HANDOVER_DAYS = (1, 5)
MIN_BRIX_DROP_X10 = 20
# Volume may fall this far under the must, percent.
VOLUME_LOSS_PCT = 3

_audit = entity_auditor("coldsoak")


def molecular_so2_x100(free_so2_x10: int, ph_x100: int) -> int:
    """Molecular SO2, mg/L x100, from free SO2 and pH.

    Only the molecular fraction crosses microbial membranes;
    it is free SO2 divided by one plus ten to the (pH - pKa).
    """
    free = free_so2_x10 / 10
    fraction = 1 / (1 + math.pow(10, ph_x100 / 100 - SO2_PKA))
    return round(free * fraction * 100)


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM coldsoak_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "cold soak lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM coldsoak_events WHERE lot_id = ? ORDER BY event_on, id",
        (lot_id,),
    )


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    started = parse_date(str(row["started_on"]))
    inoculated = parse_date(str(row["inoculated_on"])) if row["inoculated_on"] else None
    finished = parse_date(str(row["finished_on"])) if row["finished_on"] else None
    anthocyanin = [
        int(e["anthocyanin_x10"]) for e in events if e["anthocyanin_x10"] is not None
    ]
    gain = None
    if len(anthocyanin) >= 2 and anthocyanin[0] > 0:
        gain = (anthocyanin[-1] - anthocyanin[0]) * 100 // anthocyanin[0]
    return {
        "days_soaking": max(((inoculated or today) - started).days, 0),
        "days_since_inoculated": (
            max(((finished or today) - inoculated).days, 0) if inoculated else 0
        ),
        "molecular_so2_mg_l": format_scaled(
            molecular_so2_x100(int(row["free_so2_x10"]), int(row["ph_x100"])),
            100,
        ),
        "latest_anthocyanin_mg_l": (
            format_scaled(anthocyanin[-1], 10) if anthocyanin else None
        ),
        "anthocyanin_gain_pct": gain,
        "warm_readings": sum(
            1
            for e in events
            if e["temperature_c_x10"] is not None
            and int(e["temperature_c_x10"]) > COLD_C_X10[1]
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
        ("initial_temperature_c_x10", "initial_temperature_c", 10),
        ("free_so2_x10", "free_so2_mg_l", 10),
        ("ph_x100", "ph", 100),
        ("initial_brix_x10", "initial_brix", 10),
        ("inoculation_temperature_c_x10", "inoculation_temperature_c", 10),
        ("final_volume_ml", "final_volume_l", 1000),
        ("final_brix_x10", "final_brix", 10),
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
            f"vessel {vessel['code']} is a {vessel['kind']}; a cold"
            " soak is held in a jacketed tank"
        )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it"
            " cannot hold a soaking lot"
        )
    purpose = require_choice(args.purpose, "purpose", PURPOSES)
    must_ml = parse_scaled(args.must_volume_l, "must-volume-l", 1000, minimum=1)
    if must_ml > int(vessel["capacity_ml"]):
        raise ValidationError(
            f"must {format_scaled(must_ml, 1000)} L does not fit"
            f" vessel {vessel['code']} at"
            f" {format_scaled(int(vessel['capacity_ml']), 1000)} L"
        )
    temperature = parse_scaled(args.temperature_c, "temperature-c", 10, maximum=400)
    if not COLD_C_X10[0] <= temperature <= COLD_C_X10[1]:
        raise ValidationError(
            f"must at {format_scaled(temperature, 10)} C is not a"
            f" cold soak; the band is {format_scaled(COLD_C_X10[0], 10)}-"
            f"{format_scaled(COLD_C_X10[1], 10)} C, cold enough that"
            " yeast cannot start"
        )
    free_so2 = parse_scaled(
        args.free_so2_mg_l,
        "free-so2-mg-l",
        10,
        minimum=FREE_SO2_X10[0],
        maximum=FREE_SO2_X10[1],
    )
    ph = parse_scaled(args.ph, "ph", 100, minimum=PH_X100[0], maximum=PH_X100[1])
    molecular = molecular_so2_x100(free_so2, ph)
    if not MOLECULAR_SO2_X100[0] <= molecular <= MOLECULAR_SO2_X100[1]:
        raise ValidationError(
            f"free SO2 {format_scaled(free_so2, 10)} mg/L at pH"
            f" {format_scaled(ph, 100)} gives molecular SO2"
            f" {format_scaled(molecular, 100)} mg/L, outside"
            f" {format_scaled(MOLECULAR_SO2_X100[0], 100)}-"
            f"{format_scaled(MOLECULAR_SO2_X100[1], 100)} mg/L; the"
            " dose is not the protection, the molecular fraction is"
        )
    brix = parse_scaled(args.brix, "brix", 10, minimum=150, maximum=320)
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO coldsoak_lots (code, vessel_id, vintage,"
                " purpose, must_volume_ml, initial_temperature_c_x10,"
                " free_so2_x10, ph_x100, initial_brix_x10, started_on,"
                " notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(vessel["id"]),
                    vintage,
                    purpose,
                    must_ml,
                    temperature,
                    free_so2,
                    ph,
                    brix,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"cold soak lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "coldsoak_lots",
            int(cur.lastrowid or 0),
            code=code,
            vessel=vessel["code"],
            purpose=purpose,
            molecular_so2_mg_l=format_scaled(molecular, 100),
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "soaking":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; readings belong"
            " to a must still soaking cold"
        )
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the soak")
    temperature = (
        None
        if args.temperature_c is None
        else parse_scaled(args.temperature_c, "temperature-c", 10, maximum=400)
    )
    anthocyanin = (
        None
        if args.anthocyanin_mg_l is None
        else parse_scaled(args.anthocyanin_mg_l, "anthocyanin-mg-l", 10, maximum=20000)
    )
    va = (
        None
        if args.va_g_l is None
        else parse_scaled(args.va_g_l, "va-g-l", 100, maximum=500)
    )
    if all(v is None for v in (temperature, anthocyanin, va)):
        raise ValidationError("a reading must measure something")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO coldsoak_events (lot_id, event_on, kind,"
                " temperature_c_x10, anthocyanin_x10, va_centi_g_l,"
                " notes, created_at)"
                " VALUES (?, ?, 'reading', ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    temperature,
                    anthocyanin,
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
            "coldsoak_lots",
            int(row["id"]),
            code=row["code"],
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def inoculate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "soaking":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; inoculation ends" " a soak, once"
        )
    inoculated_on = on_date(args)
    override = optional_text(args.override)
    purpose = str(row["purpose"])
    days = (inoculated_on - parse_date(str(row["started_on"]))).days
    low_days, high_days = SOAK_DAYS[purpose]
    if not low_days <= days <= high_days and not override:
        raise ValidationError(
            f"{days} days soaking is outside the {purpose} calendar"
            f" of {low_days}-{high_days} days; extraction that helps"
            " early is spoilage risk late -- record an --override"
        )
    temperature = parse_scaled(args.temperature_c, "temperature-c", 10, maximum=400)
    if not INOCULATION_C_X10[0] <= temperature <= INOCULATION_C_X10[1]:
        raise ValidationError(
            f"must at {format_scaled(temperature, 10)} C is outside"
            f" the inoculation band"
            f" {format_scaled(INOCULATION_C_X10[0], 10)}-"
            f"{format_scaled(INOCULATION_C_X10[1], 10)} C; pitched"
            " cold, the yeast sleeps while spoilage wakes"
        )
    rise = temperature - int(row["initial_temperature_c_x10"])
    if rise < MIN_WARMING_RISE_C_X10 and not override:
        raise ValidationError(
            f"warming of {format_scaled(rise, 10)} C from the soak"
            " temperature is a nudge, not a warming; the must must"
            " actually leave the cold -- record an --override"
        )
    yeast = require_choice(args.yeast, "yeast", YEASTS)
    state = lot_state(store, row, inoculated_on)
    if int(state["events"]) == 0 and not override:
        raise ValidationError(
            "no readings during the soak; an unmonitored must is"
            " not a cold soak, it is a hope -- record an --override"
        )
    if int(state["warm_readings"]) > MAX_WARM_READINGS and not override:
        raise ValidationError(
            f"{state['warm_readings']} readings above the cold band;"
            " the must sat warm and unprotected -- record an"
            " --override"
        )
    events = _events(store, int(row["id"]))
    va_readings = [
        int(e["va_centi_g_l"]) for e in events if e["va_centi_g_l"] is not None
    ]
    if va_readings and va_readings[-1] > VA_INOCULATION_CENTI and not override:
        raise ValidationError(
            f"volatile acidity {format_scaled(va_readings[-1], 100)}"
            " g/L before inoculation; acetic bacteria got there"
            " first -- record an --override"
        )
    if purpose == "colour" and not override:
        gain = state["anthocyanin_gain_pct"]
        if gain is None or int(gain) < MIN_COLOUR_GAIN_PCT:
            raise ValidationError(
                "a colour soak must show colour gained: anthocyanin"
                f" up at least {MIN_COLOUR_GAIN_PCT}% across the"
                " readings -- record an --override"
            )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE coldsoak_lots SET status = 'inoculated',"
            " inoculated_on = ?, inoculation_temperature_c_x10 = ?,"
            " yeast = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                inoculated_on.isoformat(),
                temperature,
                yeast,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.inoculate",
            "coldsoak_lots",
            int(row["id"]),
            code=row["code"],
            yeast=yeast,
            days_soaking=days,
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), inoculated_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "inoculated":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; only an inoculated"
            " lot can hand over to fermentation"
        )
    finished_on = on_date(args)
    override = optional_text(args.override)
    days = (finished_on - parse_date(str(row["inoculated_on"]))).days
    if not HANDOVER_DAYS[0] <= days <= HANDOVER_DAYS[1] and not override:
        raise ValidationError(
            f"{days} days since inoculation is outside the handover"
            f" window of {HANDOVER_DAYS[0]}-{HANDOVER_DAYS[1]} days;"
            " a ferment that has not shown itself by then is stuck"
            " -- record an --override"
        )
    brix = parse_scaled(args.brix, "brix", 10, maximum=320)
    drop = int(row["initial_brix_x10"]) - brix
    if drop < MIN_BRIX_DROP_X10 and not override:
        raise ValidationError(
            f"Brix fell {format_scaled(drop, 10)} from"
            f" {format_scaled(int(row['initial_brix_x10']), 10)}; the"
            f" yeast must show at least"
            f" {format_scaled(MIN_BRIX_DROP_X10, 10)} Brix consumed"
            " before handover -- record an --override"
        )
    va = parse_scaled(args.va_g_l, "va-g-l", 100, maximum=500)
    if va > VA_FINISH_CENTI and not override:
        raise ValidationError(
            f"volatile acidity {format_scaled(va, 100)} g/L is past"
            f" the {format_scaled(VA_FINISH_CENTI, 100)} g/L ceiling"
            " -- record an --override"
        )
    final_ml = parse_scaled(args.final_volume_l, "final-volume-l", 1000, minimum=1)
    must_ml = int(row["must_volume_ml"])
    if final_ml > must_ml:
        raise ValidationError("final volume exceeds the must; a soak creates nothing")
    if final_ml * 100 < must_ml * (100 - VOLUME_LOSS_PCT) and not override:
        raise ValidationError(
            f"final volume {format_scaled(final_ml, 1000)} L lost"
            f" more than {VOLUME_LOSS_PCT}% of the must -- record an"
            " --override"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE coldsoak_lots SET status = 'finished',"
            " finished_on = ?, final_volume_ml = ?,"
            " final_brix_x10 = ?, final_va_centi_g_l = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                finished_on.isoformat(),
                final_ml,
                brix,
                va,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.finish",
            "coldsoak_lots",
            int(row["id"]),
            code=row["code"],
            brix_drop=format_scaled(drop, 10),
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
            "UPDATE coldsoak_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "coldsoak_lots",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"lot": lot_view(store, get_lot(store, args.code))}


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM coldsoak_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND l.status = ?"
        params.append(require_choice(args.status, "status", LOT_STATUSES))
    if args.purpose:
        sql += " AND l.purpose = ?"
        params.append(require_choice(args.purpose, "purpose", PURPOSES))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY l.started_on DESC, l.id DESC", tuple(params))
    return {"lots": [lot_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "purposes": {
            purpose: {"soak_days": list(SOAK_DAYS[purpose])} for purpose in PURPOSES
        },
        "yeasts": list(YEASTS),
        "cold_c": [format_scaled(v, 10) for v in COLD_C_X10],
        "free_so2_mg_l": [format_scaled(v, 10) for v in FREE_SO2_X10],
        "molecular_so2_mg_l": [format_scaled(v, 100) for v in MOLECULAR_SO2_X100],
        "inoculation_c": [format_scaled(v, 10) for v in INOCULATION_C_X10],
        "min_colour_gain_pct": MIN_COLOUR_GAIN_PCT,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM coldsoak_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id"
        " ORDER BY l.started_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        "soaking": sum(1 for v in views if v["status"] == "soaking"),
        "inoculated": sum(1 for v in views if v["status"] == "inoculated"),
        "finished": len(finished),
        "finished_by_purpose": {
            purpose: sum(1 for v in finished if v["purpose"] == purpose)
            for purpose in PURPOSES
        },
        "warm": [
            v for v in views if v["status"] == "soaking" and int(v["warm_readings"]) > 0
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
        "coldsoak", help="must held cold before fermentation"
    ).add_subparsers(dest="coldsoak_command", required=True)
    p = top.add_parser("start", help="put crushed must on a cold soak")
    p.add_argument("code")
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--purpose", required=True, choices=PURPOSES)
    p.add_argument("--must-volume-l", required=True)
    p.add_argument("--temperature-c", required=True)
    p.add_argument("--free-so2-mg-l", required=True)
    p.add_argument("--ph", required=True)
    p.add_argument("--brix", required=True)
    p.add_argument("--on", help="soak started YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("read", help="record a soak reading")
    p.add_argument("code")
    p.add_argument("--temperature-c")
    p.add_argument("--anthocyanin-mg-l")
    p.add_argument("--va-g-l")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("inoculate", help="warm and pitch yeast, ending the soak")
    p.add_argument("code")
    p.add_argument("--temperature-c", required=True)
    p.add_argument("--yeast", required=True, choices=YEASTS)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="inoculated YYYY-MM-DD")
    p.set_defaults(handler=inoculate)
    p = top.add_parser("finish", help="hand over to fermentation")
    p.add_argument("code")
    p.add_argument("--brix", required=True)
    p.add_argument("--va-g-l", required=True)
    p.add_argument("--final-volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="handed over YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list cold soak lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--purpose", choices=PURPOSES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="purposes, bands and calendars")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="cold soaks across purposes")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
