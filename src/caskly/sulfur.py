"""Sulfur dioxide: readings, molecular protection and additions.

Free SO2 is the number the cellar writes on the tank, but it is
not the number that protects the wine. Only the molecular
fraction -- the part that stays un-ionised at wine pH -- crosses
microbial membranes and does the antimicrobial work, and that
fraction collapses as pH rises: 30 mg/L free is comfortable
protection at pH 3.4 and barely any at pH 3.8. This module
therefore judges every reading by its molecular SO2, never by
free SO2 alone, and computes the dose of an addition from the
lot's volume and the product's strength instead of leaving the
arithmetic to a whiteboard.

* Readings are point measurements on a lot, in a stated context
  (tank, barrel, racking, transfer, bottling line), by a stated
  method (aeration-oxidation, Ripper titration, enzymatic assay
  or plain titration). Free and total SO2 and the sample pH are
  recorded; bound SO2 (total minus free -- the part already
  spent on acetaldehyde, sugars and pigments, unavailable for
  protection) and molecular SO2 are derived, never typed in::

      molecular = free / (1 + 10 ** (pH - 1.81))

  where 1.81 is the first pKa of sulfurous acid. The verdict
  bands follow the cellar rule of thumb that 0.5 mg/L molecular
  is the minimum that reliably holds spoilage organisms in a
  clean, cool cellar, with 0.8 mg/L the usual bottling target
  above which the wine starts to taste of the protection
  itself: below 0.35 mg/L ``unprotected``, 0.35 up to 0.5
  ``marginal`` (some cover, none to spare for a warm week or a
  racking), 0.5 to 0.8 ``protected``, above 0.8 ``excessive``.
  The reading also derives the free SO2 that would reach
  0.5 mg/L molecular at the measured pH, so the next addition
  can be sized from the reading that condemned the lot. Total
  SO2 below free SO2 is refused -- the part cannot exceed the
  whole, so one of the two numbers is a bench error. A mistaken
  reading is voided with a reason, and the lot's state
  re-derives from the previous reading.
* Additions are planned against a lot in one of four forms,
  each with a stated strength assumption: potassium
  metabisulfite powder at 57.6% SO2 by mass (the stoichiometric
  yield of K2S2O5), sulfur dioxide gas at 100%, a liquid
  solution at 10% w/v (100 g of SO2 per litre of solution, so
  its dose is measured in millilitres, not grams) and
  effervescent metabisulfite tablets, assumed 2.00 g each at
  the same 57.6% and therefore dosed in whole tablets, rounded
  up -- half a fizzing tablet is not a dose. The winemaker
  states either the free-SO2 increase wanted or the target
  free SO2 to reach (which needs a baseline reading to measure
  the increase from); the product quantity is computed from
  the lot's current volume and rounded up to the centigram so
  the plan never underdoses by rounding. Two gates guard the
  plan. Adding to a lot whose latest reading is already
  ``excessive`` needs an override reason -- more sulfur on a
  wine that already tastes of it is a decision, not a routine.
  And the projected total SO2 (baseline total plus the whole
  addition, since binding spends free SO2 but never removes
  total) must stay under the house ceiling for the lot's
  style -- 200 mg/L for red and fortified, 250 for white, rose
  and sparkling, 300 for dessert, following the usual legal
  maxima for dry red, dry white and sweet wines -- unless an
  override reason is recorded. Completion may cite the
  verifying reading, which must belong to the lot and postdate
  the plan; the actual free increase against the baseline and
  the binding loss (the share of the added SO2 that bound
  instead of staying free, typically a third to a half in a
  young wine) are derived from it, never asserted.
* A lot's sulfur state is derived, never stored: the latest
  recorded reading's verdict, ``treated_unverified`` when a
  finished addition postdates that reading (dosed is not the
  same as proven -- SO2 needs days to equilibrate before a
  reading means anything), or ``unmeasured``. Bottled and
  archived lots can neither be measured nor dosed here: once
  the wine is in glass its SO2 story belongs to bottling QC.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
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

CONTEXTS = ("tank", "barrel", "racking", "transfer", "bottling", "other")
METHODS = ("aeration_oxidation", "ripper", "enzymatic", "titration")
VERDICTS = ("unprotected", "marginal", "protected", "excessive")
READING_STATUSES = ("recorded", "void")
FORMS = (
    "potassium_metabisulfite",
    "sulfur_dioxide_gas",
    "liquid_solution",
    "effervescent_tablet",
)
ADDITION_STATUSES = ("planned", "done", "cancelled")
SULFUR_STATES = (
    "unprotected",
    "marginal",
    "protected",
    "excessive",
    "treated_unverified",
    "unmeasured",
)
CLOSED_LOT_STATUSES = ("bottled", "archived")
REPORT_LOT_STATUSES = ("ageing", "ready")

# Molecular verdict bands in milli-mg/L. The protected floor is
# the 0.5 mg/L rule of thumb; the excessive line is the 0.8 mg/L
# bottling target, past which sulfur shows in the glass.
MARGINAL_MIN_MILLI = 350
PROTECTED_MIN_MILLI = 500
PROTECTED_MAX_MILLI = 800
# First pKa of sulfurous acid, x100: the pH at which half the
# free SO2 would be molecular.
PKA_CENTI = 181
# Reading bounds in deci-mg/L and centi-pH. Free SO2 past
# 300 mg/L or total past 500 is a bench error, not a wine; pH
# outside 2.50-4.50 is not wine either.
FREE_MAX_DECI = 3000
TOTAL_MAX_DECI = 5000
PH_MIN_CENTI = 250
PH_MAX_CENTI = 450
# One addition may aim at most 100 mg/L of free increase: past
# that the wine needs a bench trial and a blending conversation,
# not a bigger scoop.
TARGET_INCREASE_MAX_DECI = 1000
# House total-SO2 ceilings in deci-mg/L by lot style, following
# the usual legal maxima (dry red, dry white/rose/sparkling,
# sweet). A plan projecting past the ceiling needs an override.
TOTAL_CEILING_DECI = {
    "red": 2000,
    "fortified": 2000,
    "white": 2500,
    "rose": 2500,
    "sparkling": 2500,
    "dessert": 3000,
}
# Product strengths in per-mille SO2 by mass. KMBS yields 57.6%
# stoichiometrically; gas is pure; the liquid is 10% w/v and is
# handled in millilitres below; tablets are KMBS in 2.00 g
# effervescent form and dose in whole tablets.
STRENGTH_PER_MILLE = {
    "potassium_metabisulfite": 576,
    "sulfur_dioxide_gas": 1000,
    "effervescent_tablet": 576,
}
LIQUID_MG_PER_ML = 100
TABLET_CENTI_G = 200
# Binding loss above this share of the addition is flagged in
# the view: the wine is binding hard (young, high acetaldehyde
# or sugar) and the next dose should expect it.
HIGH_BINDING_LOSS_PCT = 50.0

_audit = entity_auditor("sulfur")


def molecular_milli(free_deci: int, ph_centi: int) -> int:
    """Molecular SO2 in milli-mg/L from free SO2 and pH.

    ``free / (1 + 10 ** (pH - 1.81))``, rounded to the nearest
    milli-mg/L so verdict boundaries are exact and testable.
    """
    free_mg_l = free_deci / 10
    ph = ph_centi / 100
    return round(free_mg_l / (1 + 10 ** (ph - PKA_CENTI / 100)) * 1000)


def molecular_verdict(milli: int) -> str:
    """Verdict band for molecular SO2, milli-mg/L."""
    if milli < MARGINAL_MIN_MILLI:
        return "unprotected"
    if milli < PROTECTED_MIN_MILLI:
        return "marginal"
    if milli <= PROTECTED_MAX_MILLI:
        return "protected"
    return "excessive"


def free_for_molecular_deci(target_milli: int, ph_centi: int) -> int:
    """Free SO2 (deci-mg/L) that yields a molecular target at a pH.

    The inverse of :func:`molecular_milli`, rounded up so the
    recommendation never undershoots the target it names.
    """
    ph = ph_centi / 100
    free_mg_l = target_milli / 1000 * (1 + 10 ** (ph - PKA_CENTI / 100))
    deci = int(free_mg_l * 10)
    return deci + (1 if free_mg_l * 10 > deci else 0)


def dose(form: str, target_increase_deci: int, volume_ml: int) -> tuple[int, int]:
    """(product centi-units, SO2 milli-g) for a planned addition.

    The SO2 mass follows from the increase and the lot volume;
    the product quantity from the form's strength, rounded up
    to the centigram (or whole tablet) so rounding never
    underdoses. Liquid solution is measured in centi-millilitres
    at 100 mg of SO2 per millilitre; every other form in
    centigrams. The SO2 actually delivered is re-derived from
    the rounded product quantity, so a tablet-rounded plan
    honestly shows the slightly larger dose it will give.
    """
    # deci-mg/L * ml -> milli-g: (deci/10 mg/L) * (ml/1000 L)
    # is deci*ml/10000 mg, and a milli-g is a milligram.
    so2_milli = -(-target_increase_deci * volume_ml // 10000)
    if form == "liquid_solution":
        # 100 mg/ml: centi-ml = milli-g * 100 / 100 = milli-g.
        product_centi = -(-so2_milli * 100 // LIQUID_MG_PER_ML)
        return product_centi, product_centi * LIQUID_MG_PER_ML // 100
    strength = STRENGTH_PER_MILLE[form]
    product_centi = -(-so2_milli * 100 // strength)
    if form == "effervescent_tablet":
        product_centi = -(-product_centi // TABLET_CENTI_G) * TABLET_CENTI_G
    return product_centi, product_centi * strength // 100


def so2_from_product(form: str, product_centi: int) -> int:
    """SO2 milli-g delivered by a product quantity, by form."""
    if form == "liquid_solution":
        return product_centi * LIQUID_MG_PER_ML // 100
    return product_centi * STRENGTH_PER_MILLE[form] // 100


def product_unit(form: str) -> str:
    """Unit the product quantity is measured in, by form."""
    return "ml" if form == "liquid_solution" else "g"


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def _deci(value: str | None, field: str, maximum: int) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 10, minimum=0, maximum=maximum)


def _require_open_lot(lot: sqlite3.Row, action: str) -> None:
    if lot["status"] in CLOSED_LOT_STATUSES:
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; it cannot be {action}"
        )


_READING_SELECT = (
    "SELECT r.*, l.code AS lot_code, l.status AS lot_status,"
    " l.style AS lot_style"
    " FROM sulfur_readings r JOIN wine_lots l ON l.id = r.lot_id"
)
_ADDITION_SELECT = (
    "SELECT a.*, l.code AS lot_code, l.status AS lot_status,"
    " l.style AS lot_style, l.volume_ml AS lot_volume_ml,"
    " b.code AS baseline_code,"
    " b.free_deci_mg_l AS baseline_free_deci,"
    " b.total_deci_mg_l AS baseline_total_deci,"
    " v.code AS result_code, v.free_deci_mg_l AS result_free_deci,"
    " v.total_deci_mg_l AS result_total_deci,"
    " v.verdict AS result_verdict"
    " FROM sulfur_additions a JOIN wine_lots l ON l.id = a.lot_id"
    " LEFT JOIN sulfur_readings b ON b.id = a.baseline_reading_id"
    " LEFT JOIN sulfur_readings v ON v.id = a.result_reading_id"
)


def get_reading(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _READING_SELECT, ref, "sulfur reading", key="r.code")


def get_addition(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _ADDITION_SELECT, ref, "sulfur addition", key="a.code")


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


def _latest_done_addition(store: Store, lot_id: int) -> sqlite3.Row | None:
    return store.one(
        _ADDITION_SELECT + " WHERE a.lot_id = ? AND a.status = 'done'"
        " ORDER BY a.done_on DESC, a.id DESC LIMIT 1",
        (lot_id,),
    )


def sulfur_state(store: Store, lot_id: int) -> dict[str, Any]:
    """Derive a lot's sulfur state from readings and additions."""
    latest = _latest_reading(store, lot_id)
    latest_done = _latest_done_addition(store, lot_id)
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
        state = str(latest["verdict"])
    else:
        state = "unmeasured"
    trend_deci: int | None = None
    molecular_trend_milli: int | None = None
    if latest is not None:
        previous = _previous_reading(store, lot_id, int(latest["id"]))
        if previous is not None:
            trend_deci = int(latest["free_deci_mg_l"]) - int(previous["free_deci_mg_l"])
            molecular_trend_milli = molecular_milli(
                int(latest["free_deci_mg_l"]), int(latest["ph_centi"])
            ) - molecular_milli(
                int(previous["free_deci_mg_l"]), int(previous["ph_centi"])
            )
    return {
        "state": state,
        "latest_reading": None if latest is None else reading_view(latest),
        "latest_addition": (
            None if latest_done is None else addition_view(latest_done)
        ),
        "trend_free_mg_l": (
            None if trend_deci is None else format_scaled(trend_deci, 10)
        ),
        "trend_molecular_mg_l": (
            None
            if molecular_trend_milli is None
            else format_scaled(molecular_trend_milli, 1000)
        ),
    }


