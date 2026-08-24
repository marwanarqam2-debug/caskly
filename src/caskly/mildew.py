"""Mildew infection-period forecasting for vineyard blocks.

Two different fungi, two different weather logics, one daily
weather record per block to drive both.

Downy mildew (*Plasmopara viticola*) overwinters as oospores
and needs free water. The classic primary-infection rule is
10:10:24 -- shoots 10 cm, temperature at least 10 C, at least
10 mm of rain in 24 hours. Shoot length is phenology, tracked
elsewhere, so the simplified model here is the weather half,
stated exactly: a primary infection day is one whose minimum
temperature is at least 10.0 C and whose rain is at least
10.0 mm. Only the first such day of a season is primary;
after that the fungus is established in the canopy and further
spread is secondary infection, which needs leaf wetness long
enough at a warm enough mean temperature (the wetness table
below, in the spirit of the Mills tables). A secondary period
before any primary one is not forecast: there is no inoculum
to splash. Consecutive wet days are one wet spell, so a downy
event is not raised within two days of the previous one.

Powdery mildew (*Erysiphe necator*) needs no rain at all; it
thrives on warm, shaded, humid canopy. It is tracked with a
Gubler-Thomas style risk index, simplified and stated
exactly: three consecutive days each with at least 6 hours
between 21 and 30 C trigger the index at 20; each further
qualifying day adds 20 (cap 100), each non-qualifying day
subtracts 10 (floor 0, and reaching 0 loses the trigger), and
any day whose maximum exceeds 35.0 C resets the index to 0
outright -- heat kills exposed conidia. Bands: 0-30 low,
40-50 moderate, 60-100 high. The day the index first crosses
into high is recorded as a powdery infection event.

An infection is not symptoms. Between them sits incubation,
counted here as degree-days above a 10 C base from the daily
mean temperature: downy needs 100 degree-days, powdery 70,
before oil spots or white felt are expected. The expected
symptom date projected at infection time assumes the
infection day's own rate continues; the status itself only
advances on weather actually recorded, so a block nobody
entered weather for stays incubating rather than being
declared due by the calendar. Events move
``forecast -> incubating -> symptoms-due`` as ``assess``
replays the weather, and a scout closes one ``confirmed`` or
``refuted`` -- but not while it is still a forecast, because
there is nothing to see yet. A symptoms-due event nobody
scouts within fourteen days expires: the forecast was made,
the window passed, and pretending it is still pending would
poison the report.

All quantities are exact integers in deci-units (deci-C,
deci-mm, deci-hours); no float ever enters a stored or
computed value.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any, NamedTuple

from caskly.common import entity_auditor, get_block, insert_row, int_field
from caskly.errors import (
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store, row_dict
from caskly.values import (
    div_half_up,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    require_choice,
)

DISEASES = ("downy", "powdery")
KINDS = ("primary", "secondary", "index")
STATUSES = (
    "forecast",
    "incubating",
    "symptoms-due",
    "confirmed",
    "refuted",
    "expired",
)
OPEN_STATUSES = ("forecast", "incubating", "symptoms-due")
# 10:10:24, weather half: minimum temperature and rain, deci-units.
PRIMARY_MIN_TEMP_DECI_C = 100
PRIMARY_RAIN_DECI_MM = 100
# Days after a downy event during which another is the same spell.
COALESCE_DAYS = 2
# Secondary infection: (mean temp low, high, wetness needed),
# deci-C and deci-hours. Outside 10.0-30.0 C mean, no infection.
WETNESS_TABLE = (
    (100, 129, 120),
    (130, 159, 90),
    (160, 209, 60),
    (210, 259, 50),
    (260, 300, 70),
)
# Gubler-Thomas style index, simplified as documented above.
POWDERY_WARM_DECI_H = 60
POWDERY_TRIGGER_DAYS = 3
POWDERY_TRIGGER_INDEX = 20
POWDERY_STEP = 20
POWDERY_DECAY = 10
POWDERY_HEAT_RESET_DECI_C = 350
POWDERY_HIGH_INDEX = 60
POWDERY_MODERATE_INDEX = 40
# Incubation: degree-days above this base, in deci-degree-days.
INCUBATION_BASE_DECI_C = 100
INCUBATION_DECI_DD = {"downy": 1000, "powdery": 700}
# Floor rate for projecting an expected date from a cold day.
PROJECTION_FLOOR_DECI_DD = 50
# Days a symptoms-due event waits for a scout before expiring.
SCOUT_GRACE_DAYS = 14
MAX_ASSESS_DAYS = 366

_audit = entity_auditor("mildew")
_RANK = {status: rank for rank, status in enumerate(OPEN_STATUSES + ("expired",))}


class WeatherDay(NamedTuple):
    """One block's recorded weather for one day, deci-units."""

    on: date
    temp_min_deci_c: int
    temp_max_deci_c: int
    rain_deci_mm: int
    leaf_wetness_deci_h: int
    rh_pct: int
    warm_hours_deci_h: int

    @property
    def mean_deci_c(self) -> int:
        return div_half_up(self.temp_min_deci_c + self.temp_max_deci_c, 2)


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def primary_conditions(day: WeatherDay) -> bool:
    """The 10:10:24 weather half: warm night, real rain."""
    return (
        day.temp_min_deci_c >= PRIMARY_MIN_TEMP_DECI_C
        and day.rain_deci_mm >= PRIMARY_RAIN_DECI_MM
    )


