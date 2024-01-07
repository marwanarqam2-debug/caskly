"""Berry maturity sampling and harvest-date prediction.

The pick decision is the one call a vintage cannot take back:
picked a week early the wine is green, a week late it is flabby,
and either way the block's whole year rides on a handful of berry
samples. This module records those samples against a per-planting,
per-season ripeness target and turns the recent trend into a
predicted harvest date, so the call is made from numbers with a
trail rather than from whoever walked the rows last.

* A target is one planting's ripeness goal for one season: a
  Brix figure (defaulting to the variety's typical picking Brix
  when the variety carries one), an optional pH, and an optional
  expected picking window. Setting a target where one already
  stands for that planting and season is refused unless the
  caller passes ``--replace``, so a target is never quietly
  moved under samples already taken against it.
* A sample is one berry draw: how many berries, the juice Brix,
  and optionally pH, titratable acidity and mean berry weight.
  A draw under a hundred berries is recorded but flagged
  undersized and kept out of every rate, because a small handful
  reads wherever the hand happened to reach. Potential alcohol
  (Brix x 0.55) and the sugar-acid ratio are derived on integers.
* The sugar loading rate is the Brix gained per day across the
  adequately sized samples of the last twenty-one days, latest
  sample per day, and the acid decline rate is its mirror in
  grams per litre per day. Extending the loading rate from the
  latest adequate sample predicts the date the target Brix is
  reached; a flat or falling rate predicts nothing.
* Status against the target is banded: below, approaching within
  one Brix, at target up to a Brix and a half over, then
  overripe. A latest sample whose berries shrank by a tenth or
  more while Brix jumped half a point is flagged as suspected
  dehydration -- sugar concentrating by water loss, not ripening.
  Inside the picking window a latest sample older than a week is
  stale: the block is flying blind exactly when it matters.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import entity_auditor, get_planting, get_variety, on_date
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
    require_code,
    require_int,
    require_text,
)

STATUSES = (
    "below",
    "approaching",
    "at_target",
    "overripe",
    "no_target",
    "no_samples",
)
SAMPLE_STATUSES = ("recorded", "void")
# A draw smaller than this is flagged and excluded from rates.
MIN_ADEQUATE_BERRIES = 100
# Rates are measured over this many days back from the latest
# adequate sample; older fruit was ripening under other weather.
RATE_WINDOW_DAYS = 21
# Inside the picking window, a latest sample this old is stale.
STALE_AFTER_DAYS = 7
# Status bands, in Brix x10 either side of the target.
APPROACHING_WITHIN_X10 = 10
AT_TARGET_OVER_X10 = 15
# Dehydration: berry weight down at least this share while Brix
# rose at least this much (x10) since the previous sample.
DEHYDRATION_WEIGHT_DROP_PCT = 10
DEHYDRATION_BRIX_RISE_X10 = 5
# Potential alcohol per Brix point, as a ratio: 0.55 = 11/20.
ALCOHOL_NUMERATOR = 11
ALCOHOL_DENOMINATOR = 20

_audit = entity_auditor("maturity")


def potential_alcohol_pct(brix_x10: int) -> float:
    """Potential alcohol percent for a Brix, one decimal, half-up.

    Computed on integers: percent x10 is ``brix_x10 * 11 / 20``,
    rounded half-up before the single float conversion.
    """
    tenths = (brix_x10 * ALCOHOL_NUMERATOR * 2 + ALCOHOL_DENOMINATOR) // (
        2 * ALCOHOL_DENOMINATOR
    )
    return tenths / 10


def sugar_acid_ratio(brix_x10: int, ta_centi_g_l: int) -> float:
    """Brix divided by titratable acidity in g/L, one decimal.

    ``(brix_x10 / 10) / (ta_centi / 100)`` is ``brix_x10 * 10 /
    ta_centi``; tenths of the ratio round half-up on integers.
    """
    tenths = (brix_x10 * 200 + ta_centi_g_l) // (2 * ta_centi_g_l)
    return tenths / 10


def status_for(brix_x10: int | None, target_brix_x10: int | None) -> str:
    """Band a latest Brix against its target; see module docstring."""
    if target_brix_x10 is None:
        return "no_target"
    if brix_x10 is None:
        return "no_samples"
    delta = brix_x10 - target_brix_x10
    if delta < -APPROACHING_WITHIN_X10:
        return "below"
    if delta < 0:
        return "approaching"
    if delta <= AT_TARGET_OVER_X10:
        return "at_target"
    return "overripe"


def _planting_ref(store: Store, ref: str) -> sqlite3.Row:
    """Resolve a ``--planting`` id the way topwork does."""
    return get_planting(
        store,
        require_int(int(ref) if str(ref).isdigit() else -1, "planting", minimum=1),
    )


def _live_planting(store: Store, ref: str) -> sqlite3.Row:
    planting = _planting_ref(store, ref)
    if planting["status"] == "removed":
        raise TransitionError(f"planting {planting['id']} is removed")
    return planting


def _season_arg(args: argparse.Namespace, default: int) -> int:
    if getattr(args, "season", None) is None:
        return default
    return require_int(args.season, "season", minimum=1900, maximum=2100)


def get_target(store: Store, planting_id: int, season_year: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT t.*, b.code AS block_code, v.name AS variety_name"
        " FROM maturity_targets t"
        " JOIN plantings pl ON pl.id = t.planting_id"
        " JOIN blocks b ON b.id = pl.block_id"
        " JOIN varieties v ON v.id = pl.variety_id"
        " WHERE t.planting_id = ? AND t.season_year = ?",
        (planting_id, season_year),
    )


def get_sample(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT s.*, b.code AS block_code, v.name AS variety_name"
        " FROM maturity_samples s"
        " JOIN plantings pl ON pl.id = s.planting_id"
        " JOIN blocks b ON b.id = pl.block_id"
        " JOIN varieties v ON v.id = pl.variety_id"
        " WHERE s.code = ? COLLATE NOCASE OR s.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no maturity sample {ref!r}")
    return row


def target_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    brix = data.pop("target_brix_x10")
    ph = data.pop("target_ph_x100")
    data["target_brix"] = format_scaled(int(brix), 10)
    data["target_ph"] = None if ph is None else format_scaled(int(ph), 100)
    data["target_potential_alcohol_pct"] = potential_alcohol_pct(int(brix))
    return data


def sample_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    brix = int(data.pop("brix_x10"))
    ph = data.pop("ph_x100")
    ta = data.pop("ta_centi_g_l")
    weight = data.pop("berry_weight_centi_g")
    data["brix"] = format_scaled(brix, 10)
    data["ph"] = None if ph is None else format_scaled(int(ph), 100)
    data["ta_g_l"] = None if ta is None else format_scaled(int(ta), 100)
    data["berry_weight_g"] = None if weight is None else format_scaled(int(weight), 100)
    data["potential_alcohol_pct"] = potential_alcohol_pct(brix)
    data["sugar_acid_ratio"] = None if ta is None else sugar_acid_ratio(brix, int(ta))
    data["undersized"] = int(data["berries_count"]) < MIN_ADEQUATE_BERRIES
    return data


def _season_samples(
    store: Store, planting_id: int, season_year: int
) -> list[sqlite3.Row]:
    """Recorded samples of one planting-season, oldest first."""
    return store.all(
        "SELECT s.*, b.code AS block_code, v.name AS variety_name"
        " FROM maturity_samples s"
        " JOIN plantings pl ON pl.id = s.planting_id"
        " JOIN blocks b ON b.id = pl.block_id"
        " JOIN varieties v ON v.id = pl.variety_id"
        " WHERE s.planting_id = ? AND s.status = 'recorded'"
        " AND CAST(substr(s.sampled_on, 1, 4) AS INTEGER) = ?"
        " ORDER BY s.sampled_on, s.id",
        (planting_id, season_year),
    )


def _rate_series(samples: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """Adequate samples, latest per day, inside the rate window.

    The window runs back ``RATE_WINDOW_DAYS`` from the latest
    adequate sample, so a stale early-season draw cannot flatten
    the rate the harvest prediction rides on.
    """
    adequate = [
        row for row in samples if int(row["berries_count"]) >= MIN_ADEQUATE_BERRIES
    ]
    if not adequate:
        return []
    latest_on = parse_date(str(adequate[-1]["sampled_on"]))
    window_start = latest_on - timedelta(days=RATE_WINDOW_DAYS)
    by_day: dict[str, sqlite3.Row] = {}
    for row in adequate:
        if parse_date(str(row["sampled_on"])) >= window_start:
            by_day[str(row["sampled_on"])] = row
    return [by_day[day] for day in sorted(by_day)]


def _rates(
    series: list[sqlite3.Row],
) -> tuple[float | None, float | None, int]:
    """Sugar loading and acid decline per day over the series.

    Returns ``(brix_per_day, acid_decline_g_l_per_day, span_days)``;
    either rate is None when the series cannot support it (fewer
    than two days, or acidity missing at an endpoint). Rates are
    rounded to three decimals from exact integer differences.
    """
    if len(series) < 2:
        return None, None, 0
    first, last = series[0], series[-1]
    span = (
        parse_date(str(last["sampled_on"])) - parse_date(str(first["sampled_on"]))
    ).days
    if span <= 0:  # pragma: no cover - latest-per-day guarantees span
        return None, None, 0
    sugar = round((int(last["brix_x10"]) - int(first["brix_x10"])) / (10 * span), 3)
    acid: float | None = None
    if first["ta_centi_g_l"] is not None and last["ta_centi_g_l"] is not None:
        decline_centi = int(first["ta_centi_g_l"]) - int(last["ta_centi_g_l"])
        acid = round(decline_centi / (100 * span), 3)
    return sugar, acid, span


def _prediction(
    series: list[sqlite3.Row], target_brix_x10: int | None, span: int
) -> tuple[str | None, int | None]:
    """Predicted date the target Brix is reached, and days to it.

    Anchored on the latest adequate sample and extended at the
    measured loading rate. Already at or past target predicts
    that sample's own date at zero days; no target, no series or
    a flat/falling rate predicts nothing. Day counts ceil on
    exact integers so the date never promises a day early.
    """
    if target_brix_x10 is None or not series:
        return None, None
    latest = series[-1]
    latest_on = parse_date(str(latest["sampled_on"]))
    gap_x10 = target_brix_x10 - int(latest["brix_x10"])
    if gap_x10 <= 0:
        return latest_on.isoformat(), 0
    if len(series) < 2 or span <= 0:
        return None, None
    gained_x10 = int(latest["brix_x10"]) - int(series[0]["brix_x10"])
    if gained_x10 <= 0:
        return None, None
    # days = gap_brix / rate = (gap_x10 / 10) / (gained_x10 / (10*span))
    days = -(-(gap_x10 * span) // gained_x10)
    return (latest_on + timedelta(days=days)).isoformat(), days


def _dehydration_suspected(samples: list[sqlite3.Row]) -> bool:
    """Latest berries shrank a tenth-plus while Brix jumped.

    Compares the latest recorded sample with the one before it;
    both need a berry weight, and the Brix rise must be at least
    half a point, before water loss is blamed for the sugar.
    """
    if len(samples) < 2:
        return False
    previous, latest = samples[-2], samples[-1]
    if (
        previous["berry_weight_centi_g"] is None
        or latest["berry_weight_centi_g"] is None
    ):
        return False
    previous_weight = int(previous["berry_weight_centi_g"])
    latest_weight = int(latest["berry_weight_centi_g"])
    shrank = latest_weight * 100 <= previous_weight * (
        100 - DEHYDRATION_WEIGHT_DROP_PCT
    )
    rose = (
        int(latest["brix_x10"]) - int(previous["brix_x10"]) >= DEHYDRATION_BRIX_RISE_X10
    )
    return shrank and rose


def _in_window(target: sqlite3.Row | None, as_of: date) -> bool:
    """Whether ``as_of`` sits inside the target's picking window.

    No target or no window bounds means the season is treated as
    live; a window that has not opened or has already closed
    means stale sampling is expected, not alarming.
    """
    if target is None:
        return True
    start = target["window_start"]
    end = target["window_end"]
    if start is not None and as_of < parse_date(str(start)):
        return False
    if end is not None and as_of > parse_date(str(end)):
        return False
    return True


def planting_summary(
    store: Store, planting: sqlite3.Row, season_year: int, as_of: date
) -> dict[str, Any]:
    """One planting-season: target, latest sample, rates, call."""
    planting_id = int(planting["id"])
    target = get_target(store, planting_id, season_year)
    samples = _season_samples(store, planting_id, season_year)
    series = _rate_series(samples)
    sugar_rate, acid_rate, span = _rates(series)
    target_brix_x10 = None if target is None else int(target["target_brix_x10"])
    predicted_on, days_to_target = _prediction(series, target_brix_x10, span)
    latest = samples[-1] if samples else None
    latest_brix_x10 = None if latest is None else int(latest["brix_x10"])
    days_since_latest: int | None = None
    stale = False
    if latest is not None:
        days_since_latest = (as_of - parse_date(str(latest["sampled_on"]))).days
        stale = days_since_latest > STALE_AFTER_DAYS and _in_window(target, as_of)
    return {
        "planting_id": planting_id,
        "block_code": planting["block_code"],
        "variety_name": planting["variety_name"],
        "planting_status": planting["status"],
        "season_year": season_year,
        "as_of": as_of.isoformat(),
        "target": None if target is None else target_view(target),
        "status": status_for(latest_brix_x10, target_brix_x10),
        "brix_gap_to_target": (
            None
            if target_brix_x10 is None or latest_brix_x10 is None
            else format_scaled(target_brix_x10 - latest_brix_x10, 10)
        ),
        "latest_sample": None if latest is None else sample_view(latest),
        "sample_count": len(samples),
        "adequate_sample_count": sum(
            1 for row in samples if int(row["berries_count"]) >= MIN_ADEQUATE_BERRIES
        ),
        "sugar_loading_rate_brix_day": sugar_rate,
        "acid_decline_rate_g_l_day": acid_rate,
        "rate_window_days": span if series else None,
        "rate_sample_count": len(series),
        "predicted_harvest_on": predicted_on,
        "days_to_target": days_to_target,
        "dehydration_suspected": _dehydration_suspected(samples),
        "days_since_latest_sample": days_since_latest,
        "stale": stale,
    }


def set_target(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    planting = _live_planting(store, args.planting)
    season_year = _season_arg(args, on_date(args).year)
    if args.brix:
        target_brix_x10 = parse_scaled(args.brix, "brix", 10, minimum=50, maximum=350)
    else:
        variety = get_variety(store, str(planting["variety_id"]))
        typical = variety["typical_brix_x10"]
        if typical is None:
            raise ValidationError(
                f"variety {variety['name']} has no typical Brix;"
                " pass --brix for the target"
            )
        target_brix_x10 = int(typical)
    target_ph_x100 = (
        None
        if not args.ph
        else parse_scaled(args.ph, "ph", 100, minimum=250, maximum=450)
    )
    window_start = (
        parse_date(args.window_start, "window-start") if args.window_start else None
    )
    window_end = parse_date(args.window_end, "window-end") if args.window_end else None
    if (
        window_start is not None
        and window_end is not None
        and window_end < window_start
    ):
        raise ValidationError("window-end must not be before window-start")
    existing = get_target(store, int(planting["id"]), season_year)
    if existing is not None and not args.replace:
        raise ConflictError(
            f"planting {planting['id']} already has a {season_year}"
            f" maturity target of"
            f" {format_scaled(int(existing['target_brix_x10']), 10)}"
            " Brix; pass --replace to move it"
        )
    notes = optional_text(args.notes)
    with store.write(args.actor):
        if existing is not None:
            store.conn.execute(
                "UPDATE maturity_targets SET target_brix_x10 = ?,"
                " target_ph_x100 = ?, window_start = ?,"
                " window_end = ?, notes = ? WHERE id = ?",
                (
                    target_brix_x10,
                    target_ph_x100,
                    window_start.isoformat() if window_start else None,
                    window_end.isoformat() if window_end else None,
                    notes,
                    int(existing["id"]),
                ),
            )
            _audit(
                store,
                args.actor,
                "target.replace",
                "maturity_targets",
                int(existing["id"]),
                planting=int(planting["id"]),
                block=planting["block_code"],
                variety=planting["variety_name"],
                season_year=season_year,
                from_brix=format_scaled(int(existing["target_brix_x10"]), 10),
                to_brix=format_scaled(target_brix_x10, 10),
            )
        else:
            try:
                cur = store.conn.execute(
                    "INSERT INTO maturity_targets (planting_id,"
                    " season_year, target_brix_x10, target_ph_x100,"
                    " window_start, window_end, notes, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        int(planting["id"]),
                        season_year,
                        target_brix_x10,
                        target_ph_x100,
                        window_start.isoformat() if window_start else None,
                        window_end.isoformat() if window_end else None,
                        notes,
                        now_iso(),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise conflict_or_validation(
                    exc,
                    f"planting {planting['id']} already has a"
                    f" {season_year} maturity target",
                ) from exc
            _audit(
                store,
                args.actor,
                "target.set",
                "maturity_targets",
                int(cur.lastrowid or 0),
                planting=int(planting["id"]),
                block=planting["block_code"],
                variety=planting["variety_name"],
                season_year=season_year,
                target_brix=format_scaled(target_brix_x10, 10),
            )
    fresh = get_target(store, int(planting["id"]), season_year)
    return {"target": target_view(fresh)}  # type: ignore[arg-type]


def list_targets(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT t.*, b.code AS block_code, v.name AS variety_name"
        " FROM maturity_targets t"
        " JOIN plantings pl ON pl.id = t.planting_id"
        " JOIN blocks b ON b.id = pl.block_id"
        " JOIN varieties v ON v.id = pl.variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.planting:
        sql += " AND t.planting_id = ?"
        params.append(int(_planting_ref(store, args.planting)["id"]))
    if args.season is not None:
        sql += " AND t.season_year = ?"
        params.append(_season_arg(args, 0))
    rows = store.all(sql + " ORDER BY t.season_year DESC, t.planting_id", tuple(params))
    return {"targets": [target_view(row) for row in rows]}


def add_sample(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    planting = _live_planting(store, args.planting)
    sampled_on = on_date(args)
    berries = require_int(args.berries, "berries", minimum=1)
    brix_x10 = parse_scaled(args.brix, "brix", 10, minimum=50, maximum=350)
    ph_x100 = (
        None
        if not args.ph
        else parse_scaled(args.ph, "ph", 100, minimum=250, maximum=450)
    )
    ta_centi = (
        None
        if not args.ta
        else parse_scaled(args.ta, "ta", 100, minimum=100, maximum=2500)
    )
    berry_weight_centi = (
        None
        if not args.berry_weight
        else parse_scaled(
            args.berry_weight, "berry-weight", 100, minimum=20, maximum=600
        )
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO maturity_samples (code, planting_id,"
                " sampled_on, berries_count, brix_x10, ph_x100,"
                " ta_centi_g_l, berry_weight_centi_g, sampler,"
                " notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(planting["id"]),
                    sampled_on.isoformat(),
                    berries,
                    brix_x10,
                    ph_x100,
                    ta_centi,
                    berry_weight_centi,
                    optional_text(args.sampler, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"maturity sample {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "sample.add",
            "maturity_samples",
            int(cur.lastrowid or 0),
            code=code,
            planting=int(planting["id"]),
            block=planting["block_code"],
            variety=planting["variety_name"],
            sampled_on=sampled_on.isoformat(),
            berries_count=berries,
            brix=format_scaled(brix_x10, 10),
            undersized=berries < MIN_ADEQUATE_BERRIES,
        )
    return {"sample": sample_view(get_sample(store, code))}


def void_sample(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_sample(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"sample {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE maturity_samples SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "sample.void",
            "maturity_samples",
            int(row["id"]),
            code=row["code"],
            planting=int(row["planting_id"]),
            reason=reason,
        )
    return {"sample": sample_view(get_sample(store, args.code))}


def list_samples(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT s.*, b.code AS block_code, v.name AS variety_name"
        " FROM maturity_samples s"
        " JOIN plantings pl ON pl.id = s.planting_id"
        " JOIN blocks b ON b.id = pl.block_id"
        " JOIN varieties v ON v.id = pl.variety_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.planting:
        sql += " AND s.planting_id = ?"
        params.append(int(_planting_ref(store, args.planting)["id"]))
    if args.season is not None:
        sql += " AND CAST(substr(s.sampled_on, 1, 4) AS INTEGER) = ?"
        params.append(_season_arg(args, 0))
    if not args.include_void:
        sql += " AND s.status = 'recorded'"
    rows = store.all(sql + " ORDER BY s.sampled_on DESC, s.id DESC", tuple(params))
    return {"samples": [sample_view(row) for row in rows]}


def show_maturity(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    planting = _planting_ref(store, args.planting)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    season_year = _season_arg(args, as_of.year)
    return {"maturity": planting_summary(store, planting, season_year, as_of)}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    season_year = _season_arg(args, as_of.year)
    planting_rows = store.all(
        "SELECT p.*, b.code AS block_code, v.name AS variety_name"
        " FROM plantings p"
        " JOIN blocks b ON b.id = p.block_id"
        " JOIN varieties v ON v.id = p.variety_id"
        " WHERE p.id IN ("
        "   SELECT planting_id FROM maturity_targets"
        "   WHERE season_year = ?"
        "   UNION"
        "   SELECT planting_id FROM maturity_samples"
        "   WHERE status = 'recorded'"
        "   AND CAST(substr(sampled_on, 1, 4) AS INTEGER) = ?"
        " ) ORDER BY b.code, p.id",
        (season_year, season_year),
    )
    summaries = [
        planting_summary(store, row, season_year, as_of) for row in planting_rows
    ]
    by_status = {status: 0 for status in STATUSES}
    for summary in summaries:
        by_status[str(summary["status"])] += 1

    def brief(summary: dict[str, Any]) -> dict[str, Any]:
        latest = summary["latest_sample"]
        return {
            "planting_id": summary["planting_id"],
            "block_code": summary["block_code"],
            "variety_name": summary["variety_name"],
            "status": summary["status"],
            "latest_brix": None if latest is None else latest["brix"],
            "latest_sampled_on": (None if latest is None else latest["sampled_on"]),
            "predicted_harvest_on": summary["predicted_harvest_on"],
            "days_to_target": summary["days_to_target"],
            "days_since_latest_sample": summary["days_since_latest_sample"],
        }

    return {
        "as_of": as_of.isoformat(),
        "season_year": season_year,
        "plantings": summaries,
        "plantings_by_status": by_status,
        "approaching": [brief(s) for s in summaries if s["status"] == "approaching"],
        "at_target": [brief(s) for s in summaries if s["status"] == "at_target"],
        "overripe": [brief(s) for s in summaries if s["status"] == "overripe"],
        "stale": [brief(s) for s in summaries if s["stale"]],
        "samples_recorded": sum(int(s["sample_count"]) for s in summaries),
        "targets_set": sum(1 for s in summaries if s["target"] is not None),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "maturity", help="berry maturity sampling and harvest prediction"
    ).add_subparsers(dest="maturity_command", required=True)
    target = top.add_parser("target", help="ripeness targets").add_subparsers(
        dest="target_command", required=True
    )
    p = target.add_parser("set", help="set a planting's season target")
    p.add_argument("--planting", required=True, help="planting id")
    p.add_argument("--season", type=int, help="season year; default current")
    p.add_argument("--brix", help="target Brix; default the variety's typical Brix")
    p.add_argument("--ph", help="target pH")
    p.add_argument("--window-start", help="picking window opens YYYY-MM-DD")
    p.add_argument("--window-end", help="picking window closes YYYY-MM-DD")
    p.add_argument(
        "--replace",
        action="store_true",
        help="move an existing target for this planting and season",
    )
    p.add_argument("--on", help="effective YYYY-MM-DD (sets default season)")
    p.add_argument("--notes")
    p.set_defaults(handler=set_target)
    p = target.add_parser("list", help="list ripeness targets")
    p.add_argument("--planting", help="planting id")
    p.add_argument("--season", type=int)
    p.set_defaults(handler=list_targets)
    sample = top.add_parser("sample", help="berry samples").add_subparsers(
        dest="sample_command", required=True
    )
    p = sample.add_parser("add", help="record a berry sample")
    p.add_argument("code")
    p.add_argument("--planting", required=True, help="planting id")
    p.add_argument("--berries", required=True, type=int, help="berries drawn")
    p.add_argument("--brix", required=True, help="juice Brix")
    p.add_argument("--ph", help="juice pH")
    p.add_argument("--ta", help="titratable acidity, g/L")
    p.add_argument("--berry-weight", help="mean berry weight, g")
    p.add_argument("--sampler", help="who drew the sample")
    p.add_argument("--on", help="sampled YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_sample)
    p = sample.add_parser("void", help="void a mistaken sample")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_sample)
    p = sample.add_parser("list", help="list berry samples")
    p.add_argument("--planting", help="planting id")
    p.add_argument("--season", type=int)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_samples)
    p = top.add_parser("show", help="one planting: latest sample, rates, prediction")
    p.add_argument("--planting", required=True, help="planting id")
    p.add_argument("--season", type=int, help="season year; default current")
    p.add_argument("--as-of", help="staleness judged at YYYY-MM-DD")
    p.set_defaults(handler=show_maturity)
    p = top.add_parser("report", help="every sampled/targeted planting this season")
    p.add_argument("--as-of", help="staleness judged at YYYY-MM-DD")
    p.add_argument("--season", type=int, help="season year; default current")
    p.set_defaults(handler=report)
