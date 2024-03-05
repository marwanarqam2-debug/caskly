"""Wine acid management: lab readings, balance bands, adjustments.

Acidity is judged here the way the cellar judges it: not by one
number but by titratable acidity and pH together against the
band the wine's style is supposed to sit in. A white at TA
6.5 g/L and pH 3.2 is balanced; the same TA at pH 3.7 is flat
and microbially exposed, because potassium has already
neutralised much of the acid the titration still counts. Every
reading therefore derives a balance assessment from both
numbers, a volatile-acidity verdict against the legal ceiling
for the style, and a pH microbial-stability risk, instead of
leaving three disconnected lab values on a whiteboard.

* Readings are point measurements on a lot (in whatever vessel
  it currently occupies) at a stated stage -- must, fermenting,
  ageing, pre-blend, pre-bottling -- by a stated method
  (titration, FTIR, enzymatic assay, HPLC or cash still).
  TA (g/L as tartaric) and pH are required; malic acid,
  volatile acidity (g/L as acetic) and residual sugar are
  recorded when the lab ran them. Sanity bounds refuse bench
  errors (TA past 20 g/L, pH outside 2.50-4.50, VA past
  3.0 g/L), and malic acid whose tartaric equivalent exceeds
  the measured TA is refused too -- the part cannot exceed
  the whole. Style target bands (house bands following common
  cellar practice: whites and sparkling wines carry more acid
  at lower pH than reds and fortified wines) give the
  assessment: ``balanced`` when TA and pH are both in band,
  ``flat`` when TA is low or pH high, ``sharp`` when TA is
  high or pH low, and ``conflicting`` when the two pull in
  opposite directions (high TA at high pH, the high-potassium
  case, needs a blending conversation, not a scoop of acid).
  Volatile acidity is judged ``sound`` below 0.60 g/L,
  ``watch`` to 0.90, ``elevated`` up to the legal ceiling
  (1.08 g/L for white/rose/sparkling, 1.20 for red/fortified/
  dessert, following the usual regulatory maxima) and
  ``over_limit`` at or past it; an over-limit lot is flagged
  blend-blocked, because acid work cannot fix vinegar and
  blending it away spreads the fault. pH risk is ``stable``
  to 3.60, ``watch`` to 3.80 and ``unstable`` above, where
  molecular SO2 collapses and spoilage organisms thrive. An
  exact duplicate reading (same lot, day, method and numbers)
  is refused; a mistaken reading is voided with a reason and
  the lot's state re-derives from the previous reading.
* Adjustments move TA by a stated delta, or to a stated
  target TA measured from a baseline reading, with one of
  seven agents. Acidulants -- tartaric, malic, citric and
  lactic -- and deacidifiers -- calcium carbonate, potassium
  bicarbonate and neutral potassium tartrate (double-salt) --
  each carry a stated effectiveness: grams of TA change (as
  tartaric) per gram of agent, from equivalent weights
  (tartaric 1.00, malic 1.12, citric 1.17, lactic 0.83,
  calcium carbonate 1.50, potassium bicarbonate 0.75) except
  potassium tartrate, whose 0.45 is the house double-salt
  factor. The dose is computed from the lot's current volume
  and rounded up to the centigram so rounding never
  underdoses. Each agent has a maximum single-addition cap
  (citric is capped hardest at 0.50 g/L of TA: past that it
  tastes of lemonade and feeds lactic bacteria), and an
  adjustment larger than 1.00 g/L of TA needs a bench trial
  first -- a dated trial whose measured TA actually moved in
  the intended direction -- because acid additions are easy
  to make and impossible to take back. Plans projecting TA
  outside 2.50-11.00 g/L, acidifying a lot already under
  pH 2.90, deacidifying one already over pH 3.90, or working
  on a VA blend-blocked lot all need a recorded override
  reason. The lifecycle is planned -> approved -> done, with
  cancellation from planned or approved; a large adjustment
  must be approved by someone other than its planner.
  Completion may cite the verifying re-reading, which must
  belong to the lot and postdate the plan; the achieved TA
  delta against the baseline, its variance from the planned
  delta, and a variance flag (off by more than the larger of
  0.20 g/L and a quarter of the plan -- buffering, bitartrate
  precipitation and incomplete mixing all show up here) are
  derived, never asserted.
* A lot's acid state is derived, never stored: the latest
  recorded reading's assessment, ``adjusted_unverified`` when
  a finished adjustment postdates that reading (dosed is not
  the same as proven -- acid needs days to equilibrate and
  precipitate before a reading means anything), or
  ``unmeasured``. Bottled and archived lots can neither be
  measured nor adjusted here: once the wine is in glass its
  acid story belongs to bottling QC.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.cellar import get_lot
from caskly.common import entity_auditor, litres, on_date, resolve_ref
from caskly.errors import (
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
    require_choice,
    require_code,
    require_text,
)

CONTEXTS = ("must", "fermenting", "ageing", "pre_blend", "pre_bottling", "other")
METHODS = ("titration", "ftir", "enzymatic", "hplc", "cash_still", "other")
ASSESSMENTS = ("balanced", "flat", "sharp", "conflicting")
READING_STATUSES = ("recorded", "void")
ACIDULANTS = ("tartaric", "malic", "citric", "lactic")
DEACIDIFIERS = (
    "calcium_carbonate",
    "potassium_bicarbonate",
    "potassium_tartrate",
)
AGENTS = ACIDULANTS + DEACIDIFIERS
DIRECTIONS = ("acidify", "deacidify")
ADJUSTMENT_STATUSES = ("planned", "approved", "done", "cancelled")
ACID_STATES = ASSESSMENTS + ("adjusted_unverified", "unmeasured")
VA_STATUSES = ("sound", "watch", "elevated", "over_limit")
PH_RISKS = ("stable", "watch", "unstable")
CLOSED_LOT_STATUSES = ("bottled", "archived")
REPORT_LOT_STATUSES = ("must", "fermenting", "ageing", "ready")

# Style target bands: (TA min, TA max) centi-g/L as tartaric and
# (pH min, pH max) centi-pH. Whites and sparkling wines are made
# to carry more acid at lower pH; reds and fortified wines sit
# softer and higher.
TA_BAND_CENTI = {
    "white": (550, 800),
    "rose": (500, 750),
    "red": (450, 700),
    "sparkling": (600, 900),
    "fortified": (400, 650),
    "dessert": (500, 900),
}
PH_BAND_CENTI = {
    "white": (300, 340),
    "rose": (310, 350),
    "red": (330, 370),
    "sparkling": (290, 330),
    "fortified": (330, 380),
    "dessert": (300, 360),
}
# Volatile acidity in milli-g/L as acetic. 0.60 is where VA
# starts to show sensorially in a clean wine; 0.90 is plainly
# vinegary. The ceilings are the usual legal maxima.
VA_WATCH_MILLI = 600
VA_ELEVATED_MILLI = 900
VA_CEILING_MILLI = {
    "white": 1080,
    "rose": 1080,
    "sparkling": 1080,
    "red": 1200,
    "fortified": 1200,
    "dessert": 1200,
}
# pH microbial-stability risk in centi-pH: past 3.60 molecular
# SO2 protection gets expensive, past 3.80 it is barely
# practical and spoilage organisms are comfortable.
PH_WATCH_CENTI = 360
PH_UNSTABLE_CENTI = 380
# Reading bounds. TA past 20 g/L, malic past 15, VA past 3.0,
# residual sugar past 400 or pH outside 2.50-4.50 is a bench
# error, not a wine.
TA_MAX_CENTI = 2000
MALIC_MAX_CENTI = 1500
VA_MAX_MILLI = 3000
RS_MAX_DECI = 4000
PH_MIN_CENTI = 250
PH_MAX_CENTI = 450
# Malic acid's tartaric equivalent is 1.12x its mass; a reading
# whose malic equivalent exceeds TA by more than this tolerance
# (centi-g/L) has a bench error in one of the two numbers.
MALIC_EQUIV_PER_MILLE = 1120
MALIC_TOLERANCE_CENTI = 30
# Agent effectiveness in per-mille: TA change as tartaric per
# gram of agent, from equivalent weights (see module docstring);
# potassium tartrate is the house double-salt factor.
EFFECTIVENESS_PER_MILLE = {
    "tartaric": 1000,
    "malic": 1120,
    "citric": 1170,
    "lactic": 830,
    "calcium_carbonate": 1500,
    "potassium_bicarbonate": 750,
    "potassium_tartrate": 450,
}
# Maximum single addition per agent, centi-g/L of TA movement.
# Citric is capped hardest (flavour and microbial substrate);
# no single scoop moves TA more than 2.50 g/L.
AGENT_CAP_CENTI = {
    "tartaric": 250,
    "malic": 150,
    "citric": 50,
    "lactic": 100,
    "calcium_carbonate": 200,
    "potassium_bicarbonate": 150,
    "potassium_tartrate": 150,
}
# Adjustments larger than this need a bench trial before
# planning and a second pair of eyes at approval.
LARGE_DELTA_CENTI = 100
# A plan projecting TA outside this window needs an override:
# below 2.50 the wine is soup, above 11.00 it is undrinkable.
PROJECTED_TA_MIN_CENTI = 250
PROJECTED_TA_MAX_CENTI = 1100
# pH guardrails for the direction of travel.
ACIDIFY_PH_FLOOR_CENTI = 290
DEACIDIFY_PH_CEILING_CENTI = 390
# Achieved-vs-planned variance flag: off by more than the
# larger of 0.20 g/L and a quarter of the planned delta.
VARIANCE_FLOOR_CENTI = 20

_audit = entity_auditor("acidity")


def agent_direction(agent: str) -> str:
    """Whether an agent raises or lowers TA."""
    return "acidify" if agent in ACIDULANTS else "deacidify"


def _position(value: int, band: tuple[int, int]) -> str:
    if value < band[0]:
        return "below"
    if value > band[1]:
        return "above"
    return "in_band"


def assess(style: str, ta_centi: int, ph_centi: int) -> str:
    """Balance assessment from TA and pH against the style bands.

    Flat pulls are low TA or high pH; sharp pulls are high TA
    or low pH. Both at once is ``conflicting`` -- the
    high-potassium wine whose titration and pH disagree.
    """
    ta_pos = _position(ta_centi, TA_BAND_CENTI[style])
    ph_pos = _position(ph_centi, PH_BAND_CENTI[style])
    flat = ta_pos == "below" or ph_pos == "above"
    sharp = ta_pos == "above" or ph_pos == "below"
    if flat and sharp:
        return "conflicting"
    if flat:
        return "flat"
    if sharp:
        return "sharp"
    return "balanced"


def va_status(style: str, va_milli: int) -> str:
    """Volatile-acidity verdict against watch/elevated/ceiling."""
    if va_milli >= VA_CEILING_MILLI[style]:
        return "over_limit"
    if va_milli >= VA_ELEVATED_MILLI:
        return "elevated"
    if va_milli >= VA_WATCH_MILLI:
        return "watch"
    return "sound"


def ph_risk(ph_centi: int) -> str:
    """Microbial-stability risk band for a pH."""
    if ph_centi > PH_UNSTABLE_CENTI:
        return "unstable"
    if ph_centi > PH_WATCH_CENTI:
        return "watch"
    return "stable"


def dose_centi_g(agent: str, delta_centi: int, volume_ml: int) -> int:
    """Agent dose in centigrams for a TA delta on a lot volume.

    ``grams = delta_g_per_l * volume_l / effectiveness``,
    rounded up to the centigram so rounding never underdoses.
    ``delta_centi`` is a magnitude; direction lives on the plan.
    """
    effectiveness = EFFECTIVENESS_PER_MILLE[agent]
    # grams = (delta/100 g/L) * (ml/1000 L) / (eff/1000), so
    # centigrams = delta_centi * volume_ml / effectiveness.
    return -(-delta_centi * volume_ml // effectiveness)


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def _scaled(value: str | None, field: str, scale: int, maximum: int) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, scale, minimum=0, maximum=maximum)


def _require_open_lot(lot: sqlite3.Row, action: str) -> None:
    if lot["status"] in CLOSED_LOT_STATUSES:
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; it cannot be {action}"
        )


_READING_SELECT = (
    "SELECT r.*, l.code AS lot_code, l.status AS lot_status,"
    " l.style AS lot_style, v.code AS vessel_code"
    " FROM acidity_readings r JOIN wine_lots l ON l.id = r.lot_id"
    " LEFT JOIN vessels v ON v.id = l.vessel_id"
)
_ADJUSTMENT_SELECT = (
    "SELECT a.*, l.code AS lot_code, l.status AS lot_status,"
    " l.style AS lot_style, l.volume_ml AS lot_volume_ml,"
    " b.code AS baseline_code, b.ta_centi_g_l AS baseline_ta_centi,"
    " b.ph_centi AS baseline_ph_centi,"
    " b.va_milli_g_l AS baseline_va_milli,"
    " v.code AS result_code, v.ta_centi_g_l AS result_ta_centi,"
    " v.ph_centi AS result_ph_centi"
    " FROM acidity_adjustments a JOIN wine_lots l ON l.id = a.lot_id"
    " LEFT JOIN acidity_readings b ON b.id = a.baseline_reading_id"
    " LEFT JOIN acidity_readings v ON v.id = a.result_reading_id"
)


def get_reading(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _READING_SELECT, ref, "acidity reading", key="r.code")


def get_adjustment(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store, _ADJUSTMENT_SELECT, ref, "acidity adjustment", key="a.code"
    )


def _latest_reading(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        _READING_SELECT + " WHERE r.lot_id = ? AND r.status = 'recorded'"
        " ORDER BY r.measured_on DESC, r.id DESC LIMIT 1",
        (lot_id,),
    )


def _previous_reading(store: Store, lot_id: int, before_id: int) -> sqlite3.Row | None:
    return store.one(
        _READING_SELECT + " WHERE r.lot_id = ? AND r.status = 'recorded'"
        " AND r.id != ? ORDER BY r.measured_on DESC, r.id DESC LIMIT 1",
        (lot_id, before_id),
    )


def _latest_done_adjustment(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        _ADJUSTMENT_SELECT + " WHERE a.lot_id = ? AND a.status = 'done'"
        " ORDER BY a.done_on DESC, a.id DESC LIMIT 1",
        (lot_id,),
    )


def acid_state(store: Store, lot_id: int) -> dict[str, Any]:
    """Derive a lot's acid state from readings and adjustments."""
    latest = _latest_reading(store, lot_id)
    latest_done = _latest_done_adjustment(store, lot_id)
    unverified = latest_done is not None and (
        latest is None
        or str(latest_done["done_on"]) > str(latest["measured_on"])
        or (
            str(latest_done["done_on"]) == str(latest["measured_on"])
            and latest_done["result_reading_id"] != latest["id"]
        )
    )
    if unverified:
        state = "adjusted_unverified"
    elif latest is not None:
        state = str(latest["assessment"])
    else:
        state = "unmeasured"
    trend_ta: int | None = None
    trend_ph: int | None = None
    if latest is not None:
        previous = _previous_reading(store, lot_id, int(latest["id"]))
        if previous is not None:
            trend_ta = int(latest["ta_centi_g_l"]) - int(previous["ta_centi_g_l"])
            trend_ph = int(latest["ph_centi"]) - int(previous["ph_centi"])
    return {
        "state": state,
        "latest_reading": None if latest is None else reading_view(latest),
        "latest_adjustment": (
            None if latest_done is None else adjustment_view(latest_done)
        ),
        "trend_ta_g_l": (None if trend_ta is None else format_scaled(trend_ta, 100)),
        "trend_ph": None if trend_ph is None else format_scaled(trend_ph, 100),
    }


