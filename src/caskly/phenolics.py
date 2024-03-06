"""Phenolics and colour management: readings, bands, fining treatments.

Colour is judged here the way the cellar judges it: not by one
absorbance but by the three-wavelength picture together against
the band the wine's style is supposed to sit in. A420 carries the
yellow/brown component, A520 the red anthocyanin component and
A620 the blue/violet component; colour intensity (their sum)
says how much colour there is and hue (A420/A520) says which way
it is ageing -- young reds sit near 0.5, and as anthocyanins
polymerise and oxidise the ratio climbs toward and past 1.0.
The same intensity that is balanced in a rose is invisible in a
red and alarming in a white, so every reading derives its
assessment from the style band, a tannin verdict where tannin
matters, and browning/oxidation flags, instead of leaving three
disconnected absorbances on a whiteboard.

* Readings are point measurements on a lot at a stated stage --
  crush, fermenting, pressing, ageing, pre-blend, pre-bottling --
  by a stated method (spectrophotometry, HPLC, Folin-Ciocalteu,
  MCP tannin assay, or other). The three absorbances are
  required, each 0.000-3.000 (stored as milli-absorbance
  integers; past 3.0 a bench spectrophotometer is reading stray
  light, not wine, so the sample wants diluting, not recording).
  Anthocyanins (mg/L), total phenolics (mg/L gallic acid
  equivalents by Folin-Ciocalteu -- the house convention here,
  not the dimensionless Folin index, so the number can be
  compared against tannin mass), tannin (g/L) and polymeric
  pigment (percent of colour that is SO2-resistant) are recorded
  when the lab ran them. Sanity bounds refuse bench errors, and
  so do internal contradictions: tannin mass cannot exceed total
  phenolics, and a wine cannot carry serious anthocyanins while
  absorbing nothing at 520 nm. Colour intensity is the sum of
  the three absorbances; hue is A420/A520 and is honestly
  ``None`` when A520 is zero (a water-white wine has no hue,
  not an infinite one). Style intensity bands (house bands for
  undiluted 10 mm readings, capped by the 3.0 absorbance bound)
  give the assessment: ``pale`` below band, ``balanced`` in
  band, ``deep`` above. Tannin is judged ``soft``/``balanced``/
  ``harsh`` for reds (and fortified wines, the other styles
  where tannin structure is the point); for other styles the
  verdict is ``not_applicable`` rather than a false precision.
  Browning is flagged when hue passes the style ceiling while
  A420 is material; oxidation is suspected when a browning wine
  has also lost its anthocyanins -- hue alone can be age, but
  hue plus vanished pigment is air. An exact duplicate reading
  is refused; a mistaken reading is voided with a reason and the
  lot's state re-derives from the previous reading.
* Treatments fine or adjust phenolics with one of eight agents,
  each with the purposes it can actually serve: PVPP and casein
  strip browning, gelatin and egg white (albumin) pull harsh
  tannin, isinglass clarifies, activated carbon strips colour
  and aroma alike, oenological tannin adds structure back (the
  opposite direction), and gum arabic stabilises colour and
  mouthfeel without removing anything. Doses are stated in
  g/hL -- the unit fining suppliers print -- and the total grams
  for the lot's current volume are computed and rounded up to
  the centigram so rounding never underdoses. Each agent has a
  maximum single-dose cap; past the cap needs a recorded
  override, and past twice the cap is refused outright. The
  gates have teeth because fining is one-way: activated carbon
  always needs an override (it cannot tell a fault from the
  wine), tannin addition to a white or sparkling wine needs an
  override, gelatin on a red needs a bench trial or an override
  (it strips colour with the tannin), stripping colour from an
  already pale lot or adding tannin to an already harsh one
  needs an override, and the allergen agents (egg white,
  casein) cannot be planned without the fining-residue
  declaration flag -- milk and egg finings carry labelling
  consequences that must be decided before, not after, dosing.
  A large dose (over half the agent's cap) needs a bench trial
  first -- a dated trial whose measured colour intensity or
  tannin actually moved in the intended direction from the
  baseline -- and approval by someone other than its planner.
  The lifecycle is planned -> approved -> done, with
  cancellation from planned or approved. Completion may cite
  the verifying re-reading, which must belong to the lot and
  postdate the plan; the achieved colour-intensity and tannin
  deltas against the baseline are derived, never asserted, and
  a variance flag marks a treatment that moved the wrong way
  (or, for a strip, barely moved at all) -- under-fining,
  incomplete mixing and a settled sample all show up here.
* A lot's phenolic state is derived, never stored: the latest
  recorded reading's assessment, ``treated_unverified`` when a
  finished treatment postdates that reading (dosed is not the
  same as proven -- fining needs settling and racking before a
  reading means anything), or ``unmeasured``. Bottled and
  archived lots can neither be measured nor treated here: once
  the wine is in glass its colour story belongs to bottling QC.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.cellar import get_lot
from caskly.common import entity_auditor, litres, on_date, resolve_ref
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
    require_choice,
    require_code,
    require_text,
)

CONTEXTS = (
    "crush",
    "fermenting",
    "pressing",
    "ageing",
    "pre_blend",
    "pre_bottling",
    "other",
)
METHODS = ("spectrophotometry", "hplc", "folin_ciocalteu", "mcp_tannin", "other")
ASSESSMENTS = ("pale", "balanced", "deep")
READING_STATUSES = ("recorded", "void")
TANNIN_VERDICTS = ("soft", "balanced", "harsh", "not_applicable")
PURPOSES = (
    "colour_reduction",
    "browning_removal",
    "tannin_softening",
    "tannin_addition",
    "colour_stabilisation",
    "mouthfeel",
    "clarification",
)
# Agent -> (direction, purposes it can serve, allergen note or "").
# Direction is what the agent does to phenolics: strip them out,
# add tannin back, or stabilise what is there.
AGENT_INFO: dict[str, tuple[str, tuple[str, ...], str]] = {
    "pvpp": (
        "reduce",
        ("browning_removal", "colour_reduction", "tannin_softening"),
        "",
    ),
    "gelatin": (
        "reduce",
        ("tannin_softening", "colour_reduction", "clarification"),
        "",
    ),
    "egg_white": (
        "reduce",
        ("tannin_softening", "clarification"),
        "egg (albumin) fining: allergen labelling / fining-residue"
        " declaration required",
    ),
    "casein": (
        "reduce",
        ("browning_removal", "colour_reduction", "clarification"),
        "milk (casein) fining: allergen labelling / fining-residue"
        " declaration required",
    ),
    "activated_carbon": (
        "reduce",
        ("colour_reduction", "browning_removal"),
        "",
    ),
    "isinglass": ("reduce", ("clarification", "tannin_softening"), ""),
    "oenological_tannin": (
        "add",
        ("tannin_addition", "colour_stabilisation", "mouthfeel"),
        "",
    ),
    "gum_arabic": ("stabilise", ("mouthfeel", "colour_stabilisation"), ""),
}
AGENTS = tuple(AGENT_INFO)
DIRECTIONS = ("reduce", "add", "stabilise")
TREATMENT_STATUSES = ("planned", "approved", "done", "cancelled")
PHENOLIC_STATES = ASSESSMENTS + ("treated_unverified", "unmeasured")
CLOSED_LOT_STATUSES = ("bottled", "archived")
REPORT_LOT_STATUSES = ("must", "fermenting", "ageing", "ready")
ALLERGEN_AGENTS = ("egg_white", "casein")

# Style colour-intensity bands in milli-absorbance (sum of the
# three wavelengths, undiluted 10 mm cell). A red under 3.0 is
# pale for its style; a white over 0.6 is carrying colour it
# should not have.
INTENSITY_BAND_MILLI = {
    "red": (3000, 7000),
    "rose": (500, 2000),
    "white": (100, 600),
    "sparkling": (50, 400),
    "fortified": (2000, 6000),
    "dessert": (300, 2500),
}
# Hue (A420/A520) ceilings in milli-ratio: past these the wine
# reads brown for its style. Whites and sparkling wines carry
# little A520, so their hue runs naturally high and the ceiling
# is set where browning is unmistakable, not merely present.
HUE_CEILING_MILLI = {
    "red": 850,
    "rose": 1050,
    "white": 2000,
    "sparkling": 2000,
    "fortified": 1200,
    "dessert": 1500,
}
# Browning also needs material A420: a near-water wine with a
# noisy ratio is pale, not brown.
BROWNING_MIN_A420_MILLI = 150
# Anthocyanins (mg/L) below these, in a browning wine, mean the
# pigment itself has gone -- the oxidation-suspect combination.
ANTHOCYANIN_LOW_MG_L = {
    "red": 150,
    "rose": 30,
    "white": 5,
    "sparkling": 5,
    "fortified": 100,
    "dessert": 50,
}
# Tannin bands in centi-g/L for the styles where tannin verdicts
# apply. Past 3.5 g/L a red is harsh however ripe the fruit was.
TANNIN_BAND_CENTI = {
    "red": (150, 350),
    "fortified": (100, 300),
}
# Reading bounds. Absorbance past 3.000 is stray light, not wine;
# anthocyanins past 2000 mg/L, total phenolics past 6000 mg/L
# GAE, tannin past 10 g/L or polymeric pigment past 100% is a
# bench error.
ABSORBANCE_MAX_MILLI = 3000
ANTHOCYANIN_MAX_MG_L = 2000
PHENOLICS_MAX_MG_L = 6000
TANNIN_MAX_CENTI = 1000
POLYMERIC_MAX_DECI_PCT = 1000
# Serious anthocyanins with essentially no A520 cannot both be
# true: the pigment is what absorbs at 520 nm.
ANTHOCYANIN_SERIOUS_MG_L = 50
A520_FLOOR_MILLI = 10
# Tannin mass may exceed Folin total phenolics only by assay
# noise; the part cannot exceed the whole by more than this.
PHENOLICS_TOLERANCE_MG_L = 100
# Maximum single dose per agent, centi-g/hL (fining suppliers'
# printed ranges, house-capped). Isinglass is dosed in single
# grams per hectolitre; gum arabic is a colloid, dosed heavy.
AGENT_CAP_CENTI_G_PER_HL = {
    "pvpp": 8000,
    "gelatin": 2500,
    "egg_white": 2000,
    "casein": 6000,
    "activated_carbon": 10000,
    "isinglass": 1000,
    "oenological_tannin": 5000,
    "gum_arabic": 15000,
}
# A dose over half the cap is large: bench trial first, and a
# second pair of eyes at approval. Past twice the cap no
# override saves the plan.
LARGE_DOSE_FRACTION_DENOMINATOR = 2
ABSOLUTE_CAP_MULTIPLE = 2
# A reducing treatment whose verifying intensity fell by less
# than this share of baseline (per cent) barely moved: flagged.
VARIANCE_MIN_FALL_PCT = 2

_audit = entity_auditor("phenolics")


def agent_direction(agent: str) -> str:
    """Whether an agent strips, adds or stabilises phenolics."""
    return AGENT_INFO[agent][0]


def _position(value: int, band: tuple[int, int]) -> str:
    if value < band[0]:
        return "below"
    if value > band[1]:
        return "above"
    return "in_band"


def colour_intensity_milli(a420: int, a520: int, a620: int) -> int:
    """Colour intensity: the three absorbances summed."""
    return a420 + a520 + a620


def hue_milli(a420: int, a520: int) -> int | None:
    """Hue A420/A520 in milli-ratio, or None when A520 is zero."""
    if a520 == 0:
        return None
    return (a420 * 1000 + a520 // 2) // a520


def assess(style: str, intensity_milli: int) -> str:
    """Colour assessment against the style intensity band."""
    position = _position(intensity_milli, INTENSITY_BAND_MILLI[style])
    if position == "below":
        return "pale"
    if position == "above":
        return "deep"
    return "balanced"


def tannin_verdict(style: str, tannin_centi: int) -> str:
    """Tannin verdict where tannin structure is the point."""
    band = TANNIN_BAND_CENTI.get(style)
    if band is None:
        return "not_applicable"
    position = _position(tannin_centi, band)
    if position == "below":
        return "soft"
    if position == "above":
        return "harsh"
    return "balanced"


def browning(style: str, a420_milli: int, hue: int | None) -> bool:
    """Hue past the style ceiling with material A420."""
    return (
        hue is not None
        and hue > HUE_CEILING_MILLI[style]
        and a420_milli >= BROWNING_MIN_A420_MILLI
    )


def oxidation_suspect(
    style: str, is_browning: bool, anthocyanins_mg_l: int | None
) -> bool:
    """Browning plus vanished anthocyanins: air has been at it."""
    return (
        is_browning
        and anthocyanins_mg_l is not None
        and anthocyanins_mg_l < ANTHOCYANIN_LOW_MG_L[style]
    )


def is_large_dose(agent: str, dose_centi_g_per_hl: int) -> bool:
    """Over half the agent's cap: bench trial and second approver."""
    return (
        dose_centi_g_per_hl * LARGE_DOSE_FRACTION_DENOMINATOR
        > AGENT_CAP_CENTI_G_PER_HL[agent]
    )


