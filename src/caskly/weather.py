"""Weather observations, phenology tracking and frost alerts.

Daily weather is recorded per block (a block on a slope frosts
differently from the valley floor). From those rows Caskly derives
growing degree days (base 10 C, the usual viticulture base),
rainfall totals, frost days and heat days for a season.

Phenology events record when a planting reaches each growth stage
in a season. Stages have a fixed order; a season's record must be
monotone in both stage and date, so a typo cannot put veraison
before flowering.

Frost alerts are raised from a forecast minimum at or below 2 C --
the threshold where tender growth is at risk -- and move
open -> acknowledged -> resolved, with the mitigation recorded.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.common import get_block, get_planting
from caskly.errors import (
    ConflictError,
    NotFoundError,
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
    require_choice,
    require_int,
)

GROWTH_STAGES = (
    "dormant",
    "budburst",
    "shoot_growth",
    "flowering",
    "fruit_set",
    "veraison",
    "ripening",
    "harvest",
    "post_harvest",
)
FROST_STATUSES = ("open", "acknowledged", "resolved")
#: Forecast minimum (x10 C) at or below which a frost alert is real.
FROST_ALERT_MAX_X10 = 20
#: Growing-degree-day base temperature, x10 C.
GDD_BASE_X10 = 100


def _temp(value: str, field: str) -> int:
    return parse_scaled(value, field, 10, minimum=-300, maximum=600)


def weather_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    for key in ("temp_min_x10", "temp_max_x10"):
        value = data.pop(key)
        data[key.removesuffix("_x10") + "_c"] = format_scaled(int(value), 10)
    rain = data.pop("rainfall_mm_x10")
    data["rainfall_mm"] = None if rain is None else format_scaled(int(rain), 10)
    wind = data.pop("wind_kmh_x10")
    data["wind_kmh"] = None if wind is None else format_scaled(int(wind), 10)
    data["gdd"] = format_scaled(
        gdd_x10(int(row["temp_min_x10"]), int(row["temp_max_x10"])), 10
    )
    data["frost_day"] = int(row["temp_min_x10"]) <= 0
    return data


def gdd_x10(temp_min_x10: int, temp_max_x10: int) -> int:
    """Growing degree days x10 for one day, base 10 C, floored at 0."""
    return max(0, (temp_min_x10 + temp_max_x10 - 2 * GDD_BASE_X10) // 2)


def add_weather(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    block = get_block(store, args.block)
    observed = parse_date(args.on, "on")
    temp_min = _temp(args.min_c, "min-c")
    temp_max = _temp(args.max_c, "max-c")
    if temp_min > temp_max:
        raise ValidationError("min-c must not exceed max-c")
    rainfall = (
        None
        if args.rain_mm is None
        else parse_scaled(args.rain_mm, "rain-mm", 10, minimum=0, maximum=5000)
    )
    humidity = (
        None
        if args.humidity is None
        else require_int(args.humidity, "humidity", minimum=0, maximum=100)
    )
    wind = (
        None
        if args.wind_kmh is None
        else parse_scaled(args.wind_kmh, "wind-kmh", 10, minimum=0, maximum=3000)
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO weather_observations (block_id, observed_on,"
                " temp_min_x10, temp_max_x10, rainfall_mm_x10,"
                " humidity_pct, wind_kmh_x10, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    block["id"],
                    observed.isoformat(),
                    temp_min,
                    temp_max,
                    rainfall,
                    humidity,
                    wind,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"weather for block {block['code']} on {observed} " "already recorded",
            ) from exc
        obs_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "weather.add",
            "weather_observation",
            obs_id,
            {"block": block["code"], "on": observed.isoformat()},
        )
    row = store.one(
        "SELECT w.*, b.code AS block_code FROM weather_observations w"
        " JOIN blocks b ON b.id = w.block_id WHERE w.id = ?",
        (obs_id,),
    )
    if row is None:  # pragma: no cover - just inserted
        raise NotFoundError("weather observation vanished")
    return {"weather": weather_view(row)}


def list_weather(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT w.*, b.code AS block_code FROM weather_observations w"
        " JOIN blocks b ON b.id = w.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND w.block_id = ?"
        params.append(get_block(store, args.block)["id"])
    if args.date_from:
        sql += " AND w.observed_on >= ?"
        params.append(parse_date(args.date_from, "from").isoformat())
    if args.date_to:
        sql += " AND w.observed_on <= ?"
        params.append(parse_date(args.date_to, "to").isoformat())
    rows = store.all(sql + " ORDER BY w.observed_on, b.code", tuple(params))
    return {"weather": [weather_view(row) for row in rows]}


def weather_summary(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Season totals per block: GDD, rain, frost and heat days."""
    season = require_int(args.season, "season", minimum=1900, maximum=2100)
    sql = (
        "SELECT w.*, b.code AS block_code FROM weather_observations w"
        " JOIN blocks b ON b.id = w.block_id"
        " WHERE substr(w.observed_on, 1, 4) = ?"
    )
    params: list[Any] = [str(season)]
    if args.block:
        sql += " AND w.block_id = ?"
        params.append(get_block(store, args.block)["id"])
    rows = store.all(sql + " ORDER BY b.code, w.observed_on", tuple(params))
    blocks: dict[str, dict[str, Any]] = {}
    for row in rows:
        entry = blocks.setdefault(
            str(row["block_code"]),
            {
                "block_code": row["block_code"],
                "days_recorded": 0,
                "gdd_x10": 0,
                "rainfall_mm_x10": 0,
                "rain_days": 0,
                "frost_days": 0,
                "heat_days": 0,
                "coldest_c_x10": None,
                "hottest_c_x10": None,
            },
        )
        entry["days_recorded"] += 1
        entry["gdd_x10"] += gdd_x10(int(row["temp_min_x10"]), int(row["temp_max_x10"]))
        if row["rainfall_mm_x10"] is not None:
            entry["rainfall_mm_x10"] += int(row["rainfall_mm_x10"])
            if int(row["rainfall_mm_x10"]) > 0:
                entry["rain_days"] += 1
        if int(row["temp_min_x10"]) <= 0:
            entry["frost_days"] += 1
        if int(row["temp_max_x10"]) >= 350:
            entry["heat_days"] += 1
        coldest = entry["coldest_c_x10"]
        entry["coldest_c_x10"] = (
            int(row["temp_min_x10"])
            if coldest is None
            else min(int(coldest), int(row["temp_min_x10"]))
        )
        hottest = entry["hottest_c_x10"]
        entry["hottest_c_x10"] = (
            int(row["temp_max_x10"])
            if hottest is None
            else max(int(hottest), int(row["temp_max_x10"]))
        )
    summaries = []
    for entry in blocks.values():
        summaries.append(
            {
                "block_code": entry["block_code"],
                "days_recorded": entry["days_recorded"],
                "growing_degree_days": format_scaled(int(entry["gdd_x10"]), 10),
                "rainfall_mm": format_scaled(int(entry["rainfall_mm_x10"]), 10),
                "rain_days": entry["rain_days"],
                "frost_days": entry["frost_days"],
                "heat_days": entry["heat_days"],
                "coldest_c": format_scaled(int(entry["coldest_c_x10"]), 10),
                "hottest_c": format_scaled(int(entry["hottest_c_x10"]), 10),
            }
        )
    return {"season": season, "blocks": summaries}