def reading_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("lot_status", None)
    style = str(data.pop("lot_style"))
    ta_centi = int(data.pop("ta_centi_g_l"))
    ph_centi = int(data.pop("ph_centi"))
    malic_centi = data.pop("malic_centi_g_l")
    va_milli = data.pop("va_milli_g_l")
    rs_deci = data.pop("rs_deci_g_l")
    ta_band = TA_BAND_CENTI[style]
    ph_band = PH_BAND_CENTI[style]
    data["ta_g_l"] = format_scaled(ta_centi, 100)
    data["ph"] = format_scaled(ph_centi, 100)
    data["malic_g_l"] = (
        None if malic_centi is None else format_scaled(int(malic_centi), 100)
    )
    data["va_g_l"] = None if va_milli is None else format_scaled(int(va_milli), 1000)
    data["residual_sugar_g_l"] = (
        None if rs_deci is None else format_scaled(int(rs_deci), 10)
    )
    data["ta_band_g_l"] = [
        format_scaled(ta_band[0], 100),
        format_scaled(ta_band[1], 100),
    ]
    data["ph_band"] = [
        format_scaled(ph_band[0], 100),
        format_scaled(ph_band[1], 100),
    ]
    data["ta_position"] = _position(ta_centi, ta_band)
    data["ph_position"] = _position(ph_centi, ph_band)
    # Signed TA movement that would reach the nearest band edge:
    # positive means acidify, negative deacidify, 0 already in.
    if ta_centi < ta_band[0]:
        gap_centi = ta_band[0] - ta_centi
    elif ta_centi > ta_band[1]:
        gap_centi = ta_band[1] - ta_centi
    else:
        gap_centi = 0
    data["ta_delta_to_band_g_l"] = format_scaled(gap_centi, 100)
    data["va_status"] = None if va_milli is None else va_status(style, int(va_milli))
    data["va_ceiling_g_l"] = format_scaled(VA_CEILING_MILLI[style], 1000)
    data["blend_blocked"] = (
        va_milli is not None and int(va_milli) >= VA_CEILING_MILLI[style]
    )
    data["ph_risk"] = ph_risk(ph_centi)
    data["malic_share_of_ta_pct"] = (
        round(int(malic_centi) * MALIC_EQUIV_PER_MILLE / 10 / ta_centi, 1)
        if malic_centi is not None and ta_centi
        else None
    )
    data["sugar_acid_ratio"] = (
        round(int(rs_deci) * 10 / ta_centi, 2)
        if rs_deci is not None and ta_centi
        else None
    )
    return data