def dose_centi_g(dose_centi_g_per_hl: int, volume_ml: int) -> int:
    """Total product in centigrams for a g/hL dose on a lot volume.

    ``grams = dose_g_per_hl * volume_l / 100``, rounded up to the
    centigram so rounding never underdoses.
    """
    # centigrams = (dose/100 g/hL) * (ml/1000 L) / 100 * 100
    #            = dose_centi * volume_ml / 100_000.
    return -(-dose_centi_g_per_hl * volume_ml // 100_000)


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
    " FROM phenolics_readings r JOIN wine_lots l ON l.id = r.lot_id"
    " LEFT JOIN vessels v ON v.id = l.vessel_id"
)
_TREATMENT_SELECT = (
    "SELECT t.*, l.code AS lot_code, l.status AS lot_status,"
    " l.style AS lot_style, l.volume_ml AS lot_volume_ml,"
    " b.code AS baseline_code,"
    " (b.a420_milli + b.a520_milli + b.a620_milli)"
    " AS baseline_intensity_milli,"
    " b.tannin_centi_g_l AS baseline_tannin_centi,"
    " b.assessment AS baseline_assessment,"
    " v.code AS result_code,"
    " (v.a420_milli + v.a520_milli + v.a620_milli)"
    " AS result_intensity_milli,"
    " v.tannin_centi_g_l AS result_tannin_centi"
    " FROM phenolics_treatments t JOIN wine_lots l ON l.id = t.lot_id"
    " LEFT JOIN phenolics_readings b ON b.id = t.baseline_reading_id"
    " LEFT JOIN phenolics_readings v ON v.id = t.result_reading_id"
)