def phenology_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    pct = data.pop("pct_vines_x10", None)
    data["pct_vines"] = None if pct is None else format_scaled(int(pct), 10)
    return data


def add_phenology(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    planting = get_planting(store, args.planting)
    if planting["status"] == "removed":
        raise TransitionError(
            f"planting {args.planting} is removed; no phenology to record"
        )
    stage = require_choice(args.stage, "stage", GROWTH_STAGES)
    observed = parse_date(args.on, "on")
    season = observed.year
    pct = (
        None
        if args.pct is None
        else parse_scaled(args.pct, "pct", 10, minimum=0, maximum=1000)
    )
    stage_index = GROWTH_STAGES.index(stage)
    with store.write(args.actor):
        existing = store.all(
            "SELECT stage, observed_on FROM phenology_events"
            " WHERE planting_id = ? AND season = ?",
            (args.planting, season),
        )
        for row in existing:
            other_index = GROWTH_STAGES.index(str(row["stage"]))
            if other_index == stage_index:
                raise ConflictError(
                    f"planting {args.planting} already recorded {stage} "
                    f"in {season} (on {row['observed_on']})"
                )
            if other_index < stage_index and str(row["observed_on"]) > (
                observed.isoformat()
            ):
                raise ValidationError(
                    f"{stage} on {observed} precedes earlier stage "
                    f"{row['stage']} on {row['observed_on']}"
                )
            if other_index > stage_index and str(row["observed_on"]) < (
                observed.isoformat()
            ):
                raise ValidationError(
                    f"{stage} on {observed} follows later stage "
                    f"{row['stage']} on {row['observed_on']}"
                )
        cur = store.conn.execute(
            "INSERT INTO phenology_events (planting_id, season, stage,"
            " observed_on, pct_vines_x10, observer, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                args.planting,
                season,
                stage,
                observed.isoformat(),
                pct,
                optional_text(args.observer),
                optional_text(args.notes),
                now_iso(),
            ),
        )
        event_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "phenology.add",
            "phenology_event",
            event_id,
            {"planting": args.planting, "stage": stage, "season": season},
        )
    event_row = store.one(
        "SELECT p.*, b.code AS block_code, v.name AS variety_name"
        " FROM phenology_events p"
        " JOIN plantings pl ON pl.id = p.planting_id"
        " JOIN blocks b ON b.id = pl.block_id"
        " JOIN varieties v ON v.id = pl.variety_id WHERE p.id = ?",
        (event_id,),
    )
    if event_row is None:  # pragma: no cover - just inserted
        raise NotFoundError("phenology event vanished")
    return {"phenology": phenology_view(event_row)}