def adjustment_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    lot_volume_ml = int(data.pop("lot_volume_ml"))
    data.pop("lot_status", None)
    data.pop("lot_style", None)
    agent = str(data["agent"])
    delta_centi = int(data.pop("delta_centi_g_l"))
    target_ta = data.pop("target_ta_centi_g_l")
    planned_product = int(data.pop("planned_product_centi_g"))
    actual_product = data.pop("actual_product_centi_g")
    bench_ta = data.pop("bench_trial_ta_centi_g_l")
    baseline_ta = data.pop("baseline_ta_centi")
    baseline_ph = data.pop("baseline_ph_centi")
    baseline_va = data.pop("baseline_va_milli")
    result_ta = data.pop("result_ta_centi")
    result_ph = data.pop("result_ph_centi")
    data["delta_ta_g_l"] = format_scaled(delta_centi, 100)
    data["target_ta_g_l"] = (
        None if target_ta is None else format_scaled(int(target_ta), 100)
    )
    data["effectiveness"] = format_scaled(EFFECTIVENESS_PER_MILLE[agent], 1000)
    data["agent_cap_g_l"] = format_scaled(AGENT_CAP_CENTI[agent], 100)
    data["bench_trial_required"] = abs(delta_centi) > LARGE_DELTA_CENTI
    data["bench_trial_ta_g_l"] = (
        None if bench_ta is None else format_scaled(int(bench_ta), 100)
    )
    data["planned_product_g"] = format_scaled(planned_product, 100)
    data["actual_product_g"] = (
        None if actual_product is None else format_scaled(int(actual_product), 100)
    )
    data["dose_g_per_l"] = (
        format_scaled(planned_product * 1000 // lot_volume_ml, 100)
        if lot_volume_ml
        else None
    )
    data["baseline_ta_g_l"] = (
        None if baseline_ta is None else format_scaled(int(baseline_ta), 100)
    )
    data["baseline_ph"] = (
        None if baseline_ph is None else format_scaled(int(baseline_ph), 100)
    )
    data["baseline_va_g_l"] = (
        None if baseline_va is None else format_scaled(int(baseline_va), 1000)
    )
    data["projected_ta_g_l"] = (
        None
        if baseline_ta is None
        else format_scaled(int(baseline_ta) + delta_centi, 100)
    )
    data["result_ta_g_l"] = (
        None if result_ta is None else format_scaled(int(result_ta), 100)
    )
    data["result_ph"] = (
        None if result_ph is None else format_scaled(int(result_ph), 100)
    )
    achieved_centi: int | None = None
    if baseline_ta is not None and result_ta is not None:
        achieved_centi = int(result_ta) - int(baseline_ta)
    data["achieved_delta_ta_g_l"] = (
        None if achieved_centi is None else format_scaled(achieved_centi, 100)
    )
    variance_centi: int | None = None
    if achieved_centi is not None:
        variance_centi = achieved_centi - delta_centi
    data["variance_ta_g_l"] = (
        None if variance_centi is None else format_scaled(variance_centi, 100)
    )
    tolerance = max(VARIANCE_FLOOR_CENTI, abs(delta_centi) // 4)
    data["variance_flag"] = (
        None if variance_centi is None else abs(variance_centi) > tolerance
    )
    if result_ta is None:
        data["target_met"] = None
    elif target_ta is not None:
        # Within the variance tolerance of the target counts as
        # met: lab TA repeats to about 0.1 g/L, so demanding the
        # exact centigram would flag every honest adjustment.
        data["target_met"] = (
            int(result_ta) >= int(target_ta) - tolerance
            if delta_centi > 0
            else int(result_ta) <= int(target_ta) + tolerance
        )
    elif achieved_centi is not None:
        data["target_met"] = (
            achieved_centi * delta_centi > 0
            and abs(achieved_centi - delta_centi) <= tolerance
        )
    else:
        data["target_met"] = None
    budget = data.pop("budget_cents")
    actual_cost = data.pop("actual_cost_cents")
    data["budget"] = None if budget is None else format_money(int(budget))
    data["actual_cost"] = (
        None if actual_cost is None else format_money(int(actual_cost))
    )
    data["variance"] = (
        format_money(int(actual_cost) - int(budget))
        if budget is not None and actual_cost is not None
        else None
    )
    data["cost_per_litre"] = (
        format_money(int(actual_cost) * 1000 // lot_volume_ml)
        if actual_cost is not None and lot_volume_ml
        else None
    )
    if data["status"] in ("planned", "approved") and data.get("due_on"):
        data["overdue"] = str(data["due_on"]) < date.today().isoformat()
    else:
        data["overdue"] = False
    return data


def _check_reading_anchor(reading: sqlite3.Row, lot: sqlite3.Row, role: str) -> None:
    if int(reading["lot_id"]) != int(lot["id"]):
        raise ValidationError(
            f"{role} reading {reading['code']} belongs to lot"
            f" {reading['lot_code']}, not {lot['code']}"
        )
    if reading["status"] == "void":
        raise TransitionError(
            f"{role} reading {reading['code']} is void; it cannot"
            " anchor acidity work"
        )


def add_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "acid-measured")
    context = require_choice(args.context, "context", CONTEXTS)
    method = require_choice(args.method, "method", METHODS)
    ta_centi = _scaled(args.ta_g_l, "ta-g-l", 100, TA_MAX_CENTI)
    if ta_centi is None:
        raise ValidationError("a reading needs --ta-g-l")
    if ta_centi <= 0:
        raise ValidationError("ta-g-l must be above zero")
    ph_centi = parse_scaled(
        args.ph, "ph", 100, minimum=PH_MIN_CENTI, maximum=PH_MAX_CENTI
    )
    malic_centi = _scaled(args.malic_g_l, "malic-g-l", 100, MALIC_MAX_CENTI)
    va_milli = _scaled(args.va_g_l, "va-g-l", 1000, VA_MAX_MILLI)
    rs_deci = _scaled(args.residual_sugar_g_l, "residual-sugar-g-l", 10, RS_MAX_DECI)
    if malic_centi is not None:
        equiv_centi = malic_centi * MALIC_EQUIV_PER_MILLE // 1000
        if equiv_centi > ta_centi + MALIC_TOLERANCE_CENTI:
            raise ValidationError(
                f"malic acid {format_scaled(malic_centi, 100)} g/L is"
                f" {format_scaled(equiv_centi, 100)} g/L as tartaric,"
                f" more than the measured TA"
                f" {format_scaled(ta_centi, 100)} g/L; the part cannot"
                " exceed the whole -- recheck the bench numbers"
            )
    measured_on = on_date(args)
    assessment = assess(str(lot["style"]), ta_centi, ph_centi)
    duplicate = store.one(
        "SELECT code FROM acidity_readings WHERE lot_id = ?"
        " AND measured_on = ? AND method = ? AND ta_centi_g_l = ?"
        " AND ph_centi = ? AND malic_centi_g_l IS ?"
        " AND va_milli_g_l IS ? AND rs_deci_g_l IS ?"
        " AND status = 'recorded'",
        (
            int(lot["id"]),
            measured_on.isoformat(),
            method,
            ta_centi,
            ph_centi,
            malic_centi,
            va_milli,
            rs_deci,
        ),
    )
    if duplicate is not None:
        raise ValidationError(
            f"reading {duplicate['code']} already records TA"
            f" {format_scaled(ta_centi, 100)} g/L at pH"
            f" {format_scaled(ph_centi, 100)} for lot {lot['code']}"
            f" by {method} on {measured_on.isoformat()};"
            " void it to correct it"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO acidity_readings (code, lot_id,"
                " measured_on, context, method, ta_centi_g_l,"
                " ph_centi, malic_centi_g_l, va_milli_g_l,"
                " rs_deci_g_l, assessment, instrument, notes,"
                " created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    measured_on.isoformat(),
                    context,
                    method,
                    ta_centi,
                    ph_centi,
                    malic_centi,
                    va_milli,
                    rs_deci,
                    assessment,
                    optional_text(args.instrument, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"acidity reading {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "reading.add",
            "acidity_readings",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            context=context,
            method=method,
            ta_g_l=format_scaled(ta_centi, 100),
            ph=format_scaled(ph_centi, 100),
            va_g_l=(None if va_milli is None else format_scaled(va_milli, 1000)),
            assessment=assessment,
        )
    return {
        "reading": reading_view(get_reading(store, code)),
        "state": acid_state(store, int(lot["id"]))["state"],
    }


def void_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_reading(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"acidity reading {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE acidity_readings SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "reading.void",
            "acidity_readings",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {
        "reading": reading_view(get_reading(store, args.code)),
        "state": acid_state(store, int(row["lot_id"]))["state"],
    }


def list_readings(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _READING_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.lot:
        sql += " AND r.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.context:
        sql += " AND r.context = ?"
        params.append(require_choice(args.context, "context", CONTEXTS))
    if args.method:
        sql += " AND r.method = ?"
        params.append(require_choice(args.method, "method", METHODS))
    if args.assessment:
        sql += " AND r.assessment = ?"
        params.append(require_choice(args.assessment, "assessment", ASSESSMENTS))
    if not args.include_void:
        sql += " AND r.status = 'recorded'"
    rows = store.all(sql + " ORDER BY r.measured_on DESC, r.id DESC", tuple(params))
    return {"readings": [reading_view(row) for row in rows]}


def plan_adjustment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "acid-adjusted")
    agent = require_choice(args.agent, "agent", AGENTS)
    direction = agent_direction(agent)
    volume_ml = int(lot["volume_ml"])
    if volume_ml <= 0:
        raise ValidationError(
            f"lot {lot['code']} holds no wine; there is nothing to adjust"
        )
    baseline: sqlite3.Row | None = None
    if args.reading:
        baseline = get_reading(store, args.reading)
        _check_reading_anchor(baseline, lot, "baseline")
    else:
        baseline = _latest_reading(store, int(lot["id"]))
    magnitude = _scaled(args.delta_ta_g_l, "delta-ta-g-l", 100, TA_MAX_CENTI)
    target_ta = _scaled(args.target_ta_g_l, "target-ta-g-l", 100, TA_MAX_CENTI)
    if (magnitude is None) == (target_ta is None):
        raise ValidationError("state exactly one of --delta-ta-g-l or --target-ta-g-l")
    if target_ta is not None:
        if baseline is None:
            raise ValidationError(
                "a target TA needs a baseline reading to measure"
                " the delta from; record one or state"
                " --delta-ta-g-l instead"
            )
        signed = target_ta - int(baseline["ta_centi_g_l"])
        if signed == 0:
            raise ValidationError(
                f"lot {lot['code']} already measures TA"
                f" {format_scaled(target_ta, 100)} g/L; there is"
                " no adjustment to make"
            )
        if (signed > 0) != (direction == "acidify"):
            raise ValidationError(
                f"moving TA from"
                f" {format_scaled(int(baseline['ta_centi_g_l']), 100)}"
                f" to {format_scaled(target_ta, 100)} g/L is a"
                f" {'acidify' if signed > 0 else 'deacidify'} move;"
                f" {agent} does the opposite"
            )
        magnitude = abs(signed)
    if magnitude is None:  # pragma: no cover - one target was stated
        raise ValidationError("state a delta for the adjustment")
    if magnitude <= 0:
        raise ValidationError("delta-ta-g-l must be above zero")
    cap = AGENT_CAP_CENTI[agent]
    if magnitude > cap:
        raise ValidationError(
            f"a single {agent} addition may move TA at most"
            f" {format_scaled(cap, 100)} g/L; split the adjustment"
            " or choose another agent"
        )
    delta_centi = magnitude if direction == "acidify" else -magnitude
    planned_on = on_date(args)
    bench_on: date | None = None
    bench_ta: int | None = None
    if (args.bench_trial_on is None) != (args.bench_trial_ta_g_l is None):
        raise ValidationError(
            "a bench trial needs both --bench-trial-on and" " --bench-trial-ta-g-l"
        )
    if args.bench_trial_on is not None:
        bench_on = parse_date(args.bench_trial_on, "bench-trial-on")
        bench_ta = _scaled(
            args.bench_trial_ta_g_l, "bench-trial-ta-g-l", 100, TA_MAX_CENTI
        )
        if bench_on > planned_on:
            raise ValidationError("the bench trial must predate the plan it justifies")
        if baseline is not None and bench_ta is not None:
            moved = bench_ta - int(baseline["ta_centi_g_l"])
            if moved * delta_centi <= 0:
                raise ValidationError(
                    f"bench trial TA {format_scaled(bench_ta, 100)} g/L"
                    f" did not move {direction} from the baseline"
                    f" {format_scaled(int(baseline['ta_centi_g_l']), 100)}"
                    " g/L; it does not justify this adjustment"
                )
    if magnitude > LARGE_DELTA_CENTI and bench_on is None:
        raise ValidationError(
            f"an adjustment of {format_scaled(magnitude, 100)} g/L"
            " needs a bench trial first (--bench-trial-on and"
            " --bench-trial-ta-g-l); acid is easy to add and"
            " impossible to take back"
        )
    override = optional_text(args.override_reason, max_len=500)
    if baseline is not None and not override:
        projected = int(baseline["ta_centi_g_l"]) + delta_centi
        if not PROJECTED_TA_MIN_CENTI <= projected <= PROJECTED_TA_MAX_CENTI:
            raise ValidationError(
                f"the adjustment projects TA to"
                f" {format_scaled(projected, 100)} g/L, outside the"
                f" {format_scaled(PROJECTED_TA_MIN_CENTI, 100)}-"
                f"{format_scaled(PROJECTED_TA_MAX_CENTI, 100)} g/L"
                " window; record --override-reason if it is"
                " intended anyway"
            )
        baseline_ph = int(baseline["ph_centi"])
        if direction == "acidify" and baseline_ph < ACIDIFY_PH_FLOOR_CENTI:
            raise ValidationError(
                f"lot {lot['code']} already measures pH"
                f" {format_scaled(baseline_ph, 100)}; acidifying"
                " further needs --override-reason"
            )
        if direction == "deacidify" and baseline_ph > DEACIDIFY_PH_CEILING_CENTI:
            raise ValidationError(
                f"lot {lot['code']} already measures pH"
                f" {format_scaled(baseline_ph, 100)}; deacidifying"
                " further needs --override-reason"
            )
        baseline_va = baseline["va_milli_g_l"]
        if (
            baseline_va is not None
            and int(baseline_va) >= VA_CEILING_MILLI[str(lot["style"])]
        ):
            raise ValidationError(
                f"lot {lot['code']} is blend-blocked at VA"
                f" {format_scaled(int(baseline_va), 1000)} g/L;"
                " acid work cannot fix volatile acidity -- record"
                " --override-reason if it is intended anyway"
            )
    product_centi = dose_centi_g(agent, magnitude, volume_ml)
    due_on = parse_date(args.due, "due") if args.due else None
    if due_on is not None and due_on < planned_on:
        raise ValidationError("due date must not be before the planned date")
    budget = _money(args.budget, "budget")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO acidity_adjustments (code, lot_id,"
                " baseline_reading_id, agent, direction, planned_on,"
                " due_on, delta_centi_g_l, target_ta_centi_g_l,"
                " planned_product_centi_g, bench_trial_on,"
                " bench_trial_ta_centi_g_l, planned_by, budget_cents,"
                " override_reason, contractor, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    None if baseline is None else int(baseline["id"]),
                    agent,
                    direction,
                    planned_on.isoformat(),
                    due_on.isoformat() if due_on else None,
                    delta_centi,
                    target_ta,
                    product_centi,
                    bench_on.isoformat() if bench_on else None,
                    bench_ta,
                    require_text(args.actor, "actor (--actor)"),
                    budget,
                    override,
                    optional_text(args.contractor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"acidity adjustment {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "adjustment.plan",
            "acidity_adjustments",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            agent=agent,
            direction=direction,
            delta_ta_g_l=format_scaled(delta_centi, 100),
            planned_product_g=format_scaled(product_centi, 100),
            bench_trial=bench_on.isoformat() if bench_on else None,
            override_reason=override or None,
        )
    return {"adjustment": adjustment_view(get_adjustment(store, code))}


def approve_adjustment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_adjustment(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"adjustment {row['code']} is {row['status']}, not planned"
        )
    approver = require_text(args.actor, "actor (--actor)")
    if (
        abs(int(row["delta_centi_g_l"])) > LARGE_DELTA_CENTI
        and approver == row["planned_by"]
    ):
        raise TransitionError(
            f"adjustment {row['code']} moves TA"
            f" {format_scaled(int(row['delta_centi_g_l']), 100)} g/L;"
            " a large adjustment must be approved by someone other"
            f" than its planner ({row['planned_by']})"
        )
    approved_on = on_date(args)
    if approved_on < parse_date(str(row["planned_on"])):
        raise ValidationError("approval must not predate planning")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE acidity_adjustments SET status = 'approved',"
            " approved_on = ?, approved_by = ?, approval_note = ?"
            " WHERE id = ?",
            (
                approved_on.isoformat(),
                approver,
                optional_text(args.note, max_len=500),
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "adjustment.approve",
            "acidity_adjustments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            agent=row["agent"],
            approved_by=approver,
        )
    return {"adjustment": adjustment_view(get_adjustment(store, args.code))}


def complete_adjustment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_adjustment(store, args.code)
    if row["status"] != "approved":
        raise TransitionError(
            f"adjustment {row['code']} is {row['status']}, not approved;"
            " approve it before completing it"
        )
    lot = get_lot(store, str(row["lot_code"]))
    _require_open_lot(lot, "acid-adjusted")
    done_on = on_date(args)
    if done_on < parse_date(str(row["approved_on"])):
        raise ValidationError("completion must not predate approval")
    result_id: int | None = None
    if args.result_reading:
        result = get_reading(store, args.result_reading)
        _check_reading_anchor(result, lot, "result")
        if str(result["measured_on"]) < str(row["planned_on"]):
            raise ValidationError(
                f"result reading {result['code']} was measured"
                f" {result['measured_on']}, before the adjustment"
                f" was planned on {row['planned_on']}; it cannot"
                " verify it"
            )
        if row["baseline_reading_id"] is not None and int(result["id"]) == int(
            row["baseline_reading_id"]
        ):
            raise ValidationError(
                "the baseline reading cannot also verify the adjustment"
            )
        result_id = int(result["id"])
    if args.actual_product_g is not None:
        actual_product = parse_scaled(
            args.actual_product_g, "actual-product-g", 100, minimum=1
        )
    else:
        actual_product = int(row["planned_product_centi_g"])
    actual_cost = _money(args.actual_cost, "actual-cost")
    if actual_cost is None:
        actual_cost = row["budget_cents"]
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE acidity_adjustments SET status = 'done',"
            " done_on = ?, actual_product_centi_g = ?,"
            " actual_cost_cents = ?, result_reading_id = ?"
            " WHERE id = ?",
            (
                done_on.isoformat(),
                actual_product,
                actual_cost,
                result_id,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "adjustment.done",
            "acidity_adjustments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            agent=row["agent"],
            actual_product_g=format_scaled(actual_product, 100),
            actual_cost_cents=actual_cost,
            result_reading=args.result_reading,
        )
    return {
        "adjustment": adjustment_view(get_adjustment(store, args.code)),
        "state": acid_state(store, int(row["lot_id"]))["state"],
    }


def cancel_adjustment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_adjustment(store, args.code)
    if row["status"] not in ("planned", "approved"):
        raise TransitionError(
            f"adjustment {row['code']} is {row['status']}; only a"
            " planned or approved adjustment can be cancelled"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE acidity_adjustments SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "adjustment.cancel",
            "acidity_adjustments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"adjustment": adjustment_view(get_adjustment(store, args.code))}


def list_adjustments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _ADJUSTMENT_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.lot:
        sql += " AND a.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.agent:
        sql += " AND a.agent = ?"
        params.append(require_choice(args.agent, "agent", AGENTS))
    if args.direction:
        sql += " AND a.direction = ?"
        params.append(require_choice(args.direction, "direction", DIRECTIONS))
    if args.status:
        sql += " AND a.status = ?"
        params.append(require_choice(args.status, "status", ADJUSTMENT_STATUSES))
    rows = store.all(sql + " ORDER BY a.planned_on DESC, a.id DESC", tuple(params))
    return {"adjustments": [adjustment_view(row) for row in rows]}


def list_agents(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "agents": [
            {
                "agent": agent,
                "direction": agent_direction(agent),
                "effectiveness": format_scaled(EFFECTIVENESS_PER_MILLE[agent], 1000),
                "max_single_delta_ta_g_l": format_scaled(AGENT_CAP_CENTI[agent], 100),
                "bench_trial_above_g_l": format_scaled(LARGE_DELTA_CENTI, 100),
            }
            for agent in AGENTS
        ]
    }


def _lot_spend(store: Store, lot_id: int) -> tuple[int, int]:
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM acidity_adjustments WHERE lot_id = ? AND status = 'done'",
        (lot_id,),
    )
    planned = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0) FROM acidity_adjustments"
        " WHERE lot_id = ? AND status IN ('planned', 'approved')",
        (lot_id,),
    )
    return int(spend or 0), int(planned or 0)


def show_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    state = acid_state(store, int(lot["id"]))
    readings = [
        reading_view(row)
        for row in store.all(
            _READING_SELECT + " WHERE r.lot_id = ? AND r.status = 'recorded'"
            " ORDER BY r.measured_on DESC, r.id DESC",
            (int(lot["id"]),),
        )
    ]
    adjustments = [
        adjustment_view(row)
        for row in store.all(
            _ADJUSTMENT_SELECT
            + " WHERE a.lot_id = ? ORDER BY a.planned_on DESC, a.id DESC",
            (int(lot["id"]),),
        )
    ]
    spend, planned_budget = _lot_spend(store, int(lot["id"]))
    volume_ml = int(lot["volume_ml"])
    latest = state["latest_reading"]
    return {
        "lot": {
            "code": lot["code"],
            "name": lot["name"],
            "vintage": int(lot["vintage"]),
            "style": lot["style"],
            "status": lot["status"],
            "volume_l": litres(volume_ml),
            "vessel_code": lot["vessel_code"],
            "variety_name": lot["variety_name"],
        },
        "state": state["state"],
        "blend_blocked": bool(latest and latest["blend_blocked"]),
        "ph_risk": None if latest is None else latest["ph_risk"],
        "latest_reading": latest,
        "latest_adjustment": state["latest_adjustment"],
        "trend_ta_g_l": state["trend_ta_g_l"],
        "trend_ph": state["trend_ph"],
        "ta_band_g_l": [
            format_scaled(TA_BAND_CENTI[str(lot["style"])][0], 100),
            format_scaled(TA_BAND_CENTI[str(lot["style"])][1], 100),
        ],
        "ph_band": [
            format_scaled(PH_BAND_CENTI[str(lot["style"])][0], 100),
            format_scaled(PH_BAND_CENTI[str(lot["style"])][1], 100),
        ],
        "readings": readings,
        "readings_recorded": len(readings),
        "adjustments": adjustments,
        "adjustments_planned": sum(
            1 for item in adjustments if item["status"] == "planned"
        ),
        "adjustments_approved": sum(
            1 for item in adjustments if item["status"] == "approved"
        ),
        "adjustments_done": sum(1 for item in adjustments if item["status"] == "done"),
        "adjustments_cancelled": sum(
            1 for item in adjustments if item["status"] == "cancelled"
        ),
        "variance_flagged": sum(1 for item in adjustments if item["variance_flag"]),
        "spend": format_money(spend),
        "planned_budget": format_money(planned_budget),
        "cost_per_litre": (
            format_money(spend * 1000 // volume_ml) if volume_ml else None
        ),
    }


def _lot_summary(store: Store, lot: sqlite3.Row) -> dict[str, Any]:
    state = acid_state(store, int(lot["id"]))
    latest = state["latest_reading"]
    return {
        "lot_code": lot["code"],
        "name": lot["name"],
        "vintage": int(lot["vintage"]),
        "style": lot["style"],
        "status": lot["status"],
        "volume_l": litres(int(lot["volume_ml"])),
        "state": state["state"],
        "latest_reading_code": None if latest is None else latest["code"],
        "latest_ta_g_l": None if latest is None else latest["ta_g_l"],
        "latest_ph": None if latest is None else latest["ph"],
        "latest_va_g_l": None if latest is None else latest["va_g_l"],
        "va_status": None if latest is None else latest["va_status"],
        "blend_blocked": bool(latest and latest["blend_blocked"]),
        "ph_risk": None if latest is None else latest["ph_risk"],
        "ta_delta_to_band_g_l": (
            None if latest is None else latest["ta_delta_to_band_g_l"]
        ),
        "latest_measured_on": (None if latest is None else latest["measured_on"]),
        "trend_ta_g_l": state["trend_ta_g_l"],
        "trend_ph": state["trend_ph"],
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    lots = store.all(
        "SELECT * FROM wine_lots"
        " WHERE status IN ('must', 'fermenting', 'ageing', 'ready')"
        " ORDER BY code"
    )
    summaries = [_lot_summary(store, lot) for lot in lots]
    by_state = {state: 0 for state in ACID_STATES}
    volume_by_state = {state: 0 for state in ACID_STATES}
    for lot, summary in zip(lots, summaries, strict=True):
        state = str(summary["state"])
        by_state[state] += 1
        volume_by_state[state] += int(lot["volume_ml"])
    pending = [
        adjustment_view(row)
        for row in store.all(
            _ADJUSTMENT_SELECT + " WHERE a.status IN ('planned', 'approved')"
            " ORDER BY a.due_on IS NULL, a.due_on, a.id"
        )
    ]
    overdue = [
        item
        for item in pending
        if item["due_on"] and str(item["due_on"]) < as_of.isoformat()
    ]
    due_soon = [
        item
        for item in pending
        if item["due_on"]
        and as_of.isoformat()
        <= str(item["due_on"])
        <= (as_of + timedelta(days=7)).isoformat()
    ]
    measured = [
        summary for summary in summaries if summary["latest_ta_g_l"] is not None
    ]

    def _average(field: str, scale: int) -> str | None:
        values = [
            parse_scaled(str(item[field]), field, scale)
            for item in measured
            if item[field] is not None
        ]
        if not values:
            return None
        return format_scaled(round(sum(values) / len(values)), scale)

    done = [
        adjustment_view(row)
        for row in store.all(
            _ADJUSTMENT_SELECT + " WHERE a.status = 'done'"
            " ORDER BY a.done_on DESC, a.id DESC"
        )
    ]
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM acidity_adjustments WHERE status = 'done'"
    )
    planned_budget = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0) FROM acidity_adjustments"
        " WHERE status IN ('planned', 'approved')"
    )
    readings_recorded = store.scalar(
        "SELECT COUNT(*) FROM acidity_readings WHERE status = 'recorded'"
    )
    return {
        "as_of": as_of.isoformat(),
        "lots_considered": len(summaries),
        "lots_by_state": by_state,
        "volume_l_by_state": {
            state: litres(volume_by_state[state]) for state in ACID_STATES
        },
        "outside_band_lots": [
            item
            for item in summaries
            if item["state"] in ("flat", "sharp", "conflicting")
        ],
        "flat_lots": [item for item in summaries if item["state"] == "flat"],
        "sharp_lots": [item for item in summaries if item["state"] == "sharp"],
        "conflicting_lots": [
            item for item in summaries if item["state"] == "conflicting"
        ],
        "adjusted_unverified_lots": [
            item for item in summaries if item["state"] == "adjusted_unverified"
        ],
        "unmeasured_lots": [
            item for item in summaries if item["state"] == "unmeasured"
        ],
        "va_watchlist": [
            item
            for item in summaries
            if item["va_status"] in ("watch", "elevated", "over_limit")
        ],
        "blend_blocked_lots": [item for item in summaries if item["blend_blocked"]],
        "ph_unstable_lots": [
            item for item in summaries if item["ph_risk"] == "unstable"
        ],
        "pending_adjustments": pending,
        "overdue_adjustments": overdue,
        "due_within_7_days": due_soon,
        "adjustment_history": done,
        "variance_flagged_adjustments": [
            item for item in done if item["variance_flag"]
        ],
        "readings_recorded": int(readings_recorded or 0),
        "average_latest_ta_g_l": _average("latest_ta_g_l", 100),
        "average_latest_ph": _average("latest_ph", 100),
        "average_latest_va_g_l": _average("latest_va_g_l", 1000),
        "adjustments_done": len(done),
        "spend": format_money(int(spend or 0)),
        "planned_budget": format_money(int(planned_budget or 0)),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "acidity", help="wine acid readings and adjustments"
    ).add_subparsers(dest="acidity_command", required=True)
    reading = top.add_parser("reading", help="acid lab readings").add_subparsers(
        dest="reading_command", required=True
    )
    p = reading.add_parser("add", help="record an acid lab reading")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--context", required=True, choices=CONTEXTS)
    p.add_argument("--method", required=True, choices=METHODS)
    p.add_argument("--ta-g-l", required=True, help="titratable acidity, g/L")
    p.add_argument("--ph", required=True, help="sample pH")
    p.add_argument("--malic-g-l", help="malic acid, g/L")
    p.add_argument("--va-g-l", help="volatile acidity, g/L as acetic")
    p.add_argument("--residual-sugar-g-l", help="residual sugar, g/L")
    p.add_argument("--instrument")
    p.add_argument("--on", help="measured YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_reading)
    p = reading.add_parser("void", help="void a mistaken reading")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_reading)
    p = reading.add_parser("list", help="list acid readings")
    p.add_argument("--lot")
    p.add_argument("--context", choices=CONTEXTS)
    p.add_argument("--method", choices=METHODS)
    p.add_argument("--assessment", choices=ASSESSMENTS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_readings)
    adjustment = top.add_parser("adjustment", help="acid adjustments").add_subparsers(
        dest="adjustment_command", required=True
    )
    p = adjustment.add_parser("plan", help="plan an acid adjustment")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--agent", required=True, choices=AGENTS)
    p.add_argument("--delta-ta-g-l", help="TA movement wanted, g/L (magnitude)")
    p.add_argument(
        "--target-ta-g-l",
        help="target TA, g/L (needs a baseline reading)",
    )
    p.add_argument("--reading", help="baseline reading; latest by default")
    p.add_argument("--bench-trial-on", help="bench trial YYYY-MM-DD")
    p.add_argument("--bench-trial-ta-g-l", help="bench trial measured TA, g/L")
    p.add_argument(
        "--override-reason",
        help="why an out-of-window or blocked adjustment is intended",
    )
    p.add_argument("--budget", help="USD")
    p.add_argument("--due", help="due YYYY-MM-DD")
    p.add_argument("--contractor")
    p.add_argument("--on", help="planned YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_adjustment)
    p = adjustment.add_parser("approve", help="approve a planned adjustment")
    p.add_argument("code")
    p.add_argument("--note")
    p.add_argument("--on", help="approved YYYY-MM-DD")
    p.set_defaults(handler=approve_adjustment)
    p = adjustment.add_parser("done", help="complete an approved adjustment")
    p.add_argument("code")
    p.add_argument("--result-reading", help="verifying re-reading")
    p.add_argument(
        "--actual-product-g",
        help="agent actually used, g; defaults to the planned dose",
    )
    p.add_argument("--actual-cost", help="USD; defaults to budget")
    p.add_argument("--on", help="completed YYYY-MM-DD")
    p.set_defaults(handler=complete_adjustment)
    p = adjustment.add_parser("cancel", help="cancel a planned adjustment")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_adjustment)
    p = adjustment.add_parser("list", help="list adjustments")
    p.add_argument("--lot")
    p.add_argument("--agent", choices=AGENTS)
    p.add_argument("--direction", choices=DIRECTIONS)
    p.add_argument("--status", choices=ADJUSTMENT_STATUSES)
    p.set_defaults(handler=list_adjustments)
    p = top.add_parser("agents", help="agents, effectiveness and caps")
    p.set_defaults(handler=list_agents)
    p = top.add_parser("lot", help="one lot's acid state and history")
    p.add_argument("--lot", required=True)
    p.set_defaults(handler=show_lot)
    p = top.add_parser("report", help="acidity across cellar lots")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