def reading_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("lot_status", None)
    style = str(data.pop("lot_style"))
    free_deci = int(data.pop("free_deci_mg_l"))
    total_deci = int(data.pop("total_deci_mg_l"))
    ph_centi = int(data.pop("ph_centi"))
    milli = molecular_milli(free_deci, ph_centi)
    ceiling_deci = TOTAL_CEILING_DECI[style]
    needed_deci = free_for_molecular_deci(PROTECTED_MIN_MILLI, ph_centi)
    data["free_mg_l"] = format_scaled(free_deci, 10)
    data["total_mg_l"] = format_scaled(total_deci, 10)
    data["bound_mg_l"] = format_scaled(total_deci - free_deci, 10)
    data["ph"] = format_scaled(ph_centi, 100)
    data["molecular_mg_l"] = format_scaled(milli, 1000)
    data["free_percent_of_total"] = (
        round(free_deci * 100 / total_deci, 1) if total_deci else None
    )
    data["free_for_protected_mg_l"] = format_scaled(needed_deci, 10)
    data["additional_free_needed_mg_l"] = format_scaled(
        max(0, needed_deci - free_deci), 10
    )
    data["total_ceiling_mg_l"] = format_scaled(ceiling_deci, 10)
    data["headroom_to_ceiling_mg_l"] = format_scaled(ceiling_deci - total_deci, 10)
    data["over_ceiling"] = total_deci > ceiling_deci
    return data


