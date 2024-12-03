"""Carbonic maceration: whole bunches fermenting inside the berry.

Carbonic maceration is the Beaujolais trick: uncrushed bunches are
sealed under carbon dioxide and the berries ferment from the inside,
enzymes converting sugar to alcohol and degrading malic acid before
any yeast gets a vote. This module records the control:

* Sealed tanks are catalogued by kind -- stainless sealed tank,
  concrete egg, amphora, plastic sealed bin -- with capacity, whether
  they take external CO2, and whether they control temperature. A
  tank with no CO2 inlet can still run semi-carbonic (the crushed
  fruit at the bottom makes the gas), but it cannot honestly be
  booked for full carbonic work, where the blanket is supplied.
* A batch states its method and its fruit honestly: full carbonic
  means at least 90% whole bunches, semi-carbonic 50-89%, and
  whole-cluster work at least 30% whole bunches with the stem share
  stated. The crushed bottom layer that seeds a semi-carbonic tank
  is recorded too, and whole plus crushed may not exceed the fruit.
* Whole bunches are mostly air: a kilogram occupies roughly 1.6
  litres in the tank, so occupancy is derived from fruit weight and
  a batch that would not physically fit is refused, however good
  the vintage looks.
* Readings track the sealed phase: CO2 blanket percentage,
  temperature, berry integrity, juice Brix and the alcohol already
  formed inside the berries. Integrity and Brix may not climb back
  up -- berries do not un-split and sugar does not un-ferment.
  Intracellular fermentation wants 25-35 C; below 20 C it stalls
  and above 35 C the fruit cooks, and both are flagged. A full
  carbonic batch whose blanket falls under 90% CO2 is breathing
  air, which is flagged as oxidation risk, not progress.
* Pressing is gated on the method's minimum sealed days and, for
  full carbonic, on an anaerobic blanket at the last reading.
  Press yield is derived in litres per kilogram and refused past
  the physical ceiling: whole-bunch fruit gives less juice than
  crushed fruit, and 0.75 L/kg is already generous.
* Finishing records what carbonic maceration is for: malic acid
  before and after (the intracellular phase degrades a third to a
  half of it), final alcohol against the potential derived from
  starting Brix, and residual sugar, with a dry finish expected
  unless an override says the wine was left sweet on purpose.
* State is derived per batch -- days sealed, Brix consumed,
  intracellular alcohol, predicted press date, stall/cook/oxidation
  flags -- and the report rolls tanks and batches together.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.cellar import get_lot
from caskly.common import entity_auditor, on_date, resolve_ref
from caskly.errors import (
    ConflictError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store, row_dict
from caskly.values import (
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

TANK_KINDS = ("stainless_sealed", "concrete_egg", "amphora", "plastic_sealed")
TANK_STATUSES = ("active", "retired")
METHODS = ("full_carbonic", "semi_carbonic", "whole_cluster")
BATCH_STATUSES = ("sealed", "pressed", "finished", "discarded")
# Whole-bunch share (percent) each method must honestly state.
WHOLE_BUNCH_RANGE = {
    "full_carbonic": (90, 100),
    "semi_carbonic": (50, 89),
    "whole_cluster": (30, 100),
}
# Minimum sealed days before pressing, by method.
MIN_SEALED_DAYS = {"full_carbonic": 7, "semi_carbonic": 5, "whole_cluster": 3}
# A kilogram of whole bunches occupies about 1.6 litres of tank.
BUNCH_ML_PER_KG = 1600
# Press yield ceiling, millilitres per kilogram of fruit.
MAX_PRESS_ML_PER_KG = 750
# Intracellular fermentation temperature window, tenths of a degree.
TEMP_STALL_X10 = 200
TEMP_COOK_X10 = 350
# A full carbonic blanket below this is breathing air.
ANAEROBIC_CO2_PCT = 90
# Potential alcohol: Brix x 0.55, in centi-percent per Brix centi.
POTENTIAL_FACTOR = 55
DRY_SUGAR_MAX_CENTI_G_L = 400  # 4.00 g/L
BRIX_RISE_TOLERANCE_CENTI = 20  # 0.20 Brix of reading noise
INTEGRITY_RISE_TOLERANCE_PCT = 2

_audit = entity_auditor("carbonic")


def _centi(
    value: str | None, field: str, *, minimum: int = 0, maximum: int
) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=minimum, maximum=maximum)


def potential_abv_centi(brix_centi: int) -> int:
    """Potential alcohol centi-percent from starting Brix centi."""
    return brix_centi * POTENTIAL_FACTOR // 100


def get_tank(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, "SELECT * FROM carbonic_tanks", ref, "carbonic tank")


def get_batch(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT b.*, t.code AS tank_code, t.kind AS tank_kind,"
        " t.co2_inlet AS tank_co2_inlet, l.code AS lot_code,"
        " l.status AS lot_status FROM carbonic_batches b"
        " JOIN carbonic_tanks t ON t.id = b.tank_id"
        " JOIN wine_lots l ON l.id = b.lot_id",
        ref,
        "carbonic batch",
        key="b.code",
    )


def tank_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    capacity_ml = int(data.pop("capacity_ml"))
    data["capacity_l"] = format_scaled(capacity_ml, 1000)
    data["co2_inlet"] = bool(data["co2_inlet"])
    data["temperature_control"] = bool(data["temperature_control"])
    live = store.one(
        "SELECT COUNT(*) AS batches,"
        " COALESCE(SUM(fruit_g), 0) AS grams FROM carbonic_batches"
        " WHERE tank_id = ? AND status = 'sealed'",
        (int(row["id"]),),
    )
    grams = int(live["grams"]) if live is not None else 0
    used_ml = grams * BUNCH_ML_PER_KG // 1000
    data["live_batches"] = int(live["batches"]) if live is not None else 0
    data["occupied_l"] = format_scaled(used_ml, 1000)
    data["free_l"] = format_scaled(max(capacity_ml - used_ml, 0), 1000)
    data["occupancy_pct"] = percent(used_ml, capacity_ml) if capacity_ml else 0.0
    return data


def _readings(store: Store, batch_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM carbonic_readings WHERE batch_id = ?" " ORDER BY read_on, id",
        (batch_id,),
    )


def batch_state(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    readings = _readings(store, int(row["id"]))
    latest = readings[-1] if readings else None
    started = parse_date(str(row["started_on"]))
    end = parse_date(str(row["pressed_on"])) if row["pressed_on"] else today
    days_sealed = max((end - started).days, 0)
    starting_brix = int(row["starting_brix_centi"])
    juice_brix = (
        None
        if latest is None or latest["juice_brix_centi"] is None
        else int(latest["juice_brix_centi"])
    )
    brix_consumed = None if juice_brix is None else max(starting_brix - juice_brix, 0)
    temperature_x10 = (
        None
        if latest is None or latest["temperature_c_x10"] is None
        else int(latest["temperature_c_x10"])
    )
    co2_pct = (
        None if latest is None or latest["co2_pct"] is None else int(latest["co2_pct"])
    )
    integrity = (
        None
        if latest is None or latest["berry_integrity_pct"] is None
        else int(latest["berry_integrity_pct"])
    )
    min_days = MIN_SEALED_DAYS[str(row["method"])]
    fruit_g = int(row["fruit_g"])
    press_ml = row["press_volume_ml"]
    malic_before = row["malic_before_centi_g_l"]
    malic_after = row["malic_after_centi_g_l"]
    return {
        "days_sealed": days_sealed,
        "min_sealed_days": min_days,
        "predicted_press_on": (started + timedelta(days=min_days)).isoformat(),
        "ready_to_press": bool(row["status"] == "sealed" and days_sealed >= min_days),
        "starting_brix": format_scaled(starting_brix, 100),
        "potential_abv_pct": format_scaled(potential_abv_centi(starting_brix), 100),
        "juice_brix": (None if juice_brix is None else format_scaled(juice_brix, 100)),
        "brix_consumed": (
            None if brix_consumed is None else format_scaled(brix_consumed, 100)
        ),
        "intracellular_abv_pct": (
            None
            if brix_consumed is None
            else format_scaled(potential_abv_centi(brix_consumed), 100)
        ),
        "co2_pct": co2_pct,
        "temperature_c": (
            None if temperature_x10 is None else format_scaled(temperature_x10, 10)
        ),
        "berry_integrity_pct": integrity,
        "stalled": bool(
            row["status"] == "sealed"
            and temperature_x10 is not None
            and temperature_x10 < TEMP_STALL_X10
        ),
        "cooking": bool(
            row["status"] == "sealed"
            and temperature_x10 is not None
            and temperature_x10 > TEMP_COOK_X10
        ),
        "oxidation_risk": bool(
            row["status"] == "sealed"
            and row["method"] == "full_carbonic"
            and co2_pct is not None
            and co2_pct < ANAEROBIC_CO2_PCT
        ),
        "press_yield_l_per_kg": (
            None
            if press_ml is None or not fruit_g
            else format_scaled(int(press_ml) * 1000 // fruit_g, 1000)
        ),
        "malic_degraded_pct": (
            None
            if malic_before is None or malic_after is None or not int(malic_before)
            else percent(int(malic_before) - int(malic_after), int(malic_before))
        ),
        "readings": len(readings),
    }


def batch_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["fruit_kg"] = format_scaled(int(data.pop("fruit_g")), 1000)
    data.pop("starting_brix_centi")
    for field in ("press_volume_ml",):
        value = data.pop(field)
        data["press_volume_l"] = (
            None if value is None else format_scaled(int(value), 1000)
        )
    for field, label in (
        ("malic_before_centi_g_l", "malic_before_g_l"),
        ("malic_after_centi_g_l", "malic_after_g_l"),
        ("final_abv_centi", "final_abv_pct"),
        ("residual_sugar_centi_g_l", "residual_sugar_g_l"),
    ):
        value = data.pop(field)
        data[label] = None if value is None else format_scaled(int(value), 100)
    data.pop("lot_status", None)
    data.pop("tank_co2_inlet", None)
    data.update(batch_state(store, row, as_of))
    return data


def add_tank(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", TANK_KINDS)
    capacity_ml = (
        None
        if not args.capacity_l
        else parse_scaled(args.capacity_l, "capacity-l", 1000, minimum=1)
    )
    if capacity_ml is None:
        raise ValidationError("capacity-l is required")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO carbonic_tanks (code, name, kind,"
                " capacity_ml, co2_inlet, temperature_control,"
                " location, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.name, "name"),
                    kind,
                    capacity_ml,
                    int(bool(args.co2_inlet)),
                    int(bool(args.temperature_control)),
                    optional_text(args.location, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"carbonic tank {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "tank.add",
            "carbonic_tanks",
            int(cur.lastrowid or 0),
            code=code,
            kind=kind,
            co2_inlet=bool(args.co2_inlet),
        )
    return {"tank": tank_view(store, get_tank(store, code))}


def retire_tank(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_tank(store, args.code)
    if row["status"] == "retired":
        raise TransitionError(f"carbonic tank {row['code']} is already retired")
    reason = require_text(args.reason, "reason")
    live = store.scalar(
        "SELECT COUNT(*) FROM carbonic_batches WHERE tank_id = ?"
        " AND status = 'sealed'",
        (int(row["id"]),),
    )
    if int(live or 0) > 0:
        raise TransitionError(
            f"carbonic tank {row['code']} still holds {live} sealed"
            " batch(es); press or discard them first"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE carbonic_tanks SET status = 'retired',"
            " retire_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "tank.retire",
            "carbonic_tanks",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"tank": tank_view(store, get_tank(store, args.code))}


def list_tanks(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM carbonic_tanks WHERE 1 = 1"
    params: list[Any] = []
    if args.kind:
        sql += " AND kind = ?"
        params.append(require_choice(args.kind, "kind", TANK_KINDS))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", TANK_STATUSES))
    rows = store.all(sql + " ORDER BY kind, code", tuple(params))
    return {"tanks": [tank_view(store, row) for row in rows]}


def start_batch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    tank = get_tank(store, args.tank)
    if tank["status"] != "active":
        raise TransitionError(f"carbonic tank {tank['code']} is {tank['status']}")
    method = require_choice(args.method, "method", METHODS)
    if method == "full_carbonic" and not int(tank["co2_inlet"]):
        raise ValidationError(
            f"tank {tank['code']} has no CO2 inlet; full carbonic"
            " maceration runs under a supplied blanket -- book it"
            " as semi-carbonic, where the crushed bottom layer"
            " makes the gas, or use a tank that takes CO2"
        )
    lot = get_lot(store, args.lot)
    if lot["status"] in ("bottled", "archived"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; its fruit cannot" " be sealed whole"
        )
    whole_pct = require_int(
        args.whole_bunch_pct, "whole-bunch-pct", minimum=0, maximum=100
    )
    low, high = WHOLE_BUNCH_RANGE[method]
    if not low <= whole_pct <= high:
        raise ValidationError(
            f"{method} means {low}-{high}% whole bunches; stated"
            f" {whole_pct}% is a different method wearing this"
            " method's name"
        )
    stem_pct = require_int(args.stem_pct or 0, "stem-pct", minimum=0, maximum=100)
    if stem_pct > whole_pct:
        raise ValidationError(
            "stems arrive on whole bunches; stem share cannot exceed"
            " the whole-bunch share"
        )
    if method == "whole_cluster" and stem_pct == 0:
        raise ValidationError(
            "whole-cluster work with no stems stated is destemmed"
            " fruit; state the stem share or pick another method"
        )
    crushed_pct = require_int(
        args.crushed_bottom_pct or 0,
        "crushed-bottom-pct",
        minimum=0,
        maximum=100,
    )
    if whole_pct + crushed_pct > 100:
        raise ValidationError(
            "whole bunches plus the crushed bottom layer exceed the"
            " fruit in the tank"
        )
    if method == "semi_carbonic" and crushed_pct == 0:
        raise ValidationError(
            "semi-carbonic maceration is seeded by a crushed bottom"
            " layer whose fermentation makes the CO2; state it"
        )
    fruit_g = (
        None
        if not args.fruit_kg
        else parse_scaled(args.fruit_kg, "fruit-kg", 1000, minimum=1)
    )
    if fruit_g is None:
        raise ValidationError("fruit-kg is required")
    occupied_g = store.scalar(
        "SELECT COALESCE(SUM(fruit_g), 0) FROM carbonic_batches"
        " WHERE tank_id = ? AND status = 'sealed'",
        (int(tank["id"]),),
    )
    needed_ml = (int(occupied_g or 0) + fruit_g) * BUNCH_ML_PER_KG // 1000
    if needed_ml > int(tank["capacity_ml"]):
        raise ConflictError(
            f"tank {tank['code']} holds"
            f" {format_scaled(int(tank['capacity_ml']), 1000)} L and"
            " whole bunches occupy about 1.6 L/kg;"
            f" {format_scaled(fruit_g, 1000)} kg more will not fit"
            " under the lid"
        )
    starting_brix = _centi(args.starting_brix, "starting-brix", minimum=1, maximum=4000)
    if starting_brix is None:
        raise ValidationError("starting-brix is required")
    malic_before = _centi(args.malic_before_g_l, "malic-before-g-l", maximum=2000)
    started_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO carbonic_batches (code, tank_id, lot_id,"
                " method, whole_bunch_pct, stem_pct,"
                " crushed_bottom_pct, fruit_g, starting_brix_centi,"
                " malic_before_centi_g_l, started_on, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?, ?)",
                (
                    code,
                    int(tank["id"]),
                    int(lot["id"]),
                    method,
                    whole_pct,
                    stem_pct,
                    crushed_pct,
                    fruit_g,
                    starting_brix,
                    malic_before,
                    started_on.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"carbonic batch {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "batch.start",
            "carbonic_batches",
            int(cur.lastrowid or 0),
            code=code,
            tank=tank["code"],
            lot=lot["code"],
            method=method,
            whole_bunch_pct=whole_pct,
        )
    return {"batch": batch_view(store, get_batch(store, code), started_on)}


def read_batch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] != "sealed":
        raise TransitionError(
            f"batch {row['code']} is {row['status']}; readings belong"
            " to the sealed phase"
        )
    read_on = on_date(args)
    if read_on < parse_date(str(row["started_on"])):
        raise ValidationError("a reading cannot predate the sealing")
    co2_pct = (
        None
        if args.co2_pct is None
        else require_int(args.co2_pct, "co2-pct", minimum=0, maximum=100)
    )
    integrity = (
        None
        if args.berry_integrity_pct is None
        else require_int(
            args.berry_integrity_pct,
            "berry-integrity-pct",
            minimum=0,
            maximum=100,
        )
    )
    juice_brix = _centi(args.juice_brix, "juice-brix", maximum=4000)
    if (
        co2_pct is None
        and integrity is None
        and juice_brix is None
        and not args.temperature_c
    ):
        raise ValidationError(
            "a reading must measure something: co2-pct,"
            " berry-integrity-pct, juice-brix or temperature-c"
        )
    readings = _readings(store, int(row["id"]))
    previous = readings[-1] if readings else None
    if previous is not None:
        prev_integrity = previous["berry_integrity_pct"]
        if (
            integrity is not None
            and prev_integrity is not None
            and integrity > int(prev_integrity) + INTEGRITY_RISE_TOLERANCE_PCT
        ):
            raise ValidationError(
                f"berry integrity rose from {prev_integrity}% to"
                f" {integrity}%; berries do not un-split inside a"
                " sealed tank"
            )
        prev_brix = previous["juice_brix_centi"]
        if (
            juice_brix is not None
            and prev_brix is not None
            and juice_brix > int(prev_brix) + BRIX_RISE_TOLERANCE_CENTI
        ):
            raise ValidationError(
                "juice Brix rose from"
                f" {format_scaled(int(prev_brix), 100)} to"
                f" {format_scaled(juice_brix, 100)}; sugar does not"
                " un-ferment"
            )
    if (
        juice_brix is not None
        and juice_brix > int(row["starting_brix_centi"]) + BRIX_RISE_TOLERANCE_CENTI
    ):
        raise ValidationError(
            "juice Brix is above the starting Brix; the berries"
            " cannot be sweeter than the fruit that went in"
        )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO carbonic_readings (batch_id, read_on,"
                " co2_pct, temperature_c_x10, berry_integrity_pct,"
                " juice_brix_centi, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    read_on.isoformat(),
                    co2_pct,
                    None
                    if not args.temperature_c
                    else parse_scaled(
                        args.temperature_c,
                        "temperature-c",
                        10,
                        minimum=-100,
                        maximum=600,
                    ),
                    integrity,
                    juice_brix,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"batch {row['code']} already has a reading on"
                f" {read_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "batch.read",
            "carbonic_batches",
            int(row["id"]),
            code=row["code"],
            co2_pct=co2_pct,
            berry_integrity_pct=integrity,
            juice_brix=(None if juice_brix is None else format_scaled(juice_brix, 100)),
        )
    return {"batch": batch_view(store, get_batch(store, args.code), read_on)}


def press(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] != "sealed":
        raise TransitionError(f"batch {row['code']} is {row['status']}, not sealed")
    pressed_on = on_date(args)
    state = batch_state(store, row, pressed_on)
    override = optional_text(args.override)
    if state["days_sealed"] < state["min_sealed_days"] and not override:
        raise ValidationError(
            f"{row['method']} maceration seals for at least"
            f" {state['min_sealed_days']} days; {row['code']} has"
            f" {state['days_sealed']} -- record --override to press"
            " it early and call the wine what it is"
        )
    if (
        row["method"] == "full_carbonic"
        and state["co2_pct"] is not None
        and int(state["co2_pct"]) < ANAEROBIC_CO2_PCT
        and not override
    ):
        raise ValidationError(
            f"batch {row['code']} last read {state['co2_pct']}% CO2,"
            f" under the {ANAEROBIC_CO2_PCT}% anaerobic blanket;"
            " pressing fruit that has been breathing air needs an"
            " --override"
        )
    press_ml = (
        None
        if not args.press_volume_l
        else parse_scaled(args.press_volume_l, "press-volume-l", 1000, minimum=1)
    )
    if press_ml is None:
        raise ValidationError("press-volume-l is required")
    fruit_g = int(row["fruit_g"])
    if press_ml * 1000 > fruit_g * MAX_PRESS_ML_PER_KG:
        raise ValidationError(
            f"{format_scaled(press_ml, 1000)} L from"
            f" {format_scaled(fruit_g, 1000)} kg is past"
            f" {format_scaled(MAX_PRESS_ML_PER_KG, 1000)} L/kg;"
            " whole-bunch fruit does not give that much juice --"
            " check the scales"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE carbonic_batches SET status = 'pressed',"
            " pressed_on = ?, press_volume_ml = ?,"
            " override_reason = ? WHERE id = ?",
            (pressed_on.isoformat(), press_ml, override, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "batch.press",
            "carbonic_batches",
            int(row["id"]),
            code=row["code"],
            days_sealed=state["days_sealed"],
            press_yield_l_per_kg=format_scaled(press_ml * 1000 // fruit_g, 1000),
            override=override or None,
        )
    return {"batch": batch_view(store, get_batch(store, args.code), pressed_on)}


def finish(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] != "pressed":
        raise TransitionError(f"batch {row['code']} is {row['status']}, not pressed")
    finished_on = on_date(args)
    override = optional_text(args.override)
    final_abv = _centi(args.final_abv_pct, "final-abv-pct", minimum=1, maximum=2000)
    if final_abv is None:
        raise ValidationError("final-abv-pct is required")
    potential = potential_abv_centi(int(row["starting_brix_centi"]))
    if final_abv > potential + 50 and not override:
        raise ValidationError(
            f"final alcohol {format_scaled(final_abv, 100)}% is past"
            f" the {format_scaled(potential, 100)}% potential of"
            f" {format_scaled(int(row['starting_brix_centi']), 100)}"
            " Brix fruit; alcohol that was not in the sugar needs"
            " an --override naming where it came from"
        )
    residual = _centi(args.residual_sugar_g_l, "residual-sugar-g-l", maximum=50000)
    if residual is not None and residual > DRY_SUGAR_MAX_CENTI_G_L and not override:
        raise ValidationError(
            f"residual sugar {format_scaled(residual, 100)} g/L is"
            " not a dry finish; leaving a carbonic wine sweet is a"
            " choice that needs an --override"
        )
    malic_after = _centi(args.malic_after_g_l, "malic-after-g-l", maximum=2000)
    malic_before = row["malic_before_centi_g_l"]
    if (
        malic_after is not None
        and malic_before is not None
        and malic_after > int(malic_before)
    ):
        raise ValidationError(
            "malic acid rose across maceration; the intracellular"
            " phase degrades malic acid, it does not make it"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE carbonic_batches SET status = 'finished',"
            " finished_on = ?, final_abv_centi = ?,"
            " residual_sugar_centi_g_l = ?,"
            " malic_after_centi_g_l = ?, override_reason = ?"
            " WHERE id = ?",
            (
                finished_on.isoformat(),
                final_abv,
                residual,
                malic_after,
                override,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "batch.finish",
            "carbonic_batches",
            int(row["id"]),
            code=row["code"],
            final_abv_pct=format_scaled(final_abv, 100),
            potential_abv_pct=format_scaled(potential, 100),
            override=override or None,
        )
    return {"batch": batch_view(store, get_batch(store, args.code), finished_on)}


def discard(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_batch(store, args.code)
    if row["status"] in ("finished", "discarded"):
        raise TransitionError(
            f"batch {row['code']} is {row['status']}; it cannot be"
            " discarded as a batch"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE carbonic_batches SET status = 'discarded',"
            " discard_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "batch.discard",
            "carbonic_batches",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"batch": batch_view(store, get_batch(store, args.code))}


def list_batches(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT b.*, t.code AS tank_code, t.kind AS tank_kind,"
        " t.co2_inlet AS tank_co2_inlet, l.code AS lot_code,"
        " l.status AS lot_status FROM carbonic_batches b"
        " JOIN carbonic_tanks t ON t.id = b.tank_id"
        " JOIN wine_lots l ON l.id = b.lot_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND b.status = ?"
        params.append(require_choice(args.status, "status", BATCH_STATUSES))
    if args.method:
        sql += " AND b.method = ?"
        params.append(require_choice(args.method, "method", METHODS))
    if args.tank:
        sql += " AND b.tank_id = ?"
        params.append(int(get_tank(store, args.tank)["id"]))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY b.started_on DESC, b.id DESC", tuple(params))
    return {"batches": [batch_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "tank_kinds": list(TANK_KINDS),
        "methods": list(METHODS),
        "whole_bunch_range_pct": {
            method: list(bounds) for method, bounds in WHOLE_BUNCH_RANGE.items()
        },
        "min_sealed_days": MIN_SEALED_DAYS,
        "bunch_litres_per_kg": format_scaled(BUNCH_ML_PER_KG, 1000),
        "max_press_l_per_kg": format_scaled(MAX_PRESS_ML_PER_KG, 1000),
        "anaerobic_co2_pct": ANAEROBIC_CO2_PCT,
        "temperature_window_c": [
            format_scaled(TEMP_STALL_X10, 10),
            format_scaled(TEMP_COOK_X10, 10),
        ],
        "potential": "potential ABV% = starting Brix x 0.55",
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT b.*, t.code AS tank_code, t.kind AS tank_kind,"
        " t.co2_inlet AS tank_co2_inlet, l.code AS lot_code,"
        " l.status AS lot_status FROM carbonic_batches b"
        " JOIN carbonic_tanks t ON t.id = b.tank_id"
        " JOIN wine_lots l ON l.id = b.lot_id"
        " ORDER BY b.started_on, b.id"
    )
    views = [batch_view(store, row, as_of) for row in rows]
    live = [v for v in views if v["status"] == "sealed"]
    return {
        "as_of": as_of.isoformat(),
        "tanks": [
            tank_view(store, row)
            for row in store.all(
                "SELECT * FROM carbonic_tanks WHERE status = 'active'"
                " ORDER BY kind, code"
            )
        ],
        "batches": len(views),
        "sealed": sum(1 for v in views if v["status"] == "sealed"),
        "pressed": sum(1 for v in views if v["status"] == "pressed"),
        "finished": sum(1 for v in views if v["status"] == "finished"),
        "ready_to_press": [v for v in live if v["ready_to_press"]],
        "stalled": [v for v in live if v["stalled"]],
        "cooking": [v for v in live if v["cooking"]],
        "oxidation_risk": [v for v in live if v["oxidation_risk"]],
        "live": live,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "carbonic", help="carbonic maceration and whole-cluster work"
    ).add_subparsers(dest="carbonic_command", required=True)
    tank = top.add_parser("tank", help="sealed tanks").add_subparsers(
        dest="tank_command", required=True
    )
    p = tank.add_parser("add", help="catalogue a sealed tank")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", required=True, choices=TANK_KINDS)
    p.add_argument("--capacity-l", required=True)
    p.add_argument("--co2-inlet", action="store_true")
    p.add_argument("--temperature-control", action="store_true")
    p.add_argument("--location")
    p.add_argument("--notes")
    p.set_defaults(handler=add_tank)
    p = tank.add_parser("retire", help="retire an empty sealed tank")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=retire_tank)
    p = tank.add_parser("list", help="list sealed tanks")
    p.add_argument("--kind", choices=TANK_KINDS)
    p.add_argument("--status", choices=TANK_STATUSES)
    p.set_defaults(handler=list_tanks)
    p = top.add_parser("start", help="seal whole bunches in a tank")
    p.add_argument("code")
    p.add_argument("--tank", required=True)
    p.add_argument("--lot", required=True)
    p.add_argument("--method", required=True, choices=METHODS)
    p.add_argument("--whole-bunch-pct", type=int, required=True)
    p.add_argument("--stem-pct", type=int)
    p.add_argument("--crushed-bottom-pct", type=int)
    p.add_argument("--fruit-kg", required=True)
    p.add_argument("--starting-brix", required=True)
    p.add_argument("--malic-before-g-l")
    p.add_argument("--on", help="sealed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=start_batch)
    p = top.add_parser("read", help="record a sealed-phase reading")
    p.add_argument("code")
    p.add_argument("--co2-pct", type=int)
    p.add_argument("--temperature-c")
    p.add_argument("--berry-integrity-pct", type=int)
    p.add_argument("--juice-brix")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=read_batch)
    p = top.add_parser("press", help="press a macerated batch")
    p.add_argument("code")
    p.add_argument("--press-volume-l", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="pressed YYYY-MM-DD")
    p.set_defaults(handler=press)
    p = top.add_parser("finish", help="finish the pressed wine")
    p.add_argument("code")
    p.add_argument("--final-abv-pct", required=True)
    p.add_argument("--residual-sugar-g-l")
    p.add_argument("--malic-after-g-l")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="finished YYYY-MM-DD")
    p.set_defaults(handler=finish)
    p = top.add_parser("discard", help="discard a batch")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=discard)
    p = top.add_parser("list", help="list carbonic batches")
    p.add_argument("--status", choices=BATCH_STATUSES)
    p.add_argument("--method", choices=METHODS)
    p.add_argument("--tank")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_batches)
    p = top.add_parser("kinds", help="methods, windows and limits")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="carbonic work across tanks")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
