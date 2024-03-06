"""Microbial stability: lab tests, verdicts and treatments.

This module is the cellar's microbiology bench book. It is
deliberately not the faults register (which records what a
taster or a marker says is already wrong with a wine) and not
the sensory panel: here a laboratory result on a named organism
in a named lot derives a verdict, and a treatment planned
against that organism must prove itself with a retest. Brett
volatile phenols appear in both places on purpose -- faults
tracks the 4-ethylphenol marker against its threshold, while
here the phenols are evidence about a Brettanomyces population,
including the awkward case where the cells are dead and gone
but the barnyard they made is still in the glass.

* Tests are point measurements on a lot for one organism
  (Brettanomyces, Acetobacter, the lactic bacteria
  Lactobacillus, Pediococcus and Oenococcus, the yeasts
  Saccharomyces and Zygosaccharomyces, or ``other``) by one
  method (PCR, culture plate, microscopy, ATP swab or other)
  at one stage (fermenting, ageing, pre-blend, pre-bottling,
  bottled check or other). A result is a count in cfu/mL --
  zero means not detected -- or, for methods that give no
  count, a qualitative detected / not-detected. The two forms
  must agree when both are stated: a count of zero flagged
  detected, or a positive count flagged not-detected, is a
  bench transcription error and is refused. An ATP swab gives
  relative light units, not colonies, so it may only report
  qualitatively. Optional markers ride along: the Brett
  volatile phenols 4-ethylphenol and 4-ethylguaiacol in ug/L,
  acetic acid in g/L (the Acetobacter product), and residual
  sugar in g/L, because sugar is what turns a surviving yeast
  from a curiosity into a refermentation.
* The verdict is derived, never typed: ``not_detected``,
  ``low``, ``established`` or ``spoilage_risk`` from
  per-organism count bands. Brettanomyces is established past
  100 cfu/mL and a spoilage risk past 1000, the counts at
  which volatile phenol production becomes a matter of time;
  Acetobacter shares those bands, since a hundred aerobic
  acetic bacteria per millilitre in a topped vessel is already
  a vinegar programme. Lactobacillus and Pediococcus are
  tolerated to 1000 and a spoilage risk past 100,000, where
  ropiness, diacetyl and mousiness live. Oenococcus is the
  malolactic worker, so its bands sit two orders higher again
  (established past 100,000, spoilage risk past 1,000,000):
  the verdict there is a population reading, not an accusation.
  Saccharomyces past 100 cfu/mL in a finished wine is
  established and past 10,000 a spoilage risk, but during
  fermentation it is the workforce -- a fermenting-context
  detection is capped at ``low`` however large the count.
  Zygosaccharomyces, the osmotolerant refermenter that laughs
  at sorbate and SO2, is established on any detection and a
  spoilage risk past 100. A qualitative detection with no count
  is ``established``: present, unquantified, and not entitled
  to the benefit of the doubt. Three modifiers then move the
  verdict, each recorded in the view's ``escalations`` so the
  reasoning is auditable: residual sugar above 2.0 g/L with a
  refermentation-capable yeast outside fermentation escalates
  Saccharomyces one band and puts any Zygosaccharomyces
  detection straight at spoilage risk; combined volatile
  phenols at or past the ~400 ug/L sensory threshold flag
  ``phenolic_taint`` whatever the count says and lift a Brett
  verdict to at least ``established`` (the taint is proof a
  population was there, even if the plate is now clean); and
  acetic acid at or past 0.90 g/L alongside detected
  Acetobacter escalates one band, because the organism is
  demonstrably working, not merely present. Sanity bounds
  refuse bench errors, an exact duplicate test (same lot,
  organism, day, method and numbers) is refused, and a
  mistaken test is voided with a reason so the lot re-derives
  from the previous result. Bottled lots may only be tested
  in the ``bottled_check`` context -- pulling a bottle to check
  what survived is legitimate QC, while an ``ageing`` test on
  bottled wine is a bookkeeping fiction -- and that context is
  refused on wine that is not bottled yet. Archived lots
  cannot be tested at all; there is nothing left to sample.
* Treatments target one organism with one of seven kinds,
  each carrying the rule that makes it that treatment rather
  than a generic intervention. Sterile filtration states a
  membrane pore size: at most 0.45 um to claim yeast removal,
  at most 0.65 um for bacteria (an ``other`` target, being
  unidentified, must meet the stricter yeast line); a coarser
  membrane needs a recorded override, as a prefiltration step
  honestly labelled. Chitosan is dosed in g/hL against a
  10 g/hL cap and is Brett-focused: a non-Brett target needs
  an override. DMDC (dimethyl dicarbonate) is capped hard at
  the 200 mg/L legal-style ceiling with no override, and is
  a bottling-line sterilant only: the lot must be ``ready``,
  so a fermenting or ageing lot is refused outright.
  Lysozyme, capped at 50 g/hL, attacks lactic bacteria only
  and is refused for yeast or Acetobacter targets. An SO2
  shock states a target free SO2 and the wine's pH, derives
  molecular SO2 exactly as the sulfur module does
  (pKa 1.81), and needs an override if the shock would not
  even reach the 0.5 mg/L molecular protective floor -- that
  is a routine addition wearing a costume. Heat flash states
  temperature and seconds, with an override outside the
  60-85 C working window (below it microbes shrug, above it
  the wine cooks). UV treatment states a dose in mJ/cm2 with
  an override past 400, where oxidation risk outruns the
  germicidal gain. Parameters belonging to other kinds are
  refused, so a plan can never silently carry two treatments.
  Where a dose is per-volume, the total product is computed
  from the lot's current volume and rounded up so rounding
  never underdoses. Caps other than DMDC's are override
  gates, not walls: exceeding one is allowed with a recorded
  reason, because a winemaker may know something the house
  cap does not, but may not do it silently.
* Two further gates guard the plan itself. Treating blind --
  the latest test for the target organism is ``not_detected``,
  or there is no test for it at all -- needs an override
  reason; prophylaxis is sometimes right (a sweet wine about
  to be bottled, a neighbour barrel gone Brett-positive) but
  it is never the unexamined default. And a treatment whose
  baseline verdict is ``spoilage_risk`` must be approved by
  someone other than its planner, because that is the point
  where dump, blend-away and treat are all live options and
  one pair of eyes is not enough. The lifecycle is planned ->
  approved -> done, with cancellation from planned or
  approved. Completion may cite a verifying retest, which
  must be the same lot and organism, postdate the plan, and
  not be the baseline itself; the log10 count reduction and
  whether the organism is cleared (retest not detected) are
  derived, never asserted. A retest count of zero against a
  positive baseline reports the reduction to the detection
  floor of 1 cfu/mL, so the figure is a floor, not a fantasy
  of infinite kill. Bottled and archived lots cannot be
  treated: what is in glass is beyond the cellar's reach.
* A lot's microbial state is derived, never stored, per
  organism first: ``unmeasured``, ``clean`` (latest verdict
  not detected), ``watch`` (low), ``established``,
  ``spoilage_risk``, or ``treated_unverified`` when a finished
  treatment postdates the latest test for its organism --
  treated is not the same as proven, and only a retest settles
  it. The lot state is the worst organism state, with
  treated-unverified ranking above watch and below
  established: an unproven treatment deserves more attention
  than a low background count, and less alarm than a known
  established population.
"""