def addition_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    lot_volume_ml = int(data.pop("lot_volume_ml"))
    data.pop("lot_status", None)
    style = str(data.pop("lot_style"))
    form = str(data["form"])
    target_increase = int(data.pop("target_increase_deci_mg_l"))
    target_free = data.pop("target_free_deci_mg_l")
    planned_product = int(data.pop("planned_product_centi"))
    actual_product = data.pop("actual_product_centi")
    planned_so2 = int(data.pop("planned_so2_milli_g"))
    actual_so2 = data.pop("actual_so2_milli_g")
    baseline_free = data.pop("baseline_free_deci")
    baseline_total = data.pop("baseline_total_deci")
    result_free = data.pop("result_free_deci")
    result_total = data.pop("result_total_deci")
    data["target_increase_mg_l"] = format_scaled(target_increase, 10)
    data["target_free_mg_l"] = (
        None if target_free is None else format_scaled(int(target_free), 10)
    )
    data["product_unit"] = product_unit(form)
    data["planned_product"] = format_scaled(planned_product, 100)
    data["actual_product"] = (
        None if actual_product is None else format_scaled(int(actual_product), 100)
    )
    data["tablets"] = (
        planned_product // TABLET_CENTI_G if form == "effervescent_tablet" else None
    )
    data["planned_so2_g"] = format_scaled(planned_so2, 1000)
    data["actual_so2_g"] = (
        None if actual_so2 is None else format_scaled(int(actual_so2), 1000)
    )
    data["baseline_free_mg_l"] = (
        None if baseline_free is None else format_scaled(int(baseline_free), 10)
    )
    data["baseline_total_mg_l"] = (
        None if baseline_total is None else format_scaled(int(baseline_total), 10)
    )
    data["result_free_mg_l"] = (
        None if result_free is None else format_scaled(int(result_free), 10)
    )
    data["result_total_mg_l"] = (
        None if result_total is None else format_scaled(int(result_total), 10)
    )
    # The whole addition lands in total SO2 whether it binds or
    # not, so the projection is baseline total plus the dose
    # expressed back in mg/L of lot volume.
    expected_deci = (
        round(planned_so2 * 10000 / lot_volume_ml) if lot_volume_ml else None
    )
    data["expected_increase_mg_l"] = (
        None if expected_deci is None else format_scaled(expected_deci, 10)
    )
    projected_deci = (
        int(baseline_total) + expected_deci
        if baseline_total is not None and expected_deci is not None
        else None
    )
    ceiling_deci = TOTAL_CEILING_DECI[style]
    data["projected_total_mg_l"] = (
        None if projected_deci is None else format_scaled(projected_deci, 10)
    )
    data["total_ceiling_mg_l"] = format_scaled(ceiling_deci, 10)
    data["over_ceiling"] = (
        None if projected_deci is None else projected_deci > ceiling_deci
    )
    actual_increase_deci: int | None = None
    if baseline_free is not None and result_free is not None:
        actual_increase_deci = int(result_free) - int(baseline_free)
    data["actual_free_increase_mg_l"] = (
        None
        if actual_increase_deci is None
        else format_scaled(actual_increase_deci, 10)
    )
    delivered_deci = (
        round(int(actual_so2) * 10000 / lot_volume_ml)
        if actual_so2 is not None and lot_volume_ml
        else expected_deci
    )
    binding_loss: float | None = None
    if actual_increase_deci is not None and delivered_deci:
        binding_loss = round(
            (delivered_deci - actual_increase_deci) * 100 / delivered_deci,
            1,
        )
    data["binding_loss_pct"] = binding_loss
    data["high_binding_loss"] = (
        binding_loss is not None and binding_loss > HIGH_BINDING_LOSS_PCT
    )
    if result_free is None:
        data["target_met"] = None
    elif target_free is not None:
        data["target_met"] = int(result_free) >= int(target_free)
    elif actual_increase_deci is not None:
        data["target_met"] = actual_increase_deci >= target_increase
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
    if data["status"] == "planned" and data.get("due_on"):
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
            f"{role} reading {reading['code']} is void; it cannot" " anchor sulfur work"
        )


