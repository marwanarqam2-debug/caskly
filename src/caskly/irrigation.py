"""Irrigation scheduling: zones, water status, and events.

Irrigation is the estate's largest controllable input and its
easiest to waste quietly: a set runs its usual hours whether the
vines needed them or not, and the meter, if read at all, is read
weeks later. This module records the hydraulics and the evidence
instead of a diary note that a block "was watered":

* Zones belong to a block and state only the specification their
  method actually has. Emitter methods (drip, subsurface drip,
  micro-sprinkler) state emitter flow and emitters per vine, from
  which the gross application rate is derived through the block's
  live vine count and area; sprinkler and furrow state an
  application rate directly and may not invent emitters. Wetted
  fraction is method-true too -- a sprinkler wetting 40% of the
  block is a broken sprinkler, a drip line wetting 100% is a
  flood -- and efficiency defaults to the method's usual figure
  when not measured. A block may carry several zones but only one
  active zone per method, and zones move active <-> suspended ->
  retired, retired being terminal and blocked by live events.
* Water-status readings are method-true in unit, range and depth:
  soil probes (capacitance, tensiometer, neutron) must state the
  depth they sat at, plant measures (pressure chamber, visual
  score) have no depth and may not invent one. Each reading
  derives a stress band -- well_watered, mild, moderate, severe --
  from documented per-method thresholds, so a tensiometer's
  80 kPa and a pressure chamber's -1.2 MPa land in the same
  language. One recorded reading per block, method, date and
  depth; a mistaken one is voided, never edited.
* Events move planned -> running -> completed, with aborted and
  cancelled exits, one live event per zone. Planning states a
  target net depth or a duration and derives the other from the
  zone's gross rate and efficiency, snapshotting the rate so later
  planting changes never rewrite history. Purpose carries rules:
  frost protection needs sprinkler or micro-sprinkler coverage,
  fertigation must name its product (and only fertigation may),
  regulated deficit needs a water-status reading no older than
  fourteen days -- deficit without measurement is just neglect
  with a nicer name -- establishment needs young or grafted vines
  on the block, and leaching through drip lines needs an override
  admitting only the wetted bulb is being leached. Completing
  states actual duration and metered volume; the expected volume
  from rate, duration and block area is derived and a meter more
  than 20% away from it is refused unless an override records
  why, because that gap is where burst laterals and stuck valves
  live. Water may be drawn against a named source from the water
  module; the source is a validated foreign key, but no
  ``water_uses`` row is written, because that ledger counts whole
  kilolitres and rounding metered litres into it would corrupt
  both records.
* A block's irrigation state is derived, never stored: season
  applied depth and volume, last event and days since, latest
  stress band, and a recommendation -- irrigate_now, monitor or
  hold -- from band, reading age and days since irrigation, with
  ``never_irrigated`` stated plainly when that is the truth. The
  report aggregates across blocks with grouped queries, not a
  query per block.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, get_block, on_date, resolve_ref
from caskly.errors import (
    ConflictError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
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

METHODS = ("drip", "subsurface_drip", "micro_sprinkler", "sprinkler", "furrow")
EMITTER_METHODS = ("drip", "subsurface_drip", "micro_sprinkler")
RATE_METHODS = ("sprinkler", "furrow")
FROST_METHODS = ("sprinkler", "micro_sprinkler")
ZONE_STATUSES = ("active", "suspended", "retired")
READING_METHODS = (
    "capacitance_probe",
    "tensiometer",
    "pressure_chamber",
    "neutron_probe",
    "visual",
)
SOIL_METHODS = ("capacitance_probe", "tensiometer", "neutron_probe")
PLANT_METHODS = ("pressure_chamber", "visual")
READING_STATUSES = ("recorded", "void")
STRESS_BANDS = ("well_watered", "mild", "moderate", "severe")
PURPOSES = (
    "establishment",
    "deficit_regulated",
    "full_replacement",
    "frost_protection",
    "fertigation",
    "leaching",
)
EVENT_STATUSES = ("planned", "running", "completed", "aborted", "cancelled")
RECOMMENDATIONS = ("irrigate_now", "monitor", "hold")

# Method defaults and wetted-fraction ranges, percent. Efficiency
# is the share of gross water reaching the root zone; wetted
# fraction is the share of the block surface the method wets.
DEFAULT_EFFICIENCY_PCT = {
    "drip": 90,
    "subsurface_drip": 95,
    "micro_sprinkler": 85,
    "sprinkler": 75,
    "furrow": 60,
}
DEFAULT_WETTED_PCT = {
    "drip": 40,
    "subsurface_drip": 40,
    "micro_sprinkler": 60,
    "sprinkler": 100,
    "furrow": 70,
}
WETTED_RANGE_PCT = {
    "drip": (10, 70),
    "subsurface_drip": (10, 70),
    "micro_sprinkler": (30, 95),
    "sprinkler": (80, 100),
    "furrow": (40, 100),
}
# Reading value ranges in centi-units of each method's own unit:
# volumetric water content percent, kilopascals of soil tension,
# megapascals of stem water potential (negative), visual score.
READING_UNITS = {
    "capacitance_probe": "% VWC",
    "tensiometer": "kPa",
    "pressure_chamber": "MPa",
    "neutron_probe": "% VWC",
    "visual": "score 1-5",
}
READING_RANGE_CENTI = {
    "capacitance_probe": (0, 6000),
    "tensiometer": (0, 20000),
    "pressure_chamber": (-300, 0),
    "neutron_probe": (0, 6000),
    "visual": (100, 500),
}
# Stress-band thresholds, centi-units. Tensiometer tension rises
# as soil dries; VWC falls; stem potential falls (more negative);
# the visual score rises from 1 (active shoot growth) to 5
# (wilting and leaf drop). Bands are generic starting points for
# scheduling language, stated here once so kinds can publish them.
TENSIOMETER_BANDS_CENTI = (3000, 6000, 10000)  # mild/moderate/severe from
VWC_BANDS_CENTI = (2500, 1800, 1200)  # well/mild/moderate from, descending
PRESSURE_BANDS_CENTI = (-90, -110, -140)  # well/mild/moderate from, descending
# A regulated-deficit plan needs evidence this fresh, and a
# recommendation only trusts a reading this fresh.
RECENT_READING_DAYS = 14
# Metered volume may stray this far from the hydraulic expectation
# before an override must explain it.
VARIANCE_LIMIT_PCT = 20.0
DEPTH_MIN_CENTI_MM = 50
DEPTH_MAX_CENTI_MM = 15000
DURATION_MIN_CENTI_H = 10
DURATION_MAX_CENTI_H = 7200

_audit = entity_auditor("irrigation")


def _div_round(numerator: int, denominator: int) -> int:
    """Integer division rounding half away from zero (positive inputs)."""
    return (numerator + denominator // 2) // denominator


def stress_band(method: str, value_centi: int) -> str:
    """Derive the stress band a reading falls in, per its method."""
    if method == "tensiometer":
        mild, moderate, severe = TENSIOMETER_BANDS_CENTI
        if value_centi < mild:
            return "well_watered"
        if value_centi < moderate:
            return "mild"
        if value_centi < severe:
            return "moderate"
        return "severe"
    if method in ("capacitance_probe", "neutron_probe"):
        well, mild, moderate = VWC_BANDS_CENTI
        if value_centi >= well:
            return "well_watered"
        if value_centi >= mild:
            return "mild"
        if value_centi >= moderate:
            return "moderate"
        return "severe"
    if method == "pressure_chamber":
        well, mild, moderate = PRESSURE_BANDS_CENTI
        if value_centi >= well:
            return "well_watered"
        if value_centi >= mild:
            return "mild"
        if value_centi >= moderate:
            return "moderate"
        return "severe"
    # Visual score: 1 vigorous, 2 slowing, 3 tendrils drying,
    # 4 leaf angle/wilt, 5 leaf drop.
    if value_centi <= 100:
        return "well_watered"
    if value_centi <= 200:
        return "mild"
    if value_centi <= 300:
        return "moderate"
    return "severe"


def gross_rate_centi_mm_h(
    method: str,
    emitter_flow_centi_lph: int | None,
    emitters_per_vine_x10: int | None,
    application_rate_centi_mm_h: int | None,
    vine_count: int,
    block_area_m2: int,
) -> int | None:
    """Gross application rate over the whole block, centi-mm/hour.

    Rate methods state it directly. Emitter methods derive it:
    litres per vine per hour, times live vines, spread over the
    block area -- one litre over one square metre is one
    millimetre, so L/h/m2 is mm/h. With no live vines there is
    nothing to derive from and the rate is honestly unknown.
    """
    if method in RATE_METHODS:
        return application_rate_centi_mm_h
    if (
        emitter_flow_centi_lph is None
        or emitters_per_vine_x10 is None
        or vine_count <= 0
        or block_area_m2 <= 0
    ):
        return None
    return _div_round(
        emitter_flow_centi_lph * emitters_per_vine_x10 * vine_count,
        10 * block_area_m2,
    )


def recommendation(
    band: str | None, reading_age_days: int | None, days_since: int | None
) -> tuple[str, str]:
    """Scheduling advice from stress band, reading age, last event."""
    if (
        band is not None
        and reading_age_days is not None
        and reading_age_days <= RECENT_READING_DAYS
    ):
        if band == "severe":
            if days_since is not None and days_since <= 1:
                return (
                    "monitor",
                    "severe stress but irrigated within a day; recheck"
                    " before running again",
                )
            return ("irrigate_now", "latest reading shows severe stress")
        if band == "moderate":
            if days_since is None or days_since >= 5:
                return (
                    "irrigate_now",
                    "moderate stress and no irrigation in the last" " five days",
                )
            return ("monitor", "moderate stress; irrigated recently")
        if band == "mild":
            if days_since is not None and days_since >= 10:
                return (
                    "irrigate_now",
                    "mild stress after ten or more dry days",
                )
            return ("monitor", "mild stress; watch the next reading")
        return ("hold", "latest reading is well watered")
    if days_since is None:
        return (
            "monitor",
            "never irrigated and no recent reading; measure water"
            " status before scheduling",
        )
    if days_since >= RECENT_READING_DAYS:
        return (
            "monitor",
            f"no recent reading and {days_since} days since"
            " irrigation; measure water status",
        )
    if days_since >= 7:
        return ("monitor", f"{days_since} days since irrigation, unmeasured")
    return ("hold", "irrigated within the week; no recent reading")


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


_ZONE_SELECT = (
    "SELECT z.*, b.code AS block_code, b.status AS block_status,"
    " b.area_m2 AS block_area_m2,"
    " COALESCE(v.vines, 0) AS vine_count,"
    " COALESCE(u.events, 0) AS events_total,"
    " COALESCE(u.completed, 0) AS events_completed,"
    " COALESCE(u.live, 0) AS live_events,"
    " COALESCE(u.volume_l, 0) AS metered_volume_l,"
    " u.last_completed_on AS last_completed_on"
    " FROM irrigation_zones z"
    " JOIN blocks b ON b.id = z.block_id"
    " LEFT JOIN (SELECT block_id, SUM(vine_count) AS vines"
    "   FROM plantings WHERE status IN ('young', 'producing', 'grafted')"
    "   GROUP BY block_id) v ON v.block_id = z.block_id"
    " LEFT JOIN (SELECT zone_id, COUNT(*) AS events,"
    "   SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END)"
    "     AS completed,"
    "   SUM(CASE WHEN status IN ('planned', 'running') THEN 1 ELSE 0 END)"
    "     AS live,"
    "   COALESCE(SUM(CASE WHEN status IN ('completed', 'aborted')"
    "     THEN COALESCE(metered_volume_l, 0) ELSE 0 END), 0) AS volume_l,"
    "   MAX(CASE WHEN status = 'completed' THEN completed_on END)"
    "     AS last_completed_on"
    "   FROM irrigation_events GROUP BY zone_id) u ON u.zone_id = z.id"
)

_READING_SELECT = (
    "SELECT r.*, b.code AS block_code FROM water_status_readings r"
    " JOIN blocks b ON b.id = r.block_id"
)

_EVENT_SELECT = (
    "SELECT e.*, z.code AS zone_code, z.method AS zone_method,"
    " z.status AS zone_status, z.efficiency_pct AS zone_efficiency_pct,"
    " z.block_id AS block_id, b.code AS block_code,"
    " b.area_m2 AS block_area_m2, s.code AS source_code"
    " FROM irrigation_events e"
    " JOIN irrigation_zones z ON z.id = e.zone_id"
    " JOIN blocks b ON b.id = z.block_id"
    " LEFT JOIN water_sources s ON s.id = e.source_id"
)


def get_zone(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _ZONE_SELECT, ref, "irrigation zone", key="z.code")


def get_reading(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store, _READING_SELECT, ref, "water-status reading", key="r.code"
    )


def get_event(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _EVENT_SELECT, ref, "irrigation event", key="e.code")


def _zone_rate(row: sqlite3.Row) -> int | None:
    return gross_rate_centi_mm_h(
        str(row["method"]),
        row["emitter_flow_centi_lph"],
        row["emitters_per_vine_x10"],
        row["application_rate_centi_mm_h"],
        int(row["vine_count"]),
        int(row["block_area_m2"]),
    )


def zone_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    flow = data.pop("emitter_flow_centi_lph")
    data["emitter_flow_lph"] = None if flow is None else format_scaled(int(flow), 100)
    emitters = data.pop("emitters_per_vine_x10")
    data["emitters_per_vine"] = (
        None if emitters is None else format_scaled(int(emitters), 10)
    )
    stated = data.pop("application_rate_centi_mm_h")
    data["stated_rate_mm_h"] = (
        None if stated is None else format_scaled(int(stated), 100)
    )
    rate = _zone_rate(row)
    data["gross_rate_mm_h"] = None if rate is None else format_scaled(rate, 100)
    data["net_rate_mm_h"] = (
        None
        if rate is None
        else format_scaled(rate * int(row["efficiency_pct"]), 10000)
    )
    data["litres_per_vine_hour"] = (
        format_scaled(int(flow) * int(emitters) // 10, 100)
        if flow is not None and emitters is not None
        else None
    )
    data["block_area_ha"] = format_scaled(int(data.pop("block_area_m2")), 10000)
    volume_l = int(data.pop("metered_volume_l"))
    data["metered_volume_kl"] = format_scaled(volume_l, 1000)
    return data


def reading_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    value = int(data.pop("value_centi"))
    data["value"] = format_scaled(value, 100)
    data["unit"] = READING_UNITS[str(data["method"])]
    data["stress_band"] = stress_band(str(data["method"]), value)
    return data


def expected_volume_l(rate_centi_mm_h: int, duration_centi_h: int, area_m2: int) -> int:
    """Gross litres a set should draw: rate x duration x area.

    Centi-mm/h times centi-hours is 1/10000 mm; a millimetre over
    a square metre is a litre.
    """
    return _div_round(rate_centi_mm_h * duration_centi_h * area_m2, 10000)


def event_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    area_m2 = int(data.pop("block_area_m2"))
    efficiency = int(data.pop("zone_efficiency_pct"))
    rate = int(data.pop("rate_centi_mm_h"))
    data["rate_mm_h"] = format_scaled(rate, 100)
    data["net_rate_mm_h"] = format_scaled(rate * efficiency, 10000)
    data["planned_depth_mm"] = format_scaled(
        int(data.pop("planned_depth_centi_mm")), 100
    )
    data["planned_duration_h"] = format_scaled(
        int(data.pop("planned_duration_centi_h")), 100
    )
    data["planned_volume_kl"] = format_scaled(int(data.pop("planned_volume_l")), 1000)
    actual_duration = data.pop("actual_duration_centi_h")
    data["actual_duration_h"] = (
        None if actual_duration is None else format_scaled(int(actual_duration), 100)
    )
    metered_l = data.pop("metered_volume_l")
    data["metered_volume_kl"] = (
        None if metered_l is None else format_scaled(int(metered_l), 1000)
    )
    expected_l = (
        None
        if actual_duration is None
        else expected_volume_l(rate, int(actual_duration), area_m2)
    )
    data["expected_volume_kl"] = (
        None if expected_l is None else format_scaled(expected_l, 1000)
    )
    variance = (
        percent(int(metered_l) - expected_l, expected_l)
        if metered_l is not None and expected_l
        else None
    )
    data["volume_variance_pct"] = variance
    data["variance_flag"] = bool(
        variance is not None and abs(variance) > VARIANCE_LIMIT_PCT
    )
    # Net depth actually delivered: gross depth over the block,
    # discounted by the zone's efficiency. Centi-mm is
    # litres x efficiency / area.
    actual_depth_centi = (
        None if metered_l is None else _div_round(int(metered_l) * efficiency, area_m2)
    )
    data["actual_depth_mm"] = (
        None if actual_depth_centi is None else format_scaled(actual_depth_centi, 100)
    )
    cost = data.pop("actual_cost_cents")
    data["actual_cost"] = None if cost is None else format_money(int(cost))
    data["cost_per_kl"] = (
        format_money(int(cost) * 1000 // int(metered_l))
        if cost is not None and metered_l
        else None
    )
    data["cost_per_mm"] = (
        format_money(int(cost) * 100 // actual_depth_centi)
        if cost is not None and actual_depth_centi
        else None
    )
    return data


def add_zone(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(
            f"block {block['code']} is retired; it cannot gain an" " irrigation zone"
        )
    method = require_choice(args.method, "method", METHODS)
    flow = (
        None
        if args.emitter_flow_lph is None
        else parse_scaled(
            args.emitter_flow_lph, "emitter-flow-lph", 100, minimum=10, maximum=10000
        )
    )
    emitters = (
        None
        if args.emitters_per_vine is None
        else parse_scaled(
            args.emitters_per_vine, "emitters-per-vine", 10, minimum=1, maximum=100
        )
    )
    rate = (
        None
        if args.application_rate_mm_h is None
        else parse_scaled(
            args.application_rate_mm_h,
            "application-rate-mm-h",
            100,
            minimum=10,
            maximum=10000,
        )
    )
    if method in EMITTER_METHODS:
        if flow is None or emitters is None:
            raise ValidationError(
                f"{method} must state --emitter-flow-lph and"
                " --emitters-per-vine; its application rate is derived"
            )
        if rate is not None:
            raise ValidationError(
                f"{method} derives its rate from its emitters;"
                " drop --application-rate-mm-h"
            )
    else:
        if rate is None:
            raise ValidationError(f"{method} must state --application-rate-mm-h")
        if flow is not None or emitters is not None:
            raise ValidationError(
                f"{method} has no emitters; drop --emitter-flow-lph"
                " and --emitters-per-vine"
            )
    wetted = (
        DEFAULT_WETTED_PCT[method]
        if args.wetted_fraction_pct is None
        else parse_scaled(args.wetted_fraction_pct, "wetted-fraction-pct", 1)
    )
    low, high = WETTED_RANGE_PCT[method]
    if not low <= wetted <= high:
        raise ValidationError(
            f"wetted-fraction-pct for {method} must sit between {low}"
            f" and {high}; {wetted} does not describe a {method} zone"
        )
    efficiency = (
        DEFAULT_EFFICIENCY_PCT[method]
        if args.efficiency_pct is None
        else parse_scaled(
            args.efficiency_pct, "efficiency-pct", 1, minimum=40, maximum=100
        )
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO irrigation_zones (code, block_id, name,"
                " method, emitter_flow_centi_lph,"
                " emitters_per_vine_x10, application_rate_centi_mm_h,"
                " wetted_fraction_pct, efficiency_pct, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    require_text(args.name, "name"),
                    method,
                    flow,
                    emitters,
                    rate,
                    wetted,
                    efficiency,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"irrigation zone {code} already exists (or block"
                f" {block['code']} already has an active {method} zone)",
            ) from exc
        _audit(
            store,
            args.actor,
            "zone.add",
            "irrigation_zones",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            method=method,
        )
    return {"zone": zone_view(get_zone(store, code))}


def _live_events(store: Store, zone_id: int, statuses: tuple[str, ...]) -> int:
    marks = ", ".join("?" for _ in statuses)
    return int(
        store.scalar(
            f"SELECT COUNT(*) FROM irrigation_events WHERE zone_id = ?"  # noqa: S608
            f" AND status IN ({marks})",
            (zone_id, *statuses),
        )
        or 0
    )


def _zone_transition(
    store: Store, args: argparse.Namespace, target: str
) -> dict[str, Any]:
    row = get_zone(store, args.code)
    current = str(row["status"])
    if current == "retired":
        raise TransitionError(
            f"irrigation zone {row['code']} is retired; retirement is terminal"
        )
    if target == "suspended":
        if current != "active":
            raise TransitionError(
                f"irrigation zone {row['code']} is {current}, not active"
            )
        if _live_events(store, int(row["id"]), ("running",)):
            raise TransitionError(
                f"irrigation zone {row['code']} has a running event;"
                " finish or abort it before suspending the zone"
            )
    elif target == "active":
        if current != "suspended":
            raise TransitionError(
                f"irrigation zone {row['code']} is {current}, not suspended"
            )
        clash = store.one(
            "SELECT code FROM irrigation_zones WHERE block_id = ?"
            " AND method = ? AND status = 'active' AND id != ?",
            (int(row["block_id"]), str(row["method"]), int(row["id"])),
        )
        if clash is not None:
            raise ConflictError(
                f"block {row['block_code']} already has active"
                f" {row['method']} zone {clash['code']}; suspend or"
                " retire it before resuming this one"
            )
    else:  # retired
        live = _live_events(store, int(row["id"]), ("planned", "running"))
        if live:
            raise TransitionError(
                f"irrigation zone {row['code']} has {live} live"
                " event(s); finish or cancel them before retiring it"
            )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "UPDATE irrigation_zones SET status = ?,"
                " status_reason = ? WHERE id = ?",
                (target, "" if target == "active" else reason, int(row["id"])),
            )
        except sqlite3.IntegrityError as exc:  # pragma: no cover - prechecked
            raise conflict_or_validation(
                exc,
                f"block {row['block_code']} already has an active"
                f" {row['method']} zone",
            ) from exc
        _audit(
            store,
            args.actor,
            f"zone.{target}",
            "irrigation_zones",
            int(row["id"]),
            code=row["code"],
            block=row["block_code"],
            reason=reason,
        )
    return {"zone": zone_view(get_zone(store, args.code))}


def suspend_zone(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _zone_transition(store, args, "suspended")


def resume_zone(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _zone_transition(store, args, "active")


def retire_zone(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _zone_transition(store, args, "retired")


def list_zones(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _ZONE_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.block:
        sql += " AND z.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.method:
        sql += " AND z.method = ?"
        params.append(require_choice(args.method, "method", METHODS))
    if args.status:
        sql += " AND z.status = ?"
        params.append(require_choice(args.status, "status", ZONE_STATUSES))
    rows = store.all(sql + " ORDER BY b.code, z.method, z.code", tuple(params))
    return {"zones": [zone_view(row) for row in rows]}


def show_zone(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"zone": zone_view(get_zone(store, args.code))}


def add_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired; it cannot be read")
    method = require_choice(args.method, "method", READING_METHODS)
    low, high = READING_RANGE_CENTI[method]
    value = parse_scaled(args.value, "value", 100, minimum=low, maximum=high)
    if method == "visual" and value % 100:
        raise ValidationError("a visual score is a whole number from 1 to 5")
    depth_cm = args.depth_cm
    if method in SOIL_METHODS:
        if depth_cm is None:
            raise ValidationError(
                f"{method} must state --depth-cm; a soil reading"
                " without its depth cannot be compared"
            )
        require_int(depth_cm, "depth-cm", minimum=10, maximum=200)
    elif depth_cm is not None:
        raise ValidationError(f"{method} reads the vine, not the soil; drop --depth-cm")
    read_on = on_date(args)
    band = stress_band(method, value)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO water_status_readings (code, block_id,"
                " read_on, method, depth_cm, value_centi, tester,"
                " notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    read_on.isoformat(),
                    method,
                    depth_cm,
                    value,
                    optional_text(args.tester, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"water-status reading {code} already exists (or block"
                f" {block['code']} already has a {method} reading on"
                f" {read_on.isoformat()}"
                + ("" if depth_cm is None else f" at {depth_cm} cm")
                + "; void it first if it was mistaken)",
            ) from exc
        _audit(
            store,
            args.actor,
            "reading.add",
            "water_status_readings",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            method=method,
            stress_band=band,
        )
    return {"reading": reading_view(get_reading(store, code))}


def void_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_reading(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"water-status reading {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE water_status_readings SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "reading.void",
            "water_status_readings",
            int(row["id"]),
            code=row["code"],
            block=row["block_code"],
            reason=reason,
        )
    return {"reading": reading_view(get_reading(store, args.code))}


def list_readings(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _READING_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.block:
        sql += " AND r.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.method:
        sql += " AND r.method = ?"
        params.append(require_choice(args.method, "method", READING_METHODS))
    if not args.include_void:
        sql += " AND r.status = 'recorded'"
    rows = store.all(sql + " ORDER BY r.read_on DESC, r.id DESC", tuple(params))
    readings = [reading_view(row) for row in rows]
    if args.band:
        band = require_choice(args.band, "band", STRESS_BANDS)
        readings = [item for item in readings if item["stress_band"] == band]
    return {"readings": readings}


def show_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"reading": reading_view(get_reading(store, args.code))}


def _latest_reading(
    store: Store, block_id: int, on_or_before: date
) -> sqlite3.Row | None:
    return store.one(
        _READING_SELECT + " WHERE r.block_id = ? AND r.status = 'recorded'"
        " AND r.read_on <= ? ORDER BY r.read_on DESC, r.id DESC LIMIT 1",
        (block_id, on_or_before.isoformat()),
    )


def plan_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    zone = get_zone(store, args.zone)
    if zone["status"] != "active":
        raise TransitionError(
            f"irrigation zone {zone['code']} is {zone['status']};"
            " it cannot be planned"
        )
    if zone["block_status"] == "retired":
        raise TransitionError(
            f"block {zone['block_code']} is retired; it cannot be irrigated"
        )
    purpose = require_choice(args.purpose, "purpose", PURPOSES)
    override = optional_text(args.override)
    product = optional_text(args.product, max_len=200)
    if purpose == "fertigation" and not product:
        raise ValidationError(
            "fertigation must name its nutrient or product with --product"
        )
    if purpose != "fertigation" and product:
        raise ValidationError(
            "only fertigation names a product; drop --product or"
            " plan the event as fertigation"
        )
    method = str(zone["method"])
    if purpose == "frost_protection" and method not in FROST_METHODS:
        raise ValidationError(
            f"frost protection needs sprinkler or micro-sprinkler"
            f" coverage to hold latent heat over the canopy;"
            f" {zone['code']} is {method}"
        )
    if purpose == "leaching" and method in ("drip", "subsurface_drip"):
        if not override:
            raise ValidationError(
                f"leaching through {method} only washes the wetted"
                " bulb and pushes salts to its edge; use a"
                " full-coverage zone or record --override"
            )
    planned_on = on_date(args)
    if purpose == "establishment" and not override:
        young = store.scalar(
            "SELECT COUNT(*) FROM plantings WHERE block_id = ?"
            " AND status IN ('young', 'grafted')",
            (int(zone["block_id"]),),
        )
        if not int(young or 0):
            raise ValidationError(
                f"establishment watering is for young or grafted"
                f" vines and block {zone['block_code']} has none;"
                " choose another purpose or record --override"
            )
    if purpose == "deficit_regulated" and not override:
        reading = _latest_reading(store, int(zone["block_id"]), planned_on)
        age = (
            None
            if reading is None
            else (planned_on - parse_date(str(reading["read_on"]))).days
        )
        if age is None or age > RECENT_READING_DAYS:
            detail = (
                "has no water-status reading"
                if reading is None
                else f"was last read {age} days before the plan" f" ({reading['code']})"
            )
            raise ValidationError(
                f"deficit_regulated needs a water-status reading no"
                f" older than {RECENT_READING_DAYS} days and block"
                f" {zone['block_code']} {detail}; measure first or"
                " record --override"
            )
    source_id: int | None = None
    source_code: str | None = None
    if args.source:
        source = resolve_ref(
            store, "SELECT * FROM water_sources", args.source, "water source"
        )
        if source["status"] == "retired":
            raise TransitionError(
                f"water source {source['code']} is retired; it cannot"
                " supply an irrigation event"
            )
        source_id = int(source["id"])
        source_code = str(source["code"])
    rate = _zone_rate(zone)
    if rate is None or rate <= 0:
        raise ValidationError(
            f"zone {zone['code']}'s application rate cannot be derived"
            f" while block {zone['block_code']} has no live vines;"
            " record the plantings first"
        )
    efficiency = int(zone["efficiency_pct"])
    if (args.target_depth_mm is None) == (args.duration_h is None):
        raise ValidationError(
            "plan with exactly one of --target-depth-mm or"
            " --duration-h; the other is derived from the zone rate"
        )
    if args.target_depth_mm is not None:
        depth_centi = parse_scaled(
            args.target_depth_mm,
            "target-depth-mm",
            100,
            minimum=DEPTH_MIN_CENTI_MM,
            maximum=DEPTH_MAX_CENTI_MM,
        )
        # Net depth = duration x gross rate x efficiency.
        duration_centi = _div_round(depth_centi * 10000, rate * efficiency)
    else:
        duration_centi = parse_scaled(
            args.duration_h,
            "duration-h",
            100,
            minimum=DURATION_MIN_CENTI_H,
            maximum=DURATION_MAX_CENTI_H,
        )
        depth_centi = _div_round(duration_centi * rate * efficiency, 10000)
    if not DURATION_MIN_CENTI_H <= duration_centi <= DURATION_MAX_CENTI_H:
        raise ValidationError(
            f"the derived set runs {format_scaled(duration_centi, 100)} h;"
            " a single set must sit between"
            f" {format_scaled(DURATION_MIN_CENTI_H, 100)} and"
            f" {format_scaled(DURATION_MAX_CENTI_H, 100)} hours --"
            " split it into sets"
        )
    if not DEPTH_MIN_CENTI_MM <= depth_centi <= DEPTH_MAX_CENTI_MM:
        raise ValidationError(
            f"the derived net depth is {format_scaled(depth_centi, 100)} mm;"
            " a single set must sit between"
            f" {format_scaled(DEPTH_MIN_CENTI_MM, 100)} and"
            f" {format_scaled(DEPTH_MAX_CENTI_MM, 100)} mm"
        )
    planned_volume_l = expected_volume_l(
        rate, duration_centi, int(zone["block_area_m2"])
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO irrigation_events (code, zone_id,"
                " source_id, purpose, product, planned_on,"
                " planned_depth_centi_mm, planned_duration_centi_h,"
                " planned_volume_l, rate_centi_mm_h,"
                " override_reason, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(zone["id"]),
                    source_id,
                    purpose,
                    product,
                    planned_on.isoformat(),
                    depth_centi,
                    duration_centi,
                    planned_volume_l,
                    rate,
                    override,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"irrigation event {code} already exists (or zone"
                f" {zone['code']} already has a live event)",
            ) from exc
        _audit(
            store,
            args.actor,
            "event.plan",
            "irrigation_events",
            int(cur.lastrowid or 0),
            code=code,
            zone=zone["code"],
            block=zone["block_code"],
            purpose=purpose,
            source=source_code,
            planned_depth_mm=format_scaled(depth_centi, 100),
            override=override or None,
        )
    return {"event": event_view(get_event(store, code))}


def start_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_event(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"irrigation event {row['code']} is {row['status']}, not planned"
        )
    if row["zone_status"] != "active":
        raise TransitionError(
            f"irrigation zone {row['zone_code']} is {row['zone_status']};"
            " resume it before starting the event"
        )
    started_on = on_date(args)
    if started_on < parse_date(str(row["planned_on"])):
        raise ValidationError("an event cannot start before it was planned")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE irrigation_events SET status = 'running',"
            " started_on = ? WHERE id = ?",
            (started_on.isoformat(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "event.start",
            "irrigation_events",
            int(row["id"]),
            code=row["code"],
            zone=row["zone_code"],
            block=row["block_code"],
        )
    return {"event": event_view(get_event(store, args.code))}


def _actuals(
    args: argparse.Namespace, *, required: bool
) -> tuple[int | None, int | None]:
    """Parse actual duration/volume as a pair, or neither."""
    if (args.duration_h is None) != (args.volume_kl is None):
        raise ValidationError(
            "state --duration-h and --volume-kl together; one without"
            " the other cannot be checked against the zone rate"
        )
    if args.duration_h is None:
        if required:
            raise ValidationError(
                "completing an event needs --duration-h and the" " metered --volume-kl"
            )
        return None, None
    duration_centi = parse_scaled(
        args.duration_h, "duration-h", 100, minimum=1, maximum=16800
    )
    volume_l = parse_scaled(args.volume_kl, "volume-kl", 1000, minimum=1)
    return duration_centi, volume_l


def complete_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_event(store, args.code)
    if row["status"] != "running":
        raise TransitionError(
            f"irrigation event {row['code']} is {row['status']}, not running"
        )
    completed_on = on_date(args)
    if completed_on < parse_date(str(row["started_on"])):
        raise ValidationError("completion must not predate the start")
    duration_centi, volume_l = _actuals(args, required=True)
    if duration_centi is None or volume_l is None:  # pragma: no cover
        raise ValidationError("completing an event needs its actuals")
    expected_l = expected_volume_l(
        int(row["rate_centi_mm_h"]), duration_centi, int(row["block_area_m2"])
    )
    variance = percent(volume_l - expected_l, expected_l) if expected_l else 0.0
    override = optional_text(args.override) or str(row["override_reason"])
    if abs(variance) > VARIANCE_LIMIT_PCT and not override:
        raise ValidationError(
            f"metered {format_scaled(volume_l, 1000)} kL is"
            f" {variance:+.1f}% from the {format_scaled(expected_l, 1000)}"
            f" kL zone {row['zone_code']}'s rate predicts for"
            f" {format_scaled(duration_centi, 100)} h; check for a"
            " burst lateral, stuck valve or misread meter, or record"
            " --override to keep the result"
        )
    cost = _money(args.actual_cost, "actual-cost")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE irrigation_events SET status = 'completed',"
            " completed_on = ?, actual_duration_centi_h = ?,"
            " metered_volume_l = ?, actual_cost_cents = ?,"
            " override_reason = ? WHERE id = ?",
            (
                completed_on.isoformat(),
                duration_centi,
                volume_l,
                cost,
                override,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "event.complete",
            "irrigation_events",
            int(row["id"]),
            code=row["code"],
            zone=row["zone_code"],
            block=row["block_code"],
            metered_volume_kl=format_scaled(volume_l, 1000),
            volume_variance_pct=variance,
        )
    return {
        "event": event_view(get_event(store, args.code)),
        "block_state": _block_state(
            store, int(row["block_id"]), completed_on.year, completed_on
        ),
    }


def abort_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_event(store, args.code)
    if row["status"] != "running":
        raise TransitionError(
            f"irrigation event {row['code']} is {row['status']}, not"
            " running; cancel a planned event instead"
        )
    reason = require_text(args.reason, "reason")
    aborted_on = on_date(args)
    if aborted_on < parse_date(str(row["started_on"])):
        raise ValidationError("an abort must not predate the start")
    duration_centi, volume_l = _actuals(args, required=False)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE irrigation_events SET status = 'aborted',"
            " completed_on = ?, actual_duration_centi_h = ?,"
            " metered_volume_l = ?, abort_reason = ? WHERE id = ?",
            (
                aborted_on.isoformat(),
                duration_centi,
                volume_l,
                reason,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "event.abort",
            "irrigation_events",
            int(row["id"]),
            code=row["code"],
            zone=row["zone_code"],
            block=row["block_code"],
            reason=reason,
            metered_volume_kl=(
                None if volume_l is None else format_scaled(volume_l, 1000)
            ),
        )
    return {"event": event_view(get_event(store, args.code))}


def cancel_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_event(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"irrigation event {row['code']} is {row['status']}, not"
            " planned; abort a running event instead"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE irrigation_events SET status = 'cancelled',"
            " abort_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "event.cancel",
            "irrigation_events",
            int(row["id"]),
            code=row["code"],
            zone=row["zone_code"],
            block=row["block_code"],
            reason=reason,
        )
    return {"event": event_view(get_event(store, args.code))}


def list_events(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _EVENT_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.zone:
        sql += " AND e.zone_id = ?"
        params.append(int(get_zone(store, args.zone)["id"]))
    if args.block:
        sql += " AND z.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.purpose:
        sql += " AND e.purpose = ?"
        params.append(require_choice(args.purpose, "purpose", PURPOSES))
    if args.status:
        sql += " AND e.status = ?"
        params.append(require_choice(args.status, "status", EVENT_STATUSES))
    rows = store.all(sql + " ORDER BY e.planned_on DESC, e.id DESC", tuple(params))
    return {"events": [event_view(row) for row in rows]}


def show_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"event": event_view(get_event(store, args.code))}


def _season_totals(
    store: Store, block_id: int, season: int, as_of: date
) -> dict[str, Any]:
    """Season-to-date applied water for one block, from metered events.

    Completed events count, and so does an aborted event that
    states a metered volume: that water really left the source and
    reached the block, whatever ended the set early.
    """
    row = store.one(
        "SELECT COUNT(*) AS events,"
        " COALESCE(SUM(e.metered_volume_l), 0) AS volume_l,"
        " COALESCE(SUM(e.metered_volume_l * z.efficiency_pct), 0)"
        "   AS weighted_l,"
        " COALESCE(SUM(CASE WHEN e.status = 'completed'"
        "   THEN COALESCE(e.actual_cost_cents, 0) ELSE 0 END), 0) AS cost"
        " FROM irrigation_events e"
        " JOIN irrigation_zones z ON z.id = e.zone_id"
        " WHERE z.block_id = ? AND e.metered_volume_l IS NOT NULL"
        " AND e.status IN ('completed', 'aborted')"
        " AND e.completed_on >= ? AND e.completed_on < ?"
        " AND e.completed_on <= ?",
        (block_id, f"{season:04d}-01-01", f"{season + 1:04d}-01-01", as_of.isoformat()),
    )
    return {
        "events": int(row["events"]) if row is not None else 0,
        "volume_l": int(row["volume_l"]) if row is not None else 0,
        "weighted_l": int(row["weighted_l"]) if row is not None else 0,
        "cost_cents": int(row["cost"]) if row is not None else 0,
    }


def _block_state(
    store: Store, block_id: int, season: int, as_of: date
) -> dict[str, Any]:
    block = store.one("SELECT * FROM blocks WHERE id = ?", (block_id,))
    if block is None:  # pragma: no cover - FK guarantees the block
        raise ValidationError(f"block {block_id} is missing")
    area_m2 = int(block["area_m2"])
    totals = _season_totals(store, block_id, season, as_of)
    latest = store.one(
        _EVENT_SELECT + " WHERE z.block_id = ? AND e.status = 'completed'"
        " AND e.completed_on <= ?"
        " ORDER BY e.completed_on DESC, e.id DESC LIMIT 1",
        (block_id, as_of.isoformat()),
    )
    reading = _latest_reading(store, block_id, as_of)
    days_since = (
        None
        if latest is None
        else (as_of - parse_date(str(latest["completed_on"]))).days
    )
    reading_age = (
        None if reading is None else (as_of - parse_date(str(reading["read_on"]))).days
    )
    band = (
        None
        if reading is None
        else stress_band(str(reading["method"]), int(reading["value_centi"]))
    )
    advice, reason = recommendation(band, reading_age, days_since)
    applied_centi_mm = _div_round(totals["weighted_l"], area_m2)
    return {
        "block": {
            "code": block["code"],
            "name": block["name"],
            "status": block["status"],
            "area_ha": format_scaled(area_m2, 10000),
        },
        "season": season,
        "as_of": as_of.isoformat(),
        "irrigation_state": "never_irrigated" if latest is None else "irrigated",
        "recommendation": advice,
        "recommendation_reason": reason,
        "season_applied_mm": format_scaled(applied_centi_mm, 100),
        "season_volume_kl": format_scaled(totals["volume_l"], 1000),
        "season_events": totals["events"],
        "season_spend": format_money(totals["cost_cents"]),
        "last_event": None if latest is None else event_view(latest),
        "days_since_irrigation": days_since,
        "latest_reading": None if reading is None else reading_view(reading),
        "latest_stress_band": band,
        "reading_age_days": reading_age,
        "zones": [
            zone_view(row)
            for row in store.all(
                _ZONE_SELECT + " WHERE z.block_id = ? ORDER BY z.method, z.code",
                (block_id,),
            )
        ],
        "live_events": [
            event_view(row)
            for row in store.all(
                _EVENT_SELECT + " WHERE z.block_id = ?"
                " AND e.status IN ('planned', 'running')"
                " ORDER BY e.planned_on, e.id",
                (block_id,),
            )
        ],
    }


def show_block(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    block = get_block(store, args.block)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    season = (
        as_of.year
        if args.season is None
        else require_int(args.season, "season", minimum=2000, maximum=2100)
    )
    return _block_state(store, int(block["id"]), season, as_of)


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "methods": list(METHODS),
        "emitter_methods": list(EMITTER_METHODS),
        "rate_methods": list(RATE_METHODS),
        "frost_protection_methods": list(FROST_METHODS),
        "default_efficiency_pct": dict(DEFAULT_EFFICIENCY_PCT),
        "default_wetted_fraction_pct": dict(DEFAULT_WETTED_PCT),
        "wetted_fraction_range_pct": {
            method: list(WETTED_RANGE_PCT[method]) for method in METHODS
        },
        "purposes": list(PURPOSES),
        "reading_methods": list(READING_METHODS),
        "soil_methods_need_depth": list(SOIL_METHODS),
        "reading_units": dict(READING_UNITS),
        "stress_bands": list(STRESS_BANDS),
        "stress_band_thresholds": {
            "tensiometer_kpa": "well < 30, mild 30-<60,"
            " moderate 60-<100, severe >= 100",
            "capacitance_probe_vwc_pct": "well >= 25, mild 18-<25,"
            " moderate 12-<18, severe < 12",
            "neutron_probe_vwc_pct": "well >= 25, mild 18-<25,"
            " moderate 12-<18, severe < 12",
            "pressure_chamber_mpa": "well >= -0.9, mild -1.1..<-0.9,"
            " moderate -1.4..<-1.1, severe < -1.4",
            "visual_score": "well 1, mild 2, moderate 3, severe 4-5",
        },
        "recent_reading_days": RECENT_READING_DAYS,
        "volume_variance_limit_pct": VARIANCE_LIMIT_PCT,
        "recommendations": list(RECOMMENDATIONS),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Irrigation across blocks, from grouped queries only.

    Season totals, latest event, latest reading, zone counts and
    live events each arrive as one aggregate query keyed by block;
    the per-block summaries are then assembled in memory. The
    query count does not grow with the number of blocks.
    """
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    season = (
        as_of.year
        if args.season is None
        else require_int(args.season, "season", minimum=2000, maximum=2100)
    )
    season_start = f"{season:04d}-01-01"
    blocks = store.all(
        "SELECT * FROM blocks WHERE status IN ('active', 'fallow') ORDER BY code"
    )
    totals_by_block = {
        int(row["block_id"]): row
        for row in store.all(
            "SELECT z.block_id AS block_id, COUNT(*) AS events,"
            " COALESCE(SUM(e.metered_volume_l), 0) AS volume_l,"
            " COALESCE(SUM(e.metered_volume_l * z.efficiency_pct), 0)"
            "   AS weighted_l,"
            " COALESCE(SUM(CASE WHEN e.status = 'completed'"
            "   THEN COALESCE(e.actual_cost_cents, 0) ELSE 0 END), 0)"
            "   AS cost"
            " FROM irrigation_events e"
            " JOIN irrigation_zones z ON z.id = e.zone_id"
            " WHERE e.metered_volume_l IS NOT NULL"
            " AND e.status IN ('completed', 'aborted')"
            " AND e.completed_on >= ? AND e.completed_on < ?"
            " AND e.completed_on <= ?"
            " GROUP BY z.block_id",
            (season_start, f"{season + 1:04d}-01-01", as_of.isoformat()),
        )
    }
    latest_event_by_block = {
        int(row["block_id"]): row
        for row in store.all(
            "SELECT block_id, code, completed_on FROM ("
            " SELECT z.block_id AS block_id, e.code AS code,"
            " e.completed_on AS completed_on,"
            " ROW_NUMBER() OVER (PARTITION BY z.block_id"
            "   ORDER BY e.completed_on DESC, e.id DESC) AS rn"
            " FROM irrigation_events e"
            " JOIN irrigation_zones z ON z.id = e.zone_id"
            " WHERE e.status = 'completed' AND e.completed_on <= ?)"
            " WHERE rn = 1",
            (as_of.isoformat(),),
        )
    }
    latest_reading_by_block = {
        int(row["block_id"]): row
        for row in store.all(
            "SELECT block_id, code, read_on, method, value_centi FROM ("
            " SELECT block_id, code, read_on, method, value_centi,"
            " ROW_NUMBER() OVER (PARTITION BY block_id"
            "   ORDER BY read_on DESC, id DESC) AS rn"
            " FROM water_status_readings"
            " WHERE status = 'recorded' AND read_on <= ?)"
            " WHERE rn = 1",
            (as_of.isoformat(),),
        )
    }
    zones_by_block = {
        int(row["block_id"]): row
        for row in store.all(
            "SELECT block_id, COUNT(*) AS zones,"
            " SUM(CASE WHEN status = 'active' THEN 1 ELSE 0 END)"
            "   AS active_zones"
            " FROM irrigation_zones GROUP BY block_id"
        )
    }
    live_by_block = {
        int(row["block_id"]): int(row["live"])
        for row in store.all(
            "SELECT z.block_id AS block_id, COUNT(*) AS live"
            " FROM irrigation_events e"
            " JOIN irrigation_zones z ON z.id = e.zone_id"
            " WHERE e.status IN ('planned', 'running')"
            " GROUP BY z.block_id"
        )
    }
    summaries: list[dict[str, Any]] = []
    for block in blocks:
        block_id = int(block["id"])
        area_m2 = int(block["area_m2"])
        totals = totals_by_block.get(block_id)
        volume_l = int(totals["volume_l"]) if totals is not None else 0
        weighted_l = int(totals["weighted_l"]) if totals is not None else 0
        latest = latest_event_by_block.get(block_id)
        days_since = (
            None
            if latest is None
            else (as_of - parse_date(str(latest["completed_on"]))).days
        )
        reading = latest_reading_by_block.get(block_id)
        reading_age = (
            None
            if reading is None
            else (as_of - parse_date(str(reading["read_on"]))).days
        )
        band = (
            None
            if reading is None
            else stress_band(str(reading["method"]), int(reading["value_centi"]))
        )
        advice, reason = recommendation(band, reading_age, days_since)
        zones = zones_by_block.get(block_id)
        summaries.append(
            {
                "block_code": block["code"],
                "block_status": block["status"],
                "area_ha": format_scaled(area_m2, 10000),
                "zones": int(zones["zones"]) if zones is not None else 0,
                "active_zones": (
                    int(zones["active_zones"] or 0) if zones is not None else 0
                ),
                "live_events": live_by_block.get(block_id, 0),
                "irrigation_state": (
                    "never_irrigated" if latest is None else "irrigated"
                ),
                "season_applied_mm": format_scaled(
                    _div_round(weighted_l, area_m2), 100
                ),
                "season_volume_kl": format_scaled(volume_l, 1000),
                "season_events": int(totals["events"]) if totals is not None else 0,
                "last_event_code": None if latest is None else latest["code"],
                "last_completed_on": (
                    None if latest is None else latest["completed_on"]
                ),
                "days_since_irrigation": days_since,
                "latest_stress_band": band,
                "reading_age_days": reading_age,
                "recommendation": advice,
                "recommendation_reason": reason,
            }
        )
    by_purpose = {
        str(row["purpose"]): {
            "events": int(row["events"]),
            "completed": int(row["completed"] or 0),
            "volume_kl": format_scaled(int(row["volume_l"]), 1000),
        }
        for row in store.all(
            "SELECT purpose, COUNT(*) AS events,"
            " SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END)"
            "   AS completed,"
            " COALESCE(SUM(CASE WHEN status IN ('completed', 'aborted')"
            "   THEN COALESCE(metered_volume_l, 0) ELSE 0 END), 0)"
            "   AS volume_l"
            " FROM irrigation_events"
            " WHERE planned_on >= ? AND planned_on < ?"
            " AND planned_on <= ?"
            " GROUP BY purpose ORDER BY purpose",
            (season_start, f"{season + 1:04d}-01-01", as_of.isoformat()),
        )
    }
    season_volume_l = sum(int(row["volume_l"]) for row in totals_by_block.values())
    season_cost = sum(int(row["cost"]) for row in totals_by_block.values())
    season_events = sum(int(row["events"]) for row in totals_by_block.values())
    stressed = [
        item
        for item in summaries
        if item["latest_stress_band"] in ("moderate", "severe")
        and item["reading_age_days"] is not None
        and int(item["reading_age_days"]) <= RECENT_READING_DAYS
    ]
    return {
        "as_of": as_of.isoformat(),
        "season": season,
        "blocks_considered": len(summaries),
        "blocks": summaries,
        "stressed_blocks": stressed,
        "overdue_blocks": [
            item for item in summaries if item["recommendation"] == "irrigate_now"
        ],
        "never_irrigated_blocks": [
            item for item in summaries if item["irrigation_state"] == "never_irrigated"
        ],
        "blocks_without_active_zone": [
            item for item in summaries if item["active_zones"] == 0
        ],
        "season_events": season_events,
        "season_volume_kl": format_scaled(season_volume_l, 1000),
        "season_spend": format_money(season_cost),
        "by_purpose": by_purpose,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "irrigation", help="irrigation zones, water status and scheduling"
    ).add_subparsers(dest="irrigation_command", required=True)
    zone = top.add_parser("zone", help="irrigation zones").add_subparsers(
        dest="zone_command", required=True
    )
    p = zone.add_parser("add", help="add an irrigation zone to a block")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--method", required=True, choices=METHODS)
    p.add_argument("--emitter-flow-lph", help="emitter methods: L/h per emitter")
    p.add_argument("--emitters-per-vine", help="emitter methods: emitters per vine")
    p.add_argument("--application-rate-mm-h", help="sprinkler/furrow: gross rate, mm/h")
    p.add_argument("--wetted-fraction-pct", help="percent of block wetted")
    p.add_argument("--efficiency-pct", help="percent reaching the root zone")
    p.add_argument("--notes")
    p.set_defaults(handler=add_zone)
    for verb, handler, help_text in (
        ("suspend", suspend_zone, "suspend an active zone"),
        ("resume", resume_zone, "resume a suspended zone"),
        ("retire", retire_zone, "retire a zone with no live events"),
    ):
        p = zone.add_parser(verb, help=help_text)
        p.add_argument("code")
        p.add_argument("--reason", required=True)
        p.set_defaults(handler=handler)
    p = zone.add_parser("list", help="list irrigation zones")
    p.add_argument("--block")
    p.add_argument("--method", choices=METHODS)
    p.add_argument("--status", choices=ZONE_STATUSES)
    p.set_defaults(handler=list_zones)
    p = zone.add_parser("show", help="one irrigation zone")
    p.add_argument("code")
    p.set_defaults(handler=show_zone)
    reading = top.add_parser(
        "reading", help="soil-moisture and vine water-status readings"
    ).add_subparsers(dest="reading_command", required=True)
    p = reading.add_parser("add", help="record a water-status reading")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--method", required=True, choices=READING_METHODS)
    p.add_argument("--value", required=True, help="in the method's own unit")
    p.add_argument("--depth-cm", type=int, help="soil methods: probe depth, cm")
    p.add_argument("--tester")
    p.add_argument("--on", help="read YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_reading)
    p = reading.add_parser("void", help="void a mistaken reading")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_reading)
    p = reading.add_parser("list", help="list water-status readings")
    p.add_argument("--block")
    p.add_argument("--method", choices=READING_METHODS)
    p.add_argument("--band", choices=STRESS_BANDS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_readings)
    p = reading.add_parser("show", help="one water-status reading")
    p.add_argument("code")
    p.set_defaults(handler=show_reading)
    event = top.add_parser("event", help="irrigation events").add_subparsers(
        dest="event_command", required=True
    )
    p = event.add_parser("plan", help="plan an irrigation event")
    p.add_argument("code")
    p.add_argument("--zone", required=True)
    p.add_argument("--purpose", required=True, choices=PURPOSES)
    p.add_argument("--target-depth-mm", help="net depth to apply, mm")
    p.add_argument("--duration-h", help="set duration, hours")
    p.add_argument("--source", help="water source code drawn against")
    p.add_argument("--product", help="fertigation nutrient/product")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="planned YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_event)
    p = event.add_parser("start", help="start a planned event")
    p.add_argument("code")
    p.add_argument("--on", help="started YYYY-MM-DD")
    p.set_defaults(handler=start_event)
    p = event.add_parser("complete", help="complete a running event")
    p.add_argument("code")
    p.add_argument("--duration-h", required=True, help="actual set duration, hours")
    p.add_argument("--volume-kl", required=True, help="metered volume, kL")
    p.add_argument("--actual-cost", help="USD")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="completed YYYY-MM-DD")
    p.set_defaults(handler=complete_event)
    p = event.add_parser("abort", help="abort a running event")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--duration-h", help="hours run before aborting")
    p.add_argument("--volume-kl", help="metered volume before aborting, kL")
    p.add_argument("--on", help="aborted YYYY-MM-DD")
    p.set_defaults(handler=abort_event)
    p = event.add_parser("cancel", help="cancel a planned event")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_event)
    p = event.add_parser("list", help="list irrigation events")
    p.add_argument("--zone")
    p.add_argument("--block")
    p.add_argument("--purpose", choices=PURPOSES)
    p.add_argument("--status", choices=EVENT_STATUSES)
    p.set_defaults(handler=list_events)
    p = event.add_parser("show", help="one irrigation event")
    p.add_argument("code")
    p.set_defaults(handler=show_event)
    p = top.add_parser("block", help="one block's derived irrigation state")
    p.add_argument("--block", required=True)
    p.add_argument("--season", type=int, help="season year (default: as-of year)")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_block)
    p = top.add_parser("kinds", help="methods, purposes and stress bands")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="irrigation across blocks")
    p.add_argument("--season", type=int, help="season year (default: as-of year)")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