from __future__ import annotations

import argparse
import math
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
    require_int,
    require_text,
)

ORGANISMS = (
    "brettanomyces",
    "acetobacter",
    "lactobacillus",
    "pediococcus",
    "saccharomyces",
    "zygosaccharomyces",
    "oenococcus",
    "other",
)
YEASTS = ("brettanomyces", "saccharomyces", "zygosaccharomyces")
LACTIC_BACTERIA = ("lactobacillus", "pediococcus", "oenococcus")
BACTERIA = ("acetobacter",) + LACTIC_BACTERIA
REFERMENTERS = ("saccharomyces", "zygosaccharomyces")
METHODS = ("pcr", "culture_plate", "microscopy", "atp_swab", "other")
CONTEXTS = (
    "fermenting",
    "ageing",
    "pre_blend",
    "pre_bottling",
    "bottled_check",
    "other",
)
VERDICTS = ("not_detected", "low", "established", "spoilage_risk")
TEST_STATUSES = ("recorded", "void")
TREATMENT_KINDS = (
    "sterile_filtration",
    "chitosan",
    "dmdc",
    "lysozyme",
    "so2_shock",
    "heat_flash",
    "uv_treatment",
)
TREATMENT_STATUSES = ("planned", "approved", "done", "cancelled")
ORGANISM_STATES = (
    "clean",
    "watch",
    "established",
    "spoilage_risk",
    "treated_unverified",
    "unmeasured",
)
# Worst-first ranking for folding organism states into a lot
# state; unmeasured only wins when nothing was measured at all.
_STATE_RANK = {
    "clean": 1,
    "watch": 2,
    "treated_unverified": 3,
    "established": 4,
    "spoilage_risk": 5,
}
_VERDICT_STATE = {
    "not_detected": "clean",
    "low": "watch",
    "established": "established",
    "spoilage_risk": "spoilage_risk",
}
REPORT_LOT_STATUSES = ("must", "fermenting", "ageing", "ready")

# Count bands per organism: (established above, spoilage risk
# above) in cfu/mL. See the module docstring for the reasoning
# behind each organism's line; Zygosaccharomyces is established
# on any detection at all.
ESTABLISHED_ABOVE_CFU = {
    "brettanomyces": 100,
    "acetobacter": 100,
    "lactobacillus": 1000,
    "pediococcus": 1000,
    "saccharomyces": 100,
    "zygosaccharomyces": 0,
    "oenococcus": 100000,
    "other": 100,
}
SPOILAGE_ABOVE_CFU = {
    "brettanomyces": 1000,
    "acetobacter": 1000,
    "lactobacillus": 100000,
    "pediococcus": 100000,
    "saccharomyces": 10000,
    "zygosaccharomyces": 100,
    "oenococcus": 1000000,
    "other": 10000,
}
# Test bounds. A count past 10^9 cfu/mL, phenols past
# 10,000 ug/L each, acetic acid past 3.0 g/L or residual sugar
# past 400 g/L is a bench error, not a wine.
CFU_MAX = 1_000_000_000
PHENOL_MAX_UG_L = 10000
ACETIC_MAX_MILLI = 3000
RS_MAX_DECI = 4000
# Combined 4-ethylphenol + 4-ethylguaiacol sensory threshold,
# ug/L: at or past it the taint is in the glass whatever the
# plate count now says. Matches the faults BRETT marker line.
PHENOL_TAINT_UG_L = 400
# Residual sugar above 2.0 g/L (deci-g/L) is fermentable
# substrate enough to matter for a surviving yeast.
SUGAR_RISK_DECI = 20
# Acetic acid at or past 0.90 g/L (milli-g/L) beside detected
# Acetobacter means the organism is working, not just present.
ACETIC_WORKING_MILLI = 900

# Treatment rules. Pore ceilings in centi-um by target class:
# yeast cells demand the 0.45 um membrane, bacteria pass a
# 0.65 um claim, and an unidentified target meets the strict
# line. Dose caps: chitosan 10 g/hL and lysozyme 50 g/hL
# (centi-g/hL, override gates), DMDC 200 mg/L (hard legal-style
# ceiling), UV 400 mJ/cm2 (deci, override gate).
PORE_MAX_CENTI_UM = {"yeast": 45, "bacteria": 65, "other": 45}
PORE_MIN_CENTI_UM = 10
PORE_ABS_MAX_CENTI_UM = 100
CHITOSAN_CAP_CENTI_G_HL = 1000
CHITOSAN_ABS_MAX_CENTI_G_HL = 2000
LYSOZYME_CAP_CENTI_G_HL = 5000
LYSOZYME_ABS_MAX_CENTI_G_HL = 10000
DMDC_CAP_MG_L = 200
# SO2 shock: target free SO2 in deci-mg/L, pH in centi-pH,
# molecular SO2 derived with sulfurous acid pKa 1.81 exactly
# as sulfur.py does; below 0.5 mg/L molecular (milli) it is
# not a shock. Free SO2 past 200 mg/L is refused outright.
SO2_TARGET_MAX_DECI = 2000
PH_MIN_CENTI = 250
PH_MAX_CENTI = 450
PKA_CENTI = 181
MOLECULAR_FLOOR_MILLI = 500
# Heat flash working window in deci-C; outside it needs an
# override. Absolute bounds refuse nonsense outright.
HEAT_MIN_DECI_C = 400
HEAT_MAX_DECI_C = 950
HEAT_WORKING_MIN_DECI_C = 600
HEAT_WORKING_MAX_DECI_C = 850
HEAT_SECONDS_MAX = 3600
UV_CAP_DECI_MJ_CM2 = 4000
UV_ABS_MAX_DECI_MJ_CM2 = 10000

_audit = entity_auditor("microbial")


def organism_class(organism: str) -> str:
    """Yeast, bacteria or other: the class filtration claims use."""
    if organism in YEASTS:
        return "yeast"
    if organism in BACTERIA:
        return "bacteria"
    return "other"


def _escalate(verdict: str, steps: int = 1) -> str:
    index = min(VERDICTS.index(verdict) + steps, len(VERDICTS) - 1)
    return VERDICTS[index]


def base_verdict(
    organism: str, context: str, cfu_per_ml: int | None, detected: bool
) -> str:
    """Verdict from the count bands alone, before risk modifiers."""
    if not detected:
        return "not_detected"
    if organism == "saccharomyces" and context == "fermenting":
        # The workforce during alcoholic fermentation; a count
        # in the millions is the plan, not a fault.
        return "low"
    if cfu_per_ml is None:
        return "established"
    if cfu_per_ml > SPOILAGE_ABOVE_CFU[organism]:
        return "spoilage_risk"
    if cfu_per_ml > ESTABLISHED_ABOVE_CFU[organism]:
        return "established"
    return "low"