def add_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "sulfur-measured")
    context = require_choice(args.context, "context", CONTEXTS)
    method = require_choice(args.method, "method", METHODS)
    free_deci = _deci(args.free_mg_l, "free-mg-l", FREE_MAX_DECI)
    if free_deci is None:
        raise ValidationError("a reading needs --free-mg-l")
    total_deci = _deci(args.total_mg_l, "total-mg-l", TOTAL_MAX_DECI)
    if total_deci is None:
        raise ValidationError("a reading needs --total-mg-l")
    if total_deci < free_deci:
        raise ValidationError(
            f"total SO2 {format_scaled(total_deci, 10)} mg/L is below"
            f" free SO2 {format_scaled(free_deci, 10)} mg/L; the part"
            " cannot exceed the whole -- recheck the bench numbers"
        )
    ph_centi = parse_scaled(
        args.ph, "ph", 100, minimum=PH_MIN_CENTI, maximum=PH_MAX_CENTI
    )
    measured_on = on_date(args)
    milli = molecular_milli(free_deci, ph_centi)
    verdict = molecular_verdict(milli)
    duplicate = store.one(
        "SELECT code FROM sulfur_readings WHERE lot_id = ?"
        " AND measured_on = ? AND context = ?"
        " AND free_deci_mg_l = ? AND total_deci_mg_l = ?"
        " AND ph_centi = ? AND status = 'recorded'",
        (
            int(lot["id"]),
            measured_on.isoformat(),
            context,
            free_deci,
            total_deci,
            ph_centi,
        ),
    )
    if duplicate is not None:
        raise ValidationError(
            f"reading {duplicate['code']} already records"
            f" {format_scaled(free_deci, 10)} mg/L free for lot"
            f" {lot['code']} in {context} on"
            f" {measured_on.isoformat()}; void it to correct it"
        )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO sulfur_readings (code, lot_id,"
                " measured_on, context, method, free_deci_mg_l,"
                " total_deci_mg_l, ph_centi, verdict, instrument,"
                " notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    measured_on.isoformat(),
                    context,
                    method,
                    free_deci,
                    total_deci,
                    ph_centi,
                    verdict,
                    optional_text(args.instrument, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"sulfur reading {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "reading.add",
            "sulfur_readings",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            context=context,
            method=method,
            free_mg_l=format_scaled(free_deci, 10),
            total_mg_l=format_scaled(total_deci, 10),
            molecular_mg_l=format_scaled(milli, 1000),
            verdict=verdict,
        )
    return {
        "reading": reading_view(get_reading(store, code)),
        "state": sulfur_state(store, int(lot["id"]))["state"],
    }


def void_reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_reading(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"sulfur reading {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE sulfur_readings SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "reading.void",
            "sulfur_readings",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {
        "reading": reading_view(get_reading(store, args.code)),
        "state": sulfur_state(store, int(row["lot_id"]))["state"],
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
    if args.verdict:
        sql += " AND r.verdict = ?"
        params.append(require_choice(args.verdict, "verdict", VERDICTS))
    if not args.include_void:
        sql += " AND r.status = 'recorded'"
    rows = store.all(sql + " ORDER BY r.measured_on DESC, r.id DESC", tuple(params))
    return {"readings": [reading_view(row) for row in rows]}


def plan_addition(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "sulfur-dosed")
    form = require_choice(args.form, "form", FORMS)
    volume_ml = int(lot["volume_ml"])
    if volume_ml <= 0:
        raise ValidationError(
            f"lot {lot['code']} holds no wine; there is nothing to dose"
        )
    baseline: sqlite3.Row | None = None
    if args.reading:
        baseline = get_reading(store, args.reading)
        _check_reading_anchor(baseline, lot, "baseline")
    else:
        baseline = _latest_reading(store, int(lot["id"]))
    increase = _deci(
        args.target_increase_mg_l,
        "target-increase-mg-l",
        TARGET_INCREASE_MAX_DECI,
    )
    target_free = _deci(args.target_free_mg_l, "target-free-mg-l", FREE_MAX_DECI)
    if (increase is None) == (target_free is None):
        raise ValidationError(
            "state exactly one of --target-increase-mg-l or" " --target-free-mg-l"
        )
    if target_free is not None:
        if baseline is None:
            raise ValidationError(
                "a target free SO2 needs a baseline reading to"
                " measure the increase from; record one or state"
                " --target-increase-mg-l instead"
            )
        increase = target_free - int(baseline["free_deci_mg_l"])
        if increase <= 0:
            raise ValidationError(
                f"lot {lot['code']} already measures"
                f" {format_scaled(int(baseline['free_deci_mg_l']), 10)}"
                " mg/L free, at or past the target"
                f" {format_scaled(target_free, 10)} mg/L; there is"
                " no increase to dose"
            )
        if increase > TARGET_INCREASE_MAX_DECI:
            raise ValidationError(
                "target-increase-mg-l must be at most"
                f" {format_scaled(TARGET_INCREASE_MAX_DECI, 10)}"
            )
    if increase is None:  # pragma: no cover - one target was stated
        raise ValidationError("state a target for the addition")
    if increase <= 0:
        raise ValidationError("target-increase-mg-l must be above zero")
    product_centi, so2_milli = dose(form, increase, volume_ml)
    override = optional_text(args.override_reason, max_len=500)
    latest = _latest_reading(store, int(lot["id"]))
    if latest is not None and latest["verdict"] == "excessive" and not override:
        raise ValidationError(
            f"lot {lot['code']} last measured"
            f" {format_scaled(int(latest['free_deci_mg_l']), 10)}"
            " mg/L free, already excessive molecular SO2; record"
            " --override-reason if the addition is intended anyway"
        )
    if baseline is not None and not override:
        expected_deci = round(so2_milli * 10000 / volume_ml)
        projected_deci = int(baseline["total_deci_mg_l"]) + expected_deci
        ceiling_deci = TOTAL_CEILING_DECI[str(lot["style"])]
        if projected_deci > ceiling_deci:
            raise ValidationError(
                f"the addition projects total SO2 to"
                f" {format_scaled(projected_deci, 10)} mg/L, past the"
                f" {format_scaled(ceiling_deci, 10)} mg/L ceiling for"
                f" a {lot['style']} lot; record --override-reason if"
                " the addition is intended anyway"
            )
    planned_on = on_date(args)
    due_on = parse_date(args.due, "due") if args.due else None
    if due_on is not None and due_on < planned_on:
        raise ValidationError("due date must not be before the planned date")
    budget = _money(args.budget, "budget")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO sulfur_additions (code, lot_id,"
                " baseline_reading_id, form, planned_on, due_on,"
                " target_increase_deci_mg_l, target_free_deci_mg_l,"
                " planned_product_centi, planned_so2_milli_g,"
                " budget_cents, override_reason, contractor, notes,"
                " created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    None if baseline is None else int(baseline["id"]),
                    form,
                    planned_on.isoformat(),
                    due_on.isoformat() if due_on else None,
                    increase,
                    target_free,
                    product_centi,
                    so2_milli,
                    budget,
                    override,
                    optional_text(args.contractor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"sulfur addition {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "addition.plan",
            "sulfur_additions",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            form=form,
            target_increase_mg_l=format_scaled(increase, 10),
            planned_product=format_scaled(product_centi, 100),
            product_unit=product_unit(form),
            planned_so2_g=format_scaled(so2_milli, 1000),
            override_reason=override or None,
        )
    return {"addition": addition_view(get_addition(store, code))}


def complete_addition(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_addition(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(f"addition {row['code']} is {row['status']}, not planned")
    lot = get_lot(store, str(row["lot_code"]))
    _require_open_lot(lot, "sulfur-dosed")
    done_on = on_date(args)
    if done_on < parse_date(str(row["planned_on"])):
        raise ValidationError("completion must not predate planning")
    result_id: int | None = None
    if args.result_reading:
        result = get_reading(store, args.result_reading)
        _check_reading_anchor(result, lot, "result")
        if str(result["measured_on"]) < str(row["planned_on"]):
            raise ValidationError(
                f"result reading {result['code']} was measured"
                f" {result['measured_on']}, before the addition was"
                f" planned on {row['planned_on']}; it cannot verify it"
            )
        if row["baseline_reading_id"] is not None and int(result["id"]) == int(
            row["baseline_reading_id"]
        ):
            raise ValidationError(
                "the baseline reading cannot also verify the addition"
            )
        result_id = int(result["id"])
    form = str(row["form"])
    if args.actual_product is not None:
        actual_product = parse_scaled(
            args.actual_product, "actual-product", 100, minimum=1
        )
        if form == "effervescent_tablet" and actual_product % TABLET_CENTI_G:
            raise ValidationError(
                "effervescent tablets dose in whole 2 g tablets;"
                " --actual-product must be a multiple of 2"
            )
    else:
        actual_product = int(row["planned_product_centi"])
    actual_so2 = so2_from_product(form, actual_product)
    actual_cost = _money(args.actual_cost, "actual-cost")
    if actual_cost is None:
        actual_cost = row["budget_cents"]
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE sulfur_additions SET status = 'done',"
            " done_on = ?, actual_product_centi = ?,"
            " actual_so2_milli_g = ?, actual_cost_cents = ?,"
            " result_reading_id = ? WHERE id = ?",
            (
                done_on.isoformat(),
                actual_product,
                actual_so2,
                actual_cost,
                result_id,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "addition.done",
            "sulfur_additions",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            form=form,
            actual_product=format_scaled(actual_product, 100),
            product_unit=product_unit(form),
            actual_so2_g=format_scaled(actual_so2, 1000),
            actual_cost_cents=actual_cost,
            result_reading=args.result_reading,
        )
    return {
        "addition": addition_view(get_addition(store, args.code)),
        "state": sulfur_state(store, int(row["lot_id"]))["state"],
    }


def cancel_addition(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_addition(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(f"addition {row['code']} is {row['status']}, not planned")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE sulfur_additions SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "addition.cancel",
            "sulfur_additions",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"addition": addition_view(get_addition(store, args.code))}


def list_additions(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _ADDITION_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.lot:
        sql += " AND a.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.form:
        sql += " AND a.form = ?"
        params.append(require_choice(args.form, "form", FORMS))
    if args.status:
        sql += " AND a.status = ?"
        params.append(require_choice(args.status, "status", ADDITION_STATUSES))
    rows = store.all(sql + " ORDER BY a.planned_on DESC, a.id DESC", tuple(params))
    return {"additions": [addition_view(row) for row in rows]}


def _lot_spend(store: Store, lot_id: int) -> tuple[int, int]:
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM sulfur_additions WHERE lot_id = ? AND status = 'done'",
        (lot_id,),
    )
    planned = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0)"
        " FROM sulfur_additions WHERE lot_id = ? AND status = 'planned'",
        (lot_id,),
    )
    return int(spend or 0), int(planned or 0)


def _binding_losses(additions: list[dict[str, Any]]) -> list[float]:
    return [
        float(item["binding_loss_pct"])
        for item in additions
        if item["binding_loss_pct"] is not None
    ]


def show_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    state = sulfur_state(store, int(lot["id"]))
    readings = [
        reading_view(row)
        for row in store.all(
            _READING_SELECT + " WHERE r.lot_id = ? AND r.status = 'recorded'"
            " ORDER BY r.measured_on DESC, r.id DESC",
            (int(lot["id"]),),
        )
    ]
    additions = [
        addition_view(row)
        for row in store.all(
            _ADDITION_SELECT
            + " WHERE a.lot_id = ? ORDER BY a.planned_on DESC, a.id DESC",
            (int(lot["id"]),),
        )
    ]
    spend, planned_budget = _lot_spend(store, int(lot["id"]))
    volume_ml = int(lot["volume_ml"])
    so2_added_milli = sum(
        parse_scaled(str(item["actual_so2_g"]), "so2", 1000)
        for item in additions
        if item["status"] == "done" and item["actual_so2_g"] is not None
    )
    losses = _binding_losses(additions)
    return {
        "lot": {
            "code": lot["code"],
            "name": lot["name"],
            "vintage": int(lot["vintage"]),
            "style": lot["style"],
            "status": lot["status"],
            "volume_l": litres(volume_ml),
            "variety_name": lot["variety_name"],
        },
        "state": state["state"],
        "latest_reading": state["latest_reading"],
        "latest_addition": state["latest_addition"],
        "trend_free_mg_l": state["trend_free_mg_l"],
        "trend_molecular_mg_l": state["trend_molecular_mg_l"],
        "total_ceiling_mg_l": format_scaled(TOTAL_CEILING_DECI[str(lot["style"])], 10),
        "readings": readings,
        "readings_recorded": len(readings),
        "additions": additions,
        "additions_planned": sum(
            1 for item in additions if item["status"] == "planned"
        ),
        "additions_done": sum(1 for item in additions if item["status"] == "done"),
        "additions_cancelled": sum(
            1 for item in additions if item["status"] == "cancelled"
        ),
        "so2_added_g": format_scaled(so2_added_milli, 1000),
        "average_binding_loss_pct": (
            round(sum(losses) / len(losses), 1) if losses else None
        ),
        "spend": format_money(spend),
        "planned_budget": format_money(planned_budget),
        "cost_per_litre": (
            format_money(spend * 1000 // volume_ml) if volume_ml else None
        ),
    }


def _lot_summary(store: Store, lot: sqlite3.Row) -> dict[str, Any]:
    state = sulfur_state(store, int(lot["id"]))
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
        "latest_free_mg_l": None if latest is None else latest["free_mg_l"],
        "latest_total_mg_l": (None if latest is None else latest["total_mg_l"]),
        "latest_molecular_mg_l": (None if latest is None else latest["molecular_mg_l"]),
        "latest_ph": None if latest is None else latest["ph"],
        "latest_measured_on": (None if latest is None else latest["measured_on"]),
        "over_ceiling": None if latest is None else latest["over_ceiling"],
        "trend_free_mg_l": state["trend_free_mg_l"],
        "trend_molecular_mg_l": state["trend_molecular_mg_l"],
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    lots = store.all(
        "SELECT * FROM wine_lots WHERE status IN ('ageing', 'ready')" " ORDER BY code"
    )
    summaries = [_lot_summary(store, lot) for lot in lots]
    by_state = {state: 0 for state in SULFUR_STATES}
    volume_by_state = {state: 0 for state in SULFUR_STATES}
    for lot, summary in zip(lots, summaries, strict=True):
        state = str(summary["state"])
        by_state[state] += 1
        volume_by_state[state] += int(lot["volume_ml"])
    overdue = [
        addition_view(row)
        for row in store.all(
            _ADDITION_SELECT + " WHERE a.status = 'planned' AND a.due_on IS NOT NULL"
            " AND a.due_on < ? ORDER BY a.due_on, a.id",
            (as_of.isoformat(),),
        )
    ]
    measured = [
        summary for summary in summaries if summary["latest_free_mg_l"] is not None
    ]
    average_free = (
        format_scaled(
            round(
                sum(
                    parse_scaled(str(item["latest_free_mg_l"]), "free", 10)
                    for item in measured
                )
                / len(measured)
            ),
            10,
        )
        if measured
        else None
    )
    average_molecular = (
        format_scaled(
            round(
                sum(
                    parse_scaled(str(item["latest_molecular_mg_l"]), "molecular", 1000)
                    for item in measured
                )
                / len(measured)
            ),
            1000,
        )
        if measured
        else None
    )
    done = [
        addition_view(row)
        for row in store.all(
            _ADDITION_SELECT + " WHERE a.status = 'done'"
            " ORDER BY a.done_on DESC, a.id DESC"
        )
    ]
    losses = _binding_losses(done)
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM sulfur_additions WHERE status = 'done'"
    )
    planned_budget = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0)"
        " FROM sulfur_additions WHERE status = 'planned'"
    )
    readings_recorded = store.scalar(
        "SELECT COUNT(*) FROM sulfur_readings WHERE status = 'recorded'"
    )
    so2_added = store.scalar(
        "SELECT COALESCE(SUM(actual_so2_milli_g), 0)"
        " FROM sulfur_additions WHERE status = 'done'"
    )
    return {
        "as_of": as_of.isoformat(),
        "lots_considered": len(summaries),
        "lots_by_state": by_state,
        "volume_l_by_state": {
            state: litres(volume_by_state[state]) for state in SULFUR_STATES
        },
        "unprotected_lots": [
            item for item in summaries if item["state"] == "unprotected"
        ],
        "marginal_lots": [item for item in summaries if item["state"] == "marginal"],
        "excessive_lots": [item for item in summaries if item["state"] == "excessive"],
        "treated_unverified_lots": [
            item for item in summaries if item["state"] == "treated_unverified"
        ],
        "unmeasured_lots": [
            item for item in summaries if item["state"] == "unmeasured"
        ],
        "over_ceiling_lots": [item for item in summaries if item["over_ceiling"]],
        "overdue_additions": overdue,
        "readings_recorded": int(readings_recorded or 0),
        "average_latest_free_mg_l": average_free,
        "average_latest_molecular_mg_l": average_molecular,
        "additions_done": len(done),
        "so2_added_g": format_scaled(int(so2_added or 0), 1000),
        "average_binding_loss_pct": (
            round(sum(losses) / len(losses), 1) if losses else None
        ),
        "spend": format_money(int(spend or 0)),
        "planned_budget": format_money(int(planned_budget or 0)),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "sulfur", help="sulfur dioxide readings and additions"
    ).add_subparsers(dest="sulfur_command", required=True)
    reading = top.add_parser("reading", help="SO2 readings").add_subparsers(
        dest="reading_command", required=True
    )
    p = reading.add_parser("add", help="record an SO2 reading")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--context", required=True, choices=CONTEXTS)
    p.add_argument("--method", required=True, choices=METHODS)
    p.add_argument("--free-mg-l", required=True, help="free SO2, mg/L")
    p.add_argument("--total-mg-l", required=True, help="total SO2, mg/L")
    p.add_argument("--ph", required=True, help="sample pH")
    p.add_argument("--instrument")
    p.add_argument("--on", help="measured YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_reading)
    p = reading.add_parser("void", help="void a mistaken reading")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_reading)
    p = reading.add_parser("list", help="list SO2 readings")
    p.add_argument("--lot")
    p.add_argument("--context", choices=CONTEXTS)
    p.add_argument("--method", choices=METHODS)
    p.add_argument("--verdict", choices=VERDICTS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_readings)
    addition = top.add_parser("addition", help="SO2 additions").add_subparsers(
        dest="addition_command", required=True
    )
    p = addition.add_parser("plan", help="plan an SO2 addition")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--form", required=True, choices=FORMS)
    p.add_argument(
        "--target-increase-mg-l",
        help="free SO2 increase wanted, mg/L",
    )
    p.add_argument(
        "--target-free-mg-l",
        help="target free SO2, mg/L (needs a baseline reading)",
    )
    p.add_argument("--reading", help="baseline reading; latest by default")
    p.add_argument(
        "--override-reason",
        help="why dosing an excessive or over-ceiling lot is intended",
    )
    p.add_argument("--budget", help="USD")
    p.add_argument("--due", help="due YYYY-MM-DD")
    p.add_argument("--contractor")
    p.add_argument("--on", help="planned YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_addition)
    p = addition.add_parser("done", help="complete a planned addition")
    p.add_argument("code")
    p.add_argument("--result-reading", help="verifying reading")
    p.add_argument(
        "--actual-product",
        help="product actually used, g (ml for liquid solution);"
        " defaults to the planned dose",
    )
    p.add_argument("--actual-cost", help="USD; defaults to budget")
    p.add_argument("--on", help="completed YYYY-MM-DD")
    p.set_defaults(handler=complete_addition)
    p = addition.add_parser("cancel", help="cancel a planned addition")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_addition)
    p = addition.add_parser("list", help="list additions")
    p.add_argument("--lot")
    p.add_argument("--form", choices=FORMS)
    p.add_argument("--status", choices=ADDITION_STATUSES)
    p.set_defaults(handler=list_additions)
    p = top.add_parser("lot", help="one lot's sulfur state and history")
    p.add_argument("--lot", required=True)
    p.set_defaults(handler=show_lot)
    p = top.add_parser("report", help="sulfur across ageing/ready lots")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
