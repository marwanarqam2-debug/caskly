"""Vineyard climate indices from daily station weather.

``weather.py`` records what a block saw on a day -- per-block
observations, phenology stages and frost alerts, with a simple
season GDD/rain summary. This module is the other half of the
question: given a weather *station's* daily series, what sort of
growing season was it, in the indices viticulture actually
classifies sites and vintages by? Stations are first-class here
(with a hemisphere and a latitude, because both change the
arithmetic), their daily observations are stored once, and every
index is computed on read from those dailies -- nothing derived
is persisted, so a corrected day corrects every index.

The season window follows the hemisphere. A northern season
``YYYY`` runs 1 April to 31 October ``YYYY``; a southern season
``YYYY`` (the harvest year) runs 1 October ``YYYY-1`` to
30 April ``YYYY``. Over that window, with exact integer
deci-degree arithmetic throughout (no floats; means and totals
round half-up once, at the end, via ``div_half_up``):

* Winkler growing degree-days, base 10 C, summed over the
  season and classified into regions I-V.
* The Huglin heliothermal index over 1 April-30 September
  (north) or 1 October-31 March (south), with the day-length
  coefficient ``k`` from the station's latitude band, classified
  on the Tonietto scale from very cool to very warm.
* The cool night index: mean minimum temperature of the
  ripening month (September north, March south), classified
  from very cool nights to warm nights.
* Growing-season mean temperature (GST) over the season
  window, classified from too cool to very hot.
* Rainfall totals by phenological period (budburst-flowering,
  flowering-veraison, ripening-harvest), frost days, heat-spike
  days at 35 C and 40 C, mean diurnal range, wet days and the
  longest dry spell.

An index over a half-recorded season is a guess wearing a
number's clothes, so every result carries its coverage: days
recorded against days in the window, as a percentage. Below
90% coverage the result is flagged ``incomplete`` and marked
unreliable (the values are still shown -- a flagged estimate
beats a refused question -- but no classification should be
quoted from it without the flag). The cool night index is
flagged separately when its ripening month is thin, and is
``None`` when no ripening-month day was recorded at all.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any, NamedTuple

from caskly.common import by_code, entity_auditor, insert_row, int_field
from caskly.errors import (
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store, row_dict
from caskly.values import (
    div_half_up,
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    require_choice,
    require_code,
    require_text,
)

HEMISPHERES = ("north", "south")
STATION_STATUSES = ("active", "retired")
# Temperatures are deci-degrees C, rain deci-mm, wind deci-km/h.
BASE_DECI_C = 100  # 10.0 C, the Winkler/Huglin base.
FROST_MAX_DECI_C = 0
HEAT_DECI_C = 350
EXTREME_HEAT_DECI_C = 400
WET_DAY_DECI_MM = 10  # 1.0 mm.
HEAVY_RAIN_DECI_MM = 200  # 20.0 mm.
# Coverage (deci-percent) at or above which a season is reliable.
RELIABLE_COVERAGE_DECI_PCT = 900
# Winkler regions I-V by season GDD in deci-degree-days.
WINKLER_BOUNDS = ((13_890, "I"), (16_670, "II"), (19_440, "III"), (22_220, "IV"))
# Huglin classes (Tonietto) by index in deci-units.
HUGLIN_BOUNDS = (
    (15_000, "very-cool"),
    (18_000, "cool"),
    (21_000, "temperate"),
    (24_000, "warm-temperate"),
    (30_000, "warm"),
)
# Cool night classes by ripening-month mean tmin, deci-C.
CNI_BOUNDS = ((120, "very-cool"), (140, "cool"), (180, "temperate"))
# GST classes by season mean temperature, deci-C; the bound is
# the first value of the next class, unlike the tables above.
GST_BOUNDS = (
    (130, "too-cool"),
    (150, "cool"),
    (170, "intermediate"),
    (190, "warm"),
    (210, "hot"),
)
# Huglin day-length coefficient k (per mille) by absolute
# latitude band in deci-degrees: (first latitude of band, k).
HUGLIN_K_BANDS = (
    (500, 1_070),
    (480, 1_060),
    (460, 1_050),
    (440, 1_040),
    (420, 1_030),
    (400, 1_020),
    (0, 1_000),
)
# Rainfall periods as season months, in season order. The first
# two months are budburst-flowering, the next three
# flowering-veraison, the last two ripening-harvest.
PERIODS = ("budburst-flowering", "flowering-veraison", "ripening-harvest")

_audit = entity_auditor("climate")


class DayObs(NamedTuple):
    """One stored daily observation, in scaled integers."""

    on: date
    tmin_deci_c: int
    tmax_deci_c: int
    rain_deci_mm: int
    rh_pct: int | None
    wind_deci_kmh: int | None


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def season_window(hemisphere: str, season: int) -> tuple[date, date]:
    """Inclusive growing-season window for a harvest year."""
    if hemisphere == "north":
        return date(season, 4, 1), date(season, 10, 31)
    return date(season - 1, 10, 1), date(season, 4, 30)


def huglin_window(hemisphere: str, season: int) -> tuple[date, date]:
    """Inclusive Huglin window: the season minus its last month."""
    if hemisphere == "north":
        return date(season, 4, 1), date(season, 9, 30)
    return date(season - 1, 10, 1), date(season, 3, 31)


def ripening_month(hemisphere: str, season: int) -> tuple[date, date]:
    """Inclusive ripening month the cool night index averages."""
    if hemisphere == "north":
        return date(season, 9, 1), date(season, 9, 30)
    return date(season, 3, 1), date(season, 3, 31)


def season_of(hemisphere: str, on: date) -> int | None:
    """Harvest year whose season window contains ``on``, if any."""
    if hemisphere == "north":
        return on.year if 4 <= on.month <= 10 else None
    if on.month >= 10:
        return on.year + 1
    return on.year if on.month <= 4 else None


def _season_months(hemisphere: str) -> tuple[int, ...]:
    if hemisphere == "north":
        return (4, 5, 6, 7, 8, 9, 10)
    return (10, 11, 12, 1, 2, 3, 4)


def _period_of(hemisphere: str, month: int) -> str:
    index = _season_months(hemisphere).index(month)
    if index < 2:
        return PERIODS[0]
    if index < 5:
        return PERIODS[1]
    return PERIODS[2]


def huglin_k_per_mille(latitude_deci: int) -> int:
    """Day-length coefficient k (per mille) for a latitude.

    Longer summer days at higher latitude ripen more than the
    thermometer alone says; Huglin's k corrects for that, from
    1.00 below 40 degrees to 1.07 at 50 and beyond.
    """
    absolute = abs(latitude_deci)
    for first, k in HUGLIN_K_BANDS:
        if absolute >= first:
            return k
    return 1_000  # pragma: no cover - the 0 band always matches


def _classify_at_most(value: int, bounds: tuple[tuple[int, str], ...], top: str) -> str:
    for bound, label in bounds:
        if value <= bound:
            return label
    return top


def winkler_region(gdd_deci: int) -> str:
    """Winkler region I-V for a season GDD total (deci)."""
    return _classify_at_most(gdd_deci, WINKLER_BOUNDS, "V")


def huglin_class(huglin_deci: int) -> str:
    """Tonietto heliothermal class for a Huglin index (deci)."""
    return _classify_at_most(huglin_deci, HUGLIN_BOUNDS, "very-warm")


def cni_class(cni_deci_c: int) -> str:
    """Cool night class for a ripening-month mean tmin (deci-C)."""
    return _classify_at_most(cni_deci_c, CNI_BOUNDS, "warm")


def gst_class(gst_deci_c: int) -> str:
    """GST class; each bound is the first value of the next class."""
    for bound, label in GST_BOUNDS:
        if gst_deci_c < bound:
            return label
    return "very-hot"


def _coverage(recorded: int, expected: int) -> tuple[int, str]:
    deci_pct = div_half_up(recorded * 1_000, expected) if expected else 0
    return deci_pct, format_scaled(deci_pct, 10)


def compute_indices(
    hemisphere: str, latitude_deci: int, season: int, days: list[DayObs]
) -> dict[str, Any]:
    """Every index for one station-season, from its recorded days.

    ``days`` must be the observations inside the season window,
    in date order. All arithmetic is integer deci-units: a daily
    mean is ``(tmin + tmax) / 2``, so sums are kept doubled (or
    quadrupled, for Huglin) and divided half-up exactly once.
    """
    start, end = season_window(hemisphere, season)
    expected = (end - start).days + 1
    recorded = len(days)
    coverage_deci_pct, coverage_pct = _coverage(recorded, expected)
    reliable = coverage_deci_pct >= RELIABLE_COVERAGE_DECI_PCT
    flags: list[str] = []
    if not reliable:
        flags.append("incomplete")

    # Winkler GDD: sum of max(0, mean - 10 C), kept doubled.
    gdd_doubled = sum(
        max(0, day.tmin_deci_c + day.tmax_deci_c - 2 * BASE_DECI_C) for day in days
    )
    gdd_deci = div_half_up(gdd_doubled, 2)

    # Huglin: k * sum of max(0, ((mean-10) + (tmax-10)) / 2) over
    # the Huglin window. The bracket is (tmin + 3*tmax - 400)/4
    # in deci-units, so the sum is kept quadrupled and k applied
    # per mille before the single half-up division.
    h_start, h_end = huglin_window(hemisphere, season)
    huglin_days = [day for day in days if h_start <= day.on <= h_end]
    huglin_quadrupled = sum(
        max(0, day.tmin_deci_c + 3 * day.tmax_deci_c - 4 * BASE_DECI_C)
        for day in huglin_days
    )
    k = huglin_k_per_mille(latitude_deci)
    huglin_deci = div_half_up(k * huglin_quadrupled, 4_000)
    huglin_expected = (h_end - h_start).days + 1
    huglin_coverage, _ = _coverage(len(huglin_days), huglin_expected)
    if huglin_coverage < RELIABLE_COVERAGE_DECI_PCT:
        flags.append("huglin-incomplete")

    # Cool night index over the ripening month.
    r_start, r_end = ripening_month(hemisphere, season)
    ripening = [day for day in days if r_start <= day.on <= r_end]
    ripening_expected = (r_end - r_start).days + 1
    cni_coverage, cni_coverage_pct = _coverage(len(ripening), ripening_expected)
    if ripening:
        cni_deci: int | None = div_half_up(
            sum(day.tmin_deci_c for day in ripening), len(ripening)
        )
        if cni_coverage < RELIABLE_COVERAGE_DECI_PCT:
            flags.append("cni-incomplete")
    else:
        cni_deci = None
        flags.append("no-ripening-days")

    gst_deci = (
        div_half_up(
            sum(day.tmin_deci_c + day.tmax_deci_c for day in days), 2 * recorded
        )
        if recorded
        else None
    )
    diurnal_deci = (
        div_half_up(sum(day.tmax_deci_c - day.tmin_deci_c for day in days), recorded)
        if recorded
        else None
    )

    rain_by_period = {period: 0 for period in PERIODS}
    for day in days:
        rain_by_period[_period_of(hemisphere, day.on.month)] += day.rain_deci_mm
    rain_deci = sum(rain_by_period.values())

    frost = [day for day in days if day.tmin_deci_c <= FROST_MAX_DECI_C]
    # Longest run of consecutive calendar days with no rain; a
    # missing day breaks the run, it does not extend it.
    dry_spell = 0
    run = 0
    previous: date | None = None
    for day in days:
        if day.rain_deci_mm == 0 and (
            previous is None or day.on == previous + timedelta(days=1)
        ):
            run += 1
        elif day.rain_deci_mm == 0:
            run = 1
        else:
            run = 0
        dry_spell = max(dry_spell, run)
        previous = day.on

    rh = [day.rh_pct for day in days if day.rh_pct is not None]
    wind = [day.wind_deci_kmh for day in days if day.wind_deci_kmh is not None]
    return {
        "season": season,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "expected_days": expected,
        "recorded_days": recorded,
        "missing_days": expected - recorded,
        "coverage_pct": coverage_pct,
        "reliable": reliable,
        "flags": flags,
        "gdd_deci": gdd_deci,
        "gdd": format_scaled(gdd_deci, 10),
        "winkler_region": winkler_region(gdd_deci),
        "huglin_deci": huglin_deci,
        "huglin": format_scaled(huglin_deci, 10),
        "huglin_class": huglin_class(huglin_deci),
        "huglin_k": format_scaled(k, 1_000),
        "huglin_days": len(huglin_days),
        "cni_deci_c": cni_deci,
        "cni_c": None if cni_deci is None else format_scaled(cni_deci, 10),
        "cni_class": None if cni_deci is None else cni_class(cni_deci),
        "cni_days": len(ripening),
        "cni_coverage_pct": cni_coverage_pct,
        "gst_deci_c": gst_deci,
        "gst_c": None if gst_deci is None else format_scaled(gst_deci, 10),
        "gst_class": None if gst_deci is None else gst_class(gst_deci),
        "diurnal_range_deci_c": diurnal_deci,
        "diurnal_range_c": (
            None if diurnal_deci is None else format_scaled(diurnal_deci, 10)
        ),
        "rain_deci_mm": rain_deci,
        "rain_mm": format_scaled(rain_deci, 10),
        "rain_by_period": [
            {
                "period": period,
                "rain_deci_mm": rain_by_period[period],
                "rain_mm": format_scaled(rain_by_period[period], 10),
            }
            for period in PERIODS
        ],
        "frost_days": len(frost),
        "first_frost_on": frost[0].on.isoformat() if frost else None,
        "last_frost_on": frost[-1].on.isoformat() if frost else None,
        "heat_days_35": sum(1 for day in days if day.tmax_deci_c >= HEAT_DECI_C),
        "heat_days_40": sum(
            1 for day in days if day.tmax_deci_c >= EXTREME_HEAT_DECI_C
        ),
        "wet_days": sum(1 for day in days if day.rain_deci_mm >= WET_DAY_DECI_MM),
        "heavy_rain_days": sum(
            1 for day in days if day.rain_deci_mm >= HEAVY_RAIN_DECI_MM
        ),
        "longest_dry_spell_days": dry_spell,
        "coldest_deci_c": min((day.tmin_deci_c for day in days), default=None),
        "hottest_deci_c": max((day.tmax_deci_c for day in days), default=None),
        "mean_rh_pct": div_half_up(sum(rh), len(rh)) if rh else None,
        "mean_wind_kmh": (
            format_scaled(div_half_up(sum(wind), len(wind)), 10) if wind else None
        ),
    }


def get_station(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "climate_stations", ref, "climate station")


def _days(store: Store, station_id: int) -> list[DayObs]:
    rows = store.all(
        "SELECT * FROM climate_days WHERE station_id = ? ORDER BY observed_on",
        (station_id,),
    )
    return [
        DayObs(
            on=parse_date(str(row["observed_on"])),
            tmin_deci_c=int(row["tmin_deci_c"]),
            tmax_deci_c=int(row["tmax_deci_c"]),
            rain_deci_mm=int(row["rain_deci_mm"]),
            rh_pct=None if row["rh_pct"] is None else int(row["rh_pct"]),
            wind_deci_kmh=(
                None if row["wind_deci_kmh"] is None else int(row["wind_deci_kmh"])
            ),
        )
        for row in rows
    ]


def _season_indices(store: Store, station: sqlite3.Row, season: int) -> dict[str, Any]:
    hemisphere = str(station["hemisphere"])
    start, end = season_window(hemisphere, season)
    days = [day for day in _days(store, int(station["id"])) if start <= day.on <= end]
    result = compute_indices(hemisphere, int(station["latitude_deci"]), season, days)
    result["station_code"] = station["code"]
    result["hemisphere"] = hemisphere
    return result


def _seasons_present(store: Store, station: sqlite3.Row) -> list[int]:
    hemisphere = str(station["hemisphere"])
    seasons = {
        season
        for day in _days(store, int(station["id"]))
        if (season := season_of(hemisphere, day.on)) is not None
    }
    return sorted(seasons)


def station_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    latitude = data.pop("latitude_deci")
    data["latitude"] = format_scaled(int(latitude), 10)
    data["huglin_k"] = format_scaled(huglin_k_per_mille(int(latitude)), 1_000)
    days = _days(store, int(row["id"]))
    data["days_recorded"] = len(days)
    data["first_day_on"] = days[0].on.isoformat() if days else None
    data["last_day_on"] = days[-1].on.isoformat() if days else None
    data["seasons"] = _seasons_present(store, row)
    return data


def day_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    tmin = int(data.pop("tmin_deci_c"))
    tmax = int(data.pop("tmax_deci_c"))
    data["tmin_c"] = format_scaled(tmin, 10)
    data["tmax_c"] = format_scaled(tmax, 10)
    data["rain_mm"] = format_scaled(int(data.pop("rain_deci_mm")), 10)
    wind = data.pop("wind_deci_kmh")
    data["wind_kmh"] = None if wind is None else format_scaled(int(wind), 10)
    data["mean_c"] = format_scaled(div_half_up(tmin + tmax, 2), 10)
    data["diurnal_range_c"] = format_scaled(tmax - tmin, 10)
    data["frost_day"] = tmin <= FROST_MAX_DECI_C
    data["heat_day"] = tmax >= HEAT_DECI_C
    return data


def add_station(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    hemisphere = require_choice(args.hemisphere, "hemisphere", HEMISPHERES)
    latitude = parse_scaled(args.latitude, "latitude", 10, minimum=-900, maximum=900)
    _check(
        not (hemisphere == "north" and latitude < 0),
        "a northern station cannot sit at a southern latitude",
    )
    _check(
        not (hemisphere == "south" and latitude > 0),
        "a southern station cannot sit at a northern latitude",
    )
    elevation = (
        None
        if args.elevation_m is None
        else int_field(args.elevation_m, "elevation-m", minimum=-500, maximum=6_000)
    )
    with store.write(args.actor):
        try:
            station_id = insert_row(
                store,
                "climate_stations",
                code=code,
                name=require_text(args.name, "name"),
                hemisphere=hemisphere,
                latitude_deci=latitude,
                elevation_m=elevation,
                location=optional_text(args.location),
                status="active",
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"climate station {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "station_add",
            "climate_stations",
            station_id,
            code=code,
            hemisphere=hemisphere,
        )
    return {"station": station_view(store, get_station(store, code))}


def retire_station(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_station(store, args.code)
    if row["status"] != "active":
        raise TransitionError(f"station {row['code']} is already retired")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE climate_stations SET status = 'retired' WHERE id = ?",
            (int(row["id"]),),
        )
        _audit(
            store,
            args.actor,
            "station_retire",
            "climate_stations",
            int(row["id"]),
            code=row["code"],
        )
    return {"station": station_view(store, get_station(store, args.code))}


def add_day(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    station = get_station(store, args.station)
    if station["status"] != "active":
        raise TransitionError(
            f"station {station['code']} is retired; its series is closed"
        )
    on = parse_date(args.on, "on")
    _check(on <= date.today(), "a daily observation cannot be dated in the future")
    tmin = parse_scaled(args.tmin_c, "tmin-c", 10, minimum=-400, maximum=600)
    tmax = parse_scaled(args.tmax_c, "tmax-c", 10, minimum=-400, maximum=600)
    _check(tmin <= tmax, "tmin-c must not exceed tmax-c")
    rain = parse_scaled(args.rain_mm, "rain-mm", 10, minimum=0, maximum=5_000)
    rh = (
        None
        if args.rh_pct is None
        else int_field(args.rh_pct, "rh-pct", minimum=0, maximum=100)
    )
    wind = (
        None
        if args.wind_kmh is None
        else parse_scaled(args.wind_kmh, "wind-kmh", 10, minimum=0, maximum=3_000)
    )
    with store.write(args.actor):
        try:
            day_id = insert_row(
                store,
                "climate_days",
                station_id=int(station["id"]),
                observed_on=on.isoformat(),
                tmin_deci_c=tmin,
                tmax_deci_c=tmax,
                rain_deci_mm=rain,
                rh_pct=rh,
                wind_deci_kmh=wind,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"station {station['code']} already has a day on {on};"
                " one observation per station per date",
            ) from exc
        _audit(
            store,
            args.actor,
            "day_add",
            "climate_days",
            day_id,
            station=station["code"],
            on=on.isoformat(),
        )
    row = store.one(
        "SELECT d.*, s.code AS station_code FROM climate_days d"
        " JOIN climate_stations s ON s.id = d.station_id WHERE d.id = ?",
        (day_id,),
    )
    if row is None:  # pragma: no cover - just inserted
        raise NotFoundError("climate day vanished")
    view = day_view(row)
    view["season"] = season_of(str(station["hemisphere"]), on)
    return {"day": view}


def list_stations(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM climate_stations WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", STATION_STATUSES))
    if args.hemisphere:
        sql += " AND hemisphere = ?"
        params.append(require_choice(args.hemisphere, "hemisphere", HEMISPHERES))
    rows = store.all(sql + " ORDER BY code", tuple(params))
    return {"stations": [station_view(store, row) for row in rows]}


def show_station(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"station": station_view(store, get_station(store, args.code))}


def list_days(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT d.*, s.code AS station_code FROM climate_days d"
        " JOIN climate_stations s ON s.id = d.station_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.station:
        sql += " AND d.station_id = ?"
        params.append(int(get_station(store, args.station)["id"]))
    if args.date_from:
        sql += " AND d.observed_on >= ?"
        params.append(parse_date(args.date_from, "from").isoformat())
    if args.date_to:
        sql += " AND d.observed_on <= ?"
        params.append(parse_date(args.date_to, "to").isoformat())
    _check(
        not (args.date_from and args.date_to and args.date_from > args.date_to),
        "from must not be after to",
    )
    rows = store.all(sql + " ORDER BY d.observed_on, s.code", tuple(params))
    return {"days": [day_view(row) for row in rows]}


def indices(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    station = get_station(store, args.station)
    season = int_field(args.season, "season", minimum=1900, maximum=2100)
    return {"indices": _season_indices(store, station, season)}


def compare(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Station-seasons side by side, with year-on-year GDD deltas.

    With ``--station`` every recorded season of that station is
    compared; with ``--season`` every station that season; with
    neither, every station-season on record; with both, the one
    row. Each row carries its GDD delta against the same
    station's previous compared season, so a warming run reads
    straight down the table.
    """
    season = (
        None
        if args.season is None
        else int_field(args.season, "season", minimum=1900, maximum=2100)
    )
    if args.station:
        stations = [get_station(store, args.station)]
    else:
        stations = store.all("SELECT * FROM climate_stations ORDER BY code")
    rows: list[dict[str, Any]] = []
    for station in stations:
        seasons = [season] if season is not None else _seasons_present(store, station)
        previous_gdd: int | None = None
        for year in seasons:
            result = _season_indices(store, station, year)
            if season is not None and result["recorded_days"] == 0 and not args.station:
                continue
            result["gdd_delta_deci"] = (
                None if previous_gdd is None else result["gdd_deci"] - previous_gdd
            )
            previous_gdd = int(result["gdd_deci"])
            rows.append(result)
    return {"comparison": rows}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "hemispheres": list(HEMISPHERES),
        "base_c": format_scaled(BASE_DECI_C, 10),
        "reliable_coverage_pct": format_scaled(RELIABLE_COVERAGE_DECI_PCT, 10),
        "winkler_bounds_gdd": [
            {"up_to": format_scaled(bound, 10), "region": label}
            for bound, label in WINKLER_BOUNDS
        ]
        + [{"up_to": None, "region": "V"}],
        "huglin_bounds": [
            {"up_to": format_scaled(bound, 10), "class": label}
            for bound, label in HUGLIN_BOUNDS
        ]
        + [{"up_to": None, "class": "very-warm"}],
        "huglin_k_bands": [
            {"from_latitude": format_scaled(first, 10), "k": format_scaled(k, 1_000)}
            for first, k in reversed(HUGLIN_K_BANDS)
        ],
        "cni_bounds_c": [
            {"up_to": format_scaled(bound, 10), "class": label}
            for bound, label in CNI_BOUNDS
        ]
        + [{"up_to": None, "class": "warm"}],
        "gst_bounds_c": [
            {"below": format_scaled(bound, 10), "class": label}
            for bound, label in GST_BOUNDS
        ]
        + [{"below": None, "class": "very-hot"}],
        "rain_periods": list(PERIODS),
        "season_windows": {
            "north": "Apr 1 - Oct 31 of the season year",
            "south": "Oct 1 of the prior year - Apr 30 of the season year",
        },
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    season = (
        None
        if args.season is None
        else int_field(args.season, "season", minimum=1900, maximum=2100)
    )
    stations = store.all("SELECT * FROM climate_stations ORDER BY code")
    summaries: list[dict[str, Any]] = []
    flagged: list[dict[str, Any]] = []
    for station in stations:
        seasons = _seasons_present(store, station)
        chosen = season if season is not None else (seasons[-1] if seasons else None)
        entry: dict[str, Any] = {
            "station_code": station["code"],
            "hemisphere": station["hemisphere"],
            "status": station["status"],
            "seasons_recorded": seasons,
            "season": chosen,
            "indices": (
                None if chosen is None else _season_indices(store, station, chosen)
            ),
        }
        summaries.append(entry)
        if entry["indices"] is not None and entry["indices"]["flags"]:
            flagged.append(
                {
                    "station_code": station["code"],
                    "season": chosen,
                    "flags": entry["indices"]["flags"],
                    "coverage_pct": entry["indices"]["coverage_pct"],
                }
            )
    total_days = int(store.scalar("SELECT COUNT(*) FROM climate_days") or 0)
    return {
        "stations": len(stations),
        "active_stations": sum(1 for s in stations if s["status"] == "active"),
        "days_recorded": total_days,
        "season": season,
        "station_summaries": summaries,
        "flagged": flagged,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "climate", help="vineyard climate indices from station dailies"
    ).add_subparsers(dest="climate_command", required=True)
    p = top.add_parser("station-add", help="register a weather station")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--hemisphere", required=True, choices=HEMISPHERES)
    p.add_argument("--latitude", required=True, help="decimal degrees, signed")
    p.add_argument("--elevation-m")
    p.add_argument("--location")
    p.add_argument("--notes")
    p.set_defaults(handler=add_station)
    p = top.add_parser("station-retire", help="close a station's series")
    p.add_argument("code")
    p.set_defaults(handler=retire_station)
    p = top.add_parser("stations", help="list stations")
    p.add_argument("--status", choices=STATION_STATUSES)
    p.add_argument("--hemisphere", choices=HEMISPHERES)
    p.set_defaults(handler=list_stations)
    p = top.add_parser("station-show", help="one station in detail")
    p.add_argument("code")
    p.set_defaults(handler=show_station)
    p = top.add_parser("day-add", help="record one day at a station")
    p.add_argument("--station", required=True)
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--tmin-c", required=True)
    p.add_argument("--tmax-c", required=True)
    p.add_argument("--rain-mm", required=True)
    p.add_argument("--rh-pct")
    p.add_argument("--wind-kmh")
    p.add_argument("--notes")
    p.set_defaults(handler=add_day)
    p = top.add_parser("days", help="list daily observations")
    p.add_argument("--station")
    p.add_argument("--from", dest="date_from")
    p.add_argument("--to", dest="date_to")
    p.set_defaults(handler=list_days)
    p = top.add_parser("indices", help="climate indices for a station-season")
    p.add_argument("--station", required=True)
    p.add_argument("--season", required=True)
    p.set_defaults(handler=indices)
    p = top.add_parser("compare", help="compare seasons and stations")
    p.add_argument("--station")
    p.add_argument("--season")
    p.set_defaults(handler=compare)
    p = top.add_parser("kinds", help="index definitions and class tables")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="station summaries and coverage flags")
    p.add_argument("--season")
    p.set_defaults(handler=report)
