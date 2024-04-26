"""Sur-lie ageing and batonnage: lees programmes, stirring, racking off.

This module is the lees book: how long a wine sits on its lees, how
often those lees are stirred back into suspension, what the stirring
and the chemistry say about autolysis and reductive risk, and what
volume is finally lost when the wine is racked off the lees. It is
deliberately not the ageing module, which tracks barrel and vessel
ageing programmes, nor the cellar module, which moves lots between
vessels. Ageing asks "where is this wine resting and for how long?";
lees asks "is it resting on yeast sediment, is that sediment being
worked or left to turn reductive, and what did the contact cost in
yield?" A lot status of ``ageing`` answers none of that.

* Programmes tie a lot to a lees kind -- fine lees, the light yeast
  sediment a wine is deliberately aged on, or gross lees, the heavy
  fruit-solid sediment a wine is usually racked off quickly -- and a
  style target. Each style carries its own stirring interval and
  minimum and target months on lees: a barrel-fermented white is
  stirred weekly and held at least six months, a sparkling base is
  stirred monthly towards a long autolysis, a rose is a short,
  gentle contact. Stated figures may depart from the style defaults
  only inside hard bounds, the target never sits below the minimum,
  and gross lees held past three months needs an override that owns
  the reductive gamble. One live programme per lot: a wine cannot
  be on two lees regimes at once.
* The vessel context matters because the stirring method depends on
  it. A programme defaults to the lot's vessel; naming a different
  vessel than the lot occupies needs an override, a barrel style
  needs a barrel or cask, and barrel rolling or chain stirring in a
  tank -- or pumping over in a barrel -- is refused as the physical
  nonsense it is.
* Stirring events (batonnage) record method, duration, turbidity and
  temperature after stirring, free SO2 and the aroma found. The
  schedule derives from the style interval: the next due date is the
  last stirring (or the start) plus the interval, overdue days are
  counted against an explicit as-of date, and a stirring that
  arrives more than two intervals late is flagged with the gap it
  left. Reductive aroma at stirring must be described, not ticked.
* Assessments read the programme's chemistry: turbidity, free SO2,
  temperature, dissolved oxygen and a reductive score. Months on
  lees and the autolysis milestone -- early, developing, mature,
  extended, long -- derive from the start date, and a reductive-risk
  verdict folds together days since stirring against the interval,
  SO2 level, temperature, lees kind and the score itself. High SO2
  is flagged the other way: it protects the wine but slows the
  autolysis the programme exists for.
* Racking off completes the programme and moves real volume: the
  recovered litres become the lot's volume, the lees loss is
  accounted against what the lot held, recovered plus loss may not
  exceed the lot, and a shortfall past a fifth of the lot needs an
  override. Racking before the style minimum needs an override
  admitting the contact was cut short. A destination vessel must
  hold the recovered wine and must not already hold another lot;
  the lot's vessel and both vessels' statuses follow the move.
  Partial rackings along the way are recorded against the same
  accounting without closing the programme.
* The report folds the cellar together: programmes by status, kind
  and style, overdue stirrings with their due dates, the
  months-on-lees distribution of live programmes, the reductive
  risk list, completed programmes with average months and yield
  loss, and total lees volume lost.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.cellar import get_lot, get_vessel
from caskly.common import entity_auditor, on_date, resolve_ref, sync_vessel_status
from caskly.errors import (
    InsufficientError,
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

LEES_KINDS = ("fine", "gross")
STYLES = (
    "sur_lie_white",
    "barrel_fermented",
    "sparkling_base",
    "rose_on_lees",
    "red_on_lees",
)
# Style defaults: (stir interval days, minimum months, target months).
STYLE_DEFAULTS = {
    "sur_lie_white": (14, 3, 9),
    "barrel_fermented": (7, 6, 12),
    "sparkling_base": (30, 9, 18),
    "rose_on_lees": (21, 2, 4),
    "red_on_lees": (30, 3, 6),
}
BARREL_STYLES = ("barrel_fermented",)
PROGRAMME_STATUSES = ("planned", "active", "paused", "completed", "abandoned")
LIVE_PROGRAMME_STATUSES = ("planned", "active", "paused")
GROSS_LEES_MAX_MONTHS = 3
MIN_INTERVAL_DAYS = 1
MAX_INTERVAL_DAYS = 90
MAX_TARGET_MONTHS = 60
LEES_VOLUME_MAX_PCT = 15
SO2_AUTOLYSIS_SLOW_MG_L = 50
SO2_REDUCTIVE_LOW_MG_L = 10
RACKING_SHORTFALL_MAX_PCT = 20

METHODS = ("batonnage_rod", "barrel_roll", "chain", "pump_over", "inert_gas")
BARREL_METHODS = ("barrel_roll", "chain")
TANK_METHODS = ("pump_over",)
# Plausible duration windows (minutes) per stirring method.
METHOD_MINUTES = {
    "batonnage_rod": (1, 60),
    "barrel_roll": (1, 30),
    "chain": (1, 45),
    "pump_over": (5, 240),
    "inert_gas": (1, 120),
}
AROMAS = ("clean", "fruity", "yeasty", "reductive", "faulty")
STIRRING_STATUSES = ("recorded", "void")

AUTOLYSIS_STAGES = ("early", "developing", "mature", "extended", "long")
RISK_VERDICTS = ("sound", "watch", "reductive_risk", "faulty_risk")
ASSESSMENT_STATUSES = ("live", "void")

RACKING_KINDS = ("partial", "final")
RACKING_STATUSES = ("recorded", "void")

_audit = entity_auditor("lees")


def _deci_temp(value: str, field: str) -> int:
    return parse_scaled(value, field, 10, minimum=-100, maximum=500)


def _int_field(value: str, field: str, *, minimum: int, maximum: int) -> int:
    return require_int(
        parse_scaled(value, field, 1), field, minimum=minimum, maximum=maximum
    )


def months_between(start: date, end: date) -> str:
    """Months on lees as a one-decimal string (mean month 30.44 days)."""
    days = max(0, (end - start).days)
    return format_scaled(round(days * 100 / 304.4), 10)


def autolysis_stage(months_deci: int) -> str:
    if months_deci < 30:
        return "early"
    if months_deci < 60:
        return "developing"
    if months_deci < 120:
        return "mature"
    if months_deci < 240:
        return "extended"
    return "long"


def _months_deci(start: date, end: date) -> int:
    return round(max(0, (end - start).days) * 100 / 304.4)


_PROGRAMME_SELECT = (
    "SELECT p.*, l.code AS lot_code, l.name AS lot_name,"
    " l.status AS lot_status, l.volume_ml AS lot_volume_ml,"
    " l.vessel_id AS lot_vessel_id, v.code AS vessel_code,"
    " v.kind AS vessel_kind, v.capacity_ml AS vessel_capacity_ml"
    " FROM lees_programmes p JOIN wine_lots l ON l.id = p.lot_id"
    " LEFT JOIN vessels v ON v.id = p.vessel_id"
)
_STIRRING_SELECT = (
    "SELECT s.*, p.code AS programme_code, l.code AS lot_code"
    " FROM lees_stirrings s"
    " JOIN lees_programmes p ON p.id = s.programme_id"
    " JOIN wine_lots l ON l.id = p.lot_id"
)
_ASSESSMENT_SELECT = (
    "SELECT a.*, p.code AS programme_code, l.code AS lot_code"
    " FROM lees_assessments a"
    " JOIN lees_programmes p ON p.id = a.programme_id"
    " JOIN wine_lots l ON l.id = a.lot_id"
)
_RACKING_SELECT = (
    "SELECT r.*, p.code AS programme_code, l.code AS lot_code,"
    " v.code AS destination_vessel_code"
    " FROM lees_rackings r"
    " JOIN lees_programmes p ON p.id = r.programme_id"
    " JOIN wine_lots l ON l.id = r.lot_id"
    " LEFT JOIN vessels v ON v.id = r.destination_vessel_id"
)


def get_programme(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _PROGRAMME_SELECT, ref, "lees programme", key="p.code")


def get_stirring(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _STIRRING_SELECT, ref, "stirring", key="s.code")


def get_assessment(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _ASSESSMENT_SELECT, ref, "lees assessment", key="a.code")


def get_racking(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _RACKING_SELECT, ref, "lees racking", key="r.code")


def _last_stirred_on(store: Store, programme_id: int) -> date | None:
    row = store.one(
        "SELECT MAX(stirred_on) AS last_on FROM lees_stirrings"
        " WHERE programme_id = ? AND status = 'recorded'",
        (programme_id,),
    )
    if row is None or row["last_on"] is None:
        return None
    return parse_date(str(row["last_on"]))


def _stirring_count(store: Store, programme_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COUNT(*) FROM lees_stirrings"
            " WHERE programme_id = ? AND status = 'recorded'",
            (programme_id,),
        )
        or 0
    )


def reductive_risk(
    *,
    lees_kind: str,
    days_since_stir: int | None,
    interval_days: int,
    free_so2_mg_l: int | None,
    temp_deci_c: int | None,
    reductive_score: int | None,
) -> tuple[str, list[str]]:
    """Fold the risk signals into a verdict with its reasons.

    Points accrue for neglect (unstirred past the interval, worse
    past twice it), low SO2, warm cellar temperature, gross lees and
    a reductive nose; the verdict bands are documented so a report
    reader can see why a programme is listed.
    """
    points = 0
    reasons: list[str] = []
    if days_since_stir is not None:
        if days_since_stir > interval_days * 2:
            points += 3
            reasons.append(
                f"unstirred {days_since_stir} days, over twice the"
                f" {interval_days}-day interval"
            )
        elif days_since_stir > interval_days:
            points += 1
            reasons.append(
                f"unstirred {days_since_stir} days against a"
                f" {interval_days}-day interval"
            )
    if free_so2_mg_l is not None and free_so2_mg_l < SO2_REDUCTIVE_LOW_MG_L:
        points += 2
        reasons.append(f"free SO2 {free_so2_mg_l} mg/L is under 10")
    if temp_deci_c is not None and temp_deci_c > 180:
        points += 1
        reasons.append(f"cellar temperature {format_scaled(temp_deci_c, 10)} C is warm")
    if lees_kind == "gross":
        points += 1
        reasons.append("gross lees turn reductive faster than fine lees")
    if reductive_score is not None:
        if reductive_score >= 4:
            points += 4
            reasons.append(f"reductive score {reductive_score}/5")
        elif reductive_score >= 2:
            points += 2
            reasons.append(f"reductive score {reductive_score}/5")
    if reductive_score is not None and reductive_score >= 4:
        return "faulty_risk", reasons
    if points >= 4:
        return "reductive_risk", reasons
    if points >= 2:
        return "watch", reasons
    return "sound", reasons


def programme_view(
    store: Store, row: sqlite3.Row, *, as_of: date | None = None
) -> dict[str, Any]:
    data = row_dict(row) or {}
    lot_volume_ml = int(data.pop("lot_volume_ml"))
    data.pop("lot_vessel_id", None)
    vessel_capacity = data.pop("vessel_capacity_ml", None)
    data["vessel_capacity_l"] = (
        None if vessel_capacity is None else format_scaled(int(vessel_capacity), 1000)
    )
    data["lot_volume_l"] = format_scaled(lot_volume_ml, 1000)
    initial = data.pop("initial_volume_ml")
    data["initial_volume_l"] = (
        None if initial is None else format_scaled(int(initial), 1000)
    )
    lees_volume = data.pop("lees_volume_ml")
    data["lees_volume_l"] = (
        None if lees_volume is None else format_scaled(int(lees_volume), 1000)
    )
    data["lees_volume_pct"] = (
        None
        if lees_volume is None or not initial
        else percent(int(lees_volume), int(initial))
    )
    depth = data.pop("lees_depth_mm")
    data["lees_depth_mm"] = None if depth is None else int(depth)
    recovered = data.pop("recovered_ml")
    data["recovered_l"] = (
        None if recovered is None else format_scaled(int(recovered), 1000)
    )
    loss = data.pop("lees_loss_ml")
    data["lees_loss_l"] = None if loss is None else format_scaled(int(loss), 1000)
    data["yield_loss_pct"] = (
        None if loss is None or not initial else percent(int(loss), int(initial))
    )
    start_so2 = data.pop("start_free_so2_mg_l")
    data["start_free_so2_mg_l"] = None if start_so2 is None else int(start_so2)
    data["autolysis_slowed_by_so2"] = bool(
        start_so2 is not None and int(start_so2) > SO2_AUTOLYSIS_SLOW_MG_L
    )
    status = str(data["status"])
    started = data["started_on"]
    end: date | None = None
    if status == "completed" and data["completed_on"]:
        end = parse_date(str(data["completed_on"]))
    elif status == "abandoned" and data["abandoned_on"]:
        end = parse_date(str(data["abandoned_on"]))
    elif started:
        end = as_of or date.today()
    if started and end is not None:
        start_date = parse_date(str(started))
        months = _months_deci(start_date, end)
        data["days_on_lees"] = max(0, (end - start_date).days)
        data["months_on_lees"] = format_scaled(months, 10)
        data["autolysis_stage"] = autolysis_stage(months)
        data["target_reached"] = months >= int(data["target_months"]) * 10
        data["minimum_reached"] = months >= int(data["min_months"]) * 10
    else:
        data["days_on_lees"] = None
        data["months_on_lees"] = None
        data["autolysis_stage"] = None
        data["target_reached"] = False
        data["minimum_reached"] = False
    programme_id = int(data["id"])
    data["stirrings"] = _stirring_count(store, programme_id)
    last = _last_stirred_on(store, programme_id)
    data["last_stirred_on"] = None if last is None else last.isoformat()
    interval = int(data["stir_interval_days"])
    if status in ("active", "paused") and started:
        base = last or parse_date(str(started))
        due = base + timedelta(days=interval)
        reference = as_of or date.today()
        data["next_stir_due_on"] = due.isoformat()
        data["stir_overdue_days"] = max(0, (reference - due).days)
        days_since = max(0, (reference - base).days)
        data["days_since_stir"] = days_since
        verdict, reasons = reductive_risk(
            lees_kind=str(data["lees_kind"]),
            days_since_stir=days_since,
            interval_days=interval,
            free_so2_mg_l=None if start_so2 is None else int(start_so2),
            temp_deci_c=None,
            reductive_score=None,
        )
        data["reductive_risk"] = verdict
        data["reductive_risk_reasons"] = reasons
    else:
        data["next_stir_due_on"] = None
        data["stir_overdue_days"] = 0
        data["days_since_stir"] = None
        data["reductive_risk"] = None
        data["reductive_risk_reasons"] = []
    for field in ("override_reason", "pause_reason", "abandon_reason", "notes"):
        data[field] = data[field] or None
    return data


def stirring_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    turbidity = data.pop("turbidity_deci_ntu")
    data["turbidity_ntu"] = (
        None if turbidity is None else format_scaled(int(turbidity), 10)
    )
    temp = data.pop("temp_deci_c")
    data["temp_c"] = None if temp is None else format_scaled(int(temp), 10)
    so2 = data.pop("free_so2_mg_l")
    data["free_so2_mg_l"] = None if so2 is None else int(so2)
    for field in ("aroma_note", "void_reason", "notes"):
        data[field] = data[field] or None
    return data


def assessment_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    programme = get_programme(store, str(data["programme_code"]))
    turbidity = data.pop("turbidity_deci_ntu")
    data["turbidity_ntu"] = (
        None if turbidity is None else format_scaled(int(turbidity), 10)
    )
    temp = data.pop("temp_deci_c")
    data["temp_c"] = None if temp is None else format_scaled(int(temp), 10)
    oxygen = data.pop("dissolved_o2_deci_mg_l")
    data["dissolved_o2_mg_l"] = (
        None if oxygen is None else format_scaled(int(oxygen), 10)
    )
    assessed = parse_date(str(data["assessed_on"]))
    started = programme["started_on"]
    if started:
        months = _months_deci(parse_date(str(started)), assessed)
        data["months_on_lees"] = format_scaled(months, 10)
        data["autolysis_stage"] = autolysis_stage(months)
    else:
        data["months_on_lees"] = None
        data["autolysis_stage"] = None
    last = _last_stirred_on(store, int(programme["id"]))
    base = last or (parse_date(str(started)) if started else None)
    days_since = None if base is None else max(0, (assessed - base).days)
    # A stirring recorded after the assessment must not flatter it:
    # count back from the assessment to the latest stirring on or
    # before it.
    prior = store.one(
        "SELECT MAX(stirred_on) AS last_on FROM lees_stirrings"
        " WHERE programme_id = ? AND status = 'recorded'"
        " AND stirred_on <= ?",
        (int(programme["id"]), assessed.isoformat()),
    )
    if prior is not None and prior["last_on"] is not None:
        days_since = (assessed - parse_date(str(prior["last_on"]))).days
    elif started:
        days_since = max(0, (assessed - parse_date(str(started))).days)
    data["days_since_stir"] = days_since
    verdict, reasons = reductive_risk(
        lees_kind=str(programme["lees_kind"]),
        days_since_stir=days_since,
        interval_days=int(programme["stir_interval_days"]),
        free_so2_mg_l=int(data["free_so2_mg_l"]),
        temp_deci_c=None if temp is None else int(temp),
        reductive_score=int(data["reductive_score"]),
    )
    data["verdict"] = verdict
    data["verdict_reasons"] = reasons
    data["autolysis_slowed_by_so2"] = (
        int(data["free_so2_mg_l"]) > SO2_AUTOLYSIS_SLOW_MG_L
    )
    for field in ("void_reason", "notes"):
        data[field] = data[field] or None
    return data


def racking_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    for source, target in (
        ("recovered_ml", "recovered_l"),
        ("lees_loss_ml", "lees_loss_l"),
        ("volume_before_ml", "volume_before_l"),
    ):
        value = data.pop(source)
        data[target] = format_scaled(int(value), 1000)
    before = parse_scaled(str(data["volume_before_l"]), "volume", 1000)
    loss = parse_scaled(str(data["lees_loss_l"]), "loss", 1000)
    data["yield_loss_pct"] = percent(loss, before) if before else 0.0
    so2 = data.pop("so2_added_mg_l")
    data["so2_added_mg_l"] = None if so2 is None else int(so2)
    for field in ("override_reason", "void_reason", "notes"):
        data[field] = data[field] or None
    return data


def plan_programme(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    if lot["status"] in ("bottled", "archived", "must"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; there are no lees"
            " to age on yet, or any more"
        )
    if int(lot["volume_ml"]) <= 0:
        raise InsufficientError(f"lot {lot['code']} holds no wine to age on lees")
    lees_kind = require_choice(args.lees_kind, "lees-kind", LEES_KINDS)
    style = require_choice(args.style, "style", STYLES)
    if lot["status"] == "fermenting" and lees_kind == "fine":
        raise ValidationError(
            "fine lees ageing starts after fermentation; a fermenting"
            " lot can only carry a gross-lees programme"
        )
    default_interval, default_min, default_target = STYLE_DEFAULTS[style]
    interval = (
        default_interval
        if args.stir_interval_days is None
        else _int_field(
            args.stir_interval_days,
            "stir-interval-days",
            minimum=MIN_INTERVAL_DAYS,
            maximum=MAX_INTERVAL_DAYS,
        )
    )
    min_months = (
        default_min
        if args.min_months is None
        else _int_field(args.min_months, "min-months", minimum=0, maximum=60)
    )
    target_months = (
        default_target
        if args.target_months is None
        else _int_field(
            args.target_months,
            "target-months",
            minimum=1,
            maximum=MAX_TARGET_MONTHS,
        )
    )
    if target_months < min_months:
        raise ValidationError(
            f"target {target_months} months sits below the minimum"
            f" {min_months} months; a programme cannot aim to finish"
            " before it is allowed to"
        )
    override = optional_text(args.override_reason, max_len=500)
    if lees_kind == "gross" and target_months > GROSS_LEES_MAX_MONTHS and not override:
        raise ValidationError(
            f"gross lees held {target_months} months turn reductive;"
            " past three months needs --override-reason owning the"
            " gamble, or rack to fine lees first"
        )
    vessel: sqlite3.Row | None = None
    if args.vessel:
        vessel = get_vessel(store, args.vessel)
        if (
            lot["vessel_id"] is not None
            and int(vessel["id"]) != int(lot["vessel_id"])
            and not override
        ):
            raise ValidationError(
                f"lot {lot['code']} sits in {lot['vessel_code']}, not"
                f" {vessel['code']}; state --override-reason if the"
                " programme follows a planned move"
            )
    elif lot["vessel_id"] is not None:
        vessel = get_vessel(store, str(lot["vessel_code"]))
    if style in BARREL_STYLES:
        if vessel is None:
            raise ValidationError(
                f"style {style} ages in barrel; the lot states no"
                " vessel and none was given"
            )
        if vessel["kind"] not in ("barrel", "cask"):
            raise ValidationError(
                f"style {style} ages in barrel, but vessel"
                f" {vessel['code']} is a {vessel['kind']}"
            )
    planned_on = parse_date(args.planned_on, "planned-on")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO lees_programmes (code, lot_id, vessel_id,"
                " lees_kind, style, stir_interval_days, min_months,"
                " target_months, planned_on, override_reason, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    None if vessel is None else int(vessel["id"]),
                    lees_kind,
                    style,
                    interval,
                    min_months,
                    target_months,
                    planned_on.isoformat(),
                    override,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"lees programme {code} already exists, or lot"
                f" {lot['code']} already has a live lees programme",
            ) from exc
        _audit(
            store,
            args.actor,
            "programme.plan",
            "lees_programmes",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            lees_kind=lees_kind,
            style=style,
            stir_interval_days=interval,
            target_months=target_months,
        )
    return {"programme": programme_view(store, get_programme(store, code))}


def start_programme(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_programme(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"lees programme {row['code']} is {row['status']};"
            " only a planned programme can start"
        )
    lot = get_lot(store, str(row["lot_code"]))
    if lot["status"] in ("bottled", "archived", "must"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; the lees contact"
            " cannot start now"
        )
    volume_ml = int(lot["volume_ml"])
    if volume_ml <= 0:
        raise InsufficientError(f"lot {lot['code']} holds no wine")
    started_on = on_date(args)
    if started_on > date.today():
        raise ValidationError("start date must not be in the future")
    if started_on < parse_date(str(row["planned_on"])):
        raise ValidationError("the programme cannot start before it was planned")
    override = optional_text(args.override_reason, max_len=500) or str(
        row["override_reason"]
    )
    lees_volume_ml = (
        None
        if args.lees_volume_l is None
        else parse_scaled(args.lees_volume_l, "lees-volume-l", 1000, minimum=0)
    )
    if lees_volume_ml is not None:
        if lees_volume_ml > volume_ml:
            raise ValidationError(
                "lees volume cannot pass the volume of wine holding it"
            )
        if lees_volume_ml * 100 > volume_ml * LEES_VOLUME_MAX_PCT and not override:
            raise ValidationError(
                f"lees at {percent(lees_volume_ml, volume_ml)}% of the"
                " lot is gross sediment, not a fine-lees bed; state"
                " --override-reason to age on it anyway"
            )
    depth = (
        None
        if args.lees_depth_mm is None
        else _int_field(args.lees_depth_mm, "lees-depth-mm", minimum=0, maximum=2000)
    )
    so2 = (
        None
        if args.free_so2_mg_l is None
        else _int_field(args.free_so2_mg_l, "free-so2-mg-l", minimum=0, maximum=500)
    )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE lees_programmes SET status = 'active',"
            " started_on = ?, initial_volume_ml = ?,"
            " lees_volume_ml = ?, lees_depth_mm = ?,"
            " start_free_so2_mg_l = ?, override_reason = ?"
            " WHERE id = ?",
            (
                started_on.isoformat(),
                volume_ml,
                lees_volume_ml,
                depth,
                so2,
                override,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "programme.start",
            "lees_programmes",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            started_on=started_on.isoformat(),
            initial_volume_l=format_scaled(volume_ml, 1000),
        )
    return {
        "programme": programme_view(
            store, get_programme(store, args.code), as_of=started_on
        )
    }


def pause_programme(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_programme(store, args.code)
    if row["status"] != "active":
        raise TransitionError(
            f"lees programme {row['code']} is {row['status']};"
            " only an active programme can pause"
        )
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE lees_programmes SET status = 'paused',"
            " pause_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "programme.pause",
            "lees_programmes",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"programme": programme_view(store, get_programme(store, args.code))}


def resume_programme(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_programme(store, args.code)
    if row["status"] != "paused":
        raise TransitionError(
            f"lees programme {row['code']} is {row['status']};"
            " only a paused programme can resume"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE lees_programmes SET status = 'active',"
            " pause_reason = '' WHERE id = ?",
            (int(row["id"]),),
        )
        _audit(
            store,
            args.actor,
            "programme.resume",
            "lees_programmes",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
        )
    return {"programme": programme_view(store, get_programme(store, args.code))}


def abandon_programme(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_programme(store, args.code)
    if row["status"] not in LIVE_PROGRAMME_STATUSES:
        raise TransitionError(
            f"lees programme {row['code']} is {row['status']};"
            " only a live programme can be abandoned"
        )
    reason = require_text(args.reason, "reason", max_len=500)
    abandoned_on = on_date(args)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE lees_programmes SET status = 'abandoned',"
            " abandoned_on = ?, abandon_reason = ? WHERE id = ?",
            (abandoned_on.isoformat(), reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "programme.abandon",
            "lees_programmes",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"programme": programme_view(store, get_programme(store, args.code))}


def show_programme(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_programme(store, args.code)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    stirrings = [
        stirring_view(item)
        for item in store.all(
            _STIRRING_SELECT + " WHERE s.programme_id = ? ORDER BY s.stirred_on, s.id",
            (int(row["id"]),),
        )
    ]
    assessments = [
        assessment_view(store, item)
        for item in store.all(
            _ASSESSMENT_SELECT
            + " WHERE a.programme_id = ? ORDER BY a.assessed_on, a.id",
            (int(row["id"]),),
        )
    ]
    rackings = [
        racking_view(item)
        for item in store.all(
            _RACKING_SELECT + " WHERE r.programme_id = ? ORDER BY r.racked_on, r.id",
            (int(row["id"]),),
        )
    ]
    return {
        "programme": programme_view(store, row, as_of=as_of),
        "stirrings": stirrings,
        "assessments": assessments,
        "rackings": rackings,
    }


def list_programmes(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.lot:
        clauses.append("p.lot_id = ?")
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.status:
        clauses.append("p.status = ?")
        params.append(args.status)
    if args.lees_kind:
        clauses.append("p.lees_kind = ?")
        params.append(args.lees_kind)
    if args.style:
        clauses.append("p.style = ?")
        params.append(args.style)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    views = [
        programme_view(store, row, as_of=as_of)
        for row in store.all(
            _PROGRAMME_SELECT + where + " ORDER BY p.planned_on, p.id",  # noqa: S608
            tuple(params),
        )
    ]
    if args.overdue_only:
        views = [v for v in views if int(v["stir_overdue_days"]) > 0]
    return {"programmes": views}


def add_stirring(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    programme = get_programme(store, args.programme)
    if programme["status"] != "active":
        raise TransitionError(
            f"lees programme {programme['code']} is"
            f" {programme['status']}; only an active programme is stirred"
        )
    method = require_choice(args.method, "method", METHODS)
    vessel_kind = programme["vessel_kind"]
    if method in BARREL_METHODS and vessel_kind not in ("barrel", "cask"):
        raise ValidationError(
            f"{method} needs a barrel or cask; programme"
            f" {programme['code']} sits in"
            f" {vessel_kind or 'no stated vessel'}"
        )
    if method in TANK_METHODS and vessel_kind in ("barrel", "cask"):
        raise ValidationError(
            f"{method} needs a tank; programme {programme['code']}"
            f" sits in a {vessel_kind}"
        )
    stirred_on = on_date(args)
    if stirred_on > date.today():
        raise ValidationError("stirring date must not be in the future")
    started = parse_date(str(programme["started_on"]))
    if stirred_on < started:
        raise ValidationError("a stirring cannot predate the programme start")
    last = _last_stirred_on(store, int(programme["id"]))
    if last is not None and stirred_on < last:
        raise ValidationError(
            "stirrings are recorded in order; this one predates the"
            f" last stirring on {last.isoformat()}"
        )
    minutes = _int_field(args.minutes, "minutes", minimum=1, maximum=480)
    low, high = METHOD_MINUTES[method]
    if not low <= minutes <= high:
        raise ValidationError(
            f"{method} runs {low}-{high} minutes; {minutes} minutes"
            " is a different job wearing its name"
        )
    aroma = require_choice(args.aroma, "aroma", AROMAS)
    aroma_note = optional_text(args.aroma_note, max_len=500)
    if aroma in ("reductive", "faulty") and not aroma_note:
        raise ValidationError(
            f"a {aroma} aroma must be described in --aroma-note;"
            " the next winemaker needs the words, not the tick"
        )
    turbidity = (
        None
        if args.turbidity_ntu is None
        else parse_scaled(
            args.turbidity_ntu, "turbidity-ntu", 10, minimum=0, maximum=100000
        )
    )
    temp = None if args.temp_c is None else _deci_temp(args.temp_c, "temp-c")
    so2 = (
        None
        if args.free_so2_mg_l is None
        else _int_field(args.free_so2_mg_l, "free-so2-mg-l", minimum=0, maximum=500)
    )
    base = last or started
    gap_days = (stirred_on - base).days
    interval = int(programme["stir_interval_days"])
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO lees_stirrings (code, programme_id,"
                " stirred_on, method, minutes, turbidity_deci_ntu,"
                " temp_deci_c, free_so2_mg_l, aroma, aroma_note,"
                " gap_days, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(programme["id"]),
                    stirred_on.isoformat(),
                    method,
                    minutes,
                    turbidity,
                    temp,
                    so2,
                    aroma,
                    aroma_note,
                    gap_days,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"stirring {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "stirring.add",
            "lees_stirrings",
            int(cur.lastrowid or 0),
            code=code,
            programme=programme["code"],
            lot=programme["lot_code"],
            method=method,
            aroma=aroma,
            gap_days=gap_days,
        )
    view = stirring_view(get_stirring(store, code))
    view["gap_days"] = gap_days
    view["overdue_gap"] = gap_days > interval * 2
    view["programme"] = programme_view(
        store, get_programme(store, str(programme["code"])), as_of=stirred_on
    )
    return {"stirring": view}


def void_stirring(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_stirring(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"stirring {row['code']} is already void")
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE lees_stirrings SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "stirring.void",
            "lees_stirrings",
            int(row["id"]),
            code=row["code"],
            programme=row["programme_code"],
            reason=reason,
        )
    return {"stirring": stirring_view(get_stirring(store, args.code))}


def list_stirrings(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if not args.include_void:
        clauses.append("s.status = 'recorded'")
    if args.programme:
        clauses.append("s.programme_id = ?")
        params.append(int(get_programme(store, args.programme)["id"]))
    if args.method:
        clauses.append("s.method = ?")
        params.append(args.method)
    if args.aroma:
        clauses.append("s.aroma = ?")
        params.append(args.aroma)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return {
        "stirrings": [
            stirring_view(row)
            for row in store.all(
                _STIRRING_SELECT + where + " ORDER BY s.stirred_on, s.id",  # noqa: S608
                tuple(params),
            )
        ]
    }


def add_assessment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    programme = get_programme(store, args.programme)
    if programme["status"] not in ("active", "paused"):
        raise TransitionError(
            f"lees programme {programme['code']} is"
            f" {programme['status']}; assessments belong to a live"
            " programme"
        )
    assessed_on = on_date(args)
    if assessed_on > date.today():
        raise ValidationError("assessment date must not be in the future")
    if assessed_on < parse_date(str(programme["started_on"])):
        raise ValidationError("an assessment cannot predate the programme start")
    so2 = _int_field(args.free_so2_mg_l, "free-so2-mg-l", minimum=0, maximum=500)
    score = _int_field(args.reductive_score, "reductive-score", minimum=0, maximum=5)
    turbidity = (
        None
        if args.turbidity_ntu is None
        else parse_scaled(
            args.turbidity_ntu, "turbidity-ntu", 10, minimum=0, maximum=100000
        )
    )
    temp = None if args.temp_c is None else _deci_temp(args.temp_c, "temp-c")
    oxygen = (
        None
        if args.dissolved_o2_mg_l is None
        else parse_scaled(
            args.dissolved_o2_mg_l, "dissolved-o2-mg-l", 10, minimum=0, maximum=200
        )
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO lees_assessments (code, programme_id,"
                " lot_id, assessed_on, turbidity_deci_ntu,"
                " free_so2_mg_l, temp_deci_c,"
                " dissolved_o2_deci_mg_l, reductive_score, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(programme["id"]),
                    int(programme["lot_id"]),
                    assessed_on.isoformat(),
                    turbidity,
                    so2,
                    temp,
                    oxygen,
                    score,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"lees assessment {code} already exists, or programme"
                f" {programme['code']} already has a live assessment"
                f" on {assessed_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "assessment.add",
            "lees_assessments",
            int(cur.lastrowid or 0),
            code=code,
            programme=programme["code"],
            lot=programme["lot_code"],
            free_so2_mg_l=so2,
            reductive_score=score,
        )
    return {"assessment": assessment_view(store, get_assessment(store, code))}


def void_assessment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_assessment(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"lees assessment {row['code']} is already void")
    reason = require_text(args.reason, "reason", max_len=500)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE lees_assessments SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "assessment.void",
            "lees_assessments",
            int(row["id"]),
            code=row["code"],
            programme=row["programme_code"],
            reason=reason,
        )
    return {"assessment": assessment_view(store, get_assessment(store, args.code))}


def list_assessments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if not args.include_void:
        clauses.append("a.status = 'live'")
    if args.programme:
        clauses.append("a.programme_id = ?")
        params.append(int(get_programme(store, args.programme)["id"]))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    views = [
        assessment_view(store, row)
        for row in store.all(
            _ASSESSMENT_SELECT + where + " ORDER BY a.assessed_on, a.id",  # noqa: S608
            tuple(params),
        )
    ]
    if args.verdict:
        views = [v for v in views if v["verdict"] == args.verdict]
    return {"assessments": views}


def _rack(store: Store, args: argparse.Namespace, *, final: bool) -> dict[str, Any]:
    code = require_code(args.code)
    programme = get_programme(store, args.programme)
    if programme["status"] not in ("active", "paused"):
        raise TransitionError(
            f"lees programme {programme['code']} is"
            f" {programme['status']}; only a live programme is racked"
        )
    lot = get_lot(store, str(programme["lot_code"]))
    volume_before = int(lot["volume_ml"])
    if volume_before <= 0:
        raise InsufficientError(f"lot {lot['code']} holds no wine to rack")
    racked_on = on_date(args)
    if racked_on > date.today():
        raise ValidationError("racking date must not be in the future")
    if racked_on < parse_date(str(programme["started_on"])):
        raise ValidationError("a racking cannot predate the programme start")
    recovered_ml = parse_scaled(args.recovered_l, "recovered-l", 1000, minimum=0)
    loss_ml = parse_scaled(args.lees_loss_l, "lees-loss-l", 1000, minimum=0)
    if recovered_ml <= 0:
        raise ValidationError(
            "recovered-l must be positive; racking" " recovers wine or it is a disposal"
        )
    if recovered_ml + loss_ml > volume_before:
        raise ValidationError(
            f"recovered {format_scaled(recovered_ml, 1000)} L plus"
            f" lees loss {format_scaled(loss_ml, 1000)} L passes the"
            f" {format_scaled(volume_before, 1000)} L the lot holds"
        )
    override = optional_text(args.override_reason, max_len=500)
    shortfall_ml = volume_before - recovered_ml - loss_ml
    if shortfall_ml * 100 > volume_before * RACKING_SHORTFALL_MAX_PCT and not override:
        raise ValidationError(
            f"{format_scaled(shortfall_ml, 1000)} L of the lot is"
            " unaccounted between recovered wine and lees loss,"
            " over a fifth of the lot; state --override-reason or"
            " account for the wine"
        )
    if final:
        months = _months_deci(parse_date(str(programme["started_on"])), racked_on)
        if months < int(programme["min_months"]) * 10 and not override:
            raise ValidationError(
                f"programme {programme['code']} has had"
                f" {format_scaled(months, 10)} months on lees against"
                f" a {programme['min_months']}-month minimum; racking"
                " off early needs --override-reason admitting the"
                " contact was cut short"
            )
    destination: sqlite3.Row | None = None
    if args.destination_vessel:
        destination = get_vessel(store, args.destination_vessel)
        if int(destination["capacity_ml"]) < recovered_ml:
            raise InsufficientError(
                f"vessel {destination['code']} holds"
                f" {format_scaled(int(destination['capacity_ml']), 1000)}"
                f" L; {format_scaled(recovered_ml, 1000)} L of"
                " recovered wine will not fit"
            )
        occupant = store.one(
            "SELECT code FROM wine_lots WHERE vessel_id = ?"
            " AND id != ? AND volume_ml > 0"
            " AND status NOT IN ('bottled', 'archived') LIMIT 1",
            (int(destination["id"]), int(lot["id"])),
        )
        if occupant is not None:
            raise TransitionError(
                f"vessel {destination['code']} already holds lot"
                f" {occupant['code']}; racking into it would blend"
                " by accident"
            )
        if destination["status"] in ("cleaning", "maintenance", "retired"):
            raise TransitionError(
                f"vessel {destination['code']} is"
                f" {destination['status']}; it cannot receive wine"
            )
    so2_added = (
        None
        if args.so2_added_mg_l is None
        else _int_field(args.so2_added_mg_l, "so2-added-mg-l", minimum=0, maximum=500)
    )
    kind = "final" if final else "partial"
    old_vessel_id = lot["vessel_id"]
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO lees_rackings (code, programme_id,"
                " lot_id, racked_on, kind, volume_before_ml,"
                " recovered_ml, lees_loss_ml,"
                " destination_vessel_id, so2_added_mg_l,"
                " override_reason, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(programme["id"]),
                    int(lot["id"]),
                    racked_on.isoformat(),
                    kind,
                    volume_before,
                    recovered_ml,
                    loss_ml,
                    None if destination is None else int(destination["id"]),
                    so2_added,
                    override,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"lees racking {code} already exists"
            ) from exc
        if destination is not None:
            store.conn.execute(
                "UPDATE wine_lots SET volume_ml = ?, vessel_id = ?" " WHERE id = ?",
                (recovered_ml, int(destination["id"]), int(lot["id"])),
            )
        else:
            store.conn.execute(
                "UPDATE wine_lots SET volume_ml = ? WHERE id = ?",
                (recovered_ml, int(lot["id"])),
            )
        if final:
            store.conn.execute(
                "UPDATE lees_programmes SET status = 'completed',"
                " completed_on = ?, recovered_ml = ?,"
                " lees_loss_ml = ? WHERE id = ?",
                (
                    racked_on.isoformat(),
                    recovered_ml,
                    loss_ml,
                    int(programme["id"]),
                ),
            )
        sync_vessel_status(store, None if old_vessel_id is None else int(old_vessel_id))
        if destination is not None:
            sync_vessel_status(store, int(destination["id"]))
        _audit(
            store,
            args.actor,
            "racking.final" if final else "racking.partial",
            "lees_rackings",
            int(cur.lastrowid or 0),
            code=code,
            programme=programme["code"],
            lot=lot["code"],
            recovered_l=format_scaled(recovered_ml, 1000),
            lees_loss_l=format_scaled(loss_ml, 1000),
            destination=None if destination is None else destination["code"],
        )
    return {
        "racking": racking_view(get_racking(store, code)),
        "programme": programme_view(
            store, get_programme(store, str(programme["code"])), as_of=racked_on
        ),
    }


def partial_racking(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _rack(store, args, final=False)


def complete_programme(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _rack(store, args, final=True)


def list_rackings(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.programme:
        clauses.append("r.programme_id = ?")
        params.append(int(get_programme(store, args.programme)["id"]))
    if args.kind:
        clauses.append("r.kind = ?")
        params.append(args.kind)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return {
        "rackings": [
            racking_view(row)
            for row in store.all(
                _RACKING_SELECT + where + " ORDER BY r.racked_on, r.id",  # noqa: S608
                tuple(params),
            )
        ]
    }


def list_kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "lees_kinds": list(LEES_KINDS),
        "styles": [
            {
                "style": style,
                "stir_interval_days": STYLE_DEFAULTS[style][0],
                "min_months": STYLE_DEFAULTS[style][1],
                "target_months": STYLE_DEFAULTS[style][2],
                "barrel_required": style in BARREL_STYLES,
            }
            for style in STYLES
        ],
        "methods": [
            {
                "method": method,
                "minutes_range": list(METHOD_MINUTES[method]),
                "barrel_only": method in BARREL_METHODS,
                "tank_only": method in TANK_METHODS,
            }
            for method in METHODS
        ],
        "autolysis_stages": list(AUTOLYSIS_STAGES),
        "risk_verdicts": list(RISK_VERDICTS),
        "gross_lees_max_months": GROSS_LEES_MAX_MONTHS,
        "so2_autolysis_slow_mg_l": SO2_AUTOLYSIS_SLOW_MG_L,
        "so2_reductive_low_mg_l": SO2_REDUCTIVE_LOW_MG_L,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    programmes = [
        programme_view(store, row, as_of=as_of)
        for row in store.all(_PROGRAMME_SELECT + " ORDER BY p.planned_on, p.id")
    ]
    by_status = {status: 0 for status in PROGRAMME_STATUSES}
    by_kind = {kind: 0 for kind in LEES_KINDS}
    by_style = {style: 0 for style in STYLES}
    for item in programmes:
        by_status[str(item["status"])] += 1
        by_kind[str(item["lees_kind"])] += 1
        by_style[str(item["style"])] += 1
    live = [p for p in programmes if p["status"] in ("active", "paused")]
    overdue = [
        {
            "programme": p["code"],
            "lot": p["lot_code"],
            "next_stir_due_on": p["next_stir_due_on"],
            "overdue_days": p["stir_overdue_days"],
            "days_since_stir": p["days_since_stir"],
        }
        for p in live
        if int(p["stir_overdue_days"]) > 0
    ]
    overdue.sort(key=lambda item: -int(item["overdue_days"]))
    risk_list = [
        {
            "programme": p["code"],
            "lot": p["lot_code"],
            "risk": p["reductive_risk"],
            "reasons": p["reductive_risk_reasons"],
        }
        for p in live
        if p["reductive_risk"] in ("watch", "reductive_risk", "faulty_risk")
    ]
    buckets = {"under_3": 0, "3_to_6": 0, "6_to_12": 0, "12_to_24": 0, "over_24": 0}
    for item in live:
        months = item["months_on_lees"]
        if months is None:
            continue
        value = parse_scaled(str(months), "months", 10)
        if value < 30:
            buckets["under_3"] += 1
        elif value < 60:
            buckets["3_to_6"] += 1
        elif value < 120:
            buckets["6_to_12"] += 1
        elif value < 240:
            buckets["12_to_24"] += 1
        else:
            buckets["over_24"] += 1
    completed = [p for p in programmes if p["status"] == "completed"]
    total_loss_ml = int(
        store.scalar(
            "SELECT COALESCE(SUM(lees_loss_ml), 0) FROM lees_rackings"
            " WHERE status = 'recorded'"
        )
        or 0
    )
    stirrings = [
        stirring_view(row)
        for row in store.all(
            _STIRRING_SELECT + " WHERE s.status = 'recorded'"
            " ORDER BY s.stirred_on, s.id"
        )
    ]
    by_method = {method: 0 for method in METHODS}
    by_aroma = {aroma: 0 for aroma in AROMAS}
    for item in stirrings:
        by_method[str(item["method"])] += 1
        by_aroma[str(item["aroma"])] += 1
    assessments = [
        assessment_view(store, row)
        for row in store.all(
            _ASSESSMENT_SELECT + " WHERE a.status = 'live'"
            " ORDER BY a.assessed_on, a.id"
        )
    ]
    by_verdict = {verdict: 0 for verdict in RISK_VERDICTS}
    for item in assessments:
        by_verdict[str(item["verdict"])] += 1
    return {
        "as_of": as_of.isoformat(),
        "programmes": len(programmes),
        "programmes_by_status": by_status,
        "programmes_by_kind": by_kind,
        "programmes_by_style": by_style,
        "live_programmes": len(live),
        "overdue_stirrings": overdue,
        "reductive_risk_list": risk_list,
        "months_on_lees_distribution": buckets,
        "stirrings": len(stirrings),
        "stirrings_by_method": by_method,
        "stirrings_by_aroma": by_aroma,
        "assessments": len(assessments),
        "assessments_by_verdict": by_verdict,
        "completed_programmes": len(completed),
        "completed_average_months": (
            format_scaled(
                round(
                    sum(
                        parse_scaled(str(p["months_on_lees"]), "months", 10)
                        for p in completed
                        if p["months_on_lees"] is not None
                    )
                    / max(1, len(completed))
                ),
                10,
            )
            if completed
            else None
        ),
        "total_lees_loss_l": format_scaled(total_loss_ml, 1000),
        "programmes_at_target": sum(1 for p in live if p["target_reached"]),
    }


def _racking_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("code")
    parser.add_argument("--programme", required=True)
    parser.add_argument("--recovered-l", required=True)
    parser.add_argument("--lees-loss-l", required=True)
    parser.add_argument("--destination-vessel")
    parser.add_argument("--so2-added-mg-l")
    parser.add_argument("--override-reason")
    parser.add_argument("--on", help="racked YYYY-MM-DD")
    parser.add_argument("--notes")


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "lees", help="sur-lie ageing, batonnage and racking off lees"
    ).add_subparsers(dest="lees_command", required=True)
    programme = top.add_parser("programme", help="lees programmes").add_subparsers(
        dest="programme_command", required=True
    )
    p = programme.add_parser("plan", help="plan a lees programme")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--lees-kind", required=True, choices=LEES_KINDS)
    p.add_argument("--style", required=True, choices=STYLES)
    p.add_argument("--planned-on", required=True, help="YYYY-MM-DD")
    p.add_argument("--vessel")
    p.add_argument("--stir-interval-days")
    p.add_argument("--min-months")
    p.add_argument("--target-months")
    p.add_argument("--override-reason")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_programme)
    p = programme.add_parser("start", help="start lees contact")
    p.add_argument("code")
    p.add_argument("--lees-volume-l")
    p.add_argument("--lees-depth-mm")
    p.add_argument("--free-so2-mg-l")
    p.add_argument("--override-reason")
    p.add_argument("--on", help="started YYYY-MM-DD")
    p.set_defaults(handler=start_programme)
    p = programme.add_parser("pause", help="pause stirring")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=pause_programme)
    p = programme.add_parser("resume", help="resume a paused programme")
    p.add_argument("code")
    p.set_defaults(handler=resume_programme)
    p = programme.add_parser("complete", help="rack off lees and complete")
    _racking_args(p)
    p.set_defaults(handler=complete_programme)
    p = programme.add_parser("abandon", help="abandon the programme")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on", help="abandoned YYYY-MM-DD")
    p.set_defaults(handler=abandon_programme)
    p = programme.add_parser("show", help="one programme with its records")
    p.add_argument("code")
    p.add_argument("--as-of", help="judge schedule at YYYY-MM-DD")
    p.set_defaults(handler=show_programme)
    p = programme.add_parser("list", help="list lees programmes")
    p.add_argument("--lot")
    p.add_argument("--status", choices=PROGRAMME_STATUSES)
    p.add_argument("--lees-kind", choices=LEES_KINDS)
    p.add_argument("--style", choices=STYLES)
    p.add_argument("--overdue-only", action="store_true")
    p.add_argument("--as-of", help="judge schedule at YYYY-MM-DD")
    p.set_defaults(handler=list_programmes)
    stirring = top.add_parser("stirring", help="batonnage events").add_subparsers(
        dest="stirring_command", required=True
    )
    p = stirring.add_parser("add", help="record a stirring")
    p.add_argument("code")
    p.add_argument("--programme", required=True)
    p.add_argument("--method", required=True, choices=METHODS)
    p.add_argument("--minutes", required=True)
    p.add_argument("--aroma", required=True, choices=AROMAS)
    p.add_argument("--aroma-note")
    p.add_argument("--turbidity-ntu")
    p.add_argument("--temp-c")
    p.add_argument("--free-so2-mg-l")
    p.add_argument("--on", help="stirred YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_stirring)
    p = stirring.add_parser("void", help="void a mistaken stirring")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_stirring)
    p = stirring.add_parser("list", help="list stirrings")
    p.add_argument("--programme")
    p.add_argument("--method", choices=METHODS)
    p.add_argument("--aroma", choices=AROMAS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_stirrings)
    assessment = top.add_parser(
        "assessment", help="lees chemistry assessments"
    ).add_subparsers(dest="assessment_command", required=True)
    p = assessment.add_parser("add", help="assess lees chemistry")
    p.add_argument("code")
    p.add_argument("--programme", required=True)
    p.add_argument("--free-so2-mg-l", required=True)
    p.add_argument("--reductive-score", required=True)
    p.add_argument("--turbidity-ntu")
    p.add_argument("--temp-c")
    p.add_argument("--dissolved-o2-mg-l")
    p.add_argument("--on", help="assessed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_assessment)
    p = assessment.add_parser("void", help="void a mistaken assessment")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_assessment)
    p = assessment.add_parser("list", help="list assessments")
    p.add_argument("--programme")
    p.add_argument("--verdict", choices=RISK_VERDICTS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_assessments)
    racking = top.add_parser("racking", help="rackings off lees").add_subparsers(
        dest="racking_command", required=True
    )
    p = racking.add_parser("partial", help="record a partial racking")
    _racking_args(p)
    p.set_defaults(handler=partial_racking)
    p = racking.add_parser("list", help="list rackings")
    p.add_argument("--programme")
    p.add_argument("--kind", choices=RACKING_KINDS)
    p.set_defaults(handler=list_rackings)
    p = top.add_parser("kinds", help="styles, methods and risk bands")
    p.set_defaults(handler=list_kinds)
    p = top.add_parser("report", help="lees programme summary")
    p.add_argument("--as-of", help="judge schedule at YYYY-MM-DD")
    p.set_defaults(handler=report)