def list_phenology(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT p.*, b.code AS block_code, v.name AS variety_name"
        " FROM phenology_events p"
        " JOIN plantings pl ON pl.id = p.planting_id"
        " JOIN blocks b ON b.id = pl.block_id"
        " JOIN varieties v ON v.id = pl.variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.planting:
        get_planting(store, args.planting)
        sql += " AND p.planting_id = ?"
        params.append(args.planting)
    if args.season:
        sql += " AND p.season = ?"
        params.append(require_int(args.season, "season", minimum=1900, maximum=2100))
    rows = store.all(sql + " ORDER BY p.observed_on, p.id", tuple(params))
    return {"phenology": [phenology_view(row) for row in rows]}


def phenology_board(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Latest recorded stage per planting for a season."""
    season = require_int(args.season, "season", minimum=1900, maximum=2100)
    rows = store.all(
        "SELECT pl.id AS planting_id, b.code AS block_code,"
        " v.name AS variety_name, pl.status AS planting_status,"
        " p.stage, p.observed_on"
        " FROM plantings pl"
        " JOIN blocks b ON b.id = pl.block_id"
        " JOIN varieties v ON v.id = pl.variety_id"
        " LEFT JOIN phenology_events p ON p.planting_id = pl.id"
        " AND p.season = ?"
        " WHERE pl.status != 'removed'"
        " ORDER BY b.code, pl.id, p.observed_on",
        (season,),
    )
    board: dict[int, dict[str, Any]] = {}
    for row in rows:
        entry = board.setdefault(
            int(row["planting_id"]),
            {
                "planting_id": row["planting_id"],
                "block_code": row["block_code"],
                "variety_name": row["variety_name"],
                "planting_status": row["planting_status"],
                "stage": None,
                "stage_on": None,
                "stages_recorded": 0,
            },
        )
        if row["stage"] is not None:
            entry["stages_recorded"] += 1
            entry["stage"] = row["stage"]
            entry["stage_on"] = row["observed_on"]
    return {"season": season, "plantings": list(board.values())}


def frost_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    forecast = data.pop("forecast_min_x10")
    data["forecast_min_c"] = format_scaled(int(forecast), 10)
    actual = data.pop("actual_min_x10", None)
    data["actual_min_c"] = None if actual is None else format_scaled(int(actual), 10)
    data["severity"] = frost_severity(int(forecast))
    return data


def frost_severity(forecast_min_x10: int) -> str:
    if forecast_min_x10 <= -20:
        return "severe"
    if forecast_min_x10 <= 0:
        return "frost"
    return "watch"


def add_frost(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired")
    forecast_on = parse_date(args.on, "on")
    forecast_min = _temp(args.forecast_min_c, "forecast-min-c")
    if forecast_min > FROST_ALERT_MAX_X10:
        raise ValidationError(
            "forecast-min-c above 2 C is not a frost risk; "
            "record it as weather instead"
        )
    with store.write(args.actor):
        cur = store.conn.execute(
            "INSERT INTO frost_alerts (block_id, forecast_on,"
            " forecast_min_x10, mitigation, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                block["id"],
                forecast_on.isoformat(),
                forecast_min,
                optional_text(args.mitigation),
                optional_text(args.notes),
                now_iso(),
            ),
        )
        alert_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "frost.add",
            "frost_alert",
            alert_id,
            {"block": block["code"], "on": forecast_on.isoformat()},
        )
    return {"frost_alert": frost_view(_get_frost(store, alert_id))}


def _get_frost(store: Store, alert_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT f.*, b.code AS block_code FROM frost_alerts f"
        " JOIN blocks b ON b.id = f.block_id WHERE f.id = ?",
        (alert_id,),
    )
    if row is None:
        raise NotFoundError(f"no frost alert {alert_id}")
    return row


def list_frost(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT f.*, b.code AS block_code FROM frost_alerts f"
        " JOIN blocks b ON b.id = f.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND f.status = ?"
        params.append(require_choice(args.status, "status", FROST_STATUSES))
    if args.block:
        sql += " AND f.block_id = ?"
        params.append(get_block(store, args.block)["id"])
    rows = store.all(sql + " ORDER BY f.forecast_on, f.id", tuple(params))
    return {"frost_alerts": [frost_view(row) for row in rows]}


def _frost_transition(
    store: Store, args: argparse.Namespace, target: str
) -> dict[str, Any]:
    alert = _get_frost(store, args.id)
    allowed = {"acknowledged": "open", "resolved": "acknowledged"}
    if alert["status"] != allowed[target]:
        raise TransitionError(
            f"frost alert {args.id} is {alert['status']}; "
            f"only a {allowed[target]} alert can become {target}"
        )
    actual = (
        None
        if getattr(args, "actual_min_c", None) is None
        else _temp(args.actual_min_c, "actual-min-c")
    )
    damage = optional_text(getattr(args, "damage", None))
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE frost_alerts SET status = ?,"
            " actual_min_x10 = COALESCE(?, actual_min_x10),"
            " damage = CASE WHEN ? != '' THEN ? ELSE damage END"
            " WHERE id = ?",
            (target, actual, damage, damage, args.id),
        )
        store.audit(
            args.actor,
            f"frost.{target}",
            "frost_alert",
            args.id,
            {"block": alert["block_code"], "to": target},
        )
    return {"frost_alert": frost_view(_get_frost(store, args.id))}


def ack_frost(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _frost_transition(store, args, "acknowledged")


def resolve_frost(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _frost_transition(store, args, "resolved")


def register(sub: argparse._SubParsersAction[Any]) -> None:
    weather = sub.add_parser("weather", help="daily weather").add_subparsers(
        dest="weather_command", required=True
    )
    p = weather.add_parser("add", help="record a day's weather for a block")
    p.add_argument("--block", required=True)
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--min-c", required=True)
    p.add_argument("--max-c", required=True)
    p.add_argument("--rain-mm")
    p.add_argument("--humidity", type=int)
    p.add_argument("--wind-kmh")
    p.add_argument("--notes")
    p.set_defaults(handler=add_weather)
    p = weather.add_parser("list", help="list weather observations")
    p.add_argument("--block")
    p.add_argument("--from", dest="date_from")
    p.add_argument("--to", dest="date_to")
    p.set_defaults(handler=list_weather)
    p = weather.add_parser("summary", help="season GDD/rain/frost totals")
    p.add_argument("--season", type=int, required=True)
    p.add_argument("--block")
    p.set_defaults(handler=weather_summary)

    phenology = sub.add_parser(
        "phenology", help="growth-stage tracking"
    ).add_subparsers(dest="phenology_command", required=True)
    p = phenology.add_parser("add", help="record a growth stage")
    p.add_argument("--planting", type=int, required=True)
    p.add_argument("--stage", choices=GROWTH_STAGES, required=True)
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--pct", help="percent of vines at the stage")
    p.add_argument("--observer")
    p.add_argument("--notes")
    p.set_defaults(handler=add_phenology)
    p = phenology.add_parser("list", help="list phenology events")
    p.add_argument("--planting", type=int)
    p.add_argument("--season", type=int)
    p.set_defaults(handler=list_phenology)
    p = phenology.add_parser("board", help="latest stage per planting")
    p.add_argument("--season", type=int, required=True)
    p.set_defaults(handler=phenology_board)

    frost = sub.add_parser("frost", help="frost alerts").add_subparsers(
        dest="frost_command", required=True
    )
    p = frost.add_parser("add", help="raise a frost alert")
    p.add_argument("--block", required=True)
    p.add_argument("--on", required=True, help="forecast date YYYY-MM-DD")
    p.add_argument("--forecast-min-c", required=True)
    p.add_argument("--mitigation")
    p.add_argument("--notes")
    p.set_defaults(handler=add_frost)
    p = frost.add_parser("list", help="list frost alerts")
    p.add_argument("--status", choices=FROST_STATUSES)
    p.add_argument("--block")
    p.set_defaults(handler=list_frost)
    p = frost.add_parser("ack", help="acknowledge an open alert")
    p.add_argument("id", type=int)
    p.set_defaults(handler=ack_frost)
    p = frost.add_parser("resolve", help="resolve an acknowledged alert")
    p.add_argument("id", type=int)
    p.add_argument("--actual-min-c")
    p.add_argument("--damage")
    p.set_defaults(handler=resolve_frost)