def assess(
    organism: str,
    context: str,
    cfu_per_ml: int | None,
    detected: bool,
    *,
    rs_deci: int | None = None,
    phenols_ug_l: int | None = None,
    acetic_milli: int | None = None,
) -> tuple[str, list[str]]:
    """Derived verdict plus the modifiers that moved it.

    Sugar, phenols and acetic acid escalate as the module
    docstring describes; each escalation is named so the view
    can show its working instead of a bare verdict.
    """
    verdict = base_verdict(organism, context, cfu_per_ml, detected)
    escalations: list[str] = []
    if (
        detected
        and organism in REFERMENTERS
        and context != "fermenting"
        and rs_deci is not None
        and rs_deci > SUGAR_RISK_DECI
    ):
        if organism == "zygosaccharomyces":
            verdict = "spoilage_risk"
        else:
            verdict = _escalate(verdict)
        escalations.append("residual_sugar")
    if (
        organism == "brettanomyces"
        and phenols_ug_l is not None
        and phenols_ug_l >= PHENOL_TAINT_UG_L
        and VERDICTS.index(verdict) < VERDICTS.index("established")
    ):
        verdict = "established"
        escalations.append("volatile_phenols")
    if (
        detected
        and organism == "acetobacter"
        and acetic_milli is not None
        and acetic_milli >= ACETIC_WORKING_MILLI
    ):
        verdict = _escalate(verdict)
        escalations.append("acetic_acid")
    return verdict, escalations


def molecular_milli(free_deci: int, ph_centi: int) -> int:
    """Molecular SO2 in milli-mg/L from free SO2 and pH.

    ``free / (1 + 10 ** (pH - 1.81))``, the sulfur module's
    derivation, rounded to the nearest milli-mg/L.
    """
    free_mg_l = free_deci / 10
    ph = ph_centi / 100
    return round(free_mg_l / (1 + 10 ** (ph - PKA_CENTI / 100)) * 1000)