def get_reading(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _READING_SELECT, ref, "phenolics reading", key="r.code")


def get_treatment(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store, _TREATMENT_SELECT, ref, "phenolics treatment", key="t.code"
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


def _latest_done_treatment(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        _TREATMENT_SELECT + " WHERE t.lot_id = ? AND t.status = 'done'"
        " ORDER BY t.done_on DESC, t.id DESC LIMIT 1",
        (lot_id,),
    )


def _intensity_of(row: sqlite3.Row) -> int:
    return colour_intensity_milli(
        int(row["a420_milli"]), int(row["a520_milli"]), int(row["a620_milli"])
    )


def phenolic_state(store: Store, lot_id: int) -> dict[str, Any]:
    """Derive a lot's phenolic state from readings and treatments."""
    latest = _latest_reading(store, lot_id)
    latest_done = _latest_done_treatment(store, lot_id)
    unverified = latest_done is not None and (
        latest is None
        or str(latest_done["done_on"]) > str(latest["measured_on"])
        or (
            str(latest_done["done_on"]) == str(latest["measured_on"])
            and latest_done["result_reading_id"] != latest["id"]
        )
    )
    if unverified:
        state = "treated_unverified"
    elif latest is not None:
        state = str(latest["assessment"])
    else:
        state = "unmeasured"
    trend_intensity: int | None = None
    trend_hue: int | None = None
    if latest is not None:
        previous = _previous_reading(store, lot_id, int(latest["id"]))
        if previous is not None:
            trend_intensity = _intensity_of(latest) - _intensity_of(previous)
            latest_hue = hue_milli(int(latest["a420_milli"]), int(latest["a520_milli"]))
            previous_hue = hue_milli(
                int(previous["a420_milli"]), int(previous["a520_milli"])
            )
            if latest_hue is not None and previous_hue is not None:
                trend_hue = latest_hue - previous_hue
    return {
        "state": state,
        "latest_reading": None if latest is None else reading_view(latest),
        "latest_treatment": (
            None if latest_done is None else treatment_view(latest_done)
        ),
        "trend_colour_intensity": (
            None if trend_intensity is None else format_scaled(trend_intensity, 1000)
        ),
        "trend_hue": None if trend_hue is None else format_scaled(trend_hue, 1000),
    }


def reading_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("lot_status", None)
    style = str(data.pop("lot_style"))
    a420 = int(data.pop("a420_milli"))
    a520 = int(data.pop("a520_milli"))
    a620 = int(data.pop("a620_milli"))
    anthocyanins = data.pop("anthocyanins_mg_l")
    phenolics_mg = data.pop("total_phenolics_mg_l")
    tannin_centi = data.pop("tannin_centi_g_l")
    polymeric_deci = data.pop("polymeric_pigment_deci_pct")
    intensity = colour_intensity_milli(a420, a520, a620)
    hue = hue_milli(a420, a520)
    band = INTENSITY_BAND_MILLI[style]
    is_browning = browning(style, a420, hue)
    data["a420"] = format_scaled(a420, 1000)
    data["a520"] = format_scaled(a520, 1000)
    data["a620"] = format_scaled(a620, 1000)
    data["colour_intensity"] = format_scaled(intensity, 1000)
    data["hue"] = None if hue is None else format_scaled(hue, 1000)
    data["intensity_band"] = [
        format_scaled(band[0], 1000),
        format_scaled(band[1], 1000),
    ]
    data["intensity_position"] = _position(intensity, band)
    # Signed intensity movement that would reach the nearest band
    # edge: positive means the wine needs colour, negative that
    # it carries too much, 0 already in band.
    if intensity < band[0]:
        gap = band[0] - intensity
    elif intensity > band[1]:
        gap = band[1] - intensity
    else:
        gap = 0
    data["intensity_delta_to_band"] = format_scaled(gap, 1000)
    # Component shares of the colour: red share collapsing while
    # yellow share climbs is ageing (or air) made visible.
    data["yellow_share_pct"] = round(a420 * 100 / intensity, 1) if intensity else None
    data["red_share_pct"] = round(a520 * 100 / intensity, 1) if intensity else None
    data["blue_share_pct"] = round(a620 * 100 / intensity, 1) if intensity else None
    data["anthocyanins_mg_l"] = None if anthocyanins is None else int(anthocyanins)
    data["total_phenolics_mg_l"] = None if phenolics_mg is None else int(phenolics_mg)
    data["tannin_g_l"] = (
        None if tannin_centi is None else format_scaled(int(tannin_centi), 100)
    )
    tannin_band = TANNIN_BAND_CENTI.get(style)
    data["tannin_band_g_l"] = (
        None
        if tannin_band is None
        else [
            format_scaled(tannin_band[0], 100),
            format_scaled(tannin_band[1], 100),
        ]
    )
    data["tannin_verdict"] = (
        None if tannin_centi is None else tannin_verdict(style, int(tannin_centi))
    )
    data["polymeric_pigment_pct"] = (
        None if polymeric_deci is None else format_scaled(int(polymeric_deci), 10)
    )
    # Colour that survives SO2 bleaching is polymeric and stable;
    # under a quarter the colour is still fragile monomeric red.
    data["colour_stability"] = (
        None
        if polymeric_deci is None
        else (
            "stable"
            if int(polymeric_deci) >= 400
            else "developing"
            if int(polymeric_deci) >= 250
            else "fragile"
        )
    )
    data["hue_ceiling"] = format_scaled(HUE_CEILING_MILLI[style], 1000)
    data["browning"] = is_browning
    data["oxidation_suspect"] = oxidation_suspect(
        style,
        is_browning,
        None if anthocyanins is None else int(anthocyanins),
    )
    return data


def treatment_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    lot_volume_ml = int(data.pop("lot_volume_ml"))
    data.pop("lot_status", None)
    style = str(data.pop("lot_style"))
    agent = str(data["agent"])
    dose_centi = int(data.pop("dose_centi_g_per_hl"))
    planned_product = int(data.pop("planned_product_centi_g"))
    actual_product = data.pop("actual_product_centi_g")
    bench_intensity = data.pop("bench_trial_intensity_milli")
    bench_tannin = data.pop("bench_trial_tannin_centi_g_l")
    baseline_intensity = data.pop("baseline_intensity_milli")
    baseline_tannin = data.pop("baseline_tannin_centi")
    baseline_assessment = data.pop("baseline_assessment")
    result_intensity = data.pop("result_intensity_milli")
    result_tannin = data.pop("result_tannin_centi")
    allergen_declared = int(data.pop("allergen_declared"))
    data["dose_g_per_hl"] = format_scaled(dose_centi, 100)
    data["agent_cap_g_per_hl"] = format_scaled(AGENT_CAP_CENTI_G_PER_HL[agent], 100)
    data["over_cap"] = dose_centi > AGENT_CAP_CENTI_G_PER_HL[agent]
    data["large_dose"] = is_large_dose(agent, dose_centi)
    data["bench_trial_required"] = data["large_dose"] or (
        agent == "gelatin" and style == "red"
    )
    data["bench_trial_colour_intensity"] = (
        None if bench_intensity is None else format_scaled(int(bench_intensity), 1000)
    )
    data["bench_trial_tannin_g_l"] = (
        None if bench_tannin is None else format_scaled(int(bench_tannin), 100)
    )
    data["planned_product_g"] = format_scaled(planned_product, 100)
    data["actual_product_g"] = (
        None if actual_product is None else format_scaled(int(actual_product), 100)
    )
    data["planned_dose_g_per_l"] = (
        format_scaled(planned_product * 1000 // lot_volume_ml, 100)
        if lot_volume_ml
        else None
    )
    allergen_note = AGENT_INFO[agent][2]
    data["allergen_note"] = allergen_note or None
    data["fining_residue_declaration_required"] = agent in ALLERGEN_AGENTS
    data["allergen_declared"] = bool(allergen_declared)
    data["baseline_colour_intensity"] = (
        None
        if baseline_intensity is None
        else format_scaled(int(baseline_intensity), 1000)
    )
    data["baseline_tannin_g_l"] = (
        None if baseline_tannin is None else format_scaled(int(baseline_tannin), 100)
    )
    data["baseline_assessment"] = baseline_assessment
    data["result_colour_intensity"] = (
        None if result_intensity is None else format_scaled(int(result_intensity), 1000)
    )
    data["result_tannin_g_l"] = (
        None if result_tannin is None else format_scaled(int(result_tannin), 100)
    )
    intensity_delta: int | None = None
    if baseline_intensity is not None and result_intensity is not None:
        intensity_delta = int(result_intensity) - int(baseline_intensity)
    data["colour_intensity_delta"] = (
        None if intensity_delta is None else format_scaled(intensity_delta, 1000)
    )
    data["colour_intensity_delta_pct"] = (
        round(intensity_delta * 100 / int(baseline_intensity), 1)
        if intensity_delta is not None and baseline_intensity
        else None
    )
    tannin_delta: int | None = None
    if baseline_tannin is not None and result_tannin is not None:
        tannin_delta = int(result_tannin) - int(baseline_tannin)
    data["tannin_delta_g_l"] = (
        None if tannin_delta is None else format_scaled(tannin_delta, 100)
    )
    direction = str(data["direction"])
    purpose = str(data["purpose"])
    direction_met: bool | None = None
    if purpose == "tannin_addition" and tannin_delta is not None:
        direction_met = tannin_delta > 0
    elif direction == "reduce" and intensity_delta is not None:
        direction_met = intensity_delta < 0
    elif direction == "add" and intensity_delta is not None:
        direction_met = intensity_delta >= 0
    elif direction == "stabilise" and intensity_delta is not None:
        # A stabiliser that stripped colour did the opposite job.
        direction_met = intensity_delta >= 0
    data["direction_met"] = direction_met
    variance: bool | None = None
    if direction_met is not None:
        variance = not direction_met
        if (
            direction == "reduce"
            and intensity_delta is not None
            and baseline_intensity
            and direction_met
        ):
            # Fell, but by a whisper: under-fined or unsettled.
            fall_pct = -intensity_delta * 100 / int(baseline_intensity)
            variance = fall_pct < VARIANCE_MIN_FALL_PCT
    data["variance_flag"] = variance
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
            " anchor phenolics work"
        )


def add_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "phenolics-measured")
    context = require_choice(args.context, "context", CONTEXTS)
    method = require_choice(args.method, "method", METHODS)
    a420 = _scaled(args.a420, "a420", 1000, ABSORBANCE_MAX_MILLI)
    a520 = _scaled(args.a520, "a520", 1000, ABSORBANCE_MAX_MILLI)
    a620 = _scaled(args.a620, "a620", 1000, ABSORBANCE_MAX_MILLI)
    if a420 is None or a520 is None or a620 is None:
        raise ValidationError("a reading needs --a420, --a520 and --a620")
    if a420 == 0 and a520 == 0 and a620 == 0:
        raise ValidationError(
            "all three absorbances are zero; that is a blank cuvette,"
            " not a wine -- recheck the bench numbers"
        )
    anthocyanins = _scaled(
        args.anthocyanins_mg_l, "anthocyanins-mg-l", 1, ANTHOCYANIN_MAX_MG_L
    )
    phenolics_mg = _scaled(
        args.total_phenolics_mg_l,
        "total-phenolics-mg-l",
        1,
        PHENOLICS_MAX_MG_L,
    )
    tannin_centi = _scaled(args.tannin_g_l, "tannin-g-l", 100, TANNIN_MAX_CENTI)
    polymeric_deci = _scaled(
        args.polymeric_pigment_pct,
        "polymeric-pigment-pct",
        10,
        POLYMERIC_MAX_DECI_PCT,
    )
    if (
        anthocyanins is not None
        and anthocyanins >= ANTHOCYANIN_SERIOUS_MG_L
        and a520 < A520_FLOOR_MILLI
    ):
        raise ValidationError(
            f"anthocyanins {anthocyanins} mg/L cannot sit with A520"
            f" {format_scaled(a520, 1000)}; the pigment is what"
            " absorbs at 520 nm -- recheck the bench numbers"
        )
    if tannin_centi is not None and phenolics_mg is not None:
        tannin_mg = tannin_centi * 10
        if tannin_mg > phenolics_mg + PHENOLICS_TOLERANCE_MG_L:
            raise ValidationError(
                f"tannin {format_scaled(tannin_centi, 100)} g/L is"
                f" {tannin_mg} mg/L, more than the total phenolics"
                f" {phenolics_mg} mg/L GAE; the part cannot exceed"
                " the whole -- recheck the bench numbers"
            )
    if polymeric_deci is not None and anthocyanins == 0 and polymeric_deci > 0:
        raise ValidationError(
            "polymeric pigment cannot be present when anthocyanins"
            " measure zero; recheck the bench numbers"
        )
    measured_on = on_date(args)
    intensity = colour_intensity_milli(a420, a520, a620)
    assessment = assess(str(lot["style"]), intensity)
    duplicate = store.one(
        "SELECT code FROM phenolics_readings WHERE lot_id = ?"
        " AND measured_on = ? AND method = ? AND a420_milli = ?"
        " AND a520_milli = ? AND a620_milli = ?"
        " AND anthocyanins_mg_l IS ? AND total_phenolics_mg_l IS ?"
        " AND tannin_centi_g_l IS ?"
        " AND polymeric_pigment_deci_pct IS ?"
        " AND status = 'recorded'",
        (
            int(lot["id"]),
            measured_on.isoformat(),
            method,
            a420,
            a520,
            a620,
            anthocyanins,
            phenolics_mg,
            tannin_centi,
            polymeric_deci,
        ),
    )
    if duplicate is not None:
        raise ValidationError(
            f"reading {duplicate['code']} already records colour"
            f" intensity {format_scaled(intensity, 1000)} for lot"
            f" {lot['code']} by {method} on {measured_on.isoformat()};"
            " void it to correct it"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO phenolics_readings (code, lot_id,"
                " measured_on, context, method, a420_milli,"
                " a520_milli, a620_milli, anthocyanins_mg_l,"
                " total_phenolics_mg_l, tannin_centi_g_l,"
                " polymeric_pigment_deci_pct, assessment,"
                " instrument, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    measured_on.isoformat(),
                    context,
                    method,
                    a420,
                    a520,
                    a620,
                    anthocyanins,
                    phenolics_mg,
                    tannin_centi,
                    polymeric_deci,
                    assessment,
                    optional_text(args.instrument, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"phenolics reading {code} already exists"
            ) from exc
        hue = hue_milli(a420, a520)
        _audit(
            store,
            args.actor,
            "reading.add",
            "phenolics_readings",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            context=context,
            method=method,
            colour_intensity=format_scaled(intensity, 1000),
            hue=None if hue is None else format_scaled(hue, 1000),
            assessment=assessment,
            browning=browning(str(lot["style"]), a420, hue),
            oxidation_suspect=oxidation_suspect(
                str(lot["style"]),
                browning(str(lot["style"]), a420, hue),
                anthocyanins,
            ),
        )
    return {
        "reading": reading_view(get_reading(store, code)),
        "state": phenolic_state(store, int(lot["id"]))["state"],
    }


def void_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_reading(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"phenolics reading {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE phenolics_readings SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "reading.void",
            "phenolics_readings",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {
        "reading": reading_view(get_reading(store, args.code)),
        "state": phenolic_state(store, int(row["lot_id"]))["state"],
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


def plan_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "phenolics-treated")
    agent = require_choice(args.agent, "agent", AGENTS)
    purpose = require_choice(args.purpose, "purpose", PURPOSES)
    direction, purposes, allergen_note = AGENT_INFO[agent]
    if purpose not in purposes:
        raise ValidationError(
            f"{agent} cannot serve {purpose}; it serves:" f" {', '.join(purposes)}"
        )
    volume_ml = int(lot["volume_ml"])
    if volume_ml <= 0:
        raise ValidationError(
            f"lot {lot['code']} holds no wine; there is nothing to treat"
        )
    baseline: sqlite3.Row | None = None
    if args.reading:
        baseline = get_reading(store, args.reading)
        _check_reading_anchor(baseline, lot, "baseline")
    else:
        baseline = _latest_reading(store, int(lot["id"]))
    dose_centi = _scaled(
        args.dose_g_per_hl,
        "dose-g-per-hl",
        100,
        AGENT_CAP_CENTI_G_PER_HL[agent] * ABSOLUTE_CAP_MULTIPLE,
    )
    if dose_centi is None:
        raise ValidationError("a treatment needs --dose-g-per-hl")
    if dose_centi <= 0:
        raise ValidationError("dose-g-per-hl must be above zero")
    planned_on = on_date(args)
    bench_on: date | None = None
    bench_intensity: int | None = None
    bench_tannin: int | None = None
    if args.bench_trial_on is None and (
        args.bench_trial_intensity is not None
        or args.bench_trial_tannin_g_l is not None
    ):
        raise ValidationError(
            "a bench trial needs --bench-trial-on with its measured result"
        )
    if args.bench_trial_on is not None:
        bench_on = parse_date(args.bench_trial_on, "bench-trial-on")
        bench_intensity = _scaled(
            args.bench_trial_intensity,
            "bench-trial-intensity",
            1000,
            ABSORBANCE_MAX_MILLI * 3,
        )
        bench_tannin = _scaled(
            args.bench_trial_tannin_g_l,
            "bench-trial-tannin-g-l",
            100,
            TANNIN_MAX_CENTI,
        )
        if bench_intensity is None and bench_tannin is None:
            raise ValidationError(
                "a bench trial needs a measured result:"
                " --bench-trial-intensity and/or"
                " --bench-trial-tannin-g-l"
            )
        if bench_on > planned_on:
            raise ValidationError("the bench trial must predate the plan it justifies")
        if baseline is not None:
            _check_bench_direction(
                agent,
                purpose,
                direction,
                baseline,
                bench_intensity,
                bench_tannin,
            )
    large = is_large_dose(agent, dose_centi)
    if large and bench_on is None:
        raise ValidationError(
            f"a {agent} dose of {format_scaled(dose_centi, 100)} g/hL"
            " is over half its cap and needs a bench trial first"
            " (--bench-trial-on with --bench-trial-intensity and/or"
            " --bench-trial-tannin-g-l); fining is easy to do and"
            " impossible to undo"
        )
    if large and baseline is None:
        raise ValidationError(
            "a large dose needs a baseline reading for its bench"
            " trial to be judged against; record one first"
        )
    allergen_declared = bool(args.allergen_declared)
    if agent in ALLERGEN_AGENTS and not allergen_declared:
        raise ValidationError(
            f"{agent} is an allergen fining ({allergen_note});"
            " plan it with --allergen-declared once the"
            " fining-residue declaration is decided"
        )
    override = optional_text(args.override_reason, max_len=500)
    if not override:
        _check_override_gates(lot, agent, purpose, dose_centi, baseline, bench_on)
    product_centi = dose_centi_g(dose_centi, volume_ml)
    due_on = parse_date(args.due, "due") if args.due else None
    if due_on is not None and due_on < planned_on:
        raise ValidationError("due date must not be before the planned date")
    budget = _money(args.budget, "budget")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO phenolics_treatments (code, lot_id,"
                " baseline_reading_id, agent, purpose, direction,"
                " planned_on, due_on, dose_centi_g_per_hl,"
                " planned_product_centi_g, bench_trial_on,"
                " bench_trial_intensity_milli,"
                " bench_trial_tannin_centi_g_l, allergen_declared,"
                " planned_by, budget_cents, override_reason,"
                " contractor, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    None if baseline is None else int(baseline["id"]),
                    agent,
                    purpose,
                    direction,
                    planned_on.isoformat(),
                    due_on.isoformat() if due_on else None,
                    dose_centi,
                    product_centi,
                    bench_on.isoformat() if bench_on else None,
                    bench_intensity,
                    bench_tannin,
                    1 if allergen_declared else 0,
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
                exc, f"phenolics treatment {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "treatment.plan",
            "phenolics_treatments",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            agent=agent,
            purpose=purpose,
            direction=direction,
            dose_g_per_hl=format_scaled(dose_centi, 100),
            planned_product_g=format_scaled(product_centi, 100),
            bench_trial=bench_on.isoformat() if bench_on else None,
            allergen_declared=allergen_declared,
            override_reason=override or None,
        )
    return {"treatment": treatment_view(get_treatment(store, code))}


def _check_bench_direction(
    agent: str,
    purpose: str,
    direction: str,
    baseline: sqlite3.Row,
    bench_intensity: int | None,
    bench_tannin: int | None,
) -> None:
    """A bench trial must move the measured number the right way."""
    if purpose == "tannin_addition" and bench_tannin is not None:
        baseline_tannin = baseline["tannin_centi_g_l"]
        if baseline_tannin is not None and bench_tannin <= int(baseline_tannin):
            raise ValidationError(
                f"bench trial tannin {format_scaled(bench_tannin, 100)}"
                f" g/L did not rise from the baseline"
                f" {format_scaled(int(baseline_tannin), 100)} g/L;"
                f" it does not justify this {agent} addition"
            )
        return
    if bench_intensity is None:
        if purpose == "tannin_softening" and bench_tannin is not None:
            baseline_tannin = baseline["tannin_centi_g_l"]
            if baseline_tannin is not None and bench_tannin >= int(baseline_tannin):
                raise ValidationError(
                    f"bench trial tannin"
                    f" {format_scaled(bench_tannin, 100)} g/L did not"
                    f" fall from the baseline"
                    f" {format_scaled(int(baseline_tannin), 100)} g/L;"
                    f" it does not justify this {agent} treatment"
                )
            return
        raise ValidationError(
            f"a {agent} bench trial needs --bench-trial-intensity"
            " to show the colour moved"
        )
    baseline_intensity = _intensity_of(baseline)
    if direction == "reduce" and bench_intensity >= baseline_intensity:
        raise ValidationError(
            f"bench trial colour intensity"
            f" {format_scaled(bench_intensity, 1000)} did not fall"
            f" from the baseline"
            f" {format_scaled(baseline_intensity, 1000)};"
            f" it does not justify this {agent} treatment"
        )
    if direction in ("add", "stabilise") and bench_intensity < baseline_intensity:
        raise ValidationError(
            f"bench trial colour intensity"
            f" {format_scaled(bench_intensity, 1000)} fell from the"
            f" baseline {format_scaled(baseline_intensity, 1000)};"
            f" {agent} is meant to hold or build colour, not strip it"
        )


def _check_override_gates(
    lot: sqlite3.Row,
    agent: str,
    purpose: str,
    dose_centi: int,
    baseline: sqlite3.Row | None,
    bench_on: date | None,
) -> None:
    """Plans that need a recorded override reason, gate by gate."""
    cap = AGENT_CAP_CENTI_G_PER_HL[agent]
    if dose_centi > cap:
        raise ValidationError(
            f"a single {agent} dose is capped at"
            f" {format_scaled(cap, 100)} g/hL;"
            f" {format_scaled(dose_centi, 100)} g/hL needs"
            " --override-reason (and past"
            f" {format_scaled(cap * ABSOLUTE_CAP_MULTIPLE, 100)} g/hL"
            " is refused outright)"
        )
    if agent == "activated_carbon":
        raise ValidationError(
            "activated carbon strips colour and aroma alike and"
            " cannot tell a fault from the wine; record"
            " --override-reason if it is intended anyway"
        )
    style = str(lot["style"])
    if agent == "oenological_tannin" and style in ("white", "sparkling"):
        raise ValidationError(
            f"adding tannin to a {style} lot {lot['code']} needs"
            " --override-reason; structure is not what the style"
            " is missing by default"
        )
    if agent == "gelatin" and style == "red" and bench_on is None:
        raise ValidationError(
            f"gelatin on red lot {lot['code']} strips colour with"
            " the tannin; bench-trial it first or record"
            " --override-reason"
        )
    if baseline is not None:
        if purpose == "colour_reduction" and baseline["assessment"] == "pale":
            raise ValidationError(
                f"lot {lot['code']} already measures pale;"
                " stripping more colour needs --override-reason"
            )
        baseline_tannin = baseline["tannin_centi_g_l"]
        if (
            purpose == "tannin_addition"
            and baseline_tannin is not None
            and tannin_verdict(style, int(baseline_tannin)) == "harsh"
        ):
            raise ValidationError(
                f"lot {lot['code']} already measures harsh at tannin"
                f" {format_scaled(int(baseline_tannin), 100)} g/L;"
                " adding tannin needs --override-reason"
            )


def approve_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_treatment(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"treatment {row['code']} is {row['status']}, not planned"
        )
    approver = require_text(args.actor, "actor (--actor)")
    if (
        is_large_dose(str(row["agent"]), int(row["dose_centi_g_per_hl"]))
        and approver == row["planned_by"]
    ):
        raise TransitionError(
            f"treatment {row['code']} doses {row['agent']} at"
            f" {format_scaled(int(row['dose_centi_g_per_hl']), 100)}"
            " g/hL; a large dose must be approved by someone other"
            f" than its planner ({row['planned_by']})"
        )
    approved_on = on_date(args)
    if approved_on < parse_date(str(row["planned_on"])):
        raise ValidationError("approval must not predate planning")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE phenolics_treatments SET status = 'approved',"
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
            "treatment.approve",
            "phenolics_treatments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            agent=row["agent"],
            approved_by=approver,
        )
    return {"treatment": treatment_view(get_treatment(store, args.code))}


def complete_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_treatment(store, args.code)
    if row["status"] != "approved":
        raise TransitionError(
            f"treatment {row['code']} is {row['status']}, not approved;"
            " approve it before completing it"
        )
    lot = get_lot(store, str(row["lot_code"]))
    _require_open_lot(lot, "phenolics-treated")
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
                f" {result['measured_on']}, before the treatment"
                f" was planned on {row['planned_on']}; it cannot"
                " verify it"
            )
        if row["baseline_reading_id"] is not None and int(result["id"]) == int(
            row["baseline_reading_id"]
        ):
            raise ValidationError(
                "the baseline reading cannot also verify the treatment"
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
            "UPDATE phenolics_treatments SET status = 'done',"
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
            "treatment.done",
            "phenolics_treatments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            agent=row["agent"],
            actual_product_g=format_scaled(actual_product, 100),
            actual_cost_cents=actual_cost,
            result_reading=args.result_reading,
        )
    return {
        "treatment": treatment_view(get_treatment(store, args.code)),
        "state": phenolic_state(store, int(row["lot_id"]))["state"],
    }


def cancel_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_treatment(store, args.code)
    if row["status"] not in ("planned", "approved"):
        raise TransitionError(
            f"treatment {row['code']} is {row['status']}; only a"
            " planned or approved treatment can be cancelled"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE phenolics_treatments SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "treatment.cancel",
            "phenolics_treatments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"treatment": treatment_view(get_treatment(store, args.code))}


def list_treatments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _TREATMENT_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.lot:
        sql += " AND t.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.agent:
        sql += " AND t.agent = ?"
        params.append(require_choice(args.agent, "agent", AGENTS))
    if args.purpose:
        sql += " AND t.purpose = ?"
        params.append(require_choice(args.purpose, "purpose", PURPOSES))
    if args.status:
        sql += " AND t.status = ?"
        params.append(require_choice(args.status, "status", TREATMENT_STATUSES))
    rows = store.all(sql + " ORDER BY t.planned_on DESC, t.id DESC", tuple(params))
    return {"treatments": [treatment_view(row) for row in rows]}


def list_agents(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "agents": [
            {
                "agent": agent,
                "direction": AGENT_INFO[agent][0],
                "purposes": list(AGENT_INFO[agent][1]),
                "max_single_dose_g_per_hl": format_scaled(
                    AGENT_CAP_CENTI_G_PER_HL[agent], 100
                ),
                "bench_trial_above_g_per_hl": format_scaled(
                    AGENT_CAP_CENTI_G_PER_HL[agent] // 2, 100
                ),
                "allergen_note": AGENT_INFO[agent][2] or None,
                "fining_residue_declaration_required": agent in ALLERGEN_AGENTS,
                "override_always_required": agent == "activated_carbon",
            }
            for agent in AGENTS
        ]
    }


def _lot_spend(store: Store, lot_id: int) -> tuple[int, int]:
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM phenolics_treatments WHERE lot_id = ? AND status = 'done'",
        (lot_id,),
    )
    planned = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0) FROM phenolics_treatments"
        " WHERE lot_id = ? AND status IN ('planned', 'approved')",
        (lot_id,),
    )
    return int(spend or 0), int(planned or 0)


