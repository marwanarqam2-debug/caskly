"""Waste streams, pomace composting and finished-compost application.

A winery makes mountains of organic material -- pomace, stems,
lees, prunings -- and a steady trickle of everything else: glass,
cardboard, chemical containers. This module tracks both:

* *waste loads* leaving the site by stream and destination, so the
  diversion rate (everything not landfilled) is a measured number,
  and hazardous loads cannot leave without a contractor and a
  docket reference;
* *compost batches* built from weighed inputs whose carbon-to-
  nitrogen ratios combine into a weighted recipe. A batch cannot
  start cooking with a recipe that will never heat, temperature
  and turning logs evidence the thermophilic phase that kills
  weed seed and pathogens, and maturity is earned -- enough days,
  enough hot days, and a pile that has cooled -- never asserted;
* *applications* of finished compost to vineyard blocks, capped
  at the finished mass recorded at maturity, with the spreading
  rate per hectare derived from the block area.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import get_block
from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store
from caskly.values import (
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

MATERIALS = (
    "pomace",
    "stems",
    "lees",
    "prunings",
    "manure",
    "straw",
    "cardboard",
    "green_waste",
    "woodchip",
    "other",
)
# Typical C:N ratios used when the operator does not supply one.
DEFAULT_CN_X10 = {
    "pomace": 300,
    "stems": 600,
    "lees": 80,
    "prunings": 700,
    "manure": 150,
    "straw": 800,
    "cardboard": 3500,
    "green_waste": 250,
    "woodchip": 4000,
    "other": 300,
}
BATCH_STATUSES = ("building", "active", "curing", "mature", "closed", "rejected")
WASTE_STREAMS = (
    "glass",
    "cardboard",
    "plastic",
    "metal",
    "chemical_containers",
    "green_waste",
    "general",
    "hazardous",
)
DESTINATIONS = ("recycled", "composted", "landfill", "hazardous_disposal", "reused")
MIN_BATCH_KG = 500
CN_MIN_X10 = 150
CN_MAX_X10 = 500
CN_IDEAL_LOW_X10 = 250
CN_IDEAL_HIGH_X10 = 350
THERMOPHILIC_X10 = 550
OVERHEAT_X10 = 750
MIN_ACTIVE_DAYS = 14
MIN_MATURE_DAYS = 60
MIN_HOT_DAYS = 7
MATURE_MAX_TEMP_X10 = 400


def get_batch(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM compost_batches WHERE code = ? COLLATE NOCASE", (ref,)
    )
    if row is None:
        raise NotFoundError(f"compost batch {ref!r} not found")
    return row


def _inputs(store: Store, batch_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM compost_inputs WHERE batch_id = ? ORDER BY id",
        (batch_id,),
    )


def _weighted_cn_x10(inputs: list[sqlite3.Row]) -> int | None:
    total_kg = sum(int(row["kg"]) for row in inputs)
    if total_kg == 0:
        return None
    weighted = sum(int(row["kg"]) * int(row["cn_x10"]) for row in inputs)
    return weighted // total_kg


def _log_stats(store: Store, batch_id: int) -> dict[str, Any]:
    row = store.one(
        "SELECT COUNT(*) AS logs,"
        " COALESCE(SUM(turned), 0) AS turnings,"
        " MAX(temperature_x10) AS max_temp,"
        " SUM(CASE WHEN temperature_x10 >= ? THEN 1 ELSE 0 END) AS hot"
        " FROM compost_logs WHERE batch_id = ?",
        (THERMOPHILIC_X10, batch_id),
    )
    last = store.one(
        "SELECT * FROM compost_logs WHERE batch_id = ?"
        " ORDER BY logged_on DESC, id DESC LIMIT 1",
        (batch_id,),
    )
    return {
        "logs": int(row["logs"]) if row else 0,
        "turnings": int(row["turnings"]) if row else 0,
        "max_temperature_c": (
            None
            if row is None or row["max_temp"] is None
            else format_scaled(int(row["max_temp"]), 10)
        ),
        "hot_days": int(row["hot"] or 0) if row else 0,
        "last_logged_on": None if last is None else last["logged_on"],
        "last_temperature_c": (
            None if last is None else format_scaled(int(last["temperature_x10"]), 10)
        ),
        "overheating": bool(
            last is not None and int(last["temperature_x10"]) > OVERHEAT_X10
        ),
    }


def _applied_kg(store: Store, batch_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(kg), 0) FROM compost_applications"
            " WHERE batch_id = ?",
            (batch_id,),
        )
    )


def batch_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    as_of = as_of or date.today()
    inputs = _inputs(store, int(row["id"]))
    input_kg = sum(int(item["kg"]) for item in inputs)
    cn = _weighted_cn_x10(inputs)
    stats = _log_stats(store, int(row["id"]))
    finished = row["finished_kg"]
    applied = _applied_kg(store, int(row["id"]))
    warnings: list[str] = []
    if cn is not None and not (CN_IDEAL_LOW_X10 <= cn <= CN_IDEAL_HIGH_X10):
        warnings.append(
            "recipe C:N outside the ideal 25-35 band; expect slow or"
            " smelly composting"
        )
    if stats["overheating"]:
        warnings.append(
            "last temperature above 75C; turn and wet the pile"
            " (spontaneous combustion risk)"
        )
    return {
        "code": row["code"],
        "name": row["name"],
        "location": row["location"],
        "status": row["status"],
        "started_on": row["started_on"],
        "age_days": (as_of - date.fromisoformat(row["started_on"])).days,
        "activated_on": row["activated_on"],
        "curing_on": row["curing_on"],
        "matured_on": row["matured_on"],
        "input_kg": input_kg,
        "materials": sorted({str(item["material"]) for item in inputs}),
        "cn_ratio": None if cn is None else format_scaled(cn, 10),
        "finished_kg": None if finished is None else int(finished),
        "applied_kg": applied,
        "remaining_kg": (None if finished is None else int(finished) - applied),
        "shrink_percent": (
            None
            if finished is None or input_kg == 0
            else percent(input_kg - int(finished), input_kg)
        ),
        **stats,
        "warnings": warnings,
        "notes": row["notes"],
    }


def _audit(
    store: Store, actor: str, action: str, entity: str, row_id: int, **d: Any
) -> None:
    store.audit(actor, f"compost.{action}", entity, row_id, d)


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def batch_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    location = require_text(args.location, "location")
    started = _on(args)
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO compost_batches (code, name, location,"
                " started_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    location,
                    started.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"compost batch {code!r} already exists"
            ) from exc
        batch = get_batch(store, code)
        _audit(
            store,
            args.actor,
            "batch_add",
            "compost_batches",
            int(batch["id"]),
            code=code,
        )
    return {"batch": batch_view(store, get_batch(store, code), started)}


def input_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    material = require_choice(args.material, "material", MATERIALS)
    kg = require_int(args.kg, "kg", minimum=1, maximum=10_000_000)
    cn = (
        parse_scaled(args.cn_ratio, "cn-ratio", 10, minimum=10, maximum=10000)
        if args.cn_ratio
        else DEFAULT_CN_X10[material]
    )
    moisture = None
    if args.moisture_percent is not None:
        moisture = require_int(
            args.moisture_percent, "moisture-percent", minimum=0, maximum=100
        )
    on = _on(args)
    with store.write(args.actor):
        batch = get_batch(store, args.batch)
        if batch["status"] not in ("building", "active"):
            raise TransitionError(
                f"batch {batch['code']} is {batch['status']}; inputs"
                " can only be added while building or active"
            )
        if on < date.fromisoformat(batch["started_on"]):
            raise ValidationError(
                "input date is before the batch started on" f" {batch['started_on']}"
            )
        cursor = store.conn.execute(
            "INSERT INTO compost_inputs (batch_id, material, kg, cn_x10,"
            " moisture_percent, added_on, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                batch["id"],
                material,
                kg,
                cn,
                moisture,
                on.isoformat(),
                args.actor,
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "input_add",
            "compost_inputs",
            int(cursor.lastrowid or 0),
            batch=batch["code"],
            material=material,
            kg=kg,
        )
    return {"batch": batch_view(store, get_batch(store, args.batch), on)}


def batch_activate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        batch = get_batch(store, args.batch)
        if batch["status"] != "building":
            raise TransitionError(
                f"batch {batch['code']} is {batch['status']}; only a"
                " building batch can be activated"
            )
        inputs = _inputs(store, int(batch["id"]))
        total_kg = sum(int(row["kg"]) for row in inputs)
        if total_kg < MIN_BATCH_KG:
            raise TransitionError(
                f"batch {batch['code']} holds {total_kg} kg; at least"
                f" {MIN_BATCH_KG} kg is needed to hold heat"
            )
        if len({row["material"] for row in inputs}) < 2:
            raise TransitionError(
                "a single-material pile will not compost properly;"
                " add a second material (greens with browns)"
            )
        cn = _weighted_cn_x10(inputs)
        if cn is None or not (CN_MIN_X10 <= cn <= CN_MAX_X10):
            shown = "unknown" if cn is None else format_scaled(cn, 10)
            raise TransitionError(
                f"recipe C:N is {shown}; outside 15-50 the pile will"
                " not heat (too much nitrogen) or will sit inert"
                " (too much carbon) -- adjust the recipe first"
            )
        if on < date.fromisoformat(batch["started_on"]):
            raise ValidationError("activation date is before the batch started")
        store.conn.execute(
            "UPDATE compost_batches SET status = 'active',"
            " activated_on = ? WHERE id = ?",
            (on.isoformat(), batch["id"]),
        )
        _audit(
            store,
            args.actor,
            "activate",
            "compost_batches",
            int(batch["id"]),
            code=batch["code"],
            cn_ratio=format_scaled(cn, 10),
        )
    return {"batch": batch_view(store, get_batch(store, args.batch), on)}


def log_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    temperature = parse_scaled(
        args.temperature_c, "temperature-c", 10, minimum=-200, maximum=1200
    )
    moisture = None
    if args.moisture_percent is not None:
        moisture = require_int(
            args.moisture_percent, "moisture-percent", minimum=0, maximum=100
        )
    on = _on(args)
    with store.write(args.actor):
        batch = get_batch(store, args.batch)
        if batch["status"] not in ("active", "curing"):
            raise TransitionError(
                f"batch {batch['code']} is {batch['status']};"
                " temperature logs belong to the active and curing"
                " phases"
            )
        if batch["activated_on"] and on < date.fromisoformat(batch["activated_on"]):
            raise ValidationError(
                "log date is before activation on" f" {batch['activated_on']}"
            )
        cursor = store.conn.execute(
            "INSERT INTO compost_logs (batch_id, logged_on,"
            " temperature_x10, moisture_percent, turned, actor,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                batch["id"],
                on.isoformat(),
                temperature,
                moisture,
                1 if args.turned else 0,
                args.actor,
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "log",
            "compost_logs",
            int(cursor.lastrowid or 0),
            batch=batch["code"],
            temperature_c=format_scaled(temperature, 10),
            turned=bool(args.turned),
        )
    view = batch_view(store, get_batch(store, args.batch), on)
    return {"batch": view, "overheating": view["overheating"]}


def batch_cure(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        batch = get_batch(store, args.batch)
        if batch["status"] != "active":
            raise TransitionError(
                f"batch {batch['code']} is {batch['status']}; only an"
                " active batch can move to curing"
            )
        activated = date.fromisoformat(batch["activated_on"])
        if (on - activated).days < MIN_ACTIVE_DAYS:
            raise TransitionError(
                f"batch {batch['code']} has been active"
                f" {(on - activated).days} days; the hot phase needs"
                f" at least {MIN_ACTIVE_DAYS} days before curing"
            )
        stats = _log_stats(store, int(batch["id"]))
        if stats["logs"] < 3:
            raise TransitionError(
                "at least three temperature logs are needed to show"
                " the hot phase happened before curing"
            )
        store.conn.execute(
            "UPDATE compost_batches SET status = 'curing',"
            " curing_on = ? WHERE id = ?",
            (on.isoformat(), batch["id"]),
        )
        _audit(
            store,
            args.actor,
            "cure",
            "compost_batches",
            int(batch["id"]),
            code=batch["code"],
        )
    return {"batch": batch_view(store, get_batch(store, args.batch), on)}


def batch_mature(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    finished_kg = require_int(args.finished_kg, "finished-kg", minimum=1)
    on = _on(args)
    with store.write(args.actor):
        batch = get_batch(store, args.batch)
        if batch["status"] != "curing":
            raise TransitionError(
                f"batch {batch['code']} is {batch['status']}; only a"
                " curing batch can mature"
            )
        started = date.fromisoformat(batch["started_on"])
        if (on - started).days < MIN_MATURE_DAYS:
            raise TransitionError(
                f"batch {batch['code']} is {(on - started).days} days"
                f" old; finished compost needs at least"
                f" {MIN_MATURE_DAYS} days"
            )
        stats = _log_stats(store, int(batch["id"]))
        if stats["hot_days"] < MIN_HOT_DAYS:
            raise TransitionError(
                f"batch {batch['code']} logged {stats['hot_days']} days"
                f" at or above 55C; {MIN_HOT_DAYS} hot days are needed"
                " to sanitise weed seed and pathogens"
            )
        last = store.one(
            "SELECT temperature_x10 FROM compost_logs WHERE batch_id = ?"
            " ORDER BY logged_on DESC, id DESC LIMIT 1",
            (batch["id"],),
        )
        if last is not None and int(last["temperature_x10"]) > MATURE_MAX_TEMP_X10:
            raise TransitionError(
                "the pile is still at"
                f" {format_scaled(int(last['temperature_x10']), 10)}C;"
                " mature compost has cooled to 40C or below"
            )
        input_kg = sum(int(row["kg"]) for row in _inputs(store, int(batch["id"])))
        if finished_kg > input_kg:
            raise ValidationError(
                f"finished mass {finished_kg} kg exceeds the"
                f" {input_kg} kg put in; compost shrinks, it does"
                " not grow"
            )
        store.conn.execute(
            "UPDATE compost_batches SET status = 'mature',"
            " matured_on = ?, finished_kg = ? WHERE id = ?",
            (on.isoformat(), finished_kg, batch["id"]),
        )
        _audit(
            store,
            args.actor,
            "mature",
            "compost_batches",
            int(batch["id"]),
            code=batch["code"],
            finished_kg=finished_kg,
        )
    return {"batch": batch_view(store, get_batch(store, args.batch), on)}


def batch_reject(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        batch = get_batch(store, args.batch)
        if batch["status"] in ("closed", "rejected"):
            raise TransitionError(f"batch {batch['code']} is already {batch['status']}")
        if _applied_kg(store, int(batch["id"])):
            raise TransitionError(
                f"batch {batch['code']} has compost already applied"
                " to blocks; it cannot be rejected after the fact"
            )
        store.conn.execute(
            "UPDATE compost_batches SET status = 'rejected'," " notes = ? WHERE id = ?",
            (reason, batch["id"]),
        )
        _audit(
            store,
            args.actor,
            "reject",
            "compost_batches",
            int(batch["id"]),
            code=batch["code"],
            reason=reason,
        )
    return {"batch": batch_view(store, get_batch(store, args.batch))}


def batch_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    batch = get_batch(store, args.batch)
    inputs = [
        {
            "id": int(row["id"]),
            "material": row["material"],
            "kg": int(row["kg"]),
            "cn_ratio": format_scaled(int(row["cn_x10"]), 10),
            "moisture_percent": row["moisture_percent"],
            "added_on": row["added_on"],
        }
        for row in _inputs(store, int(batch["id"]))
    ]
    return {"batch": batch_view(store, batch, as_of), "inputs": inputs}


def batch_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    sql = "SELECT * FROM compost_batches WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", BATCH_STATUSES))
    rows = store.all(sql + " ORDER BY started_on, code", tuple(params))
    views = [batch_view(store, row, as_of) for row in rows]
    return {"batches": views, "count": len(views)}


def application_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    kg = require_int(args.kg, "kg", minimum=1)
    on = _on(args)
    with store.write(args.actor):
        batch = get_batch(store, args.batch)
        block = get_block(store, args.block)
        if batch["status"] != "mature":
            raise TransitionError(
                f"batch {batch['code']} is {batch['status']}; only"
                " mature compost can be spread on a block"
            )
        if block["status"] == "retired":
            raise TransitionError(
                f"block {block['code']} is retired; compost belongs" " on living ground"
            )
        if batch["matured_on"] and on < date.fromisoformat(batch["matured_on"]):
            raise ValidationError(
                "application date is before the batch matured on"
                f" {batch['matured_on']}"
            )
        remaining = int(batch["finished_kg"] or 0) - _applied_kg(
            store, int(batch["id"])
        )
        if kg > remaining:
            raise InsufficientError(
                f"batch {batch['code']} has {remaining} kg of finished"
                f" compost left; cannot apply {kg} kg"
            )
        cursor = store.conn.execute(
            "INSERT INTO compost_applications (batch_id, block_id, kg,"
            " applied_on, actor, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (batch["id"], block["id"], kg, on.isoformat(), args.actor, now_iso()),
        )
        application_id = int(cursor.lastrowid or 0)
        if kg == remaining:
            store.conn.execute(
                "UPDATE compost_batches SET status = 'closed' WHERE id = ?",
                (batch["id"],),
            )
        _audit(
            store,
            args.actor,
            "apply",
            "compost_applications",
            application_id,
            batch=batch["code"],
            block=block["code"],
            kg=kg,
        )
    rate = round(kg * 10000 / int(block["area_m2"]), 1)
    return {
        "application": {
            "id": application_id,
            "batch": batch["code"],
            "block": block["code"],
            "kg": kg,
            "applied_on": on.isoformat(),
            "rate_kg_per_ha": rate,
        },
        "batch": batch_view(store, get_batch(store, args.batch), on),
    }


def application_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT a.*, b.code AS batch_code, k.code AS block_code,"
        " k.area_m2 AS area_m2 FROM compost_applications a"
        " JOIN compost_batches b ON b.id = a.batch_id"
        " JOIN blocks k ON k.id = a.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.batch:
        sql += " AND a.batch_id = ?"
        params.append(get_batch(store, args.batch)["id"])
    if args.block:
        sql += " AND a.block_id = ?"
        params.append(get_block(store, args.block)["id"])
    rows = store.all(sql + " ORDER BY a.applied_on, a.id", tuple(params))
    views = [
        {
            "id": int(row["id"]),
            "batch": row["batch_code"],
            "block": row["block_code"],
            "kg": int(row["kg"]),
            "applied_on": row["applied_on"],
            "rate_kg_per_ha": round(int(row["kg"]) * 10000 / int(row["area_m2"]), 1),
        }
        for row in rows
    ]
    return {
        "applications": views,
        "count": len(views),
        "total_kg": sum(v["kg"] for v in views),
    }


def waste_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    stream = require_choice(args.stream, "stream", WASTE_STREAMS)
    destination = require_choice(args.destination, "destination", DESTINATIONS)
    kg = require_int(args.kg, "kg", minimum=1, maximum=10_000_000)
    cost = parse_money(args.cost, "cost") if args.cost else 0
    if cost < 0:
        raise ValidationError("cost cannot be negative")
    contractor = optional_text(args.contractor, max_len=200)
    docket = optional_text(args.docket, max_len=100)
    on = _on(args)
    if stream == "hazardous" or destination == "hazardous_disposal":
        if not contractor or not docket:
            raise ValidationError(
                "hazardous waste needs a licensed contractor and a"
                " docket reference before it leaves the site"
            )
        if destination != "hazardous_disposal":
            raise ValidationError(
                "hazardous waste must go to hazardous_disposal, not" f" {destination}"
            )
    if stream == "chemical_containers" and destination == "composted":
        raise ValidationError(
            "chemical containers cannot be composted; triple-rinse" " and recycle them"
        )
    with store.write(args.actor):
        cursor = store.conn.execute(
            "INSERT INTO waste_loads (stream, destination, kg,"
            " contractor, docket, cost_cents, removed_on, actor,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                stream,
                destination,
                kg,
                contractor,
                docket,
                cost,
                on.isoformat(),
                args.actor,
                now_iso(),
            ),
        )
        load_id = int(cursor.lastrowid or 0)
        _audit(
            store,
            args.actor,
            "waste_add",
            "waste_loads",
            load_id,
            stream=stream,
            destination=destination,
            kg=kg,
        )
    return {
        "load": {
            "id": load_id,
            "stream": stream,
            "destination": destination,
            "kg": kg,
            "contractor": contractor,
            "docket": docket,
            "cost": format_money(cost),
            "removed_on": on.isoformat(),
        }
    }


def waste_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM waste_loads WHERE 1 = 1"
    params: list[Any] = []
    if args.stream:
        sql += " AND stream = ?"
        params.append(require_choice(args.stream, "stream", WASTE_STREAMS))
    if args.destination:
        sql += " AND destination = ?"
        params.append(require_choice(args.destination, "destination", DESTINATIONS))
    if args.since:
        sql += " AND removed_on >= ?"
        params.append(parse_date(args.since, "since").isoformat())
    rows = store.all(sql + " ORDER BY removed_on, id", tuple(params))
    views = [
        {
            "id": int(row["id"]),
            "stream": row["stream"],
            "destination": row["destination"],
            "kg": int(row["kg"]),
            "contractor": row["contractor"],
            "docket": row["docket"],
            "cost": format_money(int(row["cost_cents"])),
            "removed_on": row["removed_on"],
        }
        for row in rows
    ]
    return {
        "loads": views,
        "count": len(views),
        "total_kg": sum(v["kg"] for v in views),
    }


def compost_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    batches = store.all("SELECT * FROM compost_batches ORDER BY code")
    by_status: dict[str, int] = {}
    for row in batches:
        by_status[str(row["status"])] = by_status.get(str(row["status"]), 0) + 1
    input_by_material = {
        str(row["material"]): int(row["kg"])
        for row in store.all(
            "SELECT material, SUM(kg) AS kg FROM compost_inputs" " GROUP BY material"
        )
    }
    waste_by_destination = {
        str(row["destination"]): int(row["kg"])
        for row in store.all(
            "SELECT destination, SUM(kg) AS kg FROM waste_loads" " GROUP BY destination"
        )
    }
    waste_by_stream = {
        str(row["stream"]): int(row["kg"])
        for row in store.all(
            "SELECT stream, SUM(kg) AS kg FROM waste_loads GROUP BY stream"
        )
    }
    total_waste = sum(waste_by_destination.values())
    landfilled = waste_by_destination.get("landfill", 0)
    finished = int(
        store.scalar("SELECT COALESCE(SUM(finished_kg), 0) FROM compost_batches")
    )
    applied = int(store.scalar("SELECT COALESCE(SUM(kg), 0) FROM compost_applications"))
    waste_cost = int(
        store.scalar("SELECT COALESCE(SUM(cost_cents), 0) FROM waste_loads")
    )
    return {
        "batches": len(batches),
        "batches_by_status": by_status,
        "input_kg": sum(input_by_material.values()),
        "input_by_material": input_by_material,
        "finished_kg": finished,
        "applied_kg": applied,
        "compost_on_hand_kg": finished - applied,
        "waste_loads": int(store.scalar("SELECT COUNT(*) FROM waste_loads")),
        "waste_kg": total_waste,
        "waste_by_destination": waste_by_destination,
        "waste_by_stream": waste_by_stream,
        "landfilled_kg": landfilled,
        "diversion_percent": percent(total_waste - landfilled, total_waste),
        "waste_cost": format_money(waste_cost),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    comp = sub.add_parser(
        "compost", help="waste streams and pomace composting"
    ).add_subparsers(dest="compost_command", required=True)

    p = comp.add_parser("batch-add", help="start a compost batch")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--location", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=batch_add)

    p = comp.add_parser("input-add", help="add a weighed input to a batch")
    p.add_argument("batch")
    p.add_argument("--material", required=True, choices=MATERIALS)
    p.add_argument("--kg", type=int, required=True)
    p.add_argument("--cn-ratio")
    p.add_argument("--moisture-percent", type=int)
    p.add_argument("--on")
    p.set_defaults(handler=input_add)

    p = comp.add_parser("activate", help="start the hot phase")
    p.add_argument("batch")
    p.add_argument("--on")
    p.set_defaults(handler=batch_activate)

    p = comp.add_parser("log", help="record temperature and turning")
    p.add_argument("batch")
    p.add_argument("--temperature-c", required=True)
    p.add_argument("--moisture-percent", type=int)
    p.add_argument("--turned", action="store_true")
    p.add_argument("--on")
    p.set_defaults(handler=log_add)

    p = comp.add_parser("cure", help="move an active batch to curing")
    p.add_argument("batch")
    p.add_argument("--on")
    p.set_defaults(handler=batch_cure)

    p = comp.add_parser("mature", help="declare a cured batch finished")
    p.add_argument("batch")
    p.add_argument("--finished-kg", type=int, required=True)
    p.add_argument("--on")
    p.set_defaults(handler=batch_mature)

    p = comp.add_parser("reject", help="reject a batch")
    p.add_argument("batch")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=batch_reject)

    p = comp.add_parser("batch-show", help="show a batch and its inputs")
    p.add_argument("batch")
    p.add_argument("--as-of")
    p.set_defaults(handler=batch_show)

    p = comp.add_parser("batches", help="list compost batches")
    p.add_argument("--status")
    p.add_argument("--as-of")
    p.set_defaults(handler=batch_list)

    p = comp.add_parser("apply", help="spread finished compost on a block")
    p.add_argument("batch")
    p.add_argument("--block", required=True)
    p.add_argument("--kg", type=int, required=True)
    p.add_argument("--on")
    p.set_defaults(handler=application_add)

    p = comp.add_parser("applications", help="list compost applications")
    p.add_argument("--batch")
    p.add_argument("--block")
    p.set_defaults(handler=application_list)

    p = comp.add_parser("waste-add", help="record a waste load leaving site")
    p.add_argument("--stream", required=True, choices=WASTE_STREAMS)
    p.add_argument("--destination", required=True, choices=DESTINATIONS)
    p.add_argument("--kg", type=int, required=True)
    p.add_argument("--contractor")
    p.add_argument("--docket")
    p.add_argument("--cost")
    p.add_argument("--on")
    p.set_defaults(handler=waste_add)

    p = comp.add_parser("waste", help="list waste loads")
    p.add_argument("--stream")
    p.add_argument("--destination")
    p.add_argument("--since")
    p.set_defaults(handler=waste_list)

    p = comp.add_parser("report", help="compost and waste diversion totals")
    p.set_defaults(handler=compost_report)