def dose_centi_g_per_hl(dose_centi_g_hl: int, volume_ml: int) -> int:
    """Total product in centigrams for a g/hL dose on a volume.

    Rounded up to the centigram so rounding never underdoses.
    """
    # grams = (dose/100 g/hL) * (ml/100000 hL), so centigrams
    # = dose_centi * volume_ml / 100000.
    return -(-dose_centi_g_hl * volume_ml // 100000)


def dose_centi_g_per_l(dose_mg_l: int, volume_ml: int) -> int:
    """Total product in centigrams for a mg/L dose on a volume."""
    # grams = dose_mg_l * (ml/1000 L) / 1000, so centigrams
    # = dose_mg_l * volume_ml / 10000.
    return -(-dose_mg_l * volume_ml // 10000)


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


_TEST_SELECT = (
    "SELECT t.*, l.code AS lot_code, l.status AS lot_status,"
    " l.style AS lot_style, v.code AS vessel_code"
    " FROM microbial_tests t JOIN wine_lots l ON l.id = t.lot_id"
    " LEFT JOIN vessels v ON v.id = l.vessel_id"
)
_TREATMENT_SELECT = (
    "SELECT tr.*, l.code AS lot_code, l.status AS lot_status,"
    " l.style AS lot_style, l.volume_ml AS lot_volume_ml,"
    " b.code AS baseline_code, b.cfu_per_ml AS baseline_cfu,"
    " b.detected AS baseline_detected,"
    " b.verdict AS baseline_verdict,"
    " r.code AS result_code, r.cfu_per_ml AS result_cfu,"
    " r.detected AS result_detected, r.verdict AS result_verdict"
    " FROM microbial_treatments tr JOIN wine_lots l ON l.id = tr.lot_id"
    " LEFT JOIN microbial_tests b ON b.id = tr.baseline_test_id"
    " LEFT JOIN microbial_tests r ON r.id = tr.result_test_id"
)


def get_test(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _TEST_SELECT, ref, "microbial test", key="t.code")


def get_treatment(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store, _TREATMENT_SELECT, ref, "microbial treatment", key="tr.code"
    )


def _latest_test(
    store: Store, lot_id: int, organism: str | None = None
) -> sqlite3.Row | None:
    sql = _TEST_SELECT + " WHERE t.lot_id = ? AND t.status = 'recorded'"
    params: list[Any] = [lot_id]
    if organism is not None:
        sql += " AND t.organism = ?"
        params.append(organism)
    return store.one(
        sql + " ORDER BY t.measured_on DESC, t.id DESC LIMIT 1", tuple(params)
    )


def _latest_done_treatment(
    store: Store, lot_id: int, organism: str
) -> sqlite3.Row | None:
    return store.one(
        _TREATMENT_SELECT + " WHERE tr.lot_id = ? AND tr.organism = ?"
        " AND tr.status = 'done' ORDER BY tr.done_on DESC, tr.id DESC"
        " LIMIT 1",
        (lot_id, organism),
    )


def test_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("lot_status", None)
    data.pop("lot_style", None)
    organism = str(data["organism"])
    context = str(data["context"])
    cfu = data["cfu_per_ml"]
    detected = bool(data.pop("detected"))
    ethylphenol = data.pop("ethylphenol_ug_l")
    ethylguaiacol = data.pop("ethylguaiacol_ug_l")
    acetic_milli = data.pop("acetic_milli_g_l")
    rs_deci = data.pop("rs_deci_g_l")
    phenols = None
    if ethylphenol is not None or ethylguaiacol is not None:
        phenols = int(ethylphenol or 0) + int(ethylguaiacol or 0)
    _, escalations = assess(
        organism,
        context,
        None if cfu is None else int(cfu),
        detected,
        rs_deci=None if rs_deci is None else int(rs_deci),
        phenols_ug_l=phenols,
        acetic_milli=None if acetic_milli is None else int(acetic_milli),
    )
    data["detected"] = detected
    data["organism_class"] = organism_class(organism)
    data["result_kind"] = "count" if cfu is not None else "qualitative"
    data["base_verdict"] = base_verdict(
        organism, context, None if cfu is None else int(cfu), detected
    )
    data["escalations"] = escalations
    data["established_above_cfu_per_ml"] = ESTABLISHED_ABOVE_CFU[organism]
    data["spoilage_above_cfu_per_ml"] = SPOILAGE_ABOVE_CFU[organism]
    data["ethylphenol_ug_l"] = ethylphenol
    data["ethylguaiacol_ug_l"] = ethylguaiacol
    data["volatile_phenols_ug_l"] = phenols
    data["phenol_threshold_ug_l"] = PHENOL_TAINT_UG_L
    data["phenolic_taint"] = phenols is not None and phenols >= PHENOL_TAINT_UG_L
    data["acetic_acid_g_l"] = (
        None if acetic_milli is None else format_scaled(int(acetic_milli), 1000)
    )
    data["acetic_working"] = (
        acetic_milli is not None and int(acetic_milli) >= ACETIC_WORKING_MILLI
    )
    data["residual_sugar_g_l"] = (
        None if rs_deci is None else format_scaled(int(rs_deci), 10)
    )
    data["sugar_risk"] = bool(
        detected
        and organism in REFERMENTERS
        and context != "fermenting"
        and rs_deci is not None
        and int(rs_deci) > SUGAR_RISK_DECI
    )
    return data


def treatment_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    lot_volume_ml = int(data.pop("lot_volume_ml"))
    data.pop("lot_status", None)
    data.pop("lot_style", None)
    kind = str(data["kind"])
    organism = str(data["organism"])
    pore = data.pop("pore_centi_um")
    dose_hl = data.pop("dose_centi_g_hl")
    dose_mg = data.pop("dose_mg_l")
    so2_target = data.pop("target_free_so2_deci_mg_l")
    ph_centi = data.pop("ph_centi")
    temp_deci = data.pop("temp_deci_c")
    uv_dose = data.pop("uv_dose_deci_mj_cm2")
    planned_product = data.pop("planned_product_centi_g")
    actual_product = data.pop("actual_product_centi_g")
    baseline_cfu = data.pop("baseline_cfu")
    baseline_detected = data.pop("baseline_detected")
    result_cfu = data.pop("result_cfu")
    result_detected = data.pop("result_detected")
    data["organism_class"] = organism_class(organism)
    data["pore_um"] = None if pore is None else format_scaled(int(pore), 100)
    data["pore_max_um"] = (
        format_scaled(PORE_MAX_CENTI_UM[organism_class(organism)], 100)
        if kind == "sterile_filtration"
        else None
    )
    data["dose_g_hl"] = None if dose_hl is None else format_scaled(int(dose_hl), 100)
    data["dose_mg_l"] = dose_mg
    data["target_free_so2_mg_l"] = (
        None if so2_target is None else format_scaled(int(so2_target), 10)
    )
    data["ph"] = None if ph_centi is None else format_scaled(int(ph_centi), 100)
    molecular = (
        molecular_milli(int(so2_target), int(ph_centi))
        if so2_target is not None and ph_centi is not None
        else None
    )
    data["molecular_so2_mg_l"] = (
        None if molecular is None else format_scaled(molecular, 1000)
    )
    data["molecular_floor_met"] = (
        None if molecular is None else molecular >= MOLECULAR_FLOOR_MILLI
    )
    data["temp_c"] = None if temp_deci is None else format_scaled(int(temp_deci), 10)
    data["uv_dose_mj_cm2"] = (
        None if uv_dose is None else format_scaled(int(uv_dose), 10)
    )
    data["planned_product_g"] = (
        None if planned_product is None else format_scaled(int(planned_product), 100)
    )
    data["actual_product_g"] = (
        None if actual_product is None else format_scaled(int(actual_product), 100)
    )
    data["baseline_cfu_per_ml"] = baseline_cfu
    data["baseline_detected"] = (
        None if baseline_detected is None else bool(baseline_detected)
    )
    data["result_cfu_per_ml"] = result_cfu
    data["result_detected"] = None if result_detected is None else bool(result_detected)
    data["blind"] = baseline_detected is None or not bool(baseline_detected)
    data["second_approver_required"] = data.get("baseline_verdict") == "spoilage_risk"
    log_reduction: float | None = None
    if baseline_cfu is not None and result_cfu is not None and int(baseline_cfu) > 0:
        # A zero retest is a reduction to the detection floor of
        # 1 cfu/mL, so the figure is a floor, not infinity.
        log_reduction = round(
            math.log10(int(baseline_cfu) / max(int(result_cfu), 1)), 2
        )
    data["log10_reduction"] = log_reduction
    data["cleared"] = None if result_detected is None else not bool(result_detected)
    if data.get("baseline_verdict") is None or data.get("result_verdict") is None:
        data["verdict_improved"] = None
    else:
        data["verdict_improved"] = VERDICTS.index(
            str(data["result_verdict"])
        ) < VERDICTS.index(str(data["baseline_verdict"]))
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


def organism_state(store: Store, lot_id: int, organism: str) -> dict[str, Any]:
    """One organism's derived state on one lot."""
    latest = _latest_test(store, lot_id, organism)
    latest_done = _latest_done_treatment(store, lot_id, organism)
    unverified = latest_done is not None and (
        latest is None
        or str(latest_done["done_on"]) > str(latest["measured_on"])
        or (
            str(latest_done["done_on"]) == str(latest["measured_on"])
            and latest_done["result_test_id"] != latest["id"]
        )
    )
    if unverified:
        state = "treated_unverified"
    elif latest is not None:
        state = _VERDICT_STATE[str(latest["verdict"])]
    else:
        state = "unmeasured"
    view = None if latest is None else test_view(latest)
    return {
        "organism": organism,
        "organism_class": organism_class(organism),
        "state": state,
        "latest_verdict": None if latest is None else latest["verdict"],
        "latest_test_code": None if latest is None else latest["code"],
        "latest_measured_on": None if latest is None else latest["measured_on"],
        "latest_cfu_per_ml": None if latest is None else latest["cfu_per_ml"],
        "phenolic_taint": bool(view and view["phenolic_taint"]),
        "latest_treatment_code": (None if latest_done is None else latest_done["code"]),
        "latest_treatment_done_on": (
            None if latest_done is None else latest_done["done_on"]
        ),
    }


def microbial_state(store: Store, lot_id: int) -> dict[str, Any]:
    """Derive a lot's microbial state from tests and treatments."""
    organisms = [organism_state(store, lot_id, name) for name in ORGANISMS]
    measured = [item for item in organisms if item["state"] != "unmeasured"]
    if not measured:
        state = "unmeasured"
        worst: dict[str, Any] | None = None
    else:
        worst = max(measured, key=lambda item: _STATE_RANK[str(item["state"])])
        state = str(worst["state"])
    latest = _latest_test(store, lot_id)
    return {
        "state": state,
        "worst_organism": None if worst is None else worst["organism"],
        "worst_verdict": None if worst is None else worst["latest_verdict"],
        "phenolic_taint": any(item["phenolic_taint"] for item in organisms),
        "organisms": organisms,
        "organisms_measured": sum(
            1 for item in organisms if item["latest_test_code"] is not None
        ),
        "latest_test": None if latest is None else test_view(latest),
    }


def add_test(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    organism = require_choice(args.organism, "organism", ORGANISMS)
    method = require_choice(args.method, "method", METHODS)
    context = require_choice(args.context, "context", CONTEXTS)
    lot_status = str(lot["status"])
    if lot_status == "archived":
        raise TransitionError(
            f"lot {lot['code']} is archived; there is nothing left" " to sample"
        )
    if lot_status == "bottled" and context != "bottled_check":
        raise TransitionError(
            f"lot {lot['code']} is bottled; only a bottled_check"
            f" test may be recorded on it, not {context}"
        )
    if lot_status != "bottled" and context == "bottled_check":
        raise TransitionError(
            f"lot {lot['code']} is {lot_status}, not bottled;"
            " a bottled_check test needs bottled wine"
        )
    cfu: int | None = None
    if args.cfu_per_ml is not None:
        cfu = parse_scaled(args.cfu_per_ml, "cfu-per-ml", 1, minimum=0, maximum=CFU_MAX)
    if method == "atp_swab" and cfu is not None:
        raise ValidationError(
            "an ATP swab gives relative light units, not a colony"
            " count; report it with --detected or --not-detected"
        )
    if args.detected and args.not_detected:
        raise ValidationError("state only one of --detected or --not-detected")
    if cfu is not None:
        detected = cfu > 0
        if args.detected and not detected:
            raise ValidationError(
                "cfu-per-ml 0 means not detected; it contradicts"
                " --detected -- recheck the bench numbers"
            )
        if args.not_detected and detected:
            raise ValidationError(
                f"cfu-per-ml {cfu} means detected; it contradicts"
                " --not-detected -- recheck the bench numbers"
            )
    elif args.detected:
        detected = True
    elif args.not_detected:
        detected = False
    else:
        raise ValidationError(
            "a test needs a result: --cfu-per-ml, or --detected /"
            " --not-detected for a qualitative method"
        )
    ethylphenol = _scaled(args.ethylphenol_ug_l, "ethylphenol-ug-l", 1, PHENOL_MAX_UG_L)
    ethylguaiacol = _scaled(
        args.ethylguaiacol_ug_l, "ethylguaiacol-ug-l", 1, PHENOL_MAX_UG_L
    )
    acetic_milli = _scaled(
        args.acetic_acid_g_l, "acetic-acid-g-l", 1000, ACETIC_MAX_MILLI
    )
    rs_deci = _scaled(args.residual_sugar_g_l, "residual-sugar-g-l", 10, RS_MAX_DECI)
    phenols = None
    if ethylphenol is not None or ethylguaiacol is not None:
        phenols = (ethylphenol or 0) + (ethylguaiacol or 0)
    measured_on = on_date(args)
    verdict, escalations = assess(
        organism,
        context,
        cfu,
        detected,
        rs_deci=rs_deci,
        phenols_ug_l=phenols,
        acetic_milli=acetic_milli,
    )
    duplicate = store.one(
        "SELECT code FROM microbial_tests WHERE lot_id = ?"
        " AND organism = ? AND measured_on = ? AND method = ?"
        " AND context = ? AND cfu_per_ml IS ? AND detected = ?"
        " AND ethylphenol_ug_l IS ? AND ethylguaiacol_ug_l IS ?"
        " AND acetic_milli_g_l IS ? AND rs_deci_g_l IS ?"
        " AND status = 'recorded'",
        (
            int(lot["id"]),
            organism,
            measured_on.isoformat(),
            method,
            context,
            cfu,
            int(detected),
            ethylphenol,
            ethylguaiacol,
            acetic_milli,
            rs_deci,
        ),
    )
    if duplicate is not None:
        raise ValidationError(
            f"test {duplicate['code']} already records {organism}"
            f" on lot {lot['code']} by {method} on"
            f" {measured_on.isoformat()} with the same result;"
            " void it to correct it"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO microbial_tests (code, lot_id, organism,"
                " measured_on, context, method, cfu_per_ml, detected,"
                " ethylphenol_ug_l, ethylguaiacol_ug_l,"
                " acetic_milli_g_l, rs_deci_g_l, verdict, lab, notes,"
                " created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    organism,
                    measured_on.isoformat(),
                    context,
                    method,
                    cfu,
                    int(detected),
                    ethylphenol,
                    ethylguaiacol,
                    acetic_milli,
                    rs_deci,
                    verdict,
                    optional_text(args.lab, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"microbial test {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "test.add",
            "microbial_tests",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            organism=organism,
            context=context,
            method=method,
            cfu_per_ml=cfu,
            detected=detected,
            volatile_phenols_ug_l=phenols,
            verdict=verdict,
            escalations=escalations,
        )
    return {
        "test": test_view(get_test(store, code)),
        "state": microbial_state(store, int(lot["id"]))["state"],
    }


def void_test(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_test(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"microbial test {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE microbial_tests SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "test.void",
            "microbial_tests",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            organism=row["organism"],
            reason=reason,
        )
    return {
        "test": test_view(get_test(store, args.code)),
        "state": microbial_state(store, int(row["lot_id"]))["state"],
    }


def list_tests(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _TEST_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.lot:
        sql += " AND t.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.organism:
        sql += " AND t.organism = ?"
        params.append(require_choice(args.organism, "organism", ORGANISMS))
    if args.method:
        sql += " AND t.method = ?"
        params.append(require_choice(args.method, "method", METHODS))
    if args.context:
        sql += " AND t.context = ?"
        params.append(require_choice(args.context, "context", CONTEXTS))
    if args.verdict:
        sql += " AND t.verdict = ?"
        params.append(require_choice(args.verdict, "verdict", VERDICTS))
    if not args.include_void:
        sql += " AND t.status = 'recorded'"
    rows = store.all(sql + " ORDER BY t.measured_on DESC, t.id DESC", tuple(params))
    return {"tests": [test_view(row) for row in rows]}


# Which parameter flags each treatment kind owns. Anything
# stated outside its kind is refused, so a plan can never
# silently carry two treatments at once.
_KIND_PARAMS = {
    "sterile_filtration": ("pore_um",),
    "chitosan": ("dose_g_hl",),
    "dmdc": ("dose_mg_l",),
    "lysozyme": ("dose_g_hl",),
    "so2_shock": ("target_free_so2_mg_l", "ph"),
    "heat_flash": ("temp_c", "seconds"),
    "uv_treatment": ("uv_dose_mj_cm2",),
}
_ALL_PARAMS = (
    "pore_um",
    "dose_g_hl",
    "dose_mg_l",
    "target_free_so2_mg_l",
    "ph",
    "temp_c",
    "seconds",
    "uv_dose_mj_cm2",
)


def plan_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    if lot["status"] in ("bottled", "archived"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; it cannot be" " microbially treated"
        )
    kind = require_choice(args.kind, "kind", TREATMENT_KINDS)
    organism = require_choice(args.organism, "organism", ORGANISMS)
    volume_ml = int(lot["volume_ml"])
    if volume_ml <= 0:
        raise ValidationError(
            f"lot {lot['code']} holds no wine; there is nothing to treat"
        )
    provided = {name for name in _ALL_PARAMS if getattr(args, name) is not None}
    stray = provided - set(_KIND_PARAMS[kind])
    if stray:
        flags = ", ".join("--" + name.replace("_", "-") for name in sorted(stray))
        raise ValidationError(f"{flags} does not belong to a {kind} treatment")
    missing = set(_KIND_PARAMS[kind]) - provided
    if missing:
        flags = ", ".join("--" + name.replace("_", "-") for name in sorted(missing))
        raise ValidationError(f"a {kind} treatment needs {flags}")
    override = optional_text(args.override_reason, max_len=500)
    gates: list[str] = []
    pore: int | None = None
    dose_hl: int | None = None
    dose_mg: int | None = None
    so2_target: int | None = None
    ph_centi: int | None = None
    temp_deci: int | None = None
    seconds: int | None = None
    uv_dose: int | None = None
    planned_product: int | None = None
    if kind == "sterile_filtration":
        pore = parse_scaled(
            args.pore_um,
            "pore-um",
            100,
            minimum=PORE_MIN_CENTI_UM,
            maximum=PORE_ABS_MAX_CENTI_UM,
        )
        pore_max = PORE_MAX_CENTI_UM[organism_class(organism)]
        if pore > pore_max:
            gates.append(
                f"a {format_scaled(pore, 100)} um membrane cannot"
                f" claim {organism} removal (at most"
                f" {format_scaled(pore_max, 100)} um for"
                f" {organism_class(organism)} targets)"
            )
    elif kind in ("chitosan", "lysozyme"):
        cap = CHITOSAN_CAP_CENTI_G_HL if kind == "chitosan" else LYSOZYME_CAP_CENTI_G_HL
        abs_max = (
            CHITOSAN_ABS_MAX_CENTI_G_HL
            if kind == "chitosan"
            else LYSOZYME_ABS_MAX_CENTI_G_HL
        )
        dose_hl = parse_scaled(
            args.dose_g_hl, "dose-g-hl", 100, minimum=1, maximum=abs_max
        )
        if dose_hl > cap:
            gates.append(
                f"a {kind} dose of {format_scaled(dose_hl, 100)} g/hL"
                f" exceeds the {format_scaled(cap, 100)} g/hL cap"
            )
        planned_product = dose_centi_g_per_hl(dose_hl, volume_ml)
        if kind == "chitosan" and organism != "brettanomyces":
            gates.append(
                f"chitosan is Brett-focused; targeting {organism}" " is off-label"
            )
        if kind == "lysozyme" and organism not in LACTIC_BACTERIA:
            raise ValidationError(
                f"lysozyme attacks lactic bacteria only; it does"
                f" nothing to {organism}"
            )
    elif kind == "dmdc":
        dose_mg = parse_scaled(
            args.dose_mg_l, "dose-mg-l", 1, minimum=1, maximum=DMDC_CAP_MG_L
        )
        if lot["status"] != "ready":
            raise TransitionError(
                f"DMDC is a bottling-line sterilant; lot"
                f" {lot['code']} is {lot['status']}, not ready --"
                " it is refused on fermenting and ageing wine"
            )
        planned_product = dose_centi_g_per_l(dose_mg, volume_ml)
    elif kind == "so2_shock":
        so2_target = parse_scaled(
            args.target_free_so2_mg_l,
            "target-free-so2-mg-l",
            10,
            minimum=1,
            maximum=SO2_TARGET_MAX_DECI,
        )
        ph_centi = parse_scaled(
            args.ph, "ph", 100, minimum=PH_MIN_CENTI, maximum=PH_MAX_CENTI
        )
        molecular = molecular_milli(so2_target, ph_centi)
        if molecular < MOLECULAR_FLOOR_MILLI:
            gates.append(
                f"free SO2 {format_scaled(so2_target, 10)} mg/L at"
                f" pH {format_scaled(ph_centi, 100)} is only"
                f" {format_scaled(molecular, 1000)} mg/L molecular,"
                " below the 0.5 mg/L protective floor; that is"
                " not a shock"
            )
    elif kind == "heat_flash":
        temp_deci = parse_scaled(
            args.temp_c,
            "temp-c",
            10,
            minimum=HEAT_MIN_DECI_C,
            maximum=HEAT_MAX_DECI_C,
        )
        seconds = require_int(
            parse_scaled(args.seconds, "seconds", 1),
            "seconds",
            minimum=1,
            maximum=HEAT_SECONDS_MAX,
        )
        if not HEAT_WORKING_MIN_DECI_C <= temp_deci <= HEAT_WORKING_MAX_DECI_C:
            gates.append(
                f"heat flash at {format_scaled(temp_deci, 10)} C is"
                " outside the 60-85 C working window"
            )
    else:  # uv_treatment
        uv_dose = parse_scaled(
            args.uv_dose_mj_cm2,
            "uv-dose-mj-cm2",
            10,
            minimum=1,
            maximum=UV_ABS_MAX_DECI_MJ_CM2,
        )
        if uv_dose > UV_CAP_DECI_MJ_CM2:
            gates.append(
                f"a UV dose of {format_scaled(uv_dose, 10)} mJ/cm2"
                " exceeds the 400 mJ/cm2 cap"
            )
    baseline = _latest_test(store, int(lot["id"]), organism)
    if baseline is None:
        gates.append(
            f"no {organism} test exists for lot {lot['code']};"
            " the treatment would be blind"
        )
    elif not baseline["detected"]:
        gates.append(
            f"the latest {organism} test on lot {lot['code']}"
            f" ({baseline['code']}) is not_detected; treating a"
            " clean lot is blind prophylaxis"
        )
    if gates and not override:
        raise ValidationError(
            "; ".join(gates) + "; record --override-reason if it" " is intended anyway"
        )
    planned_on = on_date(args)
    due_on = parse_date(args.due, "due") if args.due else None
    if due_on is not None and due_on < planned_on:
        raise ValidationError("due date must not be before the planned date")
    budget = _money(args.budget, "budget")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO microbial_treatments (code, lot_id,"
                " baseline_test_id, kind, organism, planned_on,"
                " due_on, pore_centi_um, dose_centi_g_hl, dose_mg_l,"
                " target_free_so2_deci_mg_l, ph_centi, temp_deci_c,"
                " duration_seconds, uv_dose_deci_mj_cm2,"
                " planned_product_centi_g, planned_by, budget_cents,"
                " override_reason, contractor, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    None if baseline is None else int(baseline["id"]),
                    kind,
                    organism,
                    planned_on.isoformat(),
                    due_on.isoformat() if due_on else None,
                    pore,
                    dose_hl,
                    dose_mg,
                    so2_target,
                    ph_centi,
                    temp_deci,
                    seconds,
                    uv_dose,
                    planned_product,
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
                exc, f"microbial treatment {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "treatment.plan",
            "microbial_treatments",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            kind=kind,
            organism=organism,
            baseline_test=None if baseline is None else baseline["code"],
            baseline_verdict=None if baseline is None else baseline["verdict"],
            planned_product_g=(
                None if planned_product is None else format_scaled(planned_product, 100)
            ),
            gates=gates,
            override_reason=override or None,
        )
    return {"treatment": treatment_view(get_treatment(store, code))}


def approve_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_treatment(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"treatment {row['code']} is {row['status']}, not planned"
        )
    approver = require_text(args.actor, "actor (--actor)")
    if row["baseline_verdict"] == "spoilage_risk" and approver == row["planned_by"]:
        raise TransitionError(
            f"treatment {row['code']} answers a spoilage_risk"
            f" {row['organism']} verdict; it must be approved by"
            f" someone other than its planner ({row['planned_by']})"
        )
    approved_on = on_date(args)
    if approved_on < parse_date(str(row["planned_on"])):
        raise ValidationError("approval must not predate planning")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE microbial_treatments SET status = 'approved',"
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
            "microbial_treatments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            kind=row["kind"],
            organism=row["organism"],
            approved_by=approver,
        )
    return {"treatment": treatment_view(get_treatment(store, args.code))}


def complete_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_treatment(store, args.code)
    if row["status"] != "approved":
        raise TransitionError(
            f"treatment {row['code']} is {row['status']}, not"
            " approved; approve it before completing it"
        )
    lot = get_lot(store, str(row["lot_code"]))
    if lot["status"] in ("bottled", "archived"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; it cannot be" " microbially treated"
        )
    done_on = on_date(args)
    if done_on < parse_date(str(row["approved_on"])):
        raise ValidationError("completion must not predate approval")
    result_id: int | None = None
    if args.result_test:
        result = get_test(store, args.result_test)
        if int(result["lot_id"]) != int(lot["id"]):
            raise ValidationError(
                f"result test {result['code']} belongs to lot"
                f" {result['lot_code']}, not {lot['code']}"
            )
        if result["organism"] != row["organism"]:
            raise ValidationError(
                f"result test {result['code']} is a"
                f" {result['organism']} test; it cannot verify a"
                f" {row['organism']} treatment"
            )
        if result["status"] == "void":
            raise TransitionError(
                f"result test {result['code']} is void; it cannot" " verify a treatment"
            )
        if str(result["measured_on"]) < str(row["planned_on"]):
            raise ValidationError(
                f"result test {result['code']} was measured"
                f" {result['measured_on']}, before the treatment"
                f" was planned on {row['planned_on']}; it cannot"
                " verify it"
            )
        if row["baseline_test_id"] is not None and int(result["id"]) == int(
            row["baseline_test_id"]
        ):
            raise ValidationError("the baseline test cannot also verify the treatment")
        result_id = int(result["id"])
    if args.actual_product_g is not None:
        actual_product: int | None = parse_scaled(
            args.actual_product_g, "actual-product-g", 100, minimum=1
        )
    else:
        actual_product = row["planned_product_centi_g"]
    actual_cost = _money(args.actual_cost, "actual-cost")
    if actual_cost is None:
        actual_cost = row["budget_cents"]
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE microbial_treatments SET status = 'done',"
            " done_on = ?, actual_product_centi_g = ?,"
            " actual_cost_cents = ?, result_test_id = ?"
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
            "microbial_treatments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            kind=row["kind"],
            organism=row["organism"],
            actual_product_g=(
                None if actual_product is None else format_scaled(actual_product, 100)
            ),
            actual_cost_cents=actual_cost,
            result_test=args.result_test,
        )
    return {
        "treatment": treatment_view(get_treatment(store, args.code)),
        "state": microbial_state(store, int(row["lot_id"]))["state"],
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
            "UPDATE microbial_treatments SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "treatment.cancel",
            "microbial_treatments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            kind=row["kind"],
            organism=row["organism"],
            reason=reason,
        )
    return {"treatment": treatment_view(get_treatment(store, args.code))}


def list_treatments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _TREATMENT_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.lot:
        sql += " AND tr.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.kind:
        sql += " AND tr.kind = ?"
        params.append(require_choice(args.kind, "kind", TREATMENT_KINDS))
    if args.organism:
        sql += " AND tr.organism = ?"
        params.append(require_choice(args.organism, "organism", ORGANISMS))
    if args.status:
        sql += " AND tr.status = ?"
        params.append(require_choice(args.status, "status", TREATMENT_STATUSES))
    rows = store.all(sql + " ORDER BY tr.planned_on DESC, tr.id DESC", tuple(params))
    return {"treatments": [treatment_view(row) for row in rows]}


def list_treatment_kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "treatments": [
            {
                "kind": "sterile_filtration",
                "parameters": ["pore_um"],
                "pore_max_um_yeast": format_scaled(PORE_MAX_CENTI_UM["yeast"], 100),
                "pore_max_um_bacteria": format_scaled(
                    PORE_MAX_CENTI_UM["bacteria"], 100
                ),
                "target_rule": "any organism; coarser membrane needs override",
            },
            {
                "kind": "chitosan",
                "parameters": ["dose_g_hl"],
                "dose_cap_g_hl": format_scaled(CHITOSAN_CAP_CENTI_G_HL, 100),
                "target_rule": "brettanomyces; other targets need override",
            },
            {
                "kind": "dmdc",
                "parameters": ["dose_mg_l"],
                "dose_cap_mg_l": DMDC_CAP_MG_L,
                "target_rule": "any organism; ready lots only, cap is hard",
            },
            {
                "kind": "lysozyme",
                "parameters": ["dose_g_hl"],
                "dose_cap_g_hl": format_scaled(LYSOZYME_CAP_CENTI_G_HL, 100),
                "target_rule": "lactic bacteria only",
            },
            {
                "kind": "so2_shock",
                "parameters": ["target_free_so2_mg_l", "ph"],
                "molecular_floor_mg_l": format_scaled(MOLECULAR_FLOOR_MILLI, 1000),
                "target_rule": "any organism; sub-floor shock needs override",
            },
            {
                "kind": "heat_flash",
                "parameters": ["temp_c", "seconds"],
                "working_window_c": [
                    format_scaled(HEAT_WORKING_MIN_DECI_C, 10),
                    format_scaled(HEAT_WORKING_MAX_DECI_C, 10),
                ],
                "target_rule": "any organism; outside window needs override",
            },
            {
                "kind": "uv_treatment",
                "parameters": ["uv_dose_mj_cm2"],
                "dose_cap_mj_cm2": format_scaled(UV_CAP_DECI_MJ_CM2, 10),
                "target_rule": "any organism; over cap needs override",
            },
        ],
        "organisms": [
            {
                "organism": organism,
                "organism_class": organism_class(organism),
                "established_above_cfu_per_ml": ESTABLISHED_ABOVE_CFU[organism],
                "spoilage_above_cfu_per_ml": SPOILAGE_ABOVE_CFU[organism],
            }
            for organism in ORGANISMS
        ],
    }


def _lot_spend(store: Store, lot_id: int) -> tuple[int, int]:
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM microbial_treatments WHERE lot_id = ? AND status = 'done'",
        (lot_id,),
    )
    planned = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0) FROM microbial_treatments"
        " WHERE lot_id = ? AND status IN ('planned', 'approved')",
        (lot_id,),
    )
    return int(spend or 0), int(planned or 0)


def show_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    state = microbial_state(store, int(lot["id"]))
    tests = [
        test_view(row)
        for row in store.all(
            _TEST_SELECT + " WHERE t.lot_id = ? AND t.status = 'recorded'"
            " ORDER BY t.measured_on DESC, t.id DESC",
            (int(lot["id"]),),
        )
    ]
    treatments = [
        treatment_view(row)
        for row in store.all(
            _TREATMENT_SELECT
            + " WHERE tr.lot_id = ? ORDER BY tr.planned_on DESC, tr.id DESC",
            (int(lot["id"]),),
        )
    ]
    spend, planned_budget = _lot_spend(store, int(lot["id"]))
    volume_ml = int(lot["volume_ml"])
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
        "worst_organism": state["worst_organism"],
        "worst_verdict": state["worst_verdict"],
        "phenolic_taint": state["phenolic_taint"],
        "organisms": state["organisms"],
        "organisms_measured": state["organisms_measured"],
        "latest_test": state["latest_test"],
        "tests": tests,
        "tests_recorded": len(tests),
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
        "cleared_treatments": sum(1 for item in treatments if item["cleared"]),
        "spend": format_money(spend),
        "planned_budget": format_money(planned_budget),
        "cost_per_litre": (
            format_money(spend * 1000 // volume_ml) if volume_ml else None
        ),
    }


def _lot_summary(store: Store, lot: sqlite3.Row) -> dict[str, Any]:
    state = microbial_state(store, int(lot["id"]))
    latest = state["latest_test"]
    return {
        "lot_code": lot["code"],
        "name": lot["name"],
        "vintage": int(lot["vintage"]),
        "style": lot["style"],
        "status": lot["status"],
        "volume_l": litres(int(lot["volume_ml"])),
        "state": state["state"],
        "worst_organism": state["worst_organism"],
        "worst_verdict": state["worst_verdict"],
        "phenolic_taint": state["phenolic_taint"],
        "organisms_measured": state["organisms_measured"],
        "latest_test_code": None if latest is None else latest["code"],
        "latest_measured_on": None if latest is None else latest["measured_on"],
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    lots = store.all(
        "SELECT * FROM wine_lots"
        " WHERE status IN ('must', 'fermenting', 'ageing', 'ready')"
        " ORDER BY code"
    )
    summaries = [_lot_summary(store, lot) for lot in lots]
    by_state = {state: 0 for state in ORGANISM_STATES}
    volume_by_state = {state: 0 for state in ORGANISM_STATES}
    for lot, summary in zip(lots, summaries, strict=True):
        state = str(summary["state"])
        by_state[state] += 1
        volume_by_state[state] += int(lot["volume_ml"])
    # Latest verdict per organism per lot, counted across the
    # cellar: how much Brett is established, not just how many
    # lots are in trouble for some reason or other.
    verdict_counts = {verdict: 0 for verdict in VERDICTS}
    for lot in lots:
        for organism in ORGANISMS:
            latest = _latest_test(store, int(lot["id"]), organism)
            if latest is not None:
                verdict_counts[str(latest["verdict"])] += 1
    pending = [
        treatment_view(row)
        for row in store.all(
            _TREATMENT_SELECT + " WHERE tr.status IN ('planned', 'approved')"
            " ORDER BY tr.due_on IS NULL, tr.due_on, tr.id"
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
    done = [
        treatment_view(row)
        for row in store.all(
            _TREATMENT_SELECT + " WHERE tr.status = 'done'"
            " ORDER BY tr.done_on DESC, tr.id DESC"
        )
    ]
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM microbial_treatments WHERE status = 'done'"
    )
    planned_budget = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0) FROM microbial_treatments"
        " WHERE status IN ('planned', 'approved')"
    )
    tests_recorded = store.scalar(
        "SELECT COUNT(*) FROM microbial_tests WHERE status = 'recorded'"
    )

    def _in_state(state: str) -> list[dict[str, Any]]:
        return [item for item in summaries if item["state"] == state]

    return {
        "as_of": as_of.isoformat(),
        "lots_considered": len(summaries),
        "lots_by_state": by_state,
        "volume_l_by_state": {
            state: litres(volume_by_state[state]) for state in ORGANISM_STATES
        },
        "verdict_counts": verdict_counts,
        "spoilage_risk_lots": _in_state("spoilage_risk"),
        "established_lots": _in_state("established"),
        "watch_lots": _in_state("watch"),
        "clean_lots": _in_state("clean"),
        "treated_unverified_lots": _in_state("treated_unverified"),
        "unmeasured_lots": _in_state("unmeasured"),
        "unmeasured_ageing_ready_lots": [
            item
            for item in summaries
            if item["state"] == "unmeasured" and item["status"] in ("ageing", "ready")
        ],
        "phenolic_taint_lots": [item for item in summaries if item["phenolic_taint"]],
        "pending_treatments": pending,
        "overdue_treatments": overdue,
        "due_within_7_days": due_soon,
        "treatment_history": done,
        "cleared_treatments": [item for item in done if item["cleared"]],
        "tests_recorded": int(tests_recorded or 0),
        "treatments_done": len(done),
        "spend": format_money(int(spend or 0)),
        "planned_budget": format_money(int(planned_budget or 0)),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "microbial", help="microbial lab tests and treatments"
    ).add_subparsers(dest="microbial_command", required=True)
    test = top.add_parser("test", help="microbial lab tests").add_subparsers(
        dest="test_command", required=True
    )
    p = test.add_parser("add", help="record a microbial lab test")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--organism", required=True, choices=ORGANISMS)
    p.add_argument("--method", required=True, choices=METHODS)
    p.add_argument("--context", required=True, choices=CONTEXTS)
    p.add_argument("--cfu-per-ml", help="count, cfu/mL; 0 is not detected")
    p.add_argument("--detected", action="store_true", help="qualitative detection")
    p.add_argument(
        "--not-detected", action="store_true", help="qualitative clean result"
    )
    p.add_argument("--ethylphenol-ug-l", help="4-ethylphenol, ug/L")
    p.add_argument("--ethylguaiacol-ug-l", help="4-ethylguaiacol, ug/L")
    p.add_argument("--acetic-acid-g-l", help="acetic acid, g/L")
    p.add_argument("--residual-sugar-g-l", help="residual sugar, g/L")
    p.add_argument("--lab")
    p.add_argument("--on", help="measured YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_test)
    p = test.add_parser("void", help="void a mistaken test")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_test)
    p = test.add_parser("list", help="list microbial tests")
    p.add_argument("--lot")
    p.add_argument("--organism", choices=ORGANISMS)
    p.add_argument("--method", choices=METHODS)
    p.add_argument("--context", choices=CONTEXTS)
    p.add_argument("--verdict", choices=VERDICTS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_tests)
    treatment = top.add_parser("treatment", help="microbial treatments").add_subparsers(
        dest="treatment_command", required=True
    )
    p = treatment.add_parser("plan", help="plan a microbial treatment")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--kind", required=True, choices=TREATMENT_KINDS)
    p.add_argument("--organism", required=True, choices=ORGANISMS)
    p.add_argument("--pore-um", help="sterile filtration membrane, um")
    p.add_argument("--dose-g-hl", help="chitosan/lysozyme dose, g/hL")
    p.add_argument("--dose-mg-l", help="DMDC dose, mg/L")
    p.add_argument("--target-free-so2-mg-l", help="SO2 shock target, mg/L")
    p.add_argument("--ph", help="wine pH for the SO2 shock")
    p.add_argument("--temp-c", help="heat flash temperature, C")
    p.add_argument("--seconds", help="heat flash duration, seconds")
    p.add_argument("--uv-dose-mj-cm2", help="UV dose, mJ/cm2")
    p.add_argument(
        "--override-reason",
        help="why a gated or blind treatment is intended",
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
    p.add_argument("--result-test", help="verifying retest")
    p.add_argument(
        "--actual-product-g",
        help="product actually used, g; defaults to the planned dose",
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
    p.add_argument("--kind", choices=TREATMENT_KINDS)
    p.add_argument("--organism", choices=ORGANISMS)
    p.add_argument("--status", choices=TREATMENT_STATUSES)
    p.set_defaults(handler=list_treatments)
    p = top.add_parser("treatments", help="treatment kinds, caps and bands")
    p.set_defaults(handler=list_treatment_kinds)
    p = top.add_parser("lot", help="one lot's microbial state and history")
    p.add_argument("--lot", required=True)
    p.set_defaults(handler=show_lot)
    p = top.add_parser("report", help="microbial stability across cellar lots")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