def show_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    state = phenolic_state(store, int(lot["id"]))
    readings = [
        reading_view(row)
        for row in store.all(
            _READING_SELECT + " WHERE r.lot_id = ? AND r.status = 'recorded'"
            " ORDER BY r.measured_on DESC, r.id DESC",
            (int(lot["id"]),),
        )
    ]
    treatments = [
        treatment_view(row)
        for row in store.all(
            _TREATMENT_SELECT
            + " WHERE t.lot_id = ? ORDER BY t.planned_on DESC, t.id DESC",
            (int(lot["id"]),),
        )
    ]
    spend, planned_budget = _lot_spend(store, int(lot["id"]))
    volume_ml = int(lot["volume_ml"])
    latest = state["latest_reading"]
    style = str(lot["style"])
    tannin_band = TANNIN_BAND_CENTI.get(style)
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
        "browning": bool(latest and latest["browning"]),
        "oxidation_suspect": bool(latest and latest["oxidation_suspect"]),
        "tannin_verdict": None if latest is None else latest["tannin_verdict"],
        "latest_reading": latest,
        "latest_treatment": state["latest_treatment"],
        "trend_colour_intensity": state["trend_colour_intensity"],
        "trend_hue": state["trend_hue"],
        "intensity_band": [
            format_scaled(INTENSITY_BAND_MILLI[style][0], 1000),
            format_scaled(INTENSITY_BAND_MILLI[style][1], 1000),
        ],
        "hue_ceiling": format_scaled(HUE_CEILING_MILLI[style], 1000),
        "tannin_band_g_l": (
            None
            if tannin_band is None
            else [
                format_scaled(tannin_band[0], 100),
                format_scaled(tannin_band[1], 100),
            ]
        ),
        "readings": readings,
        "readings_recorded": len(readings),
        "treatments": treatments,
        "treatments_planned": sum(
            1 for item in treatments if item["status"] == "planned"
        ),
        "treatments_approved": sum(
            1 for item in treatments if item["status"] == "approved"
        ),
        "treatments_done": sum(1 for item in treatments if item["status"] == "done"),
        "treatments_cancelled": sum(
            1 for item in treatments if item["status"] == "cancelled"
        ),
        "variance_flagged": sum(1 for item in treatments if item["variance_flag"]),
        "spend": format_money(spend),
        "planned_budget": format_money(planned_budget),
        "cost_per_litre": (
            format_money(spend * 1000 // volume_ml) if volume_ml else None
        ),
    }


