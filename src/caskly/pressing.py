"""Pressing: press loads, pressure cycles and juice fractions.

The press is where white and rose quality is won or lost before
fermentation starts. Gentle early pressure gives the cuvee --
clean, low-phenolic juice; harder squeezing gives the taille,
then the rebeches, each step extracting more volume and more
bitterness with it. This module keeps that trade-off honest:

* Presses are registered with a kind and a fruit capacity. A
  load names a press and a harvest pick, and may not claim more
  fruit than the press holds or more than the pick still has
  unpressed: the same kilogram cannot be pressed twice, and a
  rejected pick is never pressed at all. A press in maintenance
  or retired takes no loads, and two loads may not overlap in
  the same press window on the same day.
* A load moves planned -> pressing -> finished, with a
  cancelled exit before pressing starts. Cycles are recorded
  while pressing: pressure never falls within a load, fractions
  never regress (cuvee, then taille, then rebeches), and each
  fraction has a pressure ceiling -- juice taken past it is a
  different, harsher fraction whether the sheet admits it or
  not, so the record refuses to call it cuvee.
* Total juice is capped by extraction physics: no load yields
  more than 850 ml per kilogram of fruit, and yields past
  750 ml/kg are flagged as hard-pressed. Finishing weighs the
  press cake and checks the mass balance -- juice plus cake
  cannot outweigh the fruit that went in.
* The report totals yield in litres per tonne, fraction shares
  and volume-weighted turbidity by press, and flags loads whose
  taille share or turbidity says the press was pushed.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, insert_row, resolve_ref
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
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
)

PRESS_KINDS = ("pneumatic", "basket", "continuous")
PRESS_STATUSES = ("active", "maintenance", "retired")
LOAD_STATUSES = ("planned", "pressing", "finished", "cancelled")
FRACTIONS = ("cuvee", "taille", "rebeches")
# Pressure ceilings per fraction, in centi-bar.
FRACTION_CEILING_CENTI_BAR = {"cuvee": 120, "taille": 180, "rebeches": 220}
# Extraction physics, in ml of juice per kg of fruit.
MAX_YIELD_ML_PER_KG = 850
HARD_PRESS_YIELD_ML_PER_KG = 750
# A taille share past this reads as a pushed press.
TAILLE_SHARE_FLAG_PCT = 25
# Volume-weighted turbidity past this (NTU) reads as rough juice.
TURBIDITY_FLAG_NTU = 300

_audit = entity_auditor("pressing")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def yield_ml_per_kg(volume_ml: int, fruit_grams: int) -> int:
    """Juice yield in ml per kg of fruit, half-up, exact integers."""
    if fruit_grams <= 0:
        return 0
    numerator = volume_ml * 1000
    return (2 * numerator + fruit_grams) // (2 * fruit_grams)


def litres_per_tonne(volume_ml: int, fruit_grams: int) -> str:
    """Yield as litres per tonne (numerically ml per kg)."""
    return str(yield_ml_per_kg(volume_ml, fruit_grams))


def get_press(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, "SELECT * FROM presses", ref, "press")


def get_load(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT l.*, p.code AS press_code, p.kind AS press_kind,"
        " h.block_id AS pick_block_id, h.kg_grams AS pick_grams,"
        " h.status AS pick_status FROM press_loads l"
        " JOIN presses p ON p.id = l.press_id"
        " JOIN harvest_picks h ON h.id = l.pick_id",
        ref,
        "press load",
        key="l.code",
    )


def _cycles(store: Store, load_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM press_cycles WHERE load_id = ? ORDER BY seq",
        (load_id,),
    )


def _fraction_volumes(cycles: list[sqlite3.Row]) -> dict[str, int]:
    volumes = {fraction: 0 for fraction in FRACTIONS}
    for cycle in cycles:
        volumes[str(cycle["fraction"])] += int(cycle["volume_ml"])
    return volumes


def press_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["capacity_kg"] = format_scaled(int(data.pop("capacity_grams")), 1000)
    return data


def load_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    fruit_grams = int(data.pop("fruit_grams"))
    data["fruit_kg"] = format_scaled(fruit_grams, 1000)
    cake = data.pop("cake_grams")
    data["cake_kg"] = None if cake is None else format_scaled(int(cake), 1000)
    data.pop("pick_grams", None)
    data.pop("pick_block_id", None)
    cycles = _cycles(store, int(row["id"]))
    volumes = _fraction_volumes(cycles)
    total_ml = sum(volumes.values())
    data["cycles"] = [
        {
            "seq": int(c["seq"]),
            "fraction": c["fraction"],
            "pressure_bar": format_scaled(int(c["pressure_centi_bar"]), 100),
            "minutes": int(c["minutes"]),
            "volume_l": format_scaled(int(c["volume_ml"]), 1000),
            "turbidity_ntu": c["turbidity_ntu"],
        }
        for c in cycles
    ]
    data["juice_l"] = format_scaled(total_ml, 1000)
    data["fractions_l"] = {
        fraction: format_scaled(volume, 1000) for fraction, volume in volumes.items()
    }
    data["fraction_share_pct"] = {
        fraction: percent(volume, total_ml) for fraction, volume in volumes.items()
    }
    data["yield_l_per_tonne"] = litres_per_tonne(total_ml, fruit_grams)
    weighted = sum(int(c["volume_ml"]) * int(c["turbidity_ntu"] or 0) for c in cycles)
    measured_ml = sum(
        int(c["volume_ml"]) for c in cycles if c["turbidity_ntu"] is not None
    )
    data["turbidity_ntu"] = (
        None if measured_ml == 0 else (2 * weighted + measured_ml) // (2 * measured_ml)
    )
    flags: list[str] = []
    if yield_ml_per_kg(total_ml, fruit_grams) > HARD_PRESS_YIELD_ML_PER_KG:
        flags.append("hard-pressed")
    if percent(volumes["taille"] + volumes["rebeches"], total_ml) > (
        TAILLE_SHARE_FLAG_PCT
    ):
        flags.append("taille-heavy")
    if data["turbidity_ntu"] is not None and int(data["turbidity_ntu"]) > (
        TURBIDITY_FLAG_NTU
    ):
        flags.append("rough-juice")
    data["flags"] = flags
    return data


def add_press(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", PRESS_KINDS)
    capacity = parse_scaled(args.capacity_kg, "capacity-kg", 1000, minimum=1)
    with store.write(args.actor):
        try:
            press_id = insert_row(
                store,
                "presses",
                code=code,
                kind=kind,
                capacity_grams=capacity,
                status="active",
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"press {code} already exists") from exc
        _audit(
            store, args.actor, "press_add", "presses", press_id, code=code, kind=kind
        )
    return {"press": press_view(get_press(store, code))}


def set_press_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_press(store, args.code)
    target = require_choice(args.status, "status", PRESS_STATUSES)
    if row["status"] == target:
        raise TransitionError(f"press {row['code']} is already {target}")
    if target != "active":
        busy = store.one(
            "SELECT code FROM press_loads WHERE press_id = ?"
            " AND status = 'pressing'",
            (int(row["id"]),),
        )
        _check(
            busy is None,
            f"press {row['code']} is mid-load ({busy['code'] if busy else ''});"
            " finish it before taking the press out of service",
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE presses SET status = ? WHERE id = ?", (target, int(row["id"]))
        )
        _audit(
            store,
            args.actor,
            "press_status",
            "presses",
            int(row["id"]),
            code=row["code"],
            status=target,
        )
    return {"press": press_view(get_press(store, args.code))}


def _pressed_grams(store: Store, pick_id: int) -> int:
    row = store.one(
        "SELECT COALESCE(SUM(fruit_grams), 0) AS total FROM press_loads"
        " WHERE pick_id = ? AND status != 'cancelled'",
        (pick_id,),
    )
    return int(row["total"]) if row else 0


def add_load(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    press = get_press(store, args.press)
    if press["status"] != "active":
        raise TransitionError(
            f"press {press['code']} is {press['status']}; it takes no loads"
        )
    pick = store.one("SELECT * FROM harvest_picks WHERE id = ?", (args.pick,))
    if pick is None:
        raise ValidationError(f"no harvest pick {args.pick}")
    if pick["status"] == "rejected":
        raise TransitionError(f"pick {args.pick} was rejected; never pressed")
    fruit = parse_scaled(args.fruit_kg, "fruit-kg", 1000, minimum=1)
    _check(
        fruit <= int(press["capacity_grams"]),
        f"{format_scaled(fruit, 1000)} kg passes press {press['code']}"
        f" capacity of {format_scaled(int(press['capacity_grams']), 1000)} kg",
    )
    remaining = int(pick["kg_grams"]) - _pressed_grams(store, int(pick["id"]))
    _check(
        fruit <= remaining,
        f"pick {args.pick} has {format_scaled(max(remaining, 0), 1000)} kg"
        " unpressed; the same fruit cannot be pressed twice",
    )
    loaded_on = parse_date(args.on, "on") if args.on else date.today()
    start = parse_scaled(args.start_hour, "start-hour", 1, minimum=0, maximum=23)
    est_minutes = parse_scaled(
        args.est_minutes, "est-minutes", 1, minimum=1, maximum=1440
    )
    clash = store.one(
        "SELECT code FROM press_loads WHERE press_id = ? AND loaded_on = ?"
        " AND status IN ('planned', 'pressing')"
        " AND start_hour * 60 < ? AND ? < start_hour * 60 + est_minutes",
        (int(press["id"]), loaded_on.isoformat(), start * 60 + est_minutes, start * 60),
    )
    _check(
        clash is None,
        f"press {press['code']} already holds load"
        f" {clash['code'] if clash else ''} in that window",
    )
    with store.write(args.actor):
        try:
            load_id = insert_row(
                store,
                "press_loads",
                code=code,
                press_id=int(press["id"]),
                pick_id=int(pick["id"]),
                fruit_grams=fruit,
                whole_cluster=1 if args.whole_cluster else 0,
                loaded_on=loaded_on.isoformat(),
                start_hour=start,
                est_minutes=est_minutes,
                status="planned",
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"press load {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "load_add",
            "press_loads",
            load_id,
            code=code,
            press=press["code"],
            pick=int(pick["id"]),
        )
    return {"load": load_view(store, get_load(store, code))}


def start_load(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_load(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"load {row['code']} is {row['status']}; only a planned"
            " load can start pressing"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE press_loads SET status = 'pressing' WHERE id = ?",
            (int(row["id"]),),
        )
        _audit(
            store, args.actor, "start", "press_loads", int(row["id"]), code=row["code"]
        )
    return {"load": load_view(store, get_load(store, args.code))}


def add_cycle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_load(store, args.code)
    if row["status"] != "pressing":
        raise TransitionError(
            f"load {row['code']} is {row['status']}; cycles are"
            " recorded while pressing"
        )
    fraction = require_choice(args.fraction, "fraction", FRACTIONS)
    pressure = parse_scaled(
        args.pressure_bar, "pressure-bar", 100, minimum=1, maximum=300
    )
    ceiling = FRACTION_CEILING_CENTI_BAR[fraction]
    _check(
        pressure <= ceiling,
        f"{fraction} taken at {format_scaled(pressure, 100)} bar passes"
        f" its {format_scaled(ceiling, 100)} bar ceiling; that juice"
        " is a harsher fraction",
    )
    minutes = parse_scaled(args.minutes, "minutes", 1, minimum=1, maximum=1440)
    volume_ml = parse_scaled(args.volume_l, "volume-l", 1000, minimum=1)
    turbidity = (
        None
        if args.turbidity_ntu is None
        else parse_scaled(
            args.turbidity_ntu, "turbidity-ntu", 1, minimum=0, maximum=4000
        )
    )
    cycles = _cycles(store, int(row["id"]))
    if cycles:
        last = cycles[-1]
        _check(
            pressure >= int(last["pressure_centi_bar"]),
            "pressure does not fall within a load; the last cycle"
            f" ran at {format_scaled(int(last['pressure_centi_bar']), 100)} bar",
        )
        _check(
            FRACTIONS.index(fraction) >= FRACTIONS.index(str(last["fraction"])),
            f"fractions do not regress: {last['fraction']} juice is"
            f" already taken, {fraction} cannot follow it",
        )
    total_ml = sum(int(c["volume_ml"]) for c in cycles) + volume_ml
    _check(
        total_ml * 1000 <= MAX_YIELD_ML_PER_KG * int(row["fruit_grams"]),
        f"yield would pass {MAX_YIELD_ML_PER_KG} ml/kg of fruit;"
        " more juice than the fruit holds is a recording error",
    )
    with store.write(args.actor):
        cycle_id = insert_row(
            store,
            "press_cycles",
            load_id=int(row["id"]),
            seq=len(cycles) + 1,
            fraction=fraction,
            pressure_centi_bar=pressure,
            minutes=minutes,
            volume_ml=volume_ml,
            turbidity_ntu=turbidity,
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "cycle",
            "press_cycles",
            cycle_id,
            code=row["code"],
            fraction=fraction,
            volume_l=format_scaled(volume_ml, 1000),
        )
    return {"load": load_view(store, get_load(store, args.code))}


def finish_load(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_load(store, args.code)
    if row["status"] != "pressing":
        raise TransitionError(
            f"load {row['code']} is {row['status']}; only a pressing" " load can finish"
        )
    cycles = _cycles(store, int(row["id"]))
    _check(bool(cycles), "a load with no cycles pressed nothing")
    cake = parse_scaled(args.cake_kg, "cake-kg", 1000, minimum=0)
    fruit = int(row["fruit_grams"])
    _check(cake < fruit, "press cake cannot outweigh the fruit loaded")
    juice_ml = sum(int(c["volume_ml"]) for c in cycles)
    _check(
        juice_ml + cake <= fruit * 105 // 100,
        "juice plus cake outweighs the fruit by more than 5%;"
        " one of the three weighings is wrong",
    )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE press_loads SET status = 'finished', cake_grams = ?"
            " WHERE id = ?",
            (cake, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "finish",
            "press_loads",
            int(row["id"]),
            code=row["code"],
            yield_l_per_tonne=litres_per_tonne(juice_ml, fruit),
        )
    return {"load": load_view(store, get_load(store, args.code))}


def cancel_load(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_load(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"load {row['code']} is {row['status']}; pressing already"
            " started cannot be cancelled"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE press_loads SET status = 'cancelled' WHERE id = ?",
            (int(row["id"]),),
        )
        _audit(
            store, args.actor, "cancel", "press_loads", int(row["id"]), code=row["code"]
        )
    return {"load": load_view(store, get_load(store, args.code))}


def list_presses(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all("SELECT * FROM presses ORDER BY code")
    return {"presses": [press_view(row) for row in rows]}


def list_loads(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT l.*, p.code AS press_code, p.kind AS press_kind,"
        " h.block_id AS pick_block_id, h.kg_grams AS pick_grams,"
        " h.status AS pick_status FROM press_loads l"
        " JOIN presses p ON p.id = l.press_id"
        " JOIN harvest_picks h ON h.id = l.pick_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND l.status = ?"
        params.append(require_choice(args.status, "status", LOAD_STATUSES))
    if args.press:
        sql += " AND p.code = ? COLLATE NOCASE"
        params.append(args.press)
    rows = store.all(sql + " ORDER BY l.loaded_on, l.code", tuple(params))
    return {"loads": [load_view(store, row) for row in rows]}


def show_load(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"load": load_view(store, get_load(store, args.code))}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "press_kinds": list(PRESS_KINDS),
        "fractions": list(FRACTIONS),
        "fraction_ceiling_bar": {
            fraction: format_scaled(ceiling, 100)
            for fraction, ceiling in FRACTION_CEILING_CENTI_BAR.items()
        },
        "max_yield_ml_per_kg": MAX_YIELD_ML_PER_KG,
        "hard_press_yield_ml_per_kg": HARD_PRESS_YIELD_ML_PER_KG,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all(
        "SELECT l.*, p.code AS press_code, p.kind AS press_kind,"
        " h.block_id AS pick_block_id, h.kg_grams AS pick_grams,"
        " h.status AS pick_status FROM press_loads l"
        " JOIN presses p ON p.id = l.press_id"
        " JOIN harvest_picks h ON h.id = l.pick_id ORDER BY l.code"
    )
    views = [load_view(store, row) for row in rows]
    by_press: dict[str, dict[str, Any]] = {}
    finished_rows = [r for r in rows if r["status"] == "finished"]
    for row in finished_rows:
        entry = by_press.setdefault(
            str(row["press_code"]),
            {"loads": 0, "fruit_kg": 0, "juice_ml": 0},
        )
        entry["loads"] += 1
        entry["fruit_kg"] += int(row["fruit_grams"])
        entry["juice_ml"] += sum(
            int(c["volume_ml"]) for c in _cycles(store, int(row["id"]))
        )
    for entry in by_press.values():
        fruit_grams = int(entry.pop("fruit_kg"))
        juice_ml = int(entry.pop("juice_ml"))
        entry["fruit_kg"] = format_scaled(fruit_grams, 1000)
        entry["juice_l"] = format_scaled(juice_ml, 1000)
        entry["yield_l_per_tonne"] = litres_per_tonne(juice_ml, fruit_grams)
    return {
        "loads": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in LOAD_STATUSES},
        "by_press": by_press,
        "hard_pressed": [v["code"] for v in views if "hard-pressed" in v["flags"]],
        "taille_heavy": [v["code"] for v in views if "taille-heavy" in v["flags"]],
        "rough_juice": [v["code"] for v in views if "rough-juice" in v["flags"]],
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "pressing", help="press loads, cycles and juice fractions"
    ).add_subparsers(dest="pressing_command", required=True)
    p = top.add_parser("press-add", help="register a press")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=PRESS_KINDS)
    p.add_argument("--capacity-kg", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=add_press)
    p = top.add_parser("press-status", help="active, maintenance or retired")
    p.add_argument("code")
    p.add_argument("status", choices=PRESS_STATUSES)
    p.set_defaults(handler=set_press_status)
    p = top.add_parser("presses", help="list presses")
    p.set_defaults(handler=list_presses)
    p = top.add_parser("load", help="plan a press load from a pick")
    p.add_argument("code")
    p.add_argument("--press", required=True)
    p.add_argument("--pick", required=True, type=int)
    p.add_argument("--fruit-kg", required=True)
    p.add_argument("--whole-cluster", action="store_true")
    p.add_argument("--on")
    p.add_argument("--start-hour", default="6")
    p.add_argument("--est-minutes", default="180")
    p.add_argument("--notes")
    p.set_defaults(handler=add_load)
    p = top.add_parser("start", help="start pressing a planned load")
    p.add_argument("code")
    p.set_defaults(handler=start_load)
    p = top.add_parser("cycle", help="record a pressure cycle and fraction")
    p.add_argument("code")
    p.add_argument("--fraction", required=True, choices=FRACTIONS)
    p.add_argument("--pressure-bar", required=True)
    p.add_argument("--minutes", required=True)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--turbidity-ntu")
    p.set_defaults(handler=add_cycle)
    p = top.add_parser("finish", help="finish with the press-cake weight")
    p.add_argument("code")
    p.add_argument("--cake-kg", required=True)
    p.set_defaults(handler=finish_load)
    p = top.add_parser("cancel", help="cancel a planned load")
    p.add_argument("code")
    p.set_defaults(handler=cancel_load)
    p = top.add_parser("list", help="list press loads")
    p.add_argument("--status", choices=LOAD_STATUSES)
    p.add_argument("--press")
    p.set_defaults(handler=list_loads)
    p = top.add_parser("show", help="one press load with its cycles")
    p.add_argument("code")
    p.set_defaults(handler=show_load)
    p = top.add_parser("kinds", help="fractions, ceilings and yield caps")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="yield, fractions and flagged loads")
    p.set_defaults(handler=report)