def secondary_wetness_needed(mean_deci_c: int) -> int | None:
    """Leaf-wetness deci-hours a secondary infection needs.

    ``None`` outside the 10.0-30.0 C mean band: too cold for
    zoospores to swim, too hot for them to survive the trip.
    """
    for low, high, needed in WETNESS_TABLE:
        if low <= mean_deci_c <= high:
            return needed
    return None


def secondary_conditions(day: WeatherDay) -> bool:
    needed = secondary_wetness_needed(day.mean_deci_c)
    return needed is not None and day.leaf_wetness_deci_h >= needed


def powdery_walk(days: list[WeatherDay]) -> list[tuple[date, int, bool, int]]:
    """Replay days through the powdery risk index.

    Returns ``(date, index, triggered, qualifying_streak)`` per
    recorded day. A gap in the record breaks the trigger streak
    and decays a live index by 10 per missing day: unrecorded
    weather is not assumed kind. A maximum above 35.0 C resets
    everything, whatever the warm hours say.
    """
    walk: list[tuple[date, int, bool, int]] = []
    index = 0
    triggered = False
    streak = 0
    previous: date | None = None
    for day in days:
        if previous is not None and (day.on - previous).days > 1:
            streak = 0
            if triggered:
                index = max(0, index - POWDERY_DECAY * ((day.on - previous).days - 1))
                if index == 0:
                    triggered = False
        if day.temp_max_deci_c > POWDERY_HEAT_RESET_DECI_C:
            index, triggered, streak = 0, False, 0
        elif day.warm_hours_deci_h >= POWDERY_WARM_DECI_H:
            streak += 1
            if triggered:
                index = min(100, index + POWDERY_STEP)
            elif streak >= POWDERY_TRIGGER_DAYS:
                triggered = True
                index = POWDERY_TRIGGER_INDEX
        else:
            streak = 0
            if triggered:
                index = max(0, index - POWDERY_DECAY)
                if index == 0:
                    triggered = False
        walk.append((day.on, index, triggered, streak))
        previous = day.on
    return walk


def risk_band(index: int) -> str:
    if index >= POWDERY_HIGH_INDEX:
        return "high"
    if index >= POWDERY_MODERATE_INDEX:
        return "moderate"
    return "low"


def incubation_rate_deci_dd(day: WeatherDay) -> int:
    """One day's incubation progress: degree-days over base."""
    return max(0, day.mean_deci_c - INCUBATION_BASE_DECI_C)


