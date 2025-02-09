"""Mistelle: fresh must muted with spirit before it can ferment.

A mistelle is not a fortified wine. Fortified wine ferments first
and is strengthened after; a mistelle never ferments at all --
fresh grape must is muted (mutage) with spirit the day it is
pressed, so the sugar of the fruit stays in the glass and the
spirit does all the keeping. Pineau des Charentes mutes must with
cognac, Floc de Gascogne with armagnac, ratafia with marc or grape
spirit, and each name carries its own arithmetic:

* A lot starts from a block and variety, in a barrel, cask or
  tank, with the must volume and Brix, the spirit volume,
  strength and kind recorded separately -- because everything
  that matters is derived from the blend, not declared. The
  spirit must be the style's own (cognac for pineau, armagnac
  for floc, marc or grape spirit for ratafia); muting pineau
  must with armagnac makes a fine drink with no name.
* The blend arithmetic is checked at mutage, not at bottling.
  Predicted alcohol is the spirit's alcohol spread over the
  whole blend, predicted residual sugar is the must sugar
  diluted by the spirit, and both must land inside the style
  bands on day one. The spirit share itself is banded too:
  under a seventh of the blend the must can still ferment,
  past a third it is spirit with grape flavouring.
* Ageing is a calendar per style -- floc rests briefly, pineau
  a year with months in wood, ratafia longer -- and readings
  track what the barrel does to the blend: alcohol drifting as
  the angels take their share, residual sugar, volatile acidity
  and temperature. Volatile acidity past 0.80 g/L in a muted
  must means something fermented that should not have.
* Finishing judges the calendar first, then the measured alcohol
  and sugar against the style bands, then against the day-one
  prediction: a finish more than a point and a half of alcohol
  from the mutage arithmetic means the blend recorded is not
  the blend in the barrel, and needs an override that says so.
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

LOT_STATUSES = ("ageing", "finished", "discarded")
STYLES = ("pineau", "floc", "ratafia")
SPIRIT_KINDS = ("cognac", "armagnac", "marc", "grape_spirit")
STYLE_SPIRITS: dict[str, tuple[str, ...]] = {
    "pineau": ("cognac",),
    "floc": ("armagnac",),
    "ratafia": ("marc", "grape_spirit"),
}
# Minimum ageing before the name is earned, months.
STYLE_MIN_MONTHS: dict[str, int] = {"pineau": 12, "floc": 6, "ratafia": 18}
# Alcohol band, centi-percent, predicted at mutage and measured
# at finishing.
STYLE_ABV_CENTI: dict[str, tuple[int, int]] = {
    "pineau": (1600, 2200),
    "floc": (1600, 1800),
    "ratafia": (1600, 2200),
}
# Residual sugar band, centi g/L.
STYLE_RS_CENTI_G_L: dict[str, tuple[int, int]] = {
    "pineau": (11000, 18000),
    "floc": (10000, 16000),
    "ratafia": (12000, 20000),
}
VESSEL_KINDS = ("barrel", "cask", "tank")
# Spirit share of the blend, percent x10.
SPIRIT_SHARE_PCT_X10 = (140, 340)
# Must Brix floor: thin must makes thin mistelle.
MUST_BRIX_FLOOR_CENTI = 2000
# Spirit strength floor: mutage spirit is cask strength work.
SPIRIT_ABV_FLOOR_CENTI = 5500
VA_CEILING_CENTI_G_L = 80  # 0.80 g/L
# Finish alcohol may drift this far from the mutage prediction.
ABV_DRIFT_TOLERANCE_CENTI = 150
HOT_C_X10 = 240

_audit = entity_auditor("mistelle")


def _centi(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=minimum, maximum=maximum)


def months_between(start: date, end: date) -> int:
    """Whole calendar months from start to end, never negative."""
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if end.day < start.day:
        months -= 1
    return max(months, 0)


def predicted(row: sqlite3.Row) -> tuple[int, int, int]:
    """Blend arithmetic: (total_ml, abv_centi, rs_centi_g_l)."""
    must_ml = int(row["must_volume_ml"])
    spirit_ml = int(row["spirit_volume_ml"])
    total_ml = must_ml + spirit_ml
    abv_centi = spirit_ml * int(row["spirit_abv_centi"]) // total_ml
    # Must sugar: one Brix point is roughly 10 g/L.
    must_sugar_centi = int(row["must_brix_centi"]) * 10
    rs_centi = must_ml * must_sugar_centi // total_ml
    return total_ml, abv_centi, rs_centi


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM mistelle_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "mistelle lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM mistelle_events WHERE lot_id = ?" " ORDER BY event_on, id",
        (lot_id,),
    )


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    started = parse_date(str(row["started_on"]))
    finished = parse_date(str(row["finished_on"])) if row["finished_on"] else None
    months = months_between(started, finished or today)
    style = str(row["style"])
    total_ml, abv_centi, rs_centi = predicted(row)
    spirit_share_x10 = int(row["spirit_volume_ml"]) * 1000 // total_ml
    measured = [int(e["volume_ml"]) for e in events if e["volume_ml"] is not None]
    return {
        "months_ageing": months,
        "min_months": STYLE_MIN_MONTHS[style],
        "calendar_earned": bool(months >= STYLE_MIN_MONTHS[style]),
        "blend_volume_l": format_scaled(total_ml, 1000),
        "spirit_share_pct": format_scaled(spirit_share_x10, 10),
        "predicted_abv_pct": format_scaled(abv_centi, 100),
        "predicted_rs_g_l": format_scaled(rs_centi, 100),
        "current_volume_l": (format_scaled(measured[-1], 1000) if measured else None),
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
        ("must_volume_ml", "must_volume_l", 1000),
        ("must_brix_centi", "must_brix", 100),
        ("spirit_volume_ml", "spirit_volume_l", 1000),
        ("spirit_abv_centi", "spirit_abv_pct", 100),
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
            f"vessel {vessel['code']} is a {vessel['kind']}; mistelle"
            " ages in a barrel, cask or tank"
        )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it cannot"
            " hold an ageing lot"
        )
    style = require_choice(args.style, "style", STYLES)
    spirit_kind = require_choice(args.spirit_kind, "spirit-kind", SPIRIT_KINDS)
    if spirit_kind not in STYLE_SPIRITS[style]:
        raise ValidationError(
            f"{style} is muted with"
            f" {' or '.join(STYLE_SPIRITS[style])}, not {spirit_kind};"
            " the wrong spirit makes a fine drink with no name"
        )
    must_ml = parse_scaled(args.must_volume_l, "must-volume-l", 1000, minimum=1)
    must_brix = _centi(args.must_brix, "must-brix", minimum=1, maximum=6000)
    if must_brix is None:
        raise ValidationError("must-brix is required")
    if must_brix < MUST_BRIX_FLOOR_CENTI:
        raise ValidationError(
            f"must at {format_scaled(must_brix, 100)} Brix is under"
            " the 20 Brix floor; thin must makes thin mistelle"
        )
    spirit_ml = parse_scaled(args.spirit_volume_l, "spirit-volume-l", 1000, minimum=1)
    spirit_abv = _centi(args.spirit_abv_pct, "spirit-abv-pct", minimum=1, maximum=9600)
    if spirit_abv is None:
        raise ValidationError("spirit-abv-pct is required")
    if spirit_abv < SPIRIT_ABV_FLOOR_CENTI:
        raise ValidationError(
            f"spirit at {format_scaled(spirit_abv, 100)}% is under"
            " the 55% mutage floor; weak spirit cannot stop a"
            " fermentation, it can only join one"
        )
    total_ml = must_ml + spirit_ml
    if total_ml > int(vessel["capacity_ml"]):
        raise ValidationError(
            f"blend {format_scaled(total_ml, 1000)} L does not fit"
            f" vessel {vessel['code']} at"
            f" {format_scaled(int(vessel['capacity_ml']), 1000)} L"
        )
    share_x10 = spirit_ml * 1000 // total_ml
    low_share, high_share = SPIRIT_SHARE_PCT_X10
    if not low_share <= share_x10 <= high_share:
        raise ValidationError(
            f"spirit share {format_scaled(share_x10, 10)}% is outside"
            f" {format_scaled(low_share, 10)}-"
            f"{format_scaled(high_share, 10)}%; under a seventh the"
            " must can still ferment, past a third it is spirit"
            " with grape flavouring"
        )
    abv_centi = spirit_ml * spirit_abv // total_ml
    abv_low, abv_high = STYLE_ABV_CENTI[style]
    if not abv_low <= abv_centi <= abv_high:
        raise ValidationError(
            f"predicted alcohol {format_scaled(abv_centi, 100)}% is"
            f" outside the {style} band"
            f" {format_scaled(abv_low, 100)}-"
            f"{format_scaled(abv_high, 100)}%; the blend arithmetic"
            " is checked at mutage, not discovered at bottling"
        )
    rs_centi = must_ml * (must_brix * 10) // total_ml
    rs_low, rs_high = STYLE_RS_CENTI_G_L[style]
    if not rs_low <= rs_centi <= rs_high:
        raise ValidationError(
            f"predicted residual sugar {format_scaled(rs_centi, 100)}"
            f" g/L is outside the {style} band"
            f" {format_scaled(rs_low, 100)}-"
            f"{format_scaled(rs_high, 100)} g/L; riper must or a"
            " different spirit share, before the spirit goes in"
        )
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO mistelle_lots (code, block_id, variety_id,"
                " vessel_id, vintage, style, must_volume_ml,"
                " must_brix_centi, spirit_kind, spirit_volume_ml,"
                " spirit_abv_centi, started_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    int(variety["id"]),
                    int(vessel["id"]),
                    vintage,
                    style,
                    must_ml,
                    must_brix,
                    spirit_kind,
                    spirit_ml,
                    spirit_abv,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"mistelle lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "mistelle_lots",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            variety=variety["name"],
            vessel=vessel["code"],
            style=style,
            spirit_kind=spirit_kind,
            predicted_abv_pct=format_scaled(abv_centi, 100),
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def _ageing(store: Store, ref: str) -> sqlite3.Row:
    row = get_lot(store, ref)
    if row["status"] != "ageing":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; readings belong"
            " to mistelle still ageing"
        )
    return row


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _ageing(store, args.code)
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the mutage")
    abv = _centi(args.abv_pct, "abv-pct", maximum=3000)
    rs = _centi(args.residual_sugar_g_l, "residual-sugar-g-l", maximum=40000)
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
    if all(v is None for v in (abv, rs, va, temperature, volume_ml)):
        raise ValidationError("a reading must measure something")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO mistelle_events (lot_id, event_on, kind,"
                " abv_centi, rs_centi_g_l, va_centi_g_l,"
                " temperature_c_x10, volume_ml, notes, created_at)"
                " VALUES (?, ?, 'reading', ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    abv,
                    rs,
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
            "mistelle_lots",
            int(row["id"]),
            code=row["code"],
            abv_pct=None if abv is None else format_scaled(abv, 100),
            va_g_l=None if va is None else format_scaled(va, 100),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _ageing(store, args.code)
    finished_on = on_date(args)
    override = optional_text(args.override)
    style = str(row["style"])
    months = months_between(parse_date(str(row["started_on"])), finished_on)
    if months < STYLE_MIN_MONTHS[style] and not override:
        raise ValidationError(
            f"{months} months is not {style}; the name needs"
            f" {STYLE_MIN_MONTHS[style]} months -- finishing early"
            " needs an --override recording the lesser name"
        )
    final_abv = _centi(args.final_abv_pct, "final-abv-pct", minimum=1, maximum=3000)
    if final_abv is None:
        raise ValidationError("final-abv-pct is required")
    abv_low, abv_high = STYLE_ABV_CENTI[style]
    if not abv_low <= final_abv <= abv_high and not override:
        raise ValidationError(
            f"alcohol {format_scaled(final_abv, 100)}% is outside"
            f" the {style} band {format_scaled(abv_low, 100)}-"
            f"{format_scaled(abv_high, 100)}% without an --override"
        )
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
    va = _centi(args.va_g_l, "va-g-l", maximum=500)
    if va is None:
        raise ValidationError("va-g-l is required")
    if va > VA_CEILING_CENTI_G_L and not override:
        raise ValidationError(
            f"volatile acidity {format_scaled(va, 100)} g/L is past"
            " 0.80 g/L; something fermented that should not have"
            " -- record an --override"
        )
    total_ml, predicted_abv, _ = predicted(row)
    if abs(final_abv - predicted_abv) > ABV_DRIFT_TOLERANCE_CENTI and not override:
        raise ValidationError(
            f"final alcohol {format_scaled(final_abv, 100)}% is more"
            f" than 1.5 points from the mutage prediction"
            f" {format_scaled(predicted_abv, 100)}%; the blend"
            " recorded is not the blend in the barrel -- record an"
            " --override"
        )
    final_ml = parse_scaled(args.final_volume_l, "final-volume-l", 1000, minimum=1)
    if final_ml > total_ml:
        raise ValidationError(
            "final volume exceeds the muted blend; ageing does not" " create mistelle"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE mistelle_lots SET status = 'finished',"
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
            "mistelle_lots",
            int(row["id"]),
            code=row["code"],
            months_ageing=months,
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
            "UPDATE mistelle_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "mistelle_lots",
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
        " FROM mistelle_lots l"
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
                "spirits": list(STYLE_SPIRITS[style]),
                "min_months": STYLE_MIN_MONTHS[style],
                "abv_pct": [format_scaled(v, 100) for v in STYLE_ABV_CENTI[style]],
                "residual_sugar_g_l": [
                    format_scaled(v, 100) for v in STYLE_RS_CENTI_G_L[style]
                ],
            }
            for style in STYLES
        },
        "spirit_share_pct": [format_scaled(v, 10) for v in SPIRIT_SHARE_PCT_X10],
        "must_brix_floor": format_scaled(MUST_BRIX_FLOOR_CENTI, 100),
        "spirit_abv_floor_pct": format_scaled(SPIRIT_ABV_FLOOR_CENTI, 100),
        "va_ceiling_g_l": format_scaled(VA_CEILING_CENTI_G_L, 100),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, b.code AS block_code, v.name AS variety_name,"
        " v.color AS variety_color, ve.code AS vessel_code,"
        " ve.kind AS vessel_kind, ve.capacity_ml AS vessel_capacity_ml"
        " FROM mistelle_lots l"
        " JOIN blocks b ON b.id = l.block_id"
        " JOIN varieties v ON v.id = l.variety_id"
        " JOIN vessels ve ON ve.id = l.vessel_id"
        " ORDER BY l.started_on, l.id"
    )
    views = [lot_view(store, row, as_of) for row in rows]
    ageing = [v for v in views if v["status"] == "ageing"]
    finished = [v for v in views if v["status"] == "finished"]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        "ageing": len(ageing),
        "finished": len(finished),
        "finished_by_style": {
            style: sum(1 for v in finished if v["style"] == style) for style in STYLES
        },
        "calendar_earned": [v for v in ageing if v["calendar_earned"]],
        "ageing_lots": ageing,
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
        "mistelle", help="must muted with spirit: pineau, floc, ratafia"
    ).add_subparsers(dest="mistelle_command", required=True)
    p = top.add_parser("start", help="mute fresh must with spirit")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--variety", required=True)
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--must-volume-l", required=True)
    p.add_argument("--must-brix", required=True)
    p.add_argument("--spirit-kind", required=True, choices=SPIRIT_KINDS)
    p.add_argument("--spirit-volume-l", required=True)
    p.add_argument("--spirit-abv-pct", required=True)
    p.add_argument("--on", help="muted YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("read", help="record an ageing reading")
    p.add_argument("code")
    p.add_argument("--abv-pct")
    p.add_argument("--residual-sugar-g-l")
    p.add_argument("--va-g-l")
    p.add_argument("--temperature-c")
    p.add_argument("--volume-l")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("finish", help="finish against calendar and blend")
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
    p = top.add_parser("list", help="list mistelle lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--style", choices=STYLES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="style spirits, calendars and bands")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="mistelle lots across styles")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
