"""Frost protection: assets, frost events, protection runs, damage.

This module is the frost-night operations book. It is deliberately
not the weather module: weather records daily observations and
raises frost *alerts* from a forecast minimum, while here the
estate records what it owns to fight a frost, what actually
happened on a given night in a given block, what was run against
it and at what cost, and what the buds looked like afterwards.
An alert says "tonight may hurt" (and keeps the ``frost``
command); this module, under ``frostguard``, says "the wind
machine ran six hours, burned 210 litres, lifted the canopy
1.8 C, and the block still lost a fifth of its primary buds".

* Protection assets are the kit: wind machines, heaters,
  sprinklers, candles, foggers and contracted helicopter service.
  Each asset covers one block and states the area it can protect,
  which may not exceed the block itself -- a machine cannot
  protect vines that are not there. Kinds carry the rule that
  makes them that kind rather than a generic machine. A wind
  machine only earns its keep over a worthwhile area, so coverage
  below 2.00 ha is refused: below that, candles are cheaper and
  the tower is a monument. Sprinklers must state their water
  application rate, because the rate is the whole physics of
  latent-heat protection, and no other kind may state one.
  Heaters, candles, foggers and wind machines burn something, so
  they must name a fuel (candles are paraffin, heaters diesel or
  propane); sprinklers and helicopter service state none.
  Every asset states a rated temperature lift, capped per kind
  at what the physics plausibly delivers (a candle claiming
  4 C is a bonfire, not a candle). A last-serviced date plus a
  service interval derives the service-due flag, because the
  classic frost loss is the machine that would not start.
  Retirement is terminal and retired assets cannot run.
* Frost events are one block on one night: forecast minimum,
  actual minimum, dew point, inversion strength, minutes below
  zero and the growth stage at risk. Severity is derived, never
  typed, from the actual minimum against the stage's critical
  temperature -- the point where roughly a tenth of primary buds
  die. Dormant buds shrug off -15 C; at budburst the line is
  -2.2 C, tender shoot growth -1.7 C, flowering -1.1 C and
  fruit set -0.6 C, because hardiness drains away as the shoot
  grows. At or below the critical line the night is ``severe``,
  a degree below it ``critical``; within half a degree above it
  ``moderate``, warmer than that but still sub-zero ``mild``,
  and a minimum above zero is ``none`` whatever the forecast
  feared. Until actuals are recorded the severity derives from
  the forecast and is flagged provisional. An event cannot be
  dated in the future, one live event per block per night is
  enforced, the dew point may not sit above the air temperature,
  and closing an event requires the actual minimum and the
  minutes below zero: a closed event is a measured night, not
  a forecast with a tick beside it.
* Protection runs join one asset to one event on the same block,
  with clock times on the frost night (times before noon belong
  to the following morning, so 23:00 to 06:00 is seven hours,
  not minus seventeen). Overlapping runs of the same asset are
  refused, as are runs of retired assets. The physics gates are
  the point. Wind machines and helicopters only work by mixing
  warm air down from an inversion layer, so a run needs an
  inversion of at least 0.5 C recorded on the event; without
  one the fan is stirring cold air and the run needs a recorded
  override reason. Sprinklers protect by releasing latent heat
  as water freezes, and colder nights need more water: at
  least 2.0 mm/h down to -2 C, 2.8 mm/h to -4 C, 3.6 mm/h to
  -6 C and 4.5 mm/h below that, judged against the night's
  minimum; an under-rated system needs an override. A sprinkler
  run must state the temperature at which it stopped, and
  stopping at or below 0 C needs an override, because ice left
  on the vine without fresh water freezing on it drags the bud
  below air temperature -- you run until the ice melts off.
  Fuel-burning kinds record litres burned, sprinklers record
  (or derive from rate, duration and coverage) kilolitres of
  water, and every run may state a measured lift, from which
  effectiveness against the asset's rating is derived. The
  event derives its protected area and coverage percentage
  from the distinct assets that ran.
* Damage assessments count buds after the event: sampled and
  damaged derive the damage percentage and its band
  (negligible under 5%, light under 15%, moderate under 35%,
  severe at or past it). An estimated yield loss may not exceed
  the bud damage -- secondary buds and compensation mean yield
  loss is usually kinder than the bud count, never crueller
  than the count itself. A fresh assessment supersedes the
  live one for that event rather than arguing with it, so the
  history of what the block was thought to have lost survives.
  Each assessment carries whether the event was protected, so
  the report can set protected and unprotected damage side by
  side -- the only honest answer to "was it worth running?".
* The report folds a season together: events by severity, runs,
  total cost and cost per protected hectare, average
  effectiveness by asset kind, damage bands, blocks with severe
  damage, service-overdue assets, and the flag that matters
  most -- severe or critical events with no run at all.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import entity_auditor, get_block, on_date, resolve_ref
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
from caskly.store import Store, row_dict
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

ASSET_KINDS = (
    "wind_machine",
    "heater",
    "sprinkler",
    "candle",
    "fogger",
    "helicopter_service",
)
ASSET_STATUSES = ("active", "retired")
FUEL_TYPES = ("diesel", "propane", "paraffin", "petrol", "electric")
# Fuels each burning kind may claim. Candles are paraffin pots;
# heaters burn diesel or propane; wind machines and foggers are
# engine or electric driven. Sprinklers and helicopter service
# state no fuel at all.
KIND_FUELS = {
    "wind_machine": ("diesel", "propane", "electric"),
    "heater": ("diesel", "propane"),
    "candle": ("paraffin",),
    "fogger": ("diesel", "petrol", "electric"),
}
# Rated lift ceilings in deci-C per kind: what the physics can
# plausibly deliver over its stated coverage.
RATED_LIFT_MAX_DECI = {
    "wind_machine": 35,
    "heater": 40,
    "sprinkler": 40,
    "candle": 15,
    "fogger": 20,
    "helicopter_service": 30,
}
# A wind machine covering less than 2.00 ha (centi-ha) is not
# worth its tower; candles protect small blocks cheaper.
WIND_MACHINE_MIN_COVERAGE_CENTI_HA = 200
COVERAGE_MAX_CENTI_HA = 10000
RATE_MIN_CENTI_MM_H = 50
RATE_MAX_CENTI_MM_H = 1000
SERVICE_INTERVAL_DEFAULT_MONTHS = 12
SERVICE_DUE_SOON_DAYS = 30

STAGES = (
    "dormant",
    "budburst",
    "shoot_growth",
    "flowering",
    "fruit_set",
    "other",
)
# Critical temperature per stage in deci-C: the minimum at
# which roughly a tenth of primary buds are killed. Hardiness
# drains as growth advances; see the module docstring.
CRITICAL_DECI_C = {
    "dormant": -150,
    "budburst": -22,
    "shoot_growth": -17,
    "flowering": -11,
    "fruit_set": -6,
    "other": -17,
}
SEVERITIES = ("none", "mild", "moderate", "severe", "critical")
EVENT_STATUSES = ("recorded", "closed", "void")
TEMP_MIN_DECI_C = -300
TEMP_MAX_DECI_C = 200
INVERSION_MAX_DECI_C = 150
MINUTES_BELOW_ZERO_MAX = 1440

RUN_STATUSES = ("recorded", "void")
# Wind machines and helicopters mix inversion air down; below
# 0.5 C of inversion there is nothing worth mixing.
INVERSION_MIN_DECI_C = 5
INVERSION_KINDS = ("wind_machine", "helicopter_service")
# Sprinkler minimum application rate (centi-mm/h) by night
# minimum (deci-C): colder air strips heat faster, so more
# water must freeze per hour to hold the bud at 0 C.
SPRINKLER_RATE_TABLE = (
    (-20, 200),
    (-40, 280),
    (-60, 360),
    (None, 450),
)
RUN_MIN_MINUTES = 15
RUN_MAX_MINUTES = 960
MEASURED_LIFT_MIN_DECI_C = -20
MEASURED_LIFT_MAX_DECI_C = 80
FUEL_MAX_DECI_LITRES = 1_000_000
WATER_MAX_DECI_KL = 1_000_000

DAMAGE_STATUSES = ("live", "superseded")
DAMAGE_BANDS = ("negligible", "light", "moderate", "severe")
BUDS_MAX = 1_000_000

_audit = entity_auditor("frost")
_CLOCK_RE = re.compile(r"^([0-9]{1,2}):([0-9]{2})$")


def severity_for(stage: str, min_deci_c: int) -> str:
    """Severity band from a night minimum against the stage line."""
    if min_deci_c > 0:
        return "none"
    margin = min_deci_c - CRITICAL_DECI_C[stage]
    if margin <= -10:
        return "critical"
    if margin <= 0:
        return "severe"
    if margin <= 5:
        return "moderate"
    return "mild"


def sprinkler_rate_required_centi(min_deci_c: int) -> int:
    """Minimum sprinkler application rate for a night minimum."""
    for floor, rate in SPRINKLER_RATE_TABLE:
        if floor is None or min_deci_c > floor:
            return rate
    raise AssertionError("unreachable")  # pragma: no cover


def damage_band(damage_deci_pct: int) -> str:
    """Damage band from damage in deci-percent."""
    if damage_deci_pct < 50:
        return "negligible"
    if damage_deci_pct < 150:
        return "light"
    if damage_deci_pct < 350:
        return "moderate"
    return "severe"


def _temp(value: str | None, field: str) -> int | None:
    if value is None:
        return None
    return parse_scaled(
        value, field, 10, minimum=TEMP_MIN_DECI_C, maximum=TEMP_MAX_DECI_C
    )


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def _add_months(day: date, months: int) -> date:
    total = (day.year * 12 + day.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    # Clamp the day to the target month's length.
    if month == 12:
        next_month = date(year + 1, 1, 1)
    else:
        next_month = date(year, month + 1, 1)
    last_day = (next_month - timedelta(days=1)).day
    return date(year, month, min(day.day, last_day))


def _clock_minutes(value: str, field: str) -> int:
    """Clock time on the frost night as minutes from noon-ish.

    Times before noon belong to the following morning, so the
    normalised minute count runs 720 (noon) to 2159 (11:59 the
    next morning) and a run's end is simply later than its start.
    """
    match = _CLOCK_RE.match(value.strip())
    if match is None:
        raise ValidationError(f"{field} must be a clock time HH:MM")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        raise ValidationError(f"{field} must be a clock time HH:MM")
    total = hour * 60 + minute
    return total + 1440 if total < 720 else total


def _clock_text(minutes: int) -> str:
    total = minutes % 1440
    return f"{total // 60:02d}:{total % 60:02d}"


_ASSET_SELECT = (
    "SELECT a.*, b.code AS block_code, b.name AS block_name,"
    " b.area_m2 AS block_area_m2, b.status AS block_status"
    " FROM frost_assets a JOIN blocks b ON b.id = a.block_id"
)
_EVENT_SELECT = (
    "SELECT e.*, b.code AS block_code, b.name AS block_name,"
    " b.area_m2 AS block_area_m2"
    " FROM frost_events e JOIN blocks b ON b.id = e.block_id"
)
_RUN_SELECT = (
    "SELECT r.*, a.code AS asset_code, a.kind AS asset_kind,"
    " a.coverage_centi_ha AS asset_coverage_centi_ha,"
    " a.rated_lift_deci_c AS asset_rated_lift_deci_c,"
    " a.application_rate_centi_mm_h AS asset_rate_centi_mm_h,"
    " e.code AS event_code, e.event_on AS event_on,"
    " e.stage AS event_stage, b.code AS block_code"
    " FROM frost_runs r JOIN frost_assets a ON a.id = r.asset_id"
    " JOIN frost_events e ON e.id = r.event_id"
    " JOIN blocks b ON b.id = e.block_id"
)
_DAMAGE_SELECT = (
    "SELECT d.*, e.code AS event_code, e.event_on AS event_on,"
    " e.stage AS event_stage, b.code AS block_code,"
    " s.code AS superseded_by_code"
    " FROM frost_damage d JOIN frost_events e ON e.id = d.event_id"
    " JOIN blocks b ON b.id = e.block_id"
    " LEFT JOIN frost_damage s ON s.id = d.superseded_by_id"
)


def get_asset(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _ASSET_SELECT, ref, "frost asset", key="a.code")


def get_event(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _EVENT_SELECT, ref, "frost event", key="e.code")


def get_run(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _RUN_SELECT, ref, "frost run", key="r.code")


def get_damage(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _DAMAGE_SELECT, ref, "frost damage", key="d.code")


def _protected_centi_ha(store: Store, event_id: int) -> tuple[int, int]:
    """Distinct-asset protected area and run count for an event."""
    row = store.one(
        "SELECT COUNT(*) AS runs,"
        " COALESCE(SUM(coverage), 0) AS protected FROM ("
        " SELECT a.coverage_centi_ha AS coverage FROM frost_runs r"
        " JOIN frost_assets a ON a.id = r.asset_id"
        " WHERE r.event_id = ? AND r.status = 'recorded'"
        " GROUP BY r.asset_id)",
        (event_id,),
    )
    runs = store.scalar(
        "SELECT COUNT(*) FROM frost_runs" " WHERE event_id = ? AND status = 'recorded'",
        (event_id,),
    )
    protected = 0 if row is None else int(row["protected"] or 0)
    return protected, int(runs or 0)


def asset_view(row: sqlite3.Row, as_of: date | None = None) -> dict[str, Any]:
    data = row_dict(row) or {}
    as_of = as_of or date.today()
    block_area_m2 = int(data.pop("block_area_m2"))
    data.pop("block_status", None)
    coverage = int(data.pop("coverage_centi_ha"))
    rate = data.pop("application_rate_centi_mm_h")
    rated = int(data.pop("rated_lift_deci_c"))
    data["coverage_ha"] = format_scaled(coverage, 100)
    data["block_area_ha"] = format_scaled(block_area_m2, 10000)
    data["coverage_pct_of_block"] = percent(coverage * 100, block_area_m2)
    data["application_rate_mm_h"] = (
        None if rate is None else format_scaled(int(rate), 100)
    )
    data["rated_lift_c"] = format_scaled(rated, 10)
    data["fuel_type"] = data["fuel_type"] or None
    install_year = data["install_year"]
    data["age_years"] = None if install_year is None else as_of.year - int(install_year)
    last_serviced = data["last_serviced_on"]
    due: date | None = None
    if last_serviced:
        due = _add_months(
            parse_date(str(last_serviced)), int(data["service_interval_months"])
        )
    data["service_due_on"] = None if due is None else due.isoformat()
    if data["status"] == "retired":
        service_status = "retired"
    elif due is None:
        service_status = "unknown"
    elif due < as_of:
        service_status = "overdue"
    elif due <= as_of + timedelta(days=SERVICE_DUE_SOON_DAYS):
        service_status = "due_soon"
    else:
        service_status = "ok"
    data["service_status"] = service_status
    data["service_overdue"] = service_status in ("overdue", "unknown")
    return data


def event_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    block_area_m2 = int(data.pop("block_area_m2"))
    stage = str(data["stage"])
    forecast = int(data.pop("forecast_min_deci_c"))
    actual = data.pop("actual_min_deci_c")
    dew = data.pop("dew_point_deci_c")
    inversion = data.pop("inversion_deci_c")
    basis_min = forecast if actual is None else int(actual)
    data["forecast_min_c"] = format_scaled(forecast, 10)
    data["actual_min_c"] = None if actual is None else format_scaled(int(actual), 10)
    data["dew_point_c"] = None if dew is None else format_scaled(int(dew), 10)
    data["inversion_c"] = (
        None if inversion is None else format_scaled(int(inversion), 10)
    )
    data["inversion_usable"] = (
        inversion is not None and int(inversion) >= INVERSION_MIN_DECI_C
    )
    data["critical_temp_c"] = format_scaled(CRITICAL_DECI_C[stage], 10)
    data["severity"] = severity_for(stage, basis_min)
    data["severity_basis"] = "forecast" if actual is None else "actual"
    data["margin_to_critical_c"] = format_scaled(basis_min - CRITICAL_DECI_C[stage], 10)
    data["forecast_error_c"] = (
        None if actual is None else format_scaled(int(actual) - forecast, 10)
    )
    protected, runs = _protected_centi_ha(store, int(data["id"]))
    data["runs"] = runs
    data["protected"] = runs > 0
    data["protected_area_ha"] = format_scaled(protected, 100)
    data["block_area_ha"] = format_scaled(block_area_m2, 10000)
    data["coverage_pct"] = min(100.0, percent(protected * 100, block_area_m2))
    return data


def run_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    started = int(data.pop("started_minutes"))
    ended = int(data.pop("ended_minutes"))
    fuel = data.pop("fuel_deci_litres")
    water = data.pop("water_deci_kl")
    measured = data.pop("measured_lift_deci_c")
    stop_temp = data.pop("stop_temp_deci_c")
    rated = int(data.pop("asset_rated_lift_deci_c"))
    coverage = int(data.pop("asset_coverage_centi_ha"))
    rate = data.pop("asset_rate_centi_mm_h")
    cost = int(data.pop("cost_cents"))
    duration = ended - started
    data["started_at"] = _clock_text(started)
    data["ended_at"] = _clock_text(ended)
    data["duration_minutes"] = duration
    data["duration_hours"] = format_scaled(duration * 100 // 60, 100)
    data["protected_area_ha"] = format_scaled(coverage, 100)
    data["fuel_litres"] = None if fuel is None else format_scaled(int(fuel), 10)
    data["water_kl"] = None if water is None else format_scaled(int(water), 10)
    data["application_rate_mm_h"] = (
        None if rate is None else format_scaled(int(rate), 100)
    )
    data["rated_lift_c"] = format_scaled(rated, 10)
    data["measured_lift_c"] = (
        None if measured is None else format_scaled(int(measured), 10)
    )
    data["effectiveness_pct"] = (
        None if measured is None else percent(int(measured), rated)
    )
    data["stop_temp_c"] = (
        None if stop_temp is None else format_scaled(int(stop_temp), 10)
    )
    data["cost"] = format_money(cost)
    data["cost_per_ha"] = format_money(cost * 100 // coverage) if coverage else None
    data["cost_per_hour"] = format_money(cost * 60 // duration) if duration else None
    data["fuel_litres_per_ha_hour"] = (
        format_scaled(int(fuel) * 6000 // (coverage * duration), 100)
        if fuel is not None and coverage and duration
        else None
    )
    return data


def damage_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    sampled = int(data["buds_sampled"])
    damaged = int(data["buds_damaged"])
    damage_deci = round(damaged * 1000 / sampled)
    yield_loss = data.pop("yield_loss_deci_pct")
    data["damage_pct"] = format_scaled(damage_deci, 10)
    data["band"] = damage_band(damage_deci)
    data["yield_loss_pct"] = (
        None if yield_loss is None else format_scaled(int(yield_loss), 10)
    )
    protected, runs = _protected_centi_ha(store, int(data["event_id"]))
    data["event_protected"] = runs > 0
    data["event_runs"] = runs
    data["event_protected_area_ha"] = format_scaled(protected, 100)
    return data


def add_asset(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(
            f"block {block['code']} is retired; frost kit protects"
            " living vines, not a memory"
        )
    kind = require_choice(args.kind, "kind", ASSET_KINDS)
    coverage = parse_scaled(
        args.coverage_ha,
        "coverage-ha",
        100,
        minimum=1,
        maximum=COVERAGE_MAX_CENTI_HA,
    )
    if coverage * 100 > int(block["area_m2"]):
        raise ValidationError(
            f"coverage {format_scaled(coverage, 100)} ha exceeds"
            f" block {block['code']} at"
            f" {format_scaled(int(block['area_m2']), 10000)} ha;"
            " an asset cannot protect vines that are not there"
        )
    if kind == "wind_machine" and coverage < WIND_MACHINE_MIN_COVERAGE_CENTI_HA:
        raise ValidationError(
            "a wind machine covering under"
            f" {format_scaled(WIND_MACHINE_MIN_COVERAGE_CENTI_HA, 100)}"
            " ha is not worthwhile; candles protect small blocks"
            " cheaper"
        )
    rated = parse_scaled(
        args.rated_lift_c,
        "rated-lift-c",
        10,
        minimum=1,
        maximum=RATED_LIFT_MAX_DECI[kind],
    )
    fuel = ""
    if kind in KIND_FUELS:
        if not args.fuel:
            raise ValidationError(f"a {kind} burns something; state --fuel")
        fuel = require_choice(args.fuel, "fuel", KIND_FUELS[kind])
    elif args.fuel:
        raise ValidationError(f"a {kind} states no fuel; drop --fuel")
    rate: int | None = None
    if kind == "sprinkler":
        if args.application_rate_mm_h is None:
            raise ValidationError(
                "a sprinkler system must state"
                " --application-rate-mm-h; the rate is the physics"
            )
        rate = parse_scaled(
            args.application_rate_mm_h,
            "application-rate-mm-h",
            100,
            minimum=RATE_MIN_CENTI_MM_H,
            maximum=RATE_MAX_CENTI_MM_H,
        )
    elif args.application_rate_mm_h is not None:
        raise ValidationError(
            f"only a sprinkler states an application rate, not a {kind}"
        )
    install_year: int | None = None
    if args.install_year is not None:
        install_year = require_int(
            parse_scaled(args.install_year, "install-year", 1),
            "install-year",
            minimum=1950,
            maximum=date.today().year,
        )
    last_serviced = (
        parse_date(args.last_serviced, "last-serviced") if args.last_serviced else None
    )
    if last_serviced is not None and last_serviced > date.today():
        raise ValidationError("last-serviced must not be in the future")
    interval = SERVICE_INTERVAL_DEFAULT_MONTHS
    if args.service_interval_months is not None:
        interval = require_int(
            parse_scaled(args.service_interval_months, "service-interval-months", 1),
            "service-interval-months",
            minimum=1,
            maximum=60,
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO frost_assets (code, block_id, kind,"
                " coverage_centi_ha, fuel_type,"
                " application_rate_centi_mm_h, rated_lift_deci_c,"
                " install_year, last_serviced_on,"
                " service_interval_months, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    kind,
                    coverage,
                    fuel,
                    rate,
                    rated,
                    install_year,
                    last_serviced.isoformat() if last_serviced else None,
                    interval,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"frost asset {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "asset.add",
            "frost_assets",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            kind=kind,
            coverage_ha=format_scaled(coverage, 100),
            fuel_type=fuel or None,
            application_rate_mm_h=(None if rate is None else format_scaled(rate, 100)),
            rated_lift_c=format_scaled(rated, 10),
        )
    return {"asset": asset_view(get_asset(store, code))}


def service_asset(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_asset(store, args.code)
    if row["status"] == "retired":
        raise TransitionError(
            f"frost asset {row['code']} is retired; servicing it"
            " will not bring it back"
        )
    serviced_on = on_date(args)
    if serviced_on > date.today():
        raise ValidationError("service date must not be in the future")
    if row["last_serviced_on"] and serviced_on < parse_date(
        str(row["last_serviced_on"])
    ):
        raise ValidationError(
            f"asset {row['code']} was serviced"
            f" {row['last_serviced_on']}; a service cannot predate it"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE frost_assets SET last_serviced_on = ? WHERE id = ?",
            (serviced_on.isoformat(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "asset.service",
            "frost_assets",
            int(row["id"]),
            code=row["code"],
            block=row["block_code"],
            kind=row["kind"],
            serviced_on=serviced_on.isoformat(),
            note=optional_text(args.note, max_len=500) or None,
        )
    return {"asset": asset_view(get_asset(store, args.code), as_of=serviced_on)}


def retire_asset(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_asset(store, args.code)
    if row["status"] == "retired":
        raise TransitionError(f"frost asset {row['code']} is already retired")
    reason = require_text(args.reason, "reason")
    retired_on = on_date(args)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE frost_assets SET status = 'retired',"
            " retired_on = ?, retire_reason = ? WHERE id = ?",
            (retired_on.isoformat(), reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "asset.retire",
            "frost_assets",
            int(row["id"]),
            code=row["code"],
            block=row["block_code"],
            kind=row["kind"],
            reason=reason,
        )
    return {"asset": asset_view(get_asset(store, args.code))}


def show_asset(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_asset(store, args.code)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    runs = [
        run_view(item)
        for item in store.all(
            _RUN_SELECT + " WHERE r.asset_id = ? AND r.status = 'recorded'"
            " ORDER BY e.event_on DESC, r.id DESC",
            (int(row["id"]),),
        )
    ]
    view = asset_view(row, as_of=as_of)
    view["runs"] = runs
    view["runs_recorded"] = len(runs)
    view["total_cost"] = format_money(
        int(
            store.scalar(
                "SELECT COALESCE(SUM(cost_cents), 0) FROM frost_runs"
                " WHERE asset_id = ? AND status = 'recorded'",
                (int(row["id"]),),
            )
            or 0
        )
    )
    return {"asset": view}


def list_assets(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _ASSET_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.block:
        sql += " AND a.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.kind:
        sql += " AND a.kind = ?"
        params.append(require_choice(args.kind, "kind", ASSET_KINDS))
    if args.status:
        sql += " AND a.status = ?"
        params.append(require_choice(args.status, "status", ASSET_STATUSES))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    rows = store.all(sql + " ORDER BY a.code", tuple(params))
    assets = [asset_view(row, as_of=as_of) for row in rows]
    if args.service_overdue:
        assets = [item for item in assets if item["service_overdue"]]
    return {"assets": assets}


def _event_numbers(
    args: argparse.Namespace, existing: sqlite3.Row | None = None
) -> dict[str, int | None]:
    """Parse and cross-check the temperature fields of an event."""
    numbers: dict[str, int | None] = {
        "actual": _temp(args.actual_min_c, "actual-min-c"),
        "dew": _temp(args.dew_point_c, "dew-point-c"),
        "inversion": (
            None
            if args.inversion_c is None
            else parse_scaled(
                args.inversion_c,
                "inversion-c",
                10,
                minimum=0,
                maximum=INVERSION_MAX_DECI_C,
            )
        ),
        "minutes": (
            None
            if args.minutes_below_zero is None
            else require_int(
                parse_scaled(args.minutes_below_zero, "minutes-below-zero", 1),
                "minutes-below-zero",
                minimum=0,
                maximum=MINUTES_BELOW_ZERO_MAX,
            )
        ),
    }
    if existing is not None:
        for key, column in (
            ("actual", "actual_min_deci_c"),
            ("dew", "dew_point_deci_c"),
            ("inversion", "inversion_deci_c"),
            ("minutes", "minutes_below_zero"),
        ):
            if numbers[key] is None and existing[column] is not None:
                numbers[key] = int(existing[column])
    actual, dew, minutes = numbers["actual"], numbers["dew"], numbers["minutes"]
    if actual is not None and dew is not None and dew > actual:
        raise ValidationError(
            f"dew point {format_scaled(dew, 10)} C cannot sit above"
            f" the actual minimum {format_scaled(actual, 10)} C;"
            " recheck the night's numbers"
        )
    if actual is not None and actual > 0 and minutes:
        raise ValidationError(
            f"actual minimum {format_scaled(actual, 10)} C is above"
            f" zero, so minutes below zero cannot be {minutes}"
        )
    if actual is not None and actual <= 0 and minutes == 0:
        raise ValidationError(
            f"actual minimum {format_scaled(actual, 10)} C is at or"
            " below zero, so minutes below zero cannot be 0"
        )
    return numbers


def add_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    stage = require_choice(args.stage, "stage", STAGES)
    event_on = on_date(args)
    if event_on > date.today():
        raise ValidationError(
            "a frost event is a night that happened; it cannot be"
            " dated in the future (forecasts belong to weather alerts)"
        )
    forecast = _temp(args.forecast_min_c, "forecast-min-c")
    if forecast is None:  # pragma: no cover - argparse requires it
        raise ValidationError("forecast-min-c is required")
    numbers = _event_numbers(args)
    duplicate = store.one(
        "SELECT code FROM frost_events WHERE block_id = ?"
        " AND event_on = ? AND status != 'void'",
        (int(block["id"]), event_on.isoformat()),
    )
    if duplicate is not None:
        raise ValidationError(
            f"event {duplicate['code']} already records block"
            f" {block['code']} on {event_on.isoformat()}; one live"
            " event per block per night -- void it to replace it"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO frost_events (code, block_id, event_on,"
                " stage, forecast_min_deci_c, actual_min_deci_c,"
                " dew_point_deci_c, inversion_deci_c,"
                " minutes_below_zero, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    event_on.isoformat(),
                    stage,
                    forecast,
                    numbers["actual"],
                    numbers["dew"],
                    numbers["inversion"],
                    numbers["minutes"],
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"frost event {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "event.add",
            "frost_events",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            event_on=event_on.isoformat(),
            stage=stage,
            forecast_min_c=format_scaled(forecast, 10),
            actual_min_c=(
                None
                if numbers["actual"] is None
                else format_scaled(numbers["actual"], 10)
            ),
            severity=severity_for(
                stage,
                forecast if numbers["actual"] is None else numbers["actual"],
            ),
        )
    return {"event": event_view(store, get_event(store, code))}


def close_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_event(store, args.code)
    if row["status"] != "recorded":
        raise TransitionError(
            f"frost event {row['code']} is {row['status']}, not recorded"
        )
    numbers = _event_numbers(args, existing=row)
    missing = [
        name
        for name, key in (
            ("--actual-min-c", "actual"),
            ("--minutes-below-zero", "minutes"),
        )
        if numbers[key] is None
    ]
    if missing:
        raise ValidationError(
            "closing an event needs the measured night:"
            f" {' and '.join(missing)} must be recorded"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE frost_events SET status = 'closed',"
            " actual_min_deci_c = ?, dew_point_deci_c = ?,"
            " inversion_deci_c = ?, minutes_below_zero = ?"
            " WHERE id = ?",
            (
                numbers["actual"],
                numbers["dew"],
                numbers["inversion"],
                numbers["minutes"],
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "event.close",
            "frost_events",
            int(row["id"]),
            code=row["code"],
            block=row["block_code"],
            actual_min_c=format_scaled(int(numbers["actual"] or 0), 10),
            minutes_below_zero=numbers["minutes"],
            severity=severity_for(str(row["stage"]), int(numbers["actual"] or 0)),
        )
    return {"event": event_view(store, get_event(store, args.code))}


def void_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_event(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"frost event {row['code']} is already void")
    runs = int(
        store.scalar(
            "SELECT COUNT(*) FROM frost_runs WHERE event_id = ?"
            " AND status = 'recorded'",
            (int(row["id"]),),
        )
        or 0
    )
    damage = int(
        store.scalar(
            "SELECT COUNT(*) FROM frost_damage WHERE event_id = ?"
            " AND status = 'live'",
            (int(row["id"]),),
        )
        or 0
    )
    if runs or damage:
        raise TransitionError(
            f"frost event {row['code']} has {runs} recorded run(s)"
            f" and {damage} live damage assessment(s); void those"
            " first, or the night's bookkeeping orphans"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE frost_events SET status = 'void'," " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "event.void",
            "frost_events",
            int(row["id"]),
            code=row["code"],
            block=row["block_code"],
            reason=reason,
        )
    return {"event": event_view(store, get_event(store, args.code))}


def show_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_event(store, args.code)
    view = event_view(store, row)
    view["run_list"] = [
        run_view(item)
        for item in store.all(
            _RUN_SELECT + " WHERE r.event_id = ? AND r.status = 'recorded'"
            " ORDER BY r.started_minutes, r.id",
            (int(row["id"]),),
        )
    ]
    live = store.one(
        _DAMAGE_SELECT + " WHERE d.event_id = ? AND d.status = 'live'",
        (int(row["id"]),),
    )
    view["damage"] = None if live is None else damage_view(store, live)
    view["total_cost"] = format_money(
        int(
            store.scalar(
                "SELECT COALESCE(SUM(cost_cents), 0) FROM frost_runs"
                " WHERE event_id = ? AND status = 'recorded'",
                (int(row["id"]),),
            )
            or 0
        )
    )
    return {"event": view}


def list_events(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _EVENT_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.block:
        sql += " AND e.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.stage:
        sql += " AND e.stage = ?"
        params.append(require_choice(args.stage, "stage", STAGES))
    if args.status:
        sql += " AND e.status = ?"
        params.append(require_choice(args.status, "status", EVENT_STATUSES))
    if args.year:
        year = require_int(
            parse_scaled(args.year, "year", 1), "year", minimum=1900, maximum=2100
        )
        sql += " AND substr(e.event_on, 1, 4) = ?"
        params.append(str(year))
    if not args.include_void:
        sql += " AND e.status != 'void'"
    rows = store.all(sql + " ORDER BY e.event_on DESC, e.id DESC", tuple(params))
    events = [event_view(store, row) for row in rows]
    if args.severity:
        severity = require_choice(args.severity, "severity", SEVERITIES)
        events = [item for item in events if item["severity"] == severity]
    if args.unprotected:
        events = [item for item in events if not item["protected"]]
    return {"events": events}


def add_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    asset = get_asset(store, args.asset)
    event = get_event(store, args.event)
    kind = str(asset["kind"])
    if int(asset["block_id"]) != int(event["block_id"]):
        raise ValidationError(
            f"asset {asset['code']} covers block {asset['block_code']},"
            f" but event {event['code']} is on block"
            f" {event['block_code']}; protection only counts where"
            " the kit stands"
        )
    if asset["status"] == "retired":
        raise TransitionError(f"frost asset {asset['code']} is retired; it cannot run")
    if event["status"] == "void":
        raise TransitionError(f"frost event {event['code']} is void")
    started = _clock_minutes(args.started_at, "started-at")
    ended = _clock_minutes(args.ended_at, "ended-at")
    if ended <= started:
        raise ValidationError(
            f"ended-at {args.ended_at} is not after started-at"
            f" {args.started_at} on the frost night"
        )
    duration = ended - started
    if not RUN_MIN_MINUTES <= duration <= RUN_MAX_MINUTES:
        raise ValidationError(
            f"a frost run of {duration} minutes is not credible;"
            f" runs last {RUN_MIN_MINUTES} to {RUN_MAX_MINUTES} minutes"
        )
    overlap = store.one(
        "SELECT code, started_minutes, ended_minutes FROM frost_runs"
        " WHERE asset_id = ? AND event_id = ? AND status = 'recorded'"
        " AND started_minutes < ? AND ended_minutes > ?",
        (int(asset["id"]), int(event["id"]), ended, started),
    )
    if overlap is not None:
        raise ValidationError(
            f"asset {asset['code']} already ran as {overlap['code']}"
            f" {_clock_text(int(overlap['started_minutes']))} to"
            f" {_clock_text(int(overlap['ended_minutes']))} on event"
            f" {event['code']}; one machine cannot run twice at once"
        )
    override = optional_text(args.override_reason, max_len=500)
    gates: list[str] = []
    night_min = (
        int(event["actual_min_deci_c"])
        if event["actual_min_deci_c"] is not None
        else int(event["forecast_min_deci_c"])
    )
    if kind in INVERSION_KINDS:
        inversion = event["inversion_deci_c"]
        if inversion is None or int(inversion) < INVERSION_MIN_DECI_C:
            stated = (
                "no inversion is recorded"
                if inversion is None
                else f"the recorded inversion is only"
                f" {format_scaled(int(inversion), 10)} C"
            )
            gates.append(
                f"a {kind} mixes inversion air down, but {stated} on"
                f" event {event['code']} (at least"
                f" {format_scaled(INVERSION_MIN_DECI_C, 10)} C needed);"
                " without one it stirs cold air"
            )
    fuel: int | None = None
    water: int | None = None
    stop_temp: int | None = None
    if kind == "sprinkler":
        if args.fuel_litres is not None:
            raise ValidationError("a sprinkler burns no fuel; drop --fuel-litres")
        if args.stop_temp_c is None:
            raise ValidationError(
                "a sprinkler run must state --stop-temp-c, the"
                " temperature at which it stopped"
            )
        stop_temp = _temp(args.stop_temp_c, "stop-temp-c")
        if stop_temp is not None and stop_temp <= 0:
            gates.append(
                f"sprinklers stopped at {format_scaled(stop_temp, 10)} C;"
                " ice left on the vine without fresh water freezing"
                " on it drags buds below air temperature -- run"
                " until the ice melts off above 0 C"
            )
        rate = int(asset["application_rate_centi_mm_h"])
        required = sprinkler_rate_required_centi(night_min)
        if rate < required:
            gates.append(
                f"sprinkler rate {format_scaled(rate, 100)} mm/h is"
                f" under the {format_scaled(required, 100)} mm/h a"
                f" {format_scaled(night_min, 10)} C night needs;"
                " colder air needs more water freezing per hour"
            )
        if args.water_kl is not None:
            water = parse_scaled(
                args.water_kl, "water-kl", 10, minimum=1, maximum=WATER_MAX_DECI_KL
            )
        else:
            # mm/h x hours x ha: 1 mm over 1 ha is 10 kL, so
            # kL = rate_centi * minutes * coverage_centi / 60000
            # and deci-kL divides by 6000, rounded nearest.
            water = round(rate * duration * int(asset["coverage_centi_ha"]) / 6000)
    else:
        if args.water_kl is not None:
            raise ValidationError(f"a {kind} uses no water; drop --water-kl")
        if args.stop_temp_c is not None:
            raise ValidationError(
                f"only a sprinkler run states a stop temperature, not a {kind}"
            )
        if kind in KIND_FUELS:
            if args.fuel_litres is None:
                raise ValidationError(f"a {kind} run must state --fuel-litres burned")
            fuel = parse_scaled(
                args.fuel_litres,
                "fuel-litres",
                10,
                minimum=1,
                maximum=FUEL_MAX_DECI_LITRES,
            )
        elif args.fuel_litres is not None:
            raise ValidationError(
                "helicopter service is contracted; its fuel is the"
                " operator's bookkeeping, not the estate's"
            )
    if gates and not override:
        raise ValidationError(
            "; ".join(gates) + "; record --override-reason if it is intended anyway"
        )
    measured: int | None = None
    if args.measured_lift_c is not None:
        measured = parse_scaled(
            args.measured_lift_c,
            "measured-lift-c",
            10,
            minimum=MEASURED_LIFT_MIN_DECI_C,
            maximum=MEASURED_LIFT_MAX_DECI_C,
        )
    cost = _money(args.cost, "cost") or 0
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO frost_runs (code, asset_id, event_id,"
                " started_minutes, ended_minutes, fuel_deci_litres,"
                " water_deci_kl, measured_lift_deci_c,"
                " stop_temp_deci_c, cost_cents, override_reason,"
                " notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(asset["id"]),
                    int(event["id"]),
                    started,
                    ended,
                    fuel,
                    water,
                    measured,
                    stop_temp,
                    cost,
                    override,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"frost run {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "run.add",
            "frost_runs",
            int(cur.lastrowid or 0),
            code=code,
            asset=asset["code"],
            kind=kind,
            event=event["code"],
            block=event["block_code"],
            started_at=_clock_text(started),
            ended_at=_clock_text(ended),
            duration_minutes=duration,
            fuel_litres=None if fuel is None else format_scaled(fuel, 10),
            water_kl=None if water is None else format_scaled(water, 10),
            measured_lift_c=(None if measured is None else format_scaled(measured, 10)),
            effectiveness_pct=(
                None
                if measured is None
                else percent(measured, int(asset["rated_lift_deci_c"]))
            ),
            cost_cents=cost,
            gates=gates,
            override_reason=override or None,
        )
    return {
        "run": run_view(get_run(store, code)),
        "event": event_view(store, get_event(store, str(event["code"]))),
    }


def void_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_run(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"frost run {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE frost_runs SET status = 'void', void_reason = ?" " WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "run.void",
            "frost_runs",
            int(row["id"]),
            code=row["code"],
            asset=row["asset_code"],
            event=row["event_code"],
            reason=reason,
        )
    return {"run": run_view(get_run(store, args.code))}


def show_run(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"run": run_view(get_run(store, args.code))}


def list_runs(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _RUN_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.asset:
        sql += " AND r.asset_id = ?"
        params.append(int(get_asset(store, args.asset)["id"]))
    if args.event:
        sql += " AND r.event_id = ?"
        params.append(int(get_event(store, args.event)["id"]))
    if args.block:
        sql += " AND e.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.kind:
        sql += " AND a.kind = ?"
        params.append(require_choice(args.kind, "kind", ASSET_KINDS))
    if not args.include_void:
        sql += " AND r.status = 'recorded'"
    rows = store.all(sql + " ORDER BY e.event_on DESC, r.id DESC", tuple(params))
    return {"runs": [run_view(row) for row in rows]}


def add_damage(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    event = get_event(store, args.event)
    if event["status"] == "void":
        raise TransitionError(f"frost event {event['code']} is void")
    if args.block:
        block = get_block(store, args.block)
        if int(block["id"]) != int(event["block_id"]):
            raise ValidationError(
                f"event {event['code']} is on block"
                f" {event['block_code']}, not {block['code']}; damage"
                " is assessed where the frost was"
            )
    assessed_on = on_date(args)
    if assessed_on <= parse_date(str(event["event_on"])):
        raise ValidationError(
            f"damage from the {event['event_on']} frost cannot be"
            f" assessed on {assessed_on.isoformat()}; buds need a"
            " day or more to show the kill"
        )
    if assessed_on > date.today():
        raise ValidationError("assessment date must not be in the future")
    sampled = require_int(
        parse_scaled(args.buds_sampled, "buds-sampled", 1),
        "buds-sampled",
        minimum=1,
        maximum=BUDS_MAX,
    )
    damaged = require_int(
        parse_scaled(args.buds_damaged, "buds-damaged", 1),
        "buds-damaged",
        minimum=0,
        maximum=BUDS_MAX,
    )
    if damaged > sampled:
        raise ValidationError(
            f"buds damaged {damaged} cannot exceed buds sampled {sampled}"
        )
    damage_deci = round(damaged * 1000 / sampled)
    yield_loss: int | None = None
    if args.yield_loss_pct is not None:
        yield_loss = parse_scaled(
            args.yield_loss_pct, "yield-loss-pct", 10, minimum=0, maximum=1000
        )
        if yield_loss > damage_deci:
            raise ValidationError(
                f"estimated yield loss {format_scaled(yield_loss, 10)}%"
                f" exceeds bud damage {format_scaled(damage_deci, 10)}%;"
                " secondary buds compensate, so yield loss is never"
                " crueller than the bud count"
            )
    live = store.one(
        "SELECT id, code FROM frost_damage WHERE event_id = ?" " AND status = 'live'",
        (int(event["id"]),),
    )
    with store.write(args.actor):
        if live is not None:
            # Flip the old assessment first so the one-live-per-
            # event index never sees two live rows; the pointer
            # to its replacement is filled in after the insert.
            store.conn.execute(
                "UPDATE frost_damage SET status = 'superseded'" " WHERE id = ?",
                (int(live["id"]),),
            )
        try:
            cur = store.conn.execute(
                "INSERT INTO frost_damage (code, event_id,"
                " assessed_on, buds_sampled, buds_damaged,"
                " yield_loss_deci_pct, status, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'live', ?, ?)",
                (
                    code,
                    int(event["id"]),
                    assessed_on.isoformat(),
                    sampled,
                    damaged,
                    yield_loss,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"frost damage {code} already exists"
            ) from exc
        new_id = int(cur.lastrowid or 0)
        if live is not None:
            store.conn.execute(
                "UPDATE frost_damage SET superseded_by_id = ?" " WHERE id = ?",
                (new_id, int(live["id"])),
            )
        _audit(
            store,
            args.actor,
            "damage.add",
            "frost_damage",
            new_id,
            code=code,
            event=event["code"],
            block=event["block_code"],
            assessed_on=assessed_on.isoformat(),
            buds_sampled=sampled,
            buds_damaged=damaged,
            damage_pct=format_scaled(damage_deci, 10),
            band=damage_band(damage_deci),
            supersedes=None if live is None else live["code"],
        )
    return {"damage": damage_view(store, get_damage(store, code))}


def show_damage(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"damage": damage_view(store, get_damage(store, args.code))}


def list_damage(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _DAMAGE_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.event:
        sql += " AND d.event_id = ?"
        params.append(int(get_event(store, args.event)["id"]))
    if args.block:
        sql += " AND e.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if not args.include_superseded:
        sql += " AND d.status = 'live'"
    rows = store.all(sql + " ORDER BY d.assessed_on DESC, d.id DESC", tuple(params))
    items = [damage_view(store, row) for row in rows]
    if args.band:
        band = require_choice(args.band, "band", DAMAGE_BANDS)
        items = [item for item in items if item["band"] == band]
    return {"damage": items}


def show_block(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    block = get_block(store, args.block)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    assets = [
        asset_view(row, as_of=as_of)
        for row in store.all(
            _ASSET_SELECT + " WHERE a.block_id = ? ORDER BY a.code",
            (int(block["id"]),),
        )
    ]
    active = [item for item in assets if item["status"] == "active"]
    capacity_centi = sum(
        int(row["coverage_centi_ha"])
        for row in store.all(
            "SELECT coverage_centi_ha FROM frost_assets"
            " WHERE block_id = ? AND status = 'active'",
            (int(block["id"]),),
        )
    )
    events = [
        event_view(store, row)
        for row in store.all(
            _EVENT_SELECT + " WHERE e.block_id = ? AND e.status != 'void'"
            " ORDER BY e.event_on DESC, e.id DESC",
            (int(block["id"]),),
        )
    ]
    damage = [
        damage_view(store, row)
        for row in store.all(
            _DAMAGE_SELECT + " WHERE e.block_id = ? AND d.status = 'live'"
            " ORDER BY d.assessed_on DESC, d.id DESC",
            (int(block["id"]),),
        )
    ]
    spend = int(
        store.scalar(
            "SELECT COALESCE(SUM(r.cost_cents), 0) FROM frost_runs r"
            " JOIN frost_events e ON e.id = r.event_id"
            " WHERE e.block_id = ? AND r.status = 'recorded'",
            (int(block["id"]),),
        )
        or 0
    )
    worst = max(damage, key=lambda item: float(str(item["damage_pct"])), default=None)
    return {
        "block": {
            "code": block["code"],
            "name": block["name"],
            "area_ha": format_scaled(int(block["area_m2"]), 10000),
            "status": block["status"],
        },
        "assets": assets,
        "assets_active": len(active),
        "protection_capacity_ha": format_scaled(capacity_centi, 100),
        "capacity_pct_of_block": min(
            100.0, percent(capacity_centi * 100, int(block["area_m2"]))
        ),
        "service_overdue_assets": [
            item["code"] for item in active if item["service_overdue"]
        ],
        "events": events,
        "events_recorded": len(events),
        "severe_events": sum(
            1 for item in events if item["severity"] in ("severe", "critical")
        ),
        "unprotected_severe_events": [
            item["code"]
            for item in events
            if item["severity"] in ("severe", "critical") and not item["protected"]
        ],
        "damage": damage,
        "worst_damage_pct": None if worst is None else worst["damage_pct"],
        "worst_damage_band": None if worst is None else worst["band"],
        "total_cost": format_money(spend),
    }


def list_kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "asset_kinds": [
            {
                "kind": kind,
                "fuels": list(KIND_FUELS.get(kind, ())),
                "rated_lift_max_c": format_scaled(RATED_LIFT_MAX_DECI[kind], 10),
                "min_coverage_ha": (
                    format_scaled(WIND_MACHINE_MIN_COVERAGE_CENTI_HA, 100)
                    if kind == "wind_machine"
                    else None
                ),
                "needs_inversion": kind in INVERSION_KINDS,
                "states_application_rate": kind == "sprinkler",
            }
            for kind in ASSET_KINDS
        ],
        "stages": [
            {
                "stage": stage,
                "critical_temp_c": format_scaled(CRITICAL_DECI_C[stage], 10),
            }
            for stage in STAGES
        ],
        "sprinkler_rate_table": [
            {
                "night_min_above_c": (
                    None if floor is None else format_scaled(floor, 10)
                ),
                "min_rate_mm_h": format_scaled(rate, 100),
            }
            for floor, rate in SPRINKLER_RATE_TABLE
        ],
        "inversion_min_c": format_scaled(INVERSION_MIN_DECI_C, 10),
        "damage_bands": [
            {"band": "negligible", "damage_pct_below": "5"},
            {"band": "light", "damage_pct_below": "15"},
            {"band": "moderate", "damage_pct_below": "35"},
            {"band": "severe", "damage_pct_below": None},
        ],
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    year: int | None = None
    if args.year:
        year = require_int(
            parse_scaled(args.year, "year", 1), "year", minimum=1900, maximum=2100
        )
    event_sql = _EVENT_SELECT + " WHERE e.status != 'void'"
    params: list[Any] = []
    if year is not None:
        event_sql += " AND substr(e.event_on, 1, 4) = ?"
        params.append(str(year))
    events = [
        event_view(store, row)
        for row in store.all(event_sql + " ORDER BY e.event_on, e.id", tuple(params))
    ]
    by_severity = {severity: 0 for severity in SEVERITIES}
    for item in events:
        by_severity[str(item["severity"])] += 1
    event_ids = [int(item["id"]) for item in events]
    runs: list[dict[str, Any]] = []
    if event_ids:
        marks = ", ".join("?" for _ in event_ids)
        runs = [
            run_view(row)
            for row in store.all(
                _RUN_SELECT + f" WHERE r.status = 'recorded'"  # noqa: S608
                f" AND r.event_id IN ({marks})"
                " ORDER BY e.event_on, r.id",
                tuple(event_ids),
            )
        ]
    total_cost = sum(
        int(row["cost_cents"])
        for row in store.all(
            "SELECT cost_cents FROM frost_runs WHERE status = 'recorded'"  # noqa: S608
            + (
                " AND event_id IN (SELECT id FROM frost_events"
                " WHERE substr(event_on, 1, 4) = ?)"
                if year is not None
                else ""
            ),
            (str(year),) if year is not None else (),
        )
    )
    protected_centi = sum(
        int(round(float(str(item["protected_area_ha"])) * 100)) for item in events
    )
    effectiveness: dict[str, list[float]] = {}
    for run in runs:
        if run["effectiveness_pct"] is not None:
            effectiveness.setdefault(str(run["asset_kind"]), []).append(
                float(run["effectiveness_pct"])
            )
    damage: list[dict[str, Any]] = []
    if event_ids:
        marks = ", ".join("?" for _ in event_ids)
        damage = [
            damage_view(store, row)
            for row in store.all(
                _DAMAGE_SELECT + f" WHERE d.status = 'live'"  # noqa: S608
                f" AND d.event_id IN ({marks})"
                " ORDER BY d.assessed_on, d.id",
                tuple(event_ids),
            )
        ]
    by_band = {band: 0 for band in DAMAGE_BANDS}
    for item in damage:
        by_band[str(item["band"])] += 1

    def _avg_damage(items: list[dict[str, Any]]) -> str | None:
        if not items:
            return None
        total = sum(float(str(item["damage_pct"])) for item in items)
        return format_scaled(round(total / len(items) * 10), 10)

    protected_damage = [d for d in damage if d["event_protected"]]
    unprotected_damage = [d for d in damage if not d["event_protected"]]
    assets = [
        asset_view(row, as_of=as_of)
        for row in store.all(_ASSET_SELECT + " ORDER BY a.code")
    ]
    return {
        "as_of": as_of.isoformat(),
        "year": year,
        "events": len(events),
        "events_by_severity": by_severity,
        "events_closed": sum(1 for item in events if item["status"] == "closed"),
        "unprotected_severe_events": [
            item
            for item in events
            if item["severity"] in ("severe", "critical") and not item["protected"]
        ],
        "runs": len(runs),
        "total_cost": format_money(total_cost),
        "protected_hectare_events_ha": format_scaled(protected_centi, 100),
        "cost_per_protected_ha": (
            format_money(total_cost * 100 // protected_centi)
            if protected_centi
            else None
        ),
        "fuel_litres": format_scaled(
            sum(
                int(float(str(run["fuel_litres"])) * 10)
                for run in runs
                if run["fuel_litres"] is not None
            ),
            10,
        ),
        "water_kl": format_scaled(
            sum(
                int(float(str(run["water_kl"])) * 10)
                for run in runs
                if run["water_kl"] is not None
            ),
            10,
        ),
        "average_effectiveness_pct_by_kind": {
            kind: round(sum(values) / len(values), 1)
            for kind, values in sorted(effectiveness.items())
        },
        "damage_assessments": len(damage),
        "damage_by_band": by_band,
        "severe_damage": [d for d in damage if d["band"] == "severe"],
        "average_damage_pct_protected": _avg_damage(protected_damage),
        "average_damage_pct_unprotected": _avg_damage(unprotected_damage),
        "assets_active": sum(1 for a in assets if a["status"] == "active"),
        "service_overdue_assets": [
            a for a in assets if a["status"] == "active" and a["service_overdue"]
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    # The top-level ``frost`` command belongs to weather's frost
    # alerts; the protection book lives under ``frostguard``.
    top = sub.add_parser(
        "frostguard", help="frost protection assets, events, runs and damage"
    ).add_subparsers(dest="frostguard_command", required=True)
    asset = top.add_parser("asset", help="protection assets").add_subparsers(
        dest="asset_command", required=True
    )
    p = asset.add_parser("add", help="register a protection asset")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--kind", required=True, choices=ASSET_KINDS)
    p.add_argument("--coverage-ha", required=True, help="area it can protect")
    p.add_argument("--rated-lift-c", required=True, help="rated lift, C")
    p.add_argument("--fuel", choices=FUEL_TYPES)
    p.add_argument("--application-rate-mm-h", help="sprinklers only")
    p.add_argument("--install-year")
    p.add_argument("--last-serviced", help="YYYY-MM-DD")
    p.add_argument("--service-interval-months")
    p.add_argument("--notes")
    p.set_defaults(handler=add_asset)
    p = asset.add_parser("show", help="one asset and its run history")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_asset)
    p = asset.add_parser("list", help="list protection assets")
    p.add_argument("--block")
    p.add_argument("--kind", choices=ASSET_KINDS)
    p.add_argument("--status", choices=ASSET_STATUSES)
    p.add_argument("--service-overdue", action="store_true")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_assets)
    p = asset.add_parser("service", help="record a service")
    p.add_argument("code")
    p.add_argument("--on", help="serviced YYYY-MM-DD")
    p.add_argument("--note")
    p.set_defaults(handler=service_asset)
    p = asset.add_parser("retire", help="retire an asset for good")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on", help="retired YYYY-MM-DD")
    p.set_defaults(handler=retire_asset)
    event = top.add_parser("event", help="frost events").add_subparsers(
        dest="event_command", required=True
    )
    p = event.add_parser("add", help="record a frost night")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--stage", required=True, choices=STAGES)
    p.add_argument("--forecast-min-c", required=True)
    p.add_argument("--actual-min-c")
    p.add_argument("--dew-point-c")
    p.add_argument("--inversion-c", help="inversion strength, C")
    p.add_argument("--minutes-below-zero")
    p.add_argument("--on", help="night of YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_event)
    p = event.add_parser("show", help="one event, its runs and damage")
    p.add_argument("code")
    p.set_defaults(handler=show_event)
    p = event.add_parser("list", help="list frost events")
    p.add_argument("--block")
    p.add_argument("--stage", choices=STAGES)
    p.add_argument("--status", choices=EVENT_STATUSES)
    p.add_argument("--severity", choices=SEVERITIES)
    p.add_argument("--year")
    p.add_argument("--unprotected", action="store_true")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_events)
    p = event.add_parser("close", help="close with the measured night")
    p.add_argument("code")
    p.add_argument("--actual-min-c")
    p.add_argument("--dew-point-c")
    p.add_argument("--inversion-c")
    p.add_argument("--minutes-below-zero")
    p.set_defaults(handler=close_event)
    p = event.add_parser("void", help="void a mistaken event")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_event)
    run = top.add_parser("run", help="protection runs").add_subparsers(
        dest="run_command", required=True
    )
    p = run.add_parser("add", help="record a protection run")
    p.add_argument("code")
    p.add_argument("--asset", required=True)
    p.add_argument("--event", required=True)
    p.add_argument("--started-at", required=True, help="HH:MM")
    p.add_argument("--ended-at", required=True, help="HH:MM")
    p.add_argument("--fuel-litres", help="fuel-burning kinds")
    p.add_argument("--water-kl", help="sprinklers; derived if omitted")
    p.add_argument("--stop-temp-c", help="sprinklers: stop temperature")
    p.add_argument("--measured-lift-c", help="lift actually achieved")
    p.add_argument("--cost", help="USD")
    p.add_argument("--override-reason")
    p.add_argument("--notes")
    p.set_defaults(handler=add_run)
    p = run.add_parser("show", help="one protection run")
    p.add_argument("code")
    p.set_defaults(handler=show_run)
    p = run.add_parser("list", help="list protection runs")
    p.add_argument("--asset")
    p.add_argument("--event")
    p.add_argument("--block")
    p.add_argument("--kind", choices=ASSET_KINDS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_runs)
    p = run.add_parser("void", help="void a mistaken run")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_run)
    damage = top.add_parser("damage", help="damage assessments").add_subparsers(
        dest="damage_command", required=True
    )
    p = damage.add_parser("add", help="assess bud damage after an event")
    p.add_argument("code")
    p.add_argument("--event", required=True)
    p.add_argument("--block", help="must match the event's block")
    p.add_argument("--buds-sampled", required=True)
    p.add_argument("--buds-damaged", required=True)
    p.add_argument("--yield-loss-pct")
    p.add_argument("--on", help="assessed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_damage)
    p = damage.add_parser("show", help="one damage assessment")
    p.add_argument("code")
    p.set_defaults(handler=show_damage)
    p = damage.add_parser("list", help="list damage assessments")
    p.add_argument("--event")
    p.add_argument("--block")
    p.add_argument("--band", choices=DAMAGE_BANDS)
    p.add_argument("--include-superseded", action="store_true")
    p.set_defaults(handler=list_damage)
    p = top.add_parser("block", help="one block's frost state")
    p.add_argument("--block", required=True)
    p.add_argument("--as-of")
    p.set_defaults(handler=show_block)
    p = top.add_parser("kinds", help="asset kinds, critical temps, rate table")
    p.set_defaults(handler=list_kinds)
    p = top.add_parser("report", help="frost season summary")
    p.add_argument("--year")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