def _lot_summary(store: Store, lot: sqlite3.Row) -> dict[str, Any]:
    state = phenolic_state(store, int(lot["id"]))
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
        "latest_colour_intensity": (
            None if latest is None else latest["colour_intensity"]
        ),
        "latest_hue": None if latest is None else latest["hue"],
        "latest_anthocyanins_mg_l": (
            None if latest is None else latest["anthocyanins_mg_l"]
        ),
        "latest_tannin_g_l": None if latest is None else latest["tannin_g_l"],
        "tannin_verdict": None if latest is None else latest["tannin_verdict"],
        "browning": bool(latest and latest["browning"]),
        "oxidation_suspect": bool(latest and latest["oxidation_suspect"]),
        "intensity_delta_to_band": (
            None if latest is None else latest["intensity_delta_to_band"]
        ),
        "latest_measured_on": (None if latest is None else latest["measured_on"]),
        "trend_colour_intensity": state["trend_colour_intensity"],
        "trend_hue": state["trend_hue"],
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    lots = store.all(
        "SELECT * FROM wine_lots"
        " WHERE status IN ('must', 'fermenting', 'ageing', 'ready')"
        " ORDER BY code"
    )
    summaries = [_lot_summary(store, lot) for lot in lots]
    by_state = {state: 0 for state in PHENOLIC_STATES}
    volume_by_state = {state: 0 for state in PHENOLIC_STATES}
    for lot, summary in zip(lots, summaries, strict=True):
        state = str(summary["state"])
        by_state[state] += 1
        volume_by_state[state] += int(lot["volume_ml"])
    pending = [
        treatment_view(row)
        for row in store.all(
            _TREATMENT_SELECT + " WHERE t.status IN ('planned', 'approved')"
            " ORDER BY t.due_on IS NULL, t.due_on, t.id"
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
        summary
        for summary in summaries
        if summary["latest_colour_intensity"] is not None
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
        treatment_view(row)
        for row in store.all(
            _TREATMENT_SELECT + " WHERE t.status = 'done'"
            " ORDER BY t.done_on DESC, t.id DESC"
        )
    ]
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM phenolics_treatments WHERE status = 'done'"
    )
    planned_budget = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0) FROM phenolics_treatments"
        " WHERE status IN ('planned', 'approved')"
    )
    readings_recorded = store.scalar(
        "SELECT COUNT(*) FROM phenolics_readings WHERE status = 'recorded'"
    )
    return {
        "as_of": as_of.isoformat(),
        "lots_considered": len(summaries),
        "lots_by_state": by_state,
        "volume_l_by_state": {
            state: litres(volume_by_state[state]) for state in PHENOLIC_STATES
        },
        "outside_band_lots": [
            item for item in summaries if item["state"] in ("pale", "deep")
        ],
        "pale_lots": [item for item in summaries if item["state"] == "pale"],
        "deep_lots": [item for item in summaries if item["state"] == "deep"],
        "harsh_lots": [item for item in summaries if item["tannin_verdict"] == "harsh"],
        "soft_lots": [item for item in summaries if item["tannin_verdict"] == "soft"],
        "browning_lots": [item for item in summaries if item["browning"]],
        "oxidation_suspect_lots": [
            item for item in summaries if item["oxidation_suspect"]
        ],
        "treated_unverified_lots": [
            item for item in summaries if item["state"] == "treated_unverified"
        ],
        "unmeasured_lots": [
            item for item in summaries if item["state"] == "unmeasured"
        ],
        "pending_treatments": pending,
        "overdue_treatments": overdue,
        "due_within_7_days": due_soon,
        "treatment_history": done,
        "variance_flagged_treatments": [item for item in done if item["variance_flag"]],
        "readings_recorded": int(readings_recorded or 0),
        "average_latest_colour_intensity": _average("latest_colour_intensity", 1000),
        "average_latest_hue": _average("latest_hue", 1000),
        "average_latest_tannin_g_l": _average("latest_tannin_g_l", 100),
        "treatments_done": len(done),
        "spend": format_money(int(spend or 0)),
        "planned_budget": format_money(int(planned_budget or 0)),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "phenolics", help="phenolics and colour readings and treatments"
    ).add_subparsers(dest="phenolics_command", required=True)
    reading = top.add_parser("reading", help="colour lab readings").add_subparsers(
        dest="reading_command", required=True
    )
    p = reading.add_parser("add", help="record a phenolics lab reading")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--context", required=True, choices=CONTEXTS)
    p.add_argument("--method", required=True, choices=METHODS)
    p.add_argument("--a420", required=True, help="absorbance at 420 nm")
    p.add_argument("--a520", required=True, help="absorbance at 520 nm")
    p.add_argument("--a620", required=True, help="absorbance at 620 nm")
    p.add_argument("--anthocyanins-mg-l", help="anthocyanins, mg/L")
    p.add_argument(
        "--total-phenolics-mg-l",
        help="total phenolics, mg/L gallic acid equivalents",
    )
    p.add_argument("--tannin-g-l", help="tannin, g/L")
    p.add_argument(
        "--polymeric-pigment-pct", help="polymeric pigment, percent of colour"
    )
    p.add_argument("--instrument")
    p.add_argument("--on", help="measured YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_reading)
    p = reading.add_parser("void", help="void a mistaken reading")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_reading)
    p = reading.add_parser("list", help="list phenolics readings")
    p.add_argument("--lot")
    p.add_argument("--context", choices=CONTEXTS)
    p.add_argument("--method", choices=METHODS)
    p.add_argument("--assessment", choices=ASSESSMENTS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_readings)
    treatment = top.add_parser(
        "treatment", help="fining and phenolic treatments"
    ).add_subparsers(dest="treatment_command", required=True)
    p = treatment.add_parser("plan", help="plan a phenolics treatment")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--agent", required=True, choices=AGENTS)
    p.add_argument("--purpose", required=True, choices=PURPOSES)
    p.add_argument("--dose-g-per-hl", required=True, help="dose, g/hL")
    p.add_argument("--reading", help="baseline reading; latest by default")
    p.add_argument("--bench-trial-on", help="bench trial YYYY-MM-DD")
    p.add_argument("--bench-trial-intensity", help="bench trial colour intensity")
    p.add_argument("--bench-trial-tannin-g-l", help="bench trial measured tannin, g/L")
    p.add_argument(
        "--allergen-declared",
        action="store_true",
        help="fining-residue declaration decided (egg white / casein)",
    )
    p.add_argument(
        "--override-reason",
        help="why a gated or over-cap treatment is intended",
    )
    p.add_argument("--budget", help="USD")
    p.add_argument("--due", help="due YYYY-MM-DD")
    p.add_argument("--contractor")
    p.add_argument("--on", help="planned YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_treatment)
    p = treatment.add_parser("approve", help="approve a planned treatment")
    p.add_argument("code")
    p.add_argument("--note")
    p.add_argument("--on", help="approved YYYY-MM-DD")
    p.set_defaults(handler=approve_treatment)
    p = treatment.add_parser("done", help="complete an approved treatment")
    p.add_argument("code")
    p.add_argument("--result-reading", help="verifying re-reading")
    p.add_argument(
        "--actual-product-g",
        help="agent actually used, g; defaults to the planned dose",
    )
    p.add_argument("--actual-cost", help="USD; defaults to budget")
    p.add_argument("--on", help="completed YYYY-MM-DD")
    p.set_defaults(handler=complete_treatment)
    p = treatment.add_parser("cancel", help="cancel a planned treatment")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_treatment)
    p = treatment.add_parser("list", help="list treatments")
    p.add_argument("--lot")
    p.add_argument("--agent", choices=AGENTS)
    p.add_argument("--purpose", choices=PURPOSES)
    p.add_argument("--status", choices=TREATMENT_STATUSES)
    p.set_defaults(handler=list_treatments)
    p = top.add_parser("agents", help="agents, purposes and dose caps")
    p.set_defaults(handler=list_agents)
    p = top.add_parser("lot", help="one lot's phenolic state and history")
    p.add_argument("--lot", required=True)
    p.set_defaults(handler=show_lot)
    p = top.add_parser("report", help="phenolics across cellar lots")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
