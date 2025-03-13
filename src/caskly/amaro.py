"""Amaro: botanicals macerated in spirit, sweetened to style.

Amaro is the bitter end of the cellar: roots, barks, peels and
herbs steeped in spirit until the liquid is dark with them,
then sweetened and rested until the bitterness rounds. Every
house guards its recipe; what can be recorded honestly is the
arithmetic and the calendar:

* A lot starts from a base spirit in a tank, a style, and a
  botanical count. Style is a contract: an aperitivo is light
  and bright, a digestivo darker and sweeter, a fernet is
  barely sweetened at all and strong enough to stand alone,
  an alpino sits between. Each style bands the finished
  alcohol, the sugar and the maceration calendar, and the base
  spirit must start stronger than the style can finish,
  because sweetening and dilution only ever bring strength
  down.
* Maceration is readings: temperature in the cellar band,
  colour deepening on a declared scale, bitterness units
  climbing toward the style's floor. A reading whose
  bitterness falls means the botanicals came out early or
  water went in; a hot cellar cooks the aromatics the recipe
  was built on.
* Sweetening is a recorded event, once, after the maceration
  calendar is earned: sugar in grams per litre of final
  volume and the water that carries it, with the dilution
  arithmetic derived -- final alcohol is base alcohol times
  base volume over final volume, and it must land in the
  style band before the event is accepted, not discovered at
  bottling.
* Finishing judges the rest after sweetening, then alcohol
  and sugar against the style bands and against the sweetening
  prediction, bitterness against its floor, and final volume
  against the base-plus-syrup account: amaro gains volume
  exactly once, at sweetening, and loses a little to the
  botanicals it leaves behind.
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

LOT_STATUSES = ("macerating", "resting", "finished", "discarded")
STYLES = ("aperitivo", "digestivo", "fernet", "alpino")
BASES = ("grape-spirit", "neutral-spirit", "wine-spirit", "grappa")
# Maceration happens in tank; botanicals do not steep in wood.
VESSEL_KINDS = ("tank",)
# Finished alcohol band per style, percent x100.
ALCOHOL_CENTI = {
    "aperitivo": (1100, 1600),
    "digestivo": (1600, 2400),
    "fernet": (3500, 4500),
    "alpino": (1800, 2800),
}
# Finished sugar band per style, g/L x10.
SUGAR_X10 = {
    "aperitivo": (1000, 2500),
    "digestivo": (1500, 3500),
    "fernet": (0, 500),
    "alpino": (800, 2000),
}
# Minimum maceration days per style.
MIN_MACERATION_DAYS = {
    "aperitivo": 14,
    "digestivo": 30,
    "fernet": 45,
    "alpino": 21,
}
# Bitterness floor per style, units x10.
BITTERNESS_FLOOR_X10 = {
    "aperitivo": 100,
    "digestivo": 200,
    "fernet": 500,
    "alpino": 250,
}
# Botanical count band: a recipe, not a garnish.
BOTANICALS = (5, 60)
# Cellar band for maceration readings, degrees C x10.
CELLAR_C_X10 = (100, 260)
# Minimum rest after sweetening, days.
MIN_REST_DAYS = 30
# Final alcohol may drift this far from the dilution prediction, centi.
ALCOHOL_TOLERANCE_CENTI = 50
# Final volume may fall this far under base plus syrup, percent.
VOLUME_LOSS_PCT = 10

_audit = entity_auditor("amaro")


def _centi(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=minimum, maximum=maximum)


def _deci(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 10, minimum=minimum, maximum=maximum)


def predicted_alcohol(row: sqlite3.Row) -> int | None:
    """Dilution arithmetic at sweetening, centi percent.

    Alcohol is conserved while syrup and water arrive, so the
    finished strength is the base strength scaled by base over
    final volume. ``None`` until the lot is sweetened.
    """
    if row["sweetened_volume_ml"] is None:
        return None
    return (
        int(row["base_alcohol_centi"])
        * int(row["base_volume_ml"])
        // int(row["sweetened_volume_ml"])
    )


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM amaro_lots l"
        " JOIN vessels ve ON ve.id = l.vessel_id",
        ref,
        "amaro lot",
        key="l.code",
    )


def _events(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM amaro_events WHERE lot_id = ? ORDER BY event_on, id",
        (lot_id,),
    )


def lot_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    events = _events(store, int(row["id"]))
    started = parse_date(str(row["started_on"]))
    sweetened = parse_date(str(row["sweetened_on"])) if row["sweetened_on"] else None
    finished = parse_date(str(row["finished_on"])) if row["finished_on"] else None
    bitterness = [
        int(e["bitterness_x10"]) for e in events if e["bitterness_x10"] is not None
    ]
    predicted = predicted_alcohol(row)
    return {
        "days_macerating": max(((sweetened or today) - started).days, 0),
        "days_resting": (
            max(((finished or today) - sweetened).days, 0) if sweetened else 0
        ),
        "predicted_alcohol_pct": (
            None if predicted is None else format_scaled(predicted, 100)
        ),
        "latest_bitterness": (
            format_scaled(bitterness[-1], 10) if bitterness else None
        ),
        "bitterness_falls": sum(
            1
            for earlier, later in zip(bitterness, bitterness[1:], strict=False)
            if later < earlier
        ),
        "hot_readings": sum(
            1
            for e in events
            if e["temperature_c_x10"] is not None
            and int(e["temperature_c_x10"]) > CELLAR_C_X10[1]
        ),
        "events": len(events),
    }


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("vessel_capacity_ml", None)
    for field, label, scale in (
        ("base_volume_ml", "base_volume_l", 1000),
        ("base_alcohol_centi", "base_alcohol_pct", 100),
        ("sweetened_volume_ml", "sweetened_volume_l", 1000),
        ("sugar_x10", "sugar_g_l", 10),
        ("final_volume_ml", "final_volume_l", 1000),
        ("final_alcohol_centi", "final_alcohol_pct", 100),
        ("final_sugar_x10", "final_sugar_g_l", 10),
        ("final_bitterness_x10", "final_bitterness", 10),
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
            f"vessel {vessel['code']} is a {vessel['kind']};"
            " botanicals macerate in a tank, never in wood"
        )
    if vessel["status"] in ("cleaning", "maintenance", "retired"):
        raise TransitionError(
            f"vessel {vessel['code']} is {vessel['status']}; it"
            " cannot hold a macerating lot"
        )
    style = require_choice(args.style, "style", STYLES)
    base = require_choice(args.base, "base", BASES)
    botanicals = parse_scaled(args.botanicals, "botanicals", 1, minimum=1, maximum=500)
    if not BOTANICALS[0] <= botanicals <= BOTANICALS[1]:
        raise ValidationError(
            f"{botanicals} botanicals is outside"
            f" {BOTANICALS[0]}-{BOTANICALS[1]}; amaro is a recipe,"
            " not a garnish, and past the band nobody can taste"
            " the house style"
        )
    base_ml = parse_scaled(args.base_volume_l, "base-volume-l", 1000, minimum=1)
    if base_ml > int(vessel["capacity_ml"]):
        raise ValidationError(
            f"base spirit {format_scaled(base_ml, 1000)} L does not"
            f" fit vessel {vessel['code']} at"
            f" {format_scaled(int(vessel['capacity_ml']), 1000)} L"
        )
    base_alcohol = _centi(
        args.base_alcohol_pct, "base-alcohol-pct", minimum=1, maximum=9600
    )
    if base_alcohol is None:
        raise ValidationError("base-alcohol-pct is required")
    ceiling = ALCOHOL_CENTI[style][1]
    if base_alcohol <= ceiling:
        raise ValidationError(
            f"base spirit at {format_scaled(base_alcohol, 100)}% is"
            f" not stronger than a {style} may finish"
            f" ({format_scaled(ceiling, 100)}%); sweetening only"
            " brings strength down, so the base must start above"
            " the band"
        )
    vintage = parse_scaled(args.vintage, "vintage", 1, minimum=1900, maximum=2200)
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO amaro_lots (code, vessel_id, vintage,"
                " style, base, botanicals, base_volume_ml,"
                " base_alcohol_centi, started_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(vessel["id"]),
                    vintage,
                    style,
                    base,
                    botanicals,
                    base_ml,
                    base_alcohol,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"amaro lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "lot.start",
            "amaro_lots",
            int(cur.lastrowid or 0),
            code=code,
            vessel=vessel["code"],
            style=style,
            base=base,
            botanicals=botanicals,
        )
    return {"lot": lot_view(store, get_lot(store, code), started_on)}


def read(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "macerating":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; readings belong"
            " to botanicals still macerating"
        )
    event_on = on_date(args)
    if event_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the maceration")
    bitterness = _deci(args.bitterness, "bitterness", maximum=2000)
    temperature = _deci(args.temperature_c, "temperature-c", maximum=600)
    colour = (
        None
        if args.colour is None
        else parse_scaled(args.colour, "colour", 1, minimum=1, maximum=10)
    )
    if all(v is None for v in (bitterness, temperature, colour)):
        raise ValidationError("a reading must measure something")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO amaro_events (lot_id, event_on, kind,"
                " bitterness_x10, temperature_c_x10, colour, notes,"
                " created_at) VALUES (?, ?, 'reading', ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    event_on.isoformat(),
                    bitterness,
                    temperature,
                    colour,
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
            "amaro_lots",
            int(row["id"]),
            code=row["code"],
            bitterness=(None if bitterness is None else format_scaled(bitterness, 10)),
        )
    return {"lot": lot_view(store, get_lot(store, args.code), event_on)}


def sweeten(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "macerating":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; sweetening"
            " happens once, out of maceration"
        )
    sweetened_on = on_date(args)
    override = optional_text(args.override)
    style = str(row["style"])
    days = (sweetened_on - parse_date(str(row["started_on"]))).days
    minimum = MIN_MACERATION_DAYS[style]
    if days < minimum and not override:
        raise ValidationError(
            f"{days} days macerating is not extraction; a {style}"
            f" needs {minimum} days on the botanicals -- record"
            " an --override"
        )
    sweetened_ml = parse_scaled(args.final_volume_l, "final-volume-l", 1000, minimum=1)
    if sweetened_ml < int(row["base_volume_ml"]):
        raise ValidationError(
            "sweetened volume is under the base spirit that went"
            " in; syrup and water only add"
        )
    if sweetened_ml > int(row["vessel_capacity_ml"]):
        raise ValidationError(
            f"sweetened volume {format_scaled(sweetened_ml, 1000)} L"
            f" does not fit vessel {row['vessel_code']} at"
            f" {format_scaled(int(row['vessel_capacity_ml']), 1000)} L"
        )
    sugar = _deci(args.sugar_g_l, "sugar-g-l", maximum=6000)
    if sugar is None:
        raise ValidationError("sugar-g-l is required")
    low, high = SUGAR_X10[style]
    if not low <= sugar <= high and not override:
        raise ValidationError(
            f"sugar {format_scaled(sugar, 10)} g/L is outside the"
            f" {style} band {format_scaled(low, 10)}-"
            f"{format_scaled(high, 10)} g/L without an --override"
        )
    predicted = (
        int(row["base_alcohol_centi"]) * int(row["base_volume_ml"]) // sweetened_ml
    )
    low_a, high_a = ALCOHOL_CENTI[style]
    if not low_a <= predicted <= high_a and not override:
        raise ValidationError(
            f"dilution lands at {format_scaled(predicted, 100)}%,"
            f" outside the {style} band"
            f" {format_scaled(low_a, 100)}-{format_scaled(high_a, 100)}%;"
            " fix the syrup now, not at bottling -- record an"
            " --override"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE amaro_lots SET status = 'resting',"
            " sweetened_on = ?, sweetened_volume_ml = ?,"
            " sugar_x10 = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                sweetened_on.isoformat(),
                sweetened_ml,
                sugar,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.sweeten",
            "amaro_lots",
            int(row["id"]),
            code=row["code"],
            predicted_alcohol_pct=format_scaled(predicted, 100),
            override=override or None,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), sweetened_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    if row["status"] != "resting":
        raise TransitionError(
            f"lot {row['code']} is {row['status']}; only a sweetened"
            " lot at rest can finish"
        )
    finished_on = on_date(args)
    override = optional_text(args.override)
    style = str(row["style"])
    rest_days = (finished_on - parse_date(str(row["sweetened_on"]))).days
    if rest_days < MIN_REST_DAYS and not override:
        raise ValidationError(
            f"{rest_days} days resting is not marriage; amaro needs"
            f" {MIN_REST_DAYS} days after sweetening -- record an"
            " --override"
        )
    alcohol = _centi(args.alcohol_pct, "alcohol-pct", minimum=1, maximum=9600)
    if alcohol is None:
        raise ValidationError("alcohol-pct is required")
    low_a, high_a = ALCOHOL_CENTI[style]
    if not low_a <= alcohol <= high_a and not override:
        raise ValidationError(
            f"alcohol {format_scaled(alcohol, 100)}% is outside the"
            f" {style} band {format_scaled(low_a, 100)}-"
            f"{format_scaled(high_a, 100)}% without an --override"
        )
    predicted = predicted_alcohol(row)
    if (
        predicted is not None
        and abs(alcohol - predicted) > (ALCOHOL_TOLERANCE_CENTI)
        and not override
    ):
        raise ValidationError(
            f"alcohol {format_scaled(alcohol, 100)}% is more than"
            " half a point from the dilution prediction"
            f" {format_scaled(predicted, 100)}%; alcohol is"
            " conserved, so the volumes recorded are not the"
            " volumes used -- record an --override"
        )
    sugar = _deci(args.sugar_g_l, "sugar-g-l", maximum=6000)
    if sugar is None:
        raise ValidationError("sugar-g-l is required")
    low, high = SUGAR_X10[style]
    if not low <= sugar <= high and not override:
        raise ValidationError(
            f"sugar {format_scaled(sugar, 10)} g/L is outside the"
            f" {style} band {format_scaled(low, 10)}-"
            f"{format_scaled(high, 10)} g/L without an --override"
        )
    bitterness = _deci(args.bitterness, "bitterness", minimum=1, maximum=2000)
    if bitterness is None:
        raise ValidationError("bitterness is required")
    floor = BITTERNESS_FLOOR_X10[style]
    if bitterness < floor and not override:
        raise ValidationError(
            f"bitterness {format_scaled(bitterness, 10)} is under"
            f" the {style} floor {format_scaled(floor, 10)}; the"
            " botanicals never gave what the recipe promised --"
            " record an --override"
        )
    final_ml = parse_scaled(args.final_volume_l, "final-volume-l", 1000, minimum=1)
    sweetened_ml = int(row["sweetened_volume_ml"] or 0)
    if final_ml > sweetened_ml:
        raise ValidationError(
            "final volume exceeds the sweetened volume; amaro"
            " gains volume exactly once, at sweetening"
        )
    if final_ml * 100 < sweetened_ml * (100 - VOLUME_LOSS_PCT) and (not override):
        raise ValidationError(
            f"final volume {format_scaled(final_ml, 1000)} L lost"
            f" more than {VOLUME_LOSS_PCT}% to the botanicals;"
            " that is spillage, not extraction -- record an"
            " --override"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE amaro_lots SET status = 'finished',"
            " finished_on = ?, final_volume_ml = ?,"
            " final_alcohol_centi = ?, final_sugar_x10 = ?,"
            " final_bitterness_x10 = ?,"
            " override_reason = COALESCE(?, override_reason)"
            " WHERE id = ?",
            (
                finished_on.isoformat(),
                final_ml,
                alcohol,
                sugar,
                bitterness,
                override or None,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "lot.finish",
            "amaro_lots",
            int(row["id"]),
            code=row["code"],
            rest_days=rest_days,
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
            "UPDATE amaro_lots SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "lot.discard",
            "amaro_lots",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"lot": lot_view(store, get_lot(store, args.code))}


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM amaro_lots l"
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
                "alcohol_pct": [format_scaled(v, 100) for v in ALCOHOL_CENTI[style]],
                "sugar_g_l": [format_scaled(v, 10) for v in SUGAR_X10[style]],
                "min_maceration_days": MIN_MACERATION_DAYS[style],
                "bitterness_floor": format_scaled(BITTERNESS_FLOOR_X10[style], 10),
            }
            for style in STYLES
        },
        "bases": list(BASES),
        "botanicals": list(BOTANICALS),
        "cellar_c": [format_scaled(v, 10) for v in CELLAR_C_X10],
        "min_rest_days": MIN_REST_DAYS,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT l.*, ve.code AS vessel_code, ve.kind AS vessel_kind,"
        " ve.capacity_ml AS vessel_capacity_ml FROM amaro_lots l"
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
        "resting": sum(1 for v in views if v["status"] == "resting"),
        "finished": len(finished),
        "finished_by_style": {
            style: sum(1 for v in finished if v["style"] == style) for style in STYLES
        },
        "hot": [v for v in macerating if int(v["hot_readings"]) > 0],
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
        "amaro", help="botanicals macerated in spirit, sweetened to style"
    ).add_subparsers(dest="amaro_command", required=True)
    p = top.add_parser("start", help="put botanicals into base spirit")
    p.add_argument("code")
    p.add_argument("--vessel", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--base", required=True, choices=BASES)
    p.add_argument("--botanicals", required=True)
    p.add_argument("--base-volume-l", required=True)
    p.add_argument("--base-alcohol-pct", required=True)
    p.add_argument("--on", help="maceration started YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start)
    p = top.add_parser("read", help="record a maceration reading")
    p.add_argument("code")
    p.add_argument("--bitterness")
    p.add_argument("--temperature-c")
    p.add_argument("--colour")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read)
    p = top.add_parser("sweeten", help="sweeten and dilute to style, once")
    p.add_argument("code")
    p.add_argument("--final-volume-l", required=True)
    p.add_argument("--sugar-g-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="sweetened YYYY-MM-DD")
    p.set_defaults(handler=sweeten)
    p = top.add_parser("finish", help="finish after the rest")
    p.add_argument("code")
    p.add_argument("--alcohol-pct", required=True)
    p.add_argument("--sugar-g-l", required=True)
    p.add_argument("--bitterness", required=True)
    p.add_argument("--final-volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a lot")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list amaro lots")
    p.add_argument("--status", choices=LOT_STATUSES)
    p.add_argument("--style", choices=STYLES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="styles, bands and calendars")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="amaro across styles")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