def expected_symptoms_on(infection_on: date, day: WeatherDay, disease: str) -> date:
    """Project the symptom date at the infection day's own rate."""
    rate = max(incubation_rate_deci_dd(day), PROJECTION_FLOOR_DECI_DD)
    threshold = INCUBATION_DECI_DD[disease]
    days = -(-threshold // rate)
    return infection_on + timedelta(days=days)


def incubation_state(
    infection_on: date,
    disease: str,
    days: list[WeatherDay],
    as_of: date,
) -> tuple[str, int, date | None]:
    """Status, progress and crossing date from recorded weather.

    Only days after the infection day and up to ``as_of`` count;
    the crossing date is the first recorded day the accumulated
    degree-days reach the threshold.
    """
    threshold = INCUBATION_DECI_DD[disease]
    progress = 0
    crossing: date | None = None
    for day in days:
        if infection_on < day.on <= as_of:
            progress += incubation_rate_deci_dd(day)
            if crossing is None and progress >= threshold:
                crossing = day.on
    if crossing is not None:
        if as_of > crossing + timedelta(days=SCOUT_GRACE_DAYS):
            return "expired", progress, crossing
        return "symptoms-due", progress, crossing
    if as_of > infection_on:
        return "incubating", progress, None
    return "forecast", progress, None


def _weather_days(store: Store, block_id: int) -> list[WeatherDay]:
    rows = store.all(
        "SELECT * FROM mildew_weather WHERE block_id = ? ORDER BY observed_on",
        (block_id,),
    )
    return [
        WeatherDay(
            on=parse_date(str(row["observed_on"])),
            temp_min_deci_c=int(row["temp_min_deci_c"]),
            temp_max_deci_c=int(row["temp_max_deci_c"]),
            rain_deci_mm=int(row["rain_deci_mm"]),
            leaf_wetness_deci_h=int(row["leaf_wetness_deci_h"]),
            rh_pct=int(row["rh_pct"]),
            warm_hours_deci_h=int(row["warm_hours_deci_h"]),
        )
        for row in rows
    ]


def _events(store: Store, block_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT e.*, b.code AS block_code FROM mildew_events e"
        " JOIN blocks b ON b.id = e.block_id"
        " WHERE e.block_id = ? ORDER BY e.infection_on, e.code",
        (block_id,),
    )


def get_event(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT e.*, b.code AS block_code FROM mildew_events e"
        " JOIN blocks b ON b.id = e.block_id"
        " WHERE e.code = ? COLLATE NOCASE OR e.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no mildew event {ref!r}")
    return row


def weather_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    day = WeatherDay(
        on=parse_date(str(row["observed_on"])),
        temp_min_deci_c=int(row["temp_min_deci_c"]),
        temp_max_deci_c=int(row["temp_max_deci_c"]),
        rain_deci_mm=int(row["rain_deci_mm"]),
        leaf_wetness_deci_h=int(row["leaf_wetness_deci_h"]),
        rh_pct=int(row["rh_pct"]),
        warm_hours_deci_h=int(row["warm_hours_deci_h"]),
    )
    data["mean_temp_deci_c"] = day.mean_deci_c
    data["primary_conditions"] = primary_conditions(day)
    data["secondary_wetness_needed_deci_h"] = secondary_wetness_needed(day.mean_deci_c)
    data["secondary_conditions"] = secondary_conditions(day)
    data["powdery_qualifying"] = (
        day.warm_hours_deci_h >= POWDERY_WARM_DECI_H
        and day.temp_max_deci_c <= POWDERY_HEAT_RESET_DECI_C
    )
    return data


def event_view(
    row: sqlite3.Row,
    days: list[WeatherDay] | None = None,
    as_of: date | None = None,
) -> dict[str, Any]:
    data = row_dict(row) or {}
    infection_on = parse_date(str(row["infection_on"]))
    data["incubation_threshold_deci_dd"] = INCUBATION_DECI_DD[str(row["disease"])]
    if days is not None and as_of is not None:
        _status, progress, crossing = incubation_state(
            infection_on, str(row["disease"]), days, as_of
        )
        data["incubation_progress_deci_dd"] = progress
        data["incubation_crossing_on"] = (
            crossing.isoformat() if crossing is not None else None
        )
        data["days_since_infection"] = (as_of - infection_on).days
    return data


def add_weather(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    block = get_block(store, args.block)
    on = parse_date(args.on, "on")
    temp_min = parse_scaled(args.temp_min, "temp-min", 10, minimum=-200, maximum=500)
    temp_max = parse_scaled(args.temp_max, "temp-max", 10, minimum=-200, maximum=500)
    _check(temp_max >= temp_min, "temp-max must not be below temp-min")
    rain = parse_scaled(args.rain_mm, "rain-mm", 10, minimum=0, maximum=2000)
    wetness = parse_scaled(
        args.leaf_wetness_h, "leaf-wetness-h", 10, minimum=0, maximum=240
    )
    warm = parse_scaled(args.warm_hours, "warm-hours", 10, minimum=0, maximum=240)
    rh = int_field(args.rh_pct, "rh-pct", minimum=0, maximum=100)
    with store.write(args.actor):
        try:
            weather_id = insert_row(
                store,
                "mildew_weather",
                block_id=int(block["id"]),
                observed_on=on.isoformat(),
                temp_min_deci_c=temp_min,
                temp_max_deci_c=temp_max,
                rain_deci_mm=rain,
                leaf_wetness_deci_h=wetness,
                rh_pct=rh,
                warm_hours_deci_h=warm,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"weather for block {block['code']} on {on.isoformat()}"
                " is already recorded",
            ) from exc
        _audit(
            store,
            args.actor,
            "weather_add",
            "mildew_weather",
            weather_id,
            block=block["code"],
            on=on.isoformat(),
        )
    row = store.one("SELECT * FROM mildew_weather WHERE id = ?", (weather_id,))
    view = weather_view(row) if row is not None else {}
    view["block_code"] = block["code"]
    return {"weather": view}


def list_weather(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT w.*, b.code AS block_code FROM mildew_weather w"
        " JOIN blocks b ON b.id = w.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND w.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.start:
        sql += " AND w.observed_on >= ?"
        params.append(parse_date(args.start, "from").isoformat())
    if args.end:
        sql += " AND w.observed_on <= ?"
        params.append(parse_date(args.end, "to").isoformat())
    rows = store.all(sql + " ORDER BY b.code, w.observed_on", tuple(params))
    return {"weather": [weather_view(row) for row in rows]}


def _event_code(block_code: str, on: date, disease: str, kind: str) -> str:
    tag = {"primary": "DP", "secondary": "DS", "index": "PX"}[kind]
    return f"MIL-{block_code}-{on:%Y%m%d}-{tag}"


def _create_event(
    store: Store,
    actor: str,
    block: sqlite3.Row,
    day: WeatherDay,
    disease: str,
    kind: str,
    risk_index: int | None,
    days: list[WeatherDay],
    as_of: date,
) -> int:
    status, _progress, crossing = incubation_state(day.on, disease, days, as_of)
    code = _event_code(str(block["code"]), day.on, disease, kind)
    event_id = insert_row(
        store,
        "mildew_events",
        code=code,
        block_id=int(block["id"]),
        disease=disease,
        kind=kind,
        status=status,
        infection_on=day.on.isoformat(),
        expected_symptoms_on=expected_symptoms_on(day.on, day, disease).isoformat(),
        symptoms_due_on=crossing.isoformat() if crossing is not None else None,
        risk_index=risk_index,
        scouted_on=None,
        notes="",
        created_at=now_iso(),
    )
    _audit(
        store,
        actor,
        "event_forecast",
        "mildew_events",
        event_id,
        code=code,
        block=block["code"],
        disease=disease,
        kind=kind,
        status=status,
    )
    return event_id


def assess(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Replay a block's weather, raising and advancing events.

    Weather from the start of the season year is replayed for
    context (whether a primary already happened, where the
    powdery index stands), but events are only raised for
    infection days inside the requested range. Existing open
    events advance on recorded weather up to ``--as-of``.
    Re-running an assessment is idempotent: an infection day
    already recorded, even refuted, is never raised twice.
    """
    block = get_block(store, args.block)
    start = parse_date(args.start, "from")
    end = parse_date(args.end, "to")
    _check(end >= start, "to must not be before from")
    _check(
        (end - start).days < MAX_ASSESS_DAYS,
        f"assess range must be under {MAX_ASSESS_DAYS} days",
    )
    as_of = parse_date(args.as_of, "as-of") if args.as_of else end
    _check(as_of >= start, "as-of must not be before from")
    _check(start.year == end.year, "assess range must sit in one season year")
    days = _weather_days(store, int(block["id"]))
    in_range = [day for day in days if start <= day.on <= end]
    _check(
        bool(in_range),
        f"no weather recorded for block {block['code']} between"
        f" {start.isoformat()} and {end.isoformat()}",
    )
    season = [day for day in days if day.on.year == start.year and day.on <= end]
    existing = _events(store, int(block["id"]))
    recorded = {
        (str(row["disease"]), str(row["kind"]), str(row["infection_on"]))
        for row in existing
    }
    refuted = {
        (str(row["disease"]), str(row["kind"]), str(row["infection_on"]))
        for row in existing
        if row["status"] == "refuted"
    }
    created_ids: list[int] = []
    advanced: list[dict[str, Any]] = []
    with store.write(args.actor):
        primary_seen = any(
            row["kind"] == "primary"
            and row["status"] != "refuted"
            and parse_date(str(row["infection_on"])).year == start.year
            and parse_date(str(row["infection_on"])) < start
            for row in existing
        )
        last_downy: date | None = None
        for row in existing:
            if row["disease"] == "downy" and row["status"] != "refuted":
                seen_on = parse_date(str(row["infection_on"]))
                if seen_on < start and (last_downy is None or seen_on > last_downy):
                    last_downy = seen_on
        for day in season:
            kind: str | None = None
            if primary_conditions(day) and not primary_seen:
                kind = "primary"
            elif primary_seen and secondary_conditions(day):
                kind = "secondary"
            if kind is None:
                continue
            key = ("downy", kind, day.on.isoformat())
            if key in refuted:
                continue
            if kind == "primary":
                primary_seen = True
            coalesced = (
                last_downy is not None
                and 0 < (day.on - last_downy).days <= COALESCE_DAYS
            )
            if coalesced:
                continue
            if start <= day.on <= end and key not in recorded:
                created_ids.append(
                    _create_event(
                        store, args.actor, block, day, "downy", kind, None, days, as_of
                    )
                )
                recorded.add(key)
            if last_downy is None or day.on > last_downy:
                last_downy = day.on
        walk = powdery_walk(season)
        by_date = {day.on: day for day in season}
        previous_index = 0
        for on, index, _triggered, _streak in walk:
            crossed = previous_index < POWDERY_HIGH_INDEX <= index
            previous_index = index
            if not crossed or not (start <= on <= end):
                continue
            key = ("powdery", "index", on.isoformat())
            if key in recorded:
                continue
            created_ids.append(
                _create_event(
                    store,
                    args.actor,
                    block,
                    by_date[on],
                    "powdery",
                    "index",
                    index,
                    days,
                    as_of,
                )
            )
            recorded.add(key)
        for row in _events(store, int(block["id"])):
            if row["status"] not in OPEN_STATUSES:
                continue
            infection_on = parse_date(str(row["infection_on"]))
            if infection_on > as_of:
                continue
            status, _progress, crossing = incubation_state(
                infection_on, str(row["disease"]), days, as_of
            )
            if _RANK[status] <= _RANK[str(row["status"])]:
                continue
            store.conn.execute(
                "UPDATE mildew_events SET status = ?, symptoms_due_on = ?"
                " WHERE id = ?",
                (
                    status,
                    crossing.isoformat() if crossing is not None else None,
                    int(row["id"]),
                ),
            )
            _audit(
                store,
                args.actor,
                "event_advance",
                "mildew_events",
                int(row["id"]),
                code=row["code"],
                status=status,
            )
            advanced.append({"code": row["code"], "from": row["status"], "to": status})
        _audit(
            store,
            args.actor,
            "assess",
            "blocks",
            int(block["id"]),
            block=block["code"],
            created=len(created_ids),
            advanced=len(advanced),
        )
    rows = _events(store, int(block["id"]))
    created = [
        event_view(row, days, as_of) for row in rows if int(row["id"]) in created_ids
    ]
    season_walk = powdery_walk(
        [day for day in days if day.on.year == as_of.year and day.on <= as_of]
    )
    index = season_walk[-1][1] if season_walk else 0
    open_events = [row for row in rows if row["status"] in OPEN_STATUSES]
    flags: list[str] = []
    if any(row["status"] == "incubating" for row in open_events):
        flags.append("incubating")
    if any(row["status"] == "symptoms-due" for row in open_events):
        flags.append("symptoms-due")
    if index >= POWDERY_HIGH_INDEX:
        flags.append("powdery-high")
    return {
        "block_code": block["code"],
        "from": start.isoformat(),
        "to": end.isoformat(),
        "as_of": as_of.isoformat(),
        "weather_days": len(in_range),
        "created": created,
        "advanced": advanced,
        "powdery_index": index,
        "powdery_band": risk_band(index),
        "open_events": [event_view(row, days, as_of) for row in open_events],
        "flags": flags,
    }


def list_events(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT e.*, b.code AS block_code FROM mildew_events e"
        " JOIN blocks b ON b.id = e.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND e.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.status:
        sql += " AND e.status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    if args.disease:
        sql += " AND e.disease = ?"
        params.append(require_choice(args.disease, "disease", DISEASES))
    rows = store.all(sql + " ORDER BY e.infection_on, e.code", tuple(params))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    views = []
    for row in rows:
        days = _weather_days(store, int(row["block_id"])) if as_of else None
        views.append(event_view(row, days, as_of))
    return {"events": views}


def show_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_event(store, args.code)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    days = _weather_days(store, int(row["block_id"])) if as_of else None
    return {"event": event_view(row, days, as_of)}


def _scout(store: Store, args: argparse.Namespace, status: str) -> dict[str, Any]:
    row = get_event(store, args.code)
    if row["status"] not in ("incubating", "symptoms-due"):
        raise TransitionError(
            f"event {row['code']} is {row['status']}; only an incubating"
            " or symptoms-due event can be scouted"
        )
    on = parse_date(args.on, "on") if args.on else date.today()
    infection_on = parse_date(str(row["infection_on"]))
    _check(on >= infection_on, "a scout visit cannot predate the infection")
    notes = optional_text(args.notes)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE mildew_events SET status = ?, scouted_on = ?,"
            " notes = CASE WHEN ? = '' THEN notes ELSE ? END WHERE id = ?",
            (status, on.isoformat(), notes, notes, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            f"event_{status}",
            "mildew_events",
            int(row["id"]),
            code=row["code"],
            on=on.isoformat(),
        )
    return {"event": event_view(get_event(store, args.code))}


def confirm_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _scout(store, args, "confirmed")


def refute_event(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _scout(store, args, "refuted")


def powdery_index(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    block = get_block(store, args.block)
    days = _weather_days(store, int(block["id"]))
    as_of = (
        parse_date(args.as_of, "as-of")
        if args.as_of
        else (days[-1].on if days else date.today())
    )
    season = [day for day in days if day.on.year == as_of.year and day.on <= as_of]
    walk = powdery_walk(season)
    _on, index, triggered, streak = walk[-1] if walk else (as_of, 0, False, 0)
    return {
        "block_code": block["code"],
        "as_of": as_of.isoformat(),
        "index": index,
        "band": risk_band(index),
        "triggered": triggered,
        "qualifying_streak": streak,
        "qualifying_days_to_trigger": (
            0 if triggered else max(0, POWDERY_TRIGGER_DAYS - streak)
        ),
        "weather_days": len(season),
        "last_weather_on": season[-1].on.isoformat() if season else None,
    }


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "diseases": list(DISEASES),
        "kinds": list(KINDS),
        "statuses": list(STATUSES),
        "primary_min_temp_deci_c": PRIMARY_MIN_TEMP_DECI_C,
        "primary_rain_deci_mm": PRIMARY_RAIN_DECI_MM,
        "coalesce_days": COALESCE_DAYS,
        "secondary_wetness_table": [
            {
                "mean_temp_low_deci_c": low,
                "mean_temp_high_deci_c": high,
                "wetness_needed_deci_h": needed,
            }
            for low, high, needed in WETNESS_TABLE
        ],
        "powdery_warm_deci_h": POWDERY_WARM_DECI_H,
        "powdery_trigger_days": POWDERY_TRIGGER_DAYS,
        "powdery_heat_reset_deci_c": POWDERY_HEAT_RESET_DECI_C,
        "powdery_high_index": POWDERY_HIGH_INDEX,
        "incubation_base_deci_c": INCUBATION_BASE_DECI_C,
        "incubation_deci_dd": dict(INCUBATION_DECI_DD),
        "scout_grace_days": SCOUT_GRACE_DAYS,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    if args.block:
        blocks = [get_block(store, args.block)]
    else:
        blocks = store.all("SELECT * FROM blocks ORDER BY code")
    block_reports: list[dict[str, Any]] = []
    season_events: list[sqlite3.Row] = []
    for block in blocks:
        days = _weather_days(store, int(block["id"]))
        season = [day for day in days if day.on.year == as_of.year and day.on <= as_of]
        walk = powdery_walk(season)
        index = walk[-1][1] if walk else 0
        rows = _events(store, int(block["id"]))
        season_events.extend(
            row
            for row in rows
            if parse_date(str(row["infection_on"])).year == as_of.year
        )
        open_rows = [row for row in rows if row["status"] in OPEN_STATUSES]
        flags: list[str] = []
        if any(row["status"] == "incubating" for row in open_rows):
            flags.append("incubating")
        if any(row["status"] == "symptoms-due" for row in open_rows):
            flags.append("symptoms-due")
        if index >= POWDERY_HIGH_INDEX:
            flags.append("powdery-high")
        elif index >= POWDERY_MODERATE_INDEX:
            flags.append("powdery-moderate")
        block_reports.append(
            {
                "block_code": block["code"],
                "powdery_index": index,
                "powdery_band": risk_band(index),
                "weather_days": len(season),
                "last_weather_on": season[-1].on.isoformat() if season else None,
                "open_events": [event_view(row, days, as_of) for row in open_rows],
                "incubating": sum(
                    1 for row in open_rows if row["status"] == "incubating"
                ),
                "symptoms_due": [
                    str(row["code"])
                    for row in open_rows
                    if row["status"] == "symptoms-due"
                ],
                "flags": flags,
            }
        )
    return {
        "as_of": as_of.isoformat(),
        "season_year": as_of.year,
        "blocks": block_reports,
        "flagged_blocks": [
            entry["block_code"] for entry in block_reports if entry["flags"]
        ],
        "season": {
            "events": len(season_events),
            **{
                disease: sum(1 for row in season_events if row["disease"] == disease)
                for disease in DISEASES
            },
            **{
                status: sum(1 for row in season_events if row["status"] == status)
                for status in STATUSES
            },
        },
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "mildew", help="downy/powdery mildew infection forecasting"
    ).add_subparsers(dest="mildew_command", required=True)
    p = top.add_parser("weather-add", help="record one day's block weather")
    p.add_argument("--block", required=True)
    p.add_argument("--on", required=True)
    p.add_argument("--temp-min", required=True, help="minimum temperature, C")
    p.add_argument("--temp-max", required=True, help="maximum temperature, C")
    p.add_argument("--rain-mm", required=True)
    p.add_argument("--leaf-wetness-h", required=True)
    p.add_argument("--rh-pct", required=True)
    p.add_argument("--warm-hours", default="0", help="hours between 21 and 30 C")
    p.add_argument("--notes")
    p.set_defaults(handler=add_weather)
    p = top.add_parser("weather-list", help="recorded block weather")
    p.add_argument("--block")
    p.add_argument("--from", dest="start")
    p.add_argument("--to", dest="end")
    p.set_defaults(handler=list_weather)
    p = top.add_parser("assess", help="raise and advance infection events")
    p.add_argument("--block", required=True)
    p.add_argument("--from", dest="start", required=True)
    p.add_argument("--to", dest="end", required=True)
    p.add_argument("--as-of")
    p.set_defaults(handler=assess)
    p = top.add_parser("events", help="list infection events")
    p.add_argument("--block")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--disease", choices=DISEASES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_events)
    p = top.add_parser("event-show", help="one infection event in detail")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_event)
    p = top.add_parser("event-confirm", help="scout saw the symptoms")
    p.add_argument("code")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=confirm_event)
    p = top.add_parser("event-refute", help="scout found no symptoms")
    p.add_argument("code")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=refute_event)
    p = top.add_parser("index", help="powdery mildew risk index for a block")
    p.add_argument("--block", required=True)
    p.add_argument("--as-of")
    p.set_defaults(handler=powdery_index)
    p = top.add_parser("kinds", help="infection rules and thresholds")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="block flags and season summary")
    p.add_argument("--block")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
