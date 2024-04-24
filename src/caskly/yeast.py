"""Yeast and fermentation nutrition: strains, inoculation, YAN.

This module is the yeast book: which organism ferments each lot,
whether it was pitched inside its own limits, whether the must
carried enough yeast-assimilable nitrogen for the sugar it had to
ferment, what was fed and when, and what was done when a ferment
stuck. It is deliberately not the fermentation module, which
reads the ferment's vital signs (Brix, pH, SO2, temperature) and
logs generic cellar additions. Fermentation asks "how is this
ferment doing?"; yeast asks "who is doing it, were they set up to
succeed, were they fed in time, and if they stopped, what is the
restart protocol?" A generic addition row saying "yeast 500 g"
answers none of that.

* Strains are the catalogue: species, form (active dry, liquid,
  frozen, fresh), working temperature range, alcohol tolerance,
  nitrogen demand class, SO2 tolerance, killer factor, dose range
  and flocculation. The catalogue enforces biology: non-
  Saccharomyces species top out at 10% alcohol tolerance, because
  a Torulaspora that claims 16% is a data-entry error that will
  strand a ferment; temperature range must be a range; dose range
  must be a range. Retired strains stay readable but cannot be
  pitched.
* Inoculations tie a strain to a lot with a role -- primary,
  sequential or restart -- and a kind: cultured, wild or pied de
  cuve. Wild ferments state no strain and no dose; cultured
  pitches state a dose inside the strain's range, from which the
  total grams derive against the lot's volume. The state machine
  runs planned -> rehydrated -> inoculated -> established, with
  failed and cancelled exits. Rehydration is where active dry
  yeast lives or dies, so it is recorded with its physics: water
  35-42 C, 10-30 minutes, a protectant required when the must is
  cold; liquid, frozen and pied-de-cuve pitches skip the step and
  refuse rehydration figures. At inoculation the must temperature
  must sit inside the strain's range and must SO2 inside its
  tolerance, or an override explains the gamble. Sequential
  inoculation is the co-ferment pattern enforced: a non-
  Saccharomyces primary first, then a Saccharomyces to finish --
  the reverse order is just a primary with extra steps. One live
  primary per lot.
* YAN assessments measure must nitrogen against the sugar: from
  Brix and the strain's nitrogen demand class a required YAN
  derives (a documented planning estimate, roughly 11 mg/L per
  degree Brix for a medium-demand strain, scaled 0.8/1.0/1.25 by
  demand), and the verdict -- deficient, marginal, adequate,
  excess -- with the deficit in mg/L. Demand defaults from the
  lot's live inoculation strain, so the assessment and the pitch
  cannot quietly disagree about who is fermenting.
* Nutrient additions record product, dose and timing, and derive
  the YAN contribution from each product's nitrogen fraction
  (DAP and ammonium sulfate about 2.1 mg/L per g/hL, organic
  products far less, yeast hulls none -- hulls detoxify, they do
  not feed). Two hard rules: cumulative inorganic nitrogen salts
  per lot may not pass the 96 g/hL legal cap, and inorganic
  nitrogen pitched late -- stated late, or past two-thirds sugar
  depletion against the assessed starting Brix -- is refused
  without an override, because yeast past that point cannot take
  it up and it only feeds spoilage organisms. Cumulative
  contribution past 150% of the assessed deficit flags overfeed.
* Stuck-ferment interventions run diagnosed -> treating ->
  restarted -> resolved, with abandonment recorded. Treating a
  toxic ferment (alcohol, volatile acidity) requires a yeast-hull
  detox dose before restart; restarting requires a Saccharomyces
  strain whose alcohol tolerance clears the wine's current
  alcohol by two points and a pied de cuve of 5-10% of the lot;
  resolving requires residual sugar at or under 4 g/L or an
  override that admits the wine will stay sweet. One live
  intervention per lot.
* The report folds the cellar together: strains by species and
  demand, inoculations by status and kind, fermenting lots with
  no live inoculation record, YAN verdicts and total deficit,
  nutrient totals by product with inorganic-cap headroom,
  overfed lots, and interventions by cause and outcome with the
  restart success rate.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.cellar import get_lot
from caskly.common import entity_auditor, on_date, resolve_ref
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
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

SPECIES = (
    "saccharomyces_cerevisiae",
    "saccharomyces_bayanus",
    "torulaspora_delbrueckii",
    "metschnikowia_pulcherrima",
    "lachancea_thermotolerans",
    "schizosaccharomyces_pombe",
)
SACCHAROMYCES = ("saccharomyces_cerevisiae", "saccharomyces_bayanus")
# Alcohol-tolerance ceilings (deci-%vol) by species: the catalogue
# refuses biology that does not exist.
SPECIES_ALCOHOL_CAP_DECI = {
    "saccharomyces_cerevisiae": 180,
    "saccharomyces_bayanus": 180,
    "torulaspora_delbrueckii": 100,
    "metschnikowia_pulcherrima": 100,
    "lachancea_thermotolerans": 100,
    "schizosaccharomyces_pombe": 120,
}
FORMS = ("active_dry", "liquid", "frozen", "fresh")
DEMAND_CLASSES = ("low", "medium", "high")
KILLER_FACTORS = ("killer", "neutral", "sensitive")
FLOCCULATIONS = ("low", "medium", "high")
STRAIN_STATUSES = ("active", "retired")

INOCULATION_KINDS = ("cultured", "wild", "pied_de_cuve")
INOCULATION_ROLES = ("primary", "sequential", "restart")
INOCULATION_STATUSES = (
    "planned",
    "rehydrated",
    "inoculated",
    "established",
    "failed",
    "cancelled",
)
LIVE_INOCULATION_STATUSES = ("planned", "rehydrated", "inoculated", "established")
PROTECTANTS = ("none", "goferm", "nutrient")
REHYDRATION_WATER_MIN_DECI_C = 350
REHYDRATION_WATER_MAX_DECI_C = 420
REHYDRATION_MIN_MINUTES = 10
REHYDRATION_MAX_MINUTES = 30
COLD_MUST_DECI_C = 150

YAN_VERDICTS = ("deficient", "marginal", "adequate", "excess")
DEMAND_MULTIPLIER_PCT = {"low": 80, "medium": 100, "high": 125}
YAN_REQUIRED_CAP_MG_L = 400

PRODUCTS = (
    "dap",
    "ammonium_sulfate",
    "fermaid_k",
    "fermaid_o",
    "complex_nutrient",
    "yeast_hulls",
)
INORGANIC_PRODUCTS = ("dap", "ammonium_sulfate")
# YAN contribution in deci-mg/L per deci-g/hL of product, i.e.
# mg/L per g/hL times ten: DAP is about 21% nitrogen, so 1 g/hL
# (10 mg/L of product) yields about 2.1 mg/L of YAN. Organic
# products yield far less per gram; yeast hulls yield none.
PRODUCT_YAN_DECI_PER_DECI_G_HL = {
    "dap": 21,
    "ammonium_sulfate": 21,
    "fermaid_k": 10,
    "fermaid_o": 4,
    "complex_nutrient": 8,
    "yeast_hulls": 0,
}
INORGANIC_CAP_DECI_G_HL = 960  # 96 g/hL legal cap on nitrogen salts
TIMINGS = ("at_inoculation", "one_third_depletion", "half_depletion", "late")
ADDITION_STATUSES = ("recorded", "void")

CAUSES = (
    "nitrogen_deficiency",
    "temperature",
    "alcohol_toxicity",
    "volatile_acidity",
    "so2_inhibition",
    "fructose",
    "unknown",
)
TOXIC_CAUSES = ("alcohol_toxicity", "volatile_acidity")
INTERVENTION_STATUSES = (
    "diagnosed",
    "treating",
    "restarted",
    "resolved",
    "abandoned",
)
LIVE_INTERVENTION_STATUSES = ("diagnosed", "treating", "restarted")
RESTART_TOLERANCE_MARGIN_DECI = 20
PIED_DE_CUVE_MIN_DECI_PCT = 50
PIED_DE_CUVE_MAX_DECI_PCT = 100
RESOLVED_RESIDUAL_MAX_DECI_G_L = 40

_audit = entity_auditor("yeast")


def required_yan_mg_l(brix_deci: int, demand: str) -> int:
    """Required YAN planning estimate from Brix and demand class.

    Roughly 11 mg/L per degree Brix for a medium-demand strain
    (22 Brix asks about 242 mg/L), scaled by demand class and
    capped at 400 mg/L. An estimate for planning additions, not
    a measurement of the must.
    """
    base = brix_deci * 11 // 10
    scaled = base * DEMAND_MULTIPLIER_PCT[demand] // 100
    return min(YAN_REQUIRED_CAP_MG_L, scaled)


def yan_verdict(yan_mg_l: int, required_mg_l: int) -> str:
    if yan_mg_l * 100 < required_mg_l * 80:
        return "deficient"
    if yan_mg_l < required_mg_l:
        return "marginal"
    if yan_mg_l * 100 <= required_mg_l * 150:
        return "adequate"
    return "excess"


def _deci_temp(value: str, field: str) -> int:
    return parse_scaled(value, field, 10, minimum=-100, maximum=500)


_STRAIN_SELECT = "SELECT * FROM yeast_strains"
_INOCULATION_SELECT = (
    "SELECT i.*, l.code AS lot_code, l.name AS lot_name,"
    " l.status AS lot_status, l.volume_ml AS lot_volume_ml,"
    " s.code AS strain_code, s.name AS strain_name,"
    " s.species AS strain_species, s.form AS strain_form,"
    " s.temp_min_deci_c AS strain_temp_min_deci_c,"
    " s.temp_max_deci_c AS strain_temp_max_deci_c,"
    " s.so2_tolerance_mg_l AS strain_so2_tolerance_mg_l,"
    " s.dose_min_deci_g_hl AS strain_dose_min_deci_g_hl,"
    " s.dose_max_deci_g_hl AS strain_dose_max_deci_g_hl,"
    " s.nitrogen_demand AS strain_nitrogen_demand"
    " FROM yeast_inoculations i JOIN wine_lots l ON l.id = i.lot_id"
    " LEFT JOIN yeast_strains s ON s.id = i.strain_id"
)
_YAN_SELECT = (
    "SELECT y.*, l.code AS lot_code, l.status AS lot_status"
    " FROM yeast_yan_assessments y JOIN wine_lots l ON l.id = y.lot_id"
)
_ADDITION_SELECT = (
    "SELECT n.*, l.code AS lot_code, l.volume_ml AS lot_volume_ml"
    " FROM yeast_nutrient_additions n"
    " JOIN wine_lots l ON l.id = n.lot_id"
)
_INTERVENTION_SELECT = (
    "SELECT v.*, l.code AS lot_code, l.status AS lot_status,"
    " l.volume_ml AS lot_volume_ml, s.code AS restart_strain_code,"
    " s.alcohol_tolerance_deci_pct AS restart_tolerance_deci_pct"
    " FROM yeast_interventions v JOIN wine_lots l ON l.id = v.lot_id"
    " LEFT JOIN yeast_strains s ON s.id = v.restart_strain_id"
)


def get_strain(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _STRAIN_SELECT, ref, "yeast strain")


def get_inoculation(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _INOCULATION_SELECT, ref, "inoculation", key="i.code")


def get_yan(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _YAN_SELECT, ref, "YAN assessment", key="y.code")


def get_addition(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _ADDITION_SELECT, ref, "nutrient addition", key="n.code")


def get_intervention(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, _INTERVENTION_SELECT, ref, "intervention", key="v.code")


def strain_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data["temp_min_c"] = format_scaled(int(data.pop("temp_min_deci_c")), 10)
    data["temp_max_c"] = format_scaled(int(data.pop("temp_max_deci_c")), 10)
    data["alcohol_tolerance_pct"] = format_scaled(
        int(data.pop("alcohol_tolerance_deci_pct")), 10
    )
    data["dose_min_g_hl"] = format_scaled(int(data.pop("dose_min_deci_g_hl")), 10)
    data["dose_max_g_hl"] = format_scaled(int(data.pop("dose_max_deci_g_hl")), 10)
    data["supplier"] = data["supplier"] or None
    data["retire_reason"] = data["retire_reason"] or None
    data["notes"] = data["notes"] or None
    return data


def inoculation_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    volume_ml = int(data.pop("lot_volume_ml"))
    for field in (
        "strain_temp_min_deci_c",
        "strain_temp_max_deci_c",
        "strain_so2_tolerance_mg_l",
        "strain_dose_min_deci_g_hl",
        "strain_dose_max_deci_g_hl",
    ):
        data.pop(field, None)
    dose = data.pop("dose_deci_g_hl")
    data["dose_g_hl"] = None if dose is None else format_scaled(int(dose), 10)
    # Total grams: deci-g/hL over the lot's hectolitres.
    data["total_grams"] = (
        None
        if dose is None
        else format_scaled(round(int(dose) * volume_ml / 100_000), 10)
    )
    water = data.pop("rehydration_water_deci_c")
    data["rehydration_water_c"] = (
        None if water is None else format_scaled(int(water), 10)
    )
    must_temp = data.pop("must_temp_deci_c")
    data["must_temp_c"] = (
        None if must_temp is None else format_scaled(int(must_temp), 10)
    )
    must_brix = data.pop("must_brix_deci")
    data["must_brix"] = None if must_brix is None else format_scaled(int(must_brix), 10)
    viability = data.pop("viability_deci_pct")
    data["viability_pct"] = (
        None if viability is None else format_scaled(int(viability), 10)
    )
    current_brix = data.pop("established_brix_deci")
    data["established_brix"] = (
        None if current_brix is None else format_scaled(int(current_brix), 10)
    )
    for field in ("protectant", "override_reason", "fail_reason", "notes"):
        data[field] = data[field] or None
    return data


def yan_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    brix = int(data.pop("brix_deci"))
    required = required_yan_mg_l(brix, str(data["demand_class"]))
    yan = int(data["yan_mg_l"])
    data["brix"] = format_scaled(brix, 10)
    data["required_yan_mg_l"] = required
    data["deficit_mg_l"] = max(0, required - yan)
    data["yan_pct_of_required"] = percent(yan, required)
    data["verdict"] = yan_verdict(yan, required)
    data["void_reason"] = data["void_reason"] or None
    data["notes"] = data["notes"] or None
    return data


def _lot_nutrition(store: Store, lot_id: int) -> dict[str, Any]:
    """Cumulative feeding state of one lot from recorded additions."""
    row = store.one(
        "SELECT COALESCE(SUM(CASE WHEN product IN"
        " ('dap', 'ammonium_sulfate') THEN dose_deci_g_hl ELSE 0 END),"
        " 0) AS inorganic_dose,"
        " COALESCE(SUM(yan_contribution_deci_mg_l), 0) AS contribution"
        " FROM yeast_nutrient_additions"
        " WHERE lot_id = ? AND status = 'recorded'",
        (lot_id,),
    )
    inorganic = int(row["inorganic_dose"]) if row else 0
    contribution = int(row["contribution"]) if row else 0
    latest = store.one(
        _YAN_SELECT + " WHERE y.lot_id = ? AND y.status = 'live'"
        " ORDER BY y.assessed_on DESC, y.id DESC LIMIT 1",
        (lot_id,),
    )
    deficit = None
    if latest is not None:
        deficit = yan_view(latest)["deficit_mg_l"]
    return {
        "inorganic_dose_deci_g_hl": inorganic,
        "inorganic_headroom_g_hl": format_scaled(
            INORGANIC_CAP_DECI_G_HL - inorganic, 10
        ),
        "yan_contributed_mg_l": format_scaled(contribution, 10),
        "assessed_deficit_mg_l": deficit,
        "overfed": bool(deficit is not None and contribution > int(deficit) * 15),
    }


def addition_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    volume_ml = int(data.pop("lot_volume_ml"))
    dose = int(data.pop("dose_deci_g_hl"))
    contribution = int(data.pop("yan_contribution_deci_mg_l"))
    brix = data.pop("brix_at_addition_deci")
    data["dose_g_hl"] = format_scaled(dose, 10)
    data["total_grams"] = format_scaled(round(dose * volume_ml / 100_000), 10)
    data["yan_contribution_mg_l"] = format_scaled(contribution, 10)
    data["brix_at_addition"] = None if brix is None else format_scaled(int(brix), 10)
    data["lot_nutrition"] = _lot_nutrition(store, int(data["lot_id"]))
    data["override_reason"] = data["override_reason"] or None
    data["void_reason"] = data["void_reason"] or None
    data["notes"] = data["notes"] or None
    return data


def intervention_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("lot_volume_ml", None)
    tolerance = data.pop("restart_tolerance_deci_pct")
    residual = int(data.pop("residual_sugar_deci_g_l"))
    alcohol = int(data.pop("current_alcohol_deci_pct"))
    brix = data.pop("current_brix_deci")
    va = data.pop("va_centi_g_l")
    hulls = data.pop("detox_hulls_deci_g_hl")
    pied = data.pop("pied_de_cuve_deci_pct")
    final = data.pop("final_residual_deci_g_l")
    data["residual_sugar_g_l"] = format_scaled(residual, 10)
    data["current_alcohol_pct"] = format_scaled(alcohol, 10)
    data["current_brix"] = None if brix is None else format_scaled(int(brix), 10)
    data["va_g_l"] = None if va is None else format_scaled(int(va), 100)
    data["detox_hulls_g_hl"] = None if hulls is None else format_scaled(int(hulls), 10)
    data["pied_de_cuve_pct"] = None if pied is None else format_scaled(int(pied), 10)
    data["final_residual_g_l"] = (
        None if final is None else format_scaled(int(final), 10)
    )
    data["restart_tolerance_pct"] = (
        None if tolerance is None else format_scaled(int(tolerance), 10)
    )
    for field in ("treatment_plan", "override_reason", "abandon_reason", "notes"):
        data[field] = data[field] or None
    return data


def add_strain(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    species = require_choice(args.species, "species", SPECIES)
    form = require_choice(args.form, "form", FORMS)
    temp_min = _deci_temp(args.temp_min_c, "temp-min-c")
    temp_max = _deci_temp(args.temp_max_c, "temp-max-c")
    if temp_min >= temp_max:
        raise ValidationError(
            "temp-min-c must sit below temp-max-c; a range of zero" " ferments nothing"
        )
    tolerance = parse_scaled(
        args.alcohol_tolerance_pct,
        "alcohol-tolerance-pct",
        10,
        minimum=10,
        maximum=200,
    )
    cap = SPECIES_ALCOHOL_CAP_DECI[species]
    if tolerance > cap:
        raise ValidationError(
            f"{species} tops out at {format_scaled(cap, 10)}% alcohol"
            f" tolerance; {format_scaled(tolerance, 10)}% is a"
            " catalogue error that would strand a ferment"
        )
    demand = require_choice(args.nitrogen_demand, "nitrogen-demand", DEMAND_CLASSES)
    so2 = require_int(
        parse_scaled(args.so2_tolerance_mg_l, "so2-tolerance-mg-l", 1),
        "so2-tolerance-mg-l",
        minimum=0,
        maximum=500,
    )
    killer = require_choice(args.killer_factor, "killer-factor", KILLER_FACTORS)
    dose_min = parse_scaled(
        args.dose_min_g_hl, "dose-min-g-hl", 10, minimum=10, maximum=1000
    )
    dose_max = parse_scaled(
        args.dose_max_g_hl, "dose-max-g-hl", 10, minimum=10, maximum=1000
    )
    if dose_min > dose_max:
        raise ValidationError("dose-min-g-hl must not pass dose-max-g-hl")
    flocculation = require_choice(args.flocculation, "flocculation", FLOCCULATIONS)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO yeast_strains (code, name, species, form,"
                " temp_min_deci_c, temp_max_deci_c,"
                " alcohol_tolerance_deci_pct, nitrogen_demand,"
                " so2_tolerance_mg_l, killer_factor,"
                " dose_min_deci_g_hl, dose_max_deci_g_hl,"
                " flocculation, supplier, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    name,
                    species,
                    form,
                    temp_min,
                    temp_max,
                    tolerance,
                    demand,
                    so2,
                    killer,
                    dose_min,
                    dose_max,
                    flocculation,
                    optional_text(args.supplier, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"yeast strain {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "strain.add",
            "yeast_strains",
            int(cur.lastrowid or 0),
            code=code,
            species=species,
            form=form,
            nitrogen_demand=demand,
        )
    return {"strain": strain_view(get_strain(store, code))}


def retire_strain(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_strain(store, args.code)
    if row["status"] == "retired":
        raise TransitionError(f"yeast strain {row['code']} is already retired")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE yeast_strains SET status = 'retired',"
            " retire_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "strain.retire",
            "yeast_strains",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"strain": strain_view(get_strain(store, args.code))}


def show_strain(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_strain(store, args.code)
    inoculations = [
        inoculation_view(item)
        for item in store.all(
            _INOCULATION_SELECT + " WHERE i.strain_id = ? ORDER BY i.planned_on, i.id",
            (int(row["id"]),),
        )
    ]
    return {"strain": strain_view(row), "inoculations": inoculations}


def list_strains(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.species:
        clauses.append("species = ?")
        params.append(args.species)
    if args.demand:
        clauses.append("nitrogen_demand = ?")
        params.append(args.demand)
    if args.status:
        clauses.append("status = ?")
        params.append(args.status)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return {
        "strains": [
            strain_view(row)
            for row in store.all(
                _STRAIN_SELECT + where + " ORDER BY code",
                tuple(params),  # noqa: S608
            )
        ]
    }


def plan_inoculation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    if lot["status"] in ("bottled", "archived"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; its ferment is history"
        )
    kind = require_choice(args.kind, "kind", INOCULATION_KINDS)
    role = require_choice(args.role, "role", INOCULATION_ROLES)
    planned_on = parse_date(args.planned_on, "planned-on")
    override = optional_text(args.override_reason, max_len=500)
    strain: sqlite3.Row | None = None
    dose: int | None = None
    if kind == "wild":
        if args.strain or args.dose_g_hl:
            raise ValidationError(
                "a wild ferment states no strain and no dose;"
                " that is what makes it wild"
            )
        if role != "primary":
            raise ValidationError("a wild ferment is a primary, or it is nothing")
    else:
        if not args.strain:
            raise ValidationError(f"a {kind} inoculation states --strain")
        strain = get_strain(store, args.strain)
        if strain["status"] == "retired":
            raise TransitionError(
                f"strain {strain['code']} is retired; it cannot be pitched"
            )
        if not args.dose_g_hl:
            raise ValidationError(f"a {kind} inoculation states --dose-g-hl")
        dose = parse_scaled(args.dose_g_hl, "dose-g-hl", 10, minimum=1, maximum=2000)
        if (
            not (
                int(strain["dose_min_deci_g_hl"])
                <= dose
                <= int(strain["dose_max_deci_g_hl"])
            )
            and not override
        ):
            raise ValidationError(
                f"dose {format_scaled(dose, 10)} g/hL sits outside"
                f" strain {strain['code']}'s"
                f" {format_scaled(int(strain['dose_min_deci_g_hl']), 10)}-"
                f"{format_scaled(int(strain['dose_max_deci_g_hl']), 10)}"
                " g/hL range; state --override-reason to pitch anyway"
            )
    if role == "sequential":
        if strain is None:  # wild sequential refused above
            raise ValidationError("sequential pitch states --strain")
        if strain["species"] not in SACCHAROMYCES:
            raise ValidationError(
                "the sequential pitch finishes the ferment and must be"
                " Saccharomyces; a second non-Saccharomyces finishes"
                " nothing"
            )
        primary = store.one(
            _INOCULATION_SELECT + " WHERE i.lot_id = ? AND i.role = 'primary'"
            " AND i.status IN ('inoculated', 'established')"
            " ORDER BY i.id LIMIT 1",
            (int(lot["id"]),),
        )
        if primary is None:
            raise ValidationError(
                f"lot {lot['code']} has no inoculated primary;"
                " sequential follows a primary, it does not replace one"
            )
        if primary["strain_species"] in SACCHAROMYCES:
            raise ValidationError(
                "the primary is already Saccharomyces; a sequential"
                " pitch after it adds cost, not character"
            )
    must_temp = (
        None
        if args.must_temp_c is None
        else _deci_temp(args.must_temp_c, "must-temp-c")
    )
    must_brix = (
        None
        if args.must_brix is None
        else parse_scaled(args.must_brix, "must-brix", 10, minimum=0, maximum=400)
    )
    must_so2 = (
        None
        if args.must_so2_mg_l is None
        else require_int(
            parse_scaled(args.must_so2_mg_l, "must-so2-mg-l", 1),
            "must-so2-mg-l",
            minimum=0,
            maximum=500,
        )
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO yeast_inoculations (code, lot_id,"
                " strain_id, kind, role, planned_on, dose_deci_g_hl,"
                " must_temp_deci_c, must_brix_deci, must_so2_mg_l,"
                " override_reason, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    None if strain is None else int(strain["id"]),
                    kind,
                    role,
                    planned_on.isoformat(),
                    dose,
                    must_temp,
                    must_brix,
                    must_so2,
                    override,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"inoculation {code} already exists, or lot"
                f" {lot['code']} already has a live {role} inoculation",
            ) from exc
        _audit(
            store,
            args.actor,
            "inoculation.plan",
            "yeast_inoculations",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            kind=kind,
            role=role,
            strain=None if strain is None else strain["code"],
        )
    return {"inoculation": inoculation_view(get_inoculation(store, code))}


def rehydrate_inoculation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_inoculation(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"inoculation {row['code']} is {row['status']};"
            " only a planned pitch can be rehydrated"
        )
    if row["kind"] != "cultured" or row["strain_form"] != "active_dry":
        raise TransitionError(
            f"a {row['kind']} pitch"
            + (f" of {row['strain_form']} yeast" if row["strain_form"] else "")
            + " is not rehydrated; pitch it directly"
        )
    water = _deci_temp(args.water_temp_c, "water-temp-c")
    if not REHYDRATION_WATER_MIN_DECI_C <= water <= REHYDRATION_WATER_MAX_DECI_C:
        raise ValidationError(
            f"rehydration water at {format_scaled(water, 10)} C kills or"
            " stuns active dry yeast; the window is 35-42 C"
        )
    minutes = require_int(
        parse_scaled(args.minutes, "minutes", 1),
        "minutes",
        minimum=REHYDRATION_MIN_MINUTES,
        maximum=REHYDRATION_MAX_MINUTES,
    )
    protectant = require_choice(args.protectant, "protectant", PROTECTANTS)
    must_temp = row["must_temp_deci_c"]
    if (
        must_temp is not None
        and int(must_temp) < COLD_MUST_DECI_C
        and protectant == "none"
    ):
        raise ValidationError(
            f"must at {format_scaled(int(must_temp), 10)} C is cold;"
            " rehydration needs a protectant, not plain water"
        )
    steps = require_int(
        parse_scaled(args.acclimatisation_steps, "acclimatisation-steps", 1),
        "acclimatisation-steps",
        minimum=0,
        maximum=10,
    )
    rehydrated_on = on_date(args)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE yeast_inoculations SET status = 'rehydrated',"
            " rehydration_water_deci_c = ?, rehydration_minutes = ?,"
            " protectant = ?, acclimatisation_steps = ?,"
            " rehydrated_on = ? WHERE id = ?",
            (
                water,
                minutes,
                protectant,
                steps,
                rehydrated_on.isoformat(),
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "inoculation.rehydrate",
            "yeast_inoculations",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            water_temp_c=format_scaled(water, 10),
            minutes=minutes,
            protectant=protectant,
        )
    return {"inoculation": inoculation_view(get_inoculation(store, args.code))}


def pitch_inoculation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_inoculation(store, args.code)
    needs_rehydration = row["kind"] == "cultured" and row["strain_form"] == "active_dry"
    allowed = ("rehydrated",) if needs_rehydration else ("planned",)
    if row["status"] not in allowed:
        raise TransitionError(
            f"inoculation {row['code']} is {row['status']};"
            + (
                " active dry yeast is rehydrated before it is pitched"
                if needs_rehydration and row["status"] == "planned"
                else " it cannot be pitched from here"
            )
        )
    override = optional_text(args.override_reason, max_len=500) or str(
        row["override_reason"]
    )
    must_temp = row["must_temp_deci_c"]
    if args.must_temp_c is not None:
        must_temp = _deci_temp(args.must_temp_c, "must-temp-c")
    must_brix = row["must_brix_deci"]
    if args.must_brix is not None:
        must_brix = parse_scaled(
            args.must_brix, "must-brix", 10, minimum=0, maximum=400
        )
    must_so2 = row["must_so2_mg_l"]
    if args.must_so2_mg_l is not None:
        must_so2 = require_int(
            parse_scaled(args.must_so2_mg_l, "must-so2-mg-l", 1),
            "must-so2-mg-l",
            minimum=0,
            maximum=500,
        )
    if row["strain_id"] is not None and not override:
        if must_temp is not None and not (
            int(row["strain_temp_min_deci_c"])
            <= int(must_temp)
            <= int(row["strain_temp_max_deci_c"])
        ):
            raise ValidationError(
                f"must at {format_scaled(int(must_temp), 10)} C sits"
                f" outside strain {row['strain_code']}'s"
                f" {format_scaled(int(row['strain_temp_min_deci_c']), 10)}-"
                f"{format_scaled(int(row['strain_temp_max_deci_c']), 10)}"
                " C range; state --override-reason to pitch anyway"
            )
        if must_so2 is not None and int(must_so2) > int(
            row["strain_so2_tolerance_mg_l"]
        ):
            raise ValidationError(
                f"must SO2 {must_so2} mg/L passes strain"
                f" {row['strain_code']}'s tolerance of"
                f" {row['strain_so2_tolerance_mg_l']} mg/L;"
                " state --override-reason to pitch anyway"
            )
    if (
        row["role"] == "primary"
        and must_brix is not None
        and int(must_brix) < 100
        and not override
    ):
        raise ValidationError(
            f"must at {format_scaled(int(must_brix), 10)} Brix is not"
            " must any more; a primary pitch belongs in fresh must,"
            " or state --override-reason"
        )
    viability = (
        None
        if args.viability_pct is None
        else parse_scaled(
            args.viability_pct, "viability-pct", 10, minimum=0, maximum=1000
        )
    )
    inoculated_on = on_date(args)
    if inoculated_on > date.today():
        raise ValidationError("inoculation date must not be in the future")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE yeast_inoculations SET status = 'inoculated',"
            " inoculated_on = ?, must_temp_deci_c = ?,"
            " must_brix_deci = ?, must_so2_mg_l = ?,"
            " viability_deci_pct = ?, override_reason = ?"
            " WHERE id = ?",
            (
                inoculated_on.isoformat(),
                must_temp,
                must_brix,
                must_so2,
                viability,
                override,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "inoculation.pitch",
            "yeast_inoculations",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            strain=row["strain_code"],
            inoculated_on=inoculated_on.isoformat(),
        )
    return {"inoculation": inoculation_view(get_inoculation(store, args.code))}


def establish_inoculation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_inoculation(store, args.code)
    if row["status"] != "inoculated":
        raise TransitionError(
            f"inoculation {row['code']} is {row['status']};"
            " only a pitched inoculation can establish"
        )
    established_on = on_date(args)
    inoculated_on = parse_date(str(row["inoculated_on"]))
    if established_on < inoculated_on:
        raise ValidationError("establishment cannot predate the pitch")
    current_brix = (
        None
        if args.current_brix is None
        else parse_scaled(
            args.current_brix, "current-brix", 10, minimum=-20, maximum=400
        )
    )
    if (
        current_brix is not None
        and row["must_brix_deci"] is not None
        and current_brix >= int(row["must_brix_deci"])
    ):
        raise ValidationError(
            "Brix has not fallen since the pitch; that ferment is"
            " not established, it is stuck at the start"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE yeast_inoculations SET status = 'established',"
            " established_on = ?, established_brix_deci = ?"
            " WHERE id = ?",
            (established_on.isoformat(), current_brix, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "inoculation.establish",
            "yeast_inoculations",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            established_on=established_on.isoformat(),
        )
    return {"inoculation": inoculation_view(get_inoculation(store, args.code))}


def fail_inoculation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_inoculation(store, args.code)
    if row["status"] not in ("rehydrated", "inoculated"):
        raise TransitionError(
            f"inoculation {row['code']} is {row['status']};"
            " only a rehydrated or pitched inoculation can fail"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE yeast_inoculations SET status = 'failed',"
            " fail_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "inoculation.fail",
            "yeast_inoculations",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"inoculation": inoculation_view(get_inoculation(store, args.code))}


def cancel_inoculation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_inoculation(store, args.code)
    if row["status"] not in ("planned", "rehydrated"):
        raise TransitionError(
            f"inoculation {row['code']} is {row['status']};"
            " a pitched ferment cannot be cancelled, only failed"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE yeast_inoculations SET status = 'cancelled',"
            " fail_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "inoculation.cancel",
            "yeast_inoculations",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"inoculation": inoculation_view(get_inoculation(store, args.code))}


def show_inoculation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"inoculation": inoculation_view(get_inoculation(store, args.code))}


def list_inoculations(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.lot:
        clauses.append("i.lot_id = ?")
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.strain:
        clauses.append("i.strain_id = ?")
        params.append(int(get_strain(store, args.strain)["id"]))
    if args.status:
        clauses.append("i.status = ?")
        params.append(args.status)
    if args.role:
        clauses.append("i.role = ?")
        params.append(args.role)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return {
        "inoculations": [
            inoculation_view(row)
            for row in store.all(
                _INOCULATION_SELECT + where + " ORDER BY i.planned_on, i.id",  # noqa: S608
                tuple(params),
            )
        ]
    }


def add_yan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    assessed_on = on_date(args)
    if assessed_on > date.today():
        raise ValidationError("assessment date must not be in the future")
    yan = require_int(
        parse_scaled(args.yan_mg_l, "yan-mg-l", 1),
        "yan-mg-l",
        minimum=0,
        maximum=1000,
    )
    brix = parse_scaled(args.brix, "brix", 10, minimum=50, maximum=400)
    demand = args.demand_class
    if demand is None:
        live = store.one(
            _INOCULATION_SELECT + " WHERE i.lot_id = ? AND i.strain_id IS NOT NULL"
            " AND i.status IN ('planned', 'rehydrated', 'inoculated',"
            " 'established') ORDER BY i.id DESC LIMIT 1",
            (int(lot["id"]),),
        )
        if live is None:
            raise ValidationError(
                f"lot {lot['code']} has no live cultured inoculation"
                " to take the demand class from; state --demand-class"
            )
        demand = str(live["strain_nitrogen_demand"])
    demand = require_choice(demand, "demand-class", DEMAND_CLASSES)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO yeast_yan_assessments (code, lot_id,"
                " assessed_on, yan_mg_l, brix_deci, demand_class,"
                " notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    assessed_on.isoformat(),
                    yan,
                    brix,
                    demand,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"YAN assessment {code} already exists, or lot"
                f" {lot['code']} already has a live assessment on"
                f" {assessed_on.isoformat()}",
            ) from exc
        _audit(
            store,
            args.actor,
            "yan.add",
            "yeast_yan_assessments",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            yan_mg_l=yan,
            brix=format_scaled(brix, 10),
            demand_class=demand,
        )
    return {"yan_assessment": yan_view(get_yan(store, code))}


def void_yan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_yan(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"YAN assessment {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE yeast_yan_assessments SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "yan.void",
            "yeast_yan_assessments",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"yan_assessment": yan_view(get_yan(store, args.code))}


def list_yan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if not args.include_void:
        clauses.append("y.status = 'live'")
    if args.lot:
        clauses.append("y.lot_id = ?")
        params.append(int(get_lot(store, args.lot)["id"]))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    views = [
        yan_view(row)
        for row in store.all(
            _YAN_SELECT + where + " ORDER BY y.assessed_on, y.id",  # noqa: S608
            tuple(params),
        )
    ]
    if args.verdict:
        views = [v for v in views if v["verdict"] == args.verdict]
    return {"yan_assessments": views}


def add_nutrient(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    if lot["status"] in ("bottled", "archived"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; feeding it feeds nobody"
        )
    product = require_choice(args.product, "product", PRODUCTS)
    timing = require_choice(args.timing, "timing", TIMINGS)
    added_on = on_date(args)
    if added_on > date.today():
        raise ValidationError("addition date must not be in the future")
    dose = parse_scaled(args.dose_g_hl, "dose-g-hl", 10, minimum=1, maximum=2000)
    override = optional_text(args.override_reason, max_len=500)
    brix_at = (
        None
        if args.brix_at_addition is None
        else parse_scaled(
            args.brix_at_addition, "brix-at-addition", 10, minimum=-20, maximum=400
        )
    )
    contribution = dose * PRODUCT_YAN_DECI_PER_DECI_G_HL[product] // 10
    state = _lot_nutrition(store, int(lot["id"]))
    if product in INORGANIC_PRODUCTS:
        cumulative = int(state["inorganic_dose_deci_g_hl"]) + dose
        if cumulative > INORGANIC_CAP_DECI_G_HL:
            raise ValidationError(
                f"cumulative inorganic nitrogen salts would reach"
                f" {format_scaled(cumulative, 10)} g/hL on lot"
                f" {lot['code']}, past the 96 g/hL legal cap;"
                f" headroom is {state['inorganic_headroom_g_hl']} g/hL"
            )
        if timing == "late" and not override:
            raise ValidationError(
                "inorganic nitrogen pitched late cannot be taken up"
                " and only feeds spoilage organisms; state"
                " --override-reason or use an organic product"
            )
        if brix_at is not None and not override:
            latest = store.one(
                _YAN_SELECT + " WHERE y.lot_id = ? AND y.status = 'live'"
                " ORDER BY y.assessed_on DESC, y.id DESC LIMIT 1",
                (int(lot["id"]),),
            )
            if latest is not None:
                start_brix = int(latest["brix_deci"])
                depleted = start_brix - brix_at
                if depleted * 3 > start_brix * 2:
                    raise ValidationError(
                        f"Brix {format_scaled(brix_at, 10)} against a"
                        f" starting {format_scaled(start_brix, 10)} is"
                        " past two-thirds sugar depletion; inorganic"
                        " nitrogen now is spoilage feed, state"
                        " --override-reason to add it anyway"
                    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO yeast_nutrient_additions (code, lot_id,"
                " product, dose_deci_g_hl, yan_contribution_deci_mg_l,"
                " timing, brix_at_addition_deci, added_on,"
                " override_reason, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    product,
                    dose,
                    contribution,
                    timing,
                    brix_at,
                    added_on.isoformat(),
                    override,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"nutrient addition {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "nutrient.add",
            "yeast_nutrient_additions",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            product=product,
            dose_g_hl=format_scaled(dose, 10),
            yan_contribution_mg_l=format_scaled(contribution, 10),
            timing=timing,
        )
    return {"addition": addition_view(store, get_addition(store, code))}


def void_nutrient(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_addition(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"nutrient addition {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE yeast_nutrient_additions SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "nutrient.void",
            "yeast_nutrient_additions",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"addition": addition_view(store, get_addition(store, args.code))}


def list_nutrients(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if not args.include_void:
        clauses.append("n.status = 'recorded'")
    if args.lot:
        clauses.append("n.lot_id = ?")
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.product:
        clauses.append("n.product = ?")
        params.append(args.product)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return {
        "additions": [
            addition_view(store, row)
            for row in store.all(
                _ADDITION_SELECT + where + " ORDER BY n.added_on, n.id",  # noqa: S608
                tuple(params),
            )
        ]
    }


def show_lot_nutrition(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    assessments = [
        yan_view(row)
        for row in store.all(
            _YAN_SELECT + " WHERE y.lot_id = ? AND y.status = 'live'"
            " ORDER BY y.assessed_on, y.id",
            (int(lot["id"]),),
        )
    ]
    additions = [
        addition_view(store, row)
        for row in store.all(
            _ADDITION_SELECT + " WHERE n.lot_id = ? AND n.status = 'recorded'"
            " ORDER BY n.added_on, n.id",
            (int(lot["id"]),),
        )
    ]
    inoculations = [
        inoculation_view(row)
        for row in store.all(
            _INOCULATION_SELECT + " WHERE i.lot_id = ? ORDER BY i.planned_on, i.id",
            (int(lot["id"]),),
        )
    ]
    return {
        "lot": lot["code"],
        "lot_status": lot["status"],
        "inoculations": inoculations,
        "yan_assessments": assessments,
        "additions": additions,
        "nutrition": _lot_nutrition(store, int(lot["id"])),
    }


def diagnose_intervention(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    if lot["status"] in ("bottled", "archived"):
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; there is no ferment"
            " left to rescue"
        )
    cause = require_choice(args.cause, "cause", CAUSES)
    diagnosed_on = on_date(args)
    if diagnosed_on > date.today():
        raise ValidationError("diagnosis date must not be in the future")
    residual = parse_scaled(
        args.residual_sugar_g_l, "residual-sugar-g-l", 10, minimum=0, maximum=4000
    )
    if residual < 50:
        raise ValidationError(
            f"residual sugar {format_scaled(residual, 10)} g/L is a"
            " dry or nearly dry wine, not a stuck ferment"
        )
    alcohol = parse_scaled(
        args.current_alcohol_pct, "current-alcohol-pct", 10, minimum=0, maximum=200
    )
    brix = (
        None
        if args.current_brix is None
        else parse_scaled(
            args.current_brix, "current-brix", 10, minimum=-20, maximum=400
        )
    )
    va = (
        None
        if args.va_g_l is None
        else parse_scaled(args.va_g_l, "va-g-l", 100, minimum=0, maximum=500)
    )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO yeast_interventions (code, lot_id, cause,"
                " diagnosed_on, residual_sugar_deci_g_l,"
                " current_alcohol_deci_pct, current_brix_deci,"
                " va_centi_g_l, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    cause,
                    diagnosed_on.isoformat(),
                    residual,
                    alcohol,
                    brix,
                    va,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"intervention {code} already exists, or lot"
                f" {lot['code']} already has a live intervention",
            ) from exc
        _audit(
            store,
            args.actor,
            "intervention.diagnose",
            "yeast_interventions",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            cause=cause,
            residual_sugar_g_l=format_scaled(residual, 10),
        )
    return {"intervention": intervention_view(get_intervention(store, code))}


def treat_intervention(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_intervention(store, args.code)
    if row["status"] != "diagnosed":
        raise TransitionError(
            f"intervention {row['code']} is {row['status']};"
            " only a diagnosed intervention can move to treating"
        )
    plan = require_text(args.treatment_plan, "treatment-plan", max_len=1000)
    hulls = (
        None
        if args.detox_hulls_g_hl is None
        else parse_scaled(
            args.detox_hulls_g_hl, "detox-hulls-g-hl", 10, minimum=1, maximum=1000
        )
    )
    va = row["va_centi_g_l"]
    toxic = row["cause"] in TOXIC_CAUSES or (va is not None and int(va) > 80)
    if toxic and hulls is None:
        raise ValidationError(
            "a toxic ferment is detoxified with yeast hulls before"
            " any restart yeast is asked to swim in it; state"
            " --detox-hulls-g-hl"
        )
    treating_on = on_date(args)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE yeast_interventions SET status = 'treating',"
            " treatment_plan = ?, detox_hulls_deci_g_hl = ?,"
            " treating_on = ? WHERE id = ?",
            (plan, hulls, treating_on.isoformat(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "intervention.treat",
            "yeast_interventions",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            cause=row["cause"],
        )
    return {"intervention": intervention_view(get_intervention(store, args.code))}


def restart_intervention(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_intervention(store, args.code)
    if row["status"] != "treating":
        raise TransitionError(
            f"intervention {row['code']} is {row['status']};"
            " treatment comes before restart"
        )
    strain = get_strain(store, args.restart_strain)
    if strain["status"] == "retired":
        raise TransitionError(f"strain {strain['code']} is retired")
    if strain["species"] not in SACCHAROMYCES:
        raise ValidationError(
            "a restart is finished by Saccharomyces; a"
            f" {strain['species']} will stall where the first yeast did"
        )
    needed = int(row["current_alcohol_deci_pct"]) + RESTART_TOLERANCE_MARGIN_DECI
    if int(strain["alcohol_tolerance_deci_pct"]) < needed:
        raise ValidationError(
            f"strain {strain['code']} tolerates"
            f" {format_scaled(int(strain['alcohol_tolerance_deci_pct']), 10)}%"
            f" but the wine already sits at"
            f" {format_scaled(int(row['current_alcohol_deci_pct']), 10)}%;"
            " a restart strain clears current alcohol by two points"
        )
    pied = parse_scaled(
        args.pied_de_cuve_pct, "pied-de-cuve-pct", 10, minimum=1, maximum=1000
    )
    override = optional_text(args.override_reason, max_len=500)
    if (
        not PIED_DE_CUVE_MIN_DECI_PCT <= pied <= PIED_DE_CUVE_MAX_DECI_PCT
        and not override
    ):
        raise ValidationError(
            f"a pied de cuve of {format_scaled(pied, 10)}% is outside"
            " the 5-10% restart band; state --override-reason"
        )
    restarted_on = on_date(args)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE yeast_interventions SET status = 'restarted',"
            " restart_strain_id = ?, pied_de_cuve_deci_pct = ?,"
            " restarted_on = ?, override_reason = ? WHERE id = ?",
            (
                int(strain["id"]),
                pied,
                restarted_on.isoformat(),
                override,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "intervention.restart",
            "yeast_interventions",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            restart_strain=strain["code"],
            pied_de_cuve_pct=format_scaled(pied, 10),
        )
    return {"intervention": intervention_view(get_intervention(store, args.code))}


def resolve_intervention(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_intervention(store, args.code)
    if row["status"] != "restarted":
        raise TransitionError(
            f"intervention {row['code']} is {row['status']};"
            " only a restarted ferment can resolve"
        )
    final = parse_scaled(
        args.final_residual_g_l, "final-residual-g-l", 10, minimum=0, maximum=4000
    )
    override = optional_text(args.override_reason, max_len=500) or str(
        row["override_reason"]
    )
    if final > RESOLVED_RESIDUAL_MAX_DECI_G_L and not override:
        raise ValidationError(
            f"residual sugar {format_scaled(final, 10)} g/L is still"
            " a sweet wine; resolving past 4 g/L needs"
            " --override-reason admitting it stays sweet"
        )
    resolved_on = on_date(args)
    if row["restarted_on"] and resolved_on < parse_date(str(row["restarted_on"])):
        raise ValidationError("resolution cannot predate the restart")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE yeast_interventions SET status = 'resolved',"
            " final_residual_deci_g_l = ?, resolved_on = ?,"
            " override_reason = ? WHERE id = ?",
            (final, resolved_on.isoformat(), override, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "intervention.resolve",
            "yeast_interventions",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            final_residual_g_l=format_scaled(final, 10),
        )
    return {"intervention": intervention_view(get_intervention(store, args.code))}


def abandon_intervention(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_intervention(store, args.code)
    if row["status"] not in LIVE_INTERVENTION_STATUSES:
        raise TransitionError(
            f"intervention {row['code']} is {row['status']};"
            " only a live intervention can be abandoned"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE yeast_interventions SET status = 'abandoned',"
            " abandon_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "intervention.abandon",
            "yeast_interventions",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            reason=reason,
        )
    return {"intervention": intervention_view(get_intervention(store, args.code))}


def show_intervention(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"intervention": intervention_view(get_intervention(store, args.code))}


def list_interventions(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.lot:
        clauses.append("v.lot_id = ?")
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.status:
        clauses.append("v.status = ?")
        params.append(args.status)
    if args.cause:
        clauses.append("v.cause = ?")
        params.append(args.cause)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return {
        "interventions": [
            intervention_view(row)
            for row in store.all(
                _INTERVENTION_SELECT + where + " ORDER BY v.diagnosed_on, v.id",  # noqa: S608
                tuple(params),
            )
        ]
    }


def list_kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "species": [
            {
                "species": species,
                "saccharomyces": species in SACCHAROMYCES,
                "alcohol_tolerance_cap_pct": format_scaled(
                    SPECIES_ALCOHOL_CAP_DECI[species], 10
                ),
            }
            for species in SPECIES
        ],
        "forms": list(FORMS),
        "demand_classes": [
            {
                "demand_class": demand,
                "required_yan_multiplier_pct": DEMAND_MULTIPLIER_PCT[demand],
            }
            for demand in DEMAND_CLASSES
        ],
        "required_yan_examples": [
            {
                "brix": format_scaled(brix, 10),
                "demand_class": demand,
                "required_yan_mg_l": required_yan_mg_l(brix, demand),
            }
            for brix in (200, 220, 240, 260)
            for demand in DEMAND_CLASSES
        ],
        "products": [
            {
                "product": product,
                "inorganic": product in INORGANIC_PRODUCTS,
                "yan_mg_l_per_g_hl": format_scaled(
                    PRODUCT_YAN_DECI_PER_DECI_G_HL[product], 10
                ),
            }
            for product in PRODUCTS
        ],
        "inorganic_cap_g_hl": format_scaled(INORGANIC_CAP_DECI_G_HL, 10),
        "rehydration": {
            "water_temp_c_range": [
                format_scaled(REHYDRATION_WATER_MIN_DECI_C, 10),
                format_scaled(REHYDRATION_WATER_MAX_DECI_C, 10),
            ],
            "minutes_range": [REHYDRATION_MIN_MINUTES, REHYDRATION_MAX_MINUTES],
        },
        "restart": {
            "tolerance_margin_pct": format_scaled(RESTART_TOLERANCE_MARGIN_DECI, 10),
            "pied_de_cuve_pct_range": [
                format_scaled(PIED_DE_CUVE_MIN_DECI_PCT, 10),
                format_scaled(PIED_DE_CUVE_MAX_DECI_PCT, 10),
            ],
            "resolved_residual_max_g_l": format_scaled(
                RESOLVED_RESIDUAL_MAX_DECI_G_L, 10
            ),
        },
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    year: int | None = None
    if args.year:
        year = require_int(
            parse_scaled(args.year, "year", 1), "year", minimum=1900, maximum=2100
        )
    strains = [strain_view(row) for row in store.all(_STRAIN_SELECT + " ORDER BY code")]
    by_species = {species: 0 for species in SPECIES}
    by_demand = {demand: 0 for demand in DEMAND_CLASSES}
    for item in strains:
        if item["status"] == "active":
            by_species[str(item["species"])] += 1
            by_demand[str(item["nitrogen_demand"])] += 1
    inoculations = [
        inoculation_view(row)
        for row in store.all(
            _INOCULATION_SELECT
            + (" WHERE substr(i.planned_on, 1, 4) = ?" if year else "")
            + " ORDER BY i.planned_on, i.id",
            (str(year),) if year else (),
        )
    ]
    by_status = {status: 0 for status in INOCULATION_STATUSES}
    by_kind = {kind: 0 for kind in INOCULATION_KINDS}
    for item in inoculations:
        by_status[str(item["status"])] += 1
        by_kind[str(item["kind"])] += 1
    uncovered = [
        dict(row)
        for row in store.all(
            "SELECT l.code, l.name, l.status FROM wine_lots l"
            " WHERE l.status = 'fermenting' AND NOT EXISTS"
            " (SELECT 1 FROM yeast_inoculations i WHERE i.lot_id = l.id"
            " AND i.status IN ('inoculated', 'established'))"
            " ORDER BY l.code"
        )
    ]
    assessments = [
        yan_view(row)
        for row in store.all(
            _YAN_SELECT
            + " WHERE y.status = 'live'"
            + (" AND substr(y.assessed_on, 1, 4) = ?" if year else "")
            + " ORDER BY y.assessed_on, y.id",
            (str(year),) if year else (),
        )
    ]
    by_verdict = {verdict: 0 for verdict in YAN_VERDICTS}
    for item in assessments:
        by_verdict[str(item["verdict"])] += 1
    additions = [
        addition_view(store, row)
        for row in store.all(
            _ADDITION_SELECT
            + " WHERE n.status = 'recorded'"
            + (" AND substr(n.added_on, 1, 4) = ?" if year else "")
            + " ORDER BY n.added_on, n.id",
            (str(year),) if year else (),
        )
    ]
    raw_products = {
        str(row["product"]): int(row["contribution"] or 0)
        for row in store.all(
            "SELECT product,"  # noqa: S608
            " SUM(yan_contribution_deci_mg_l) AS contribution"
            " FROM yeast_nutrient_additions WHERE status = 'recorded'"
            + (" AND substr(added_on, 1, 4) = ?" if year else "")
            + " GROUP BY product",
            (str(year),) if year else (),
        )
    }
    by_product: dict[str, dict[str, Any]] = {}
    for product in PRODUCTS:
        items = [a for a in additions if a["product"] == product]
        by_product[product] = {
            "additions": len(items),
            "yan_contributed_mg_l": format_scaled(raw_products.get(product, 0), 10),
        }
    lot_states: dict[str, dict[str, Any]] = {}
    for item in additions:
        lot_states[str(item["lot_code"])] = item["lot_nutrition"]
    interventions = [
        intervention_view(row)
        for row in store.all(
            _INTERVENTION_SELECT
            + (" WHERE substr(v.diagnosed_on, 1, 4) = ?" if year else "")
            + " ORDER BY v.diagnosed_on, v.id",
            (str(year),) if year else (),
        )
    ]
    by_cause = {cause: 0 for cause in CAUSES}
    by_outcome = {status: 0 for status in INTERVENTION_STATUSES}
    for item in interventions:
        by_cause[str(item["cause"])] += 1
        by_outcome[str(item["status"])] += 1
    closed = by_outcome["resolved"] + by_outcome["abandoned"]
    return {
        "year": year,
        "strains_active": sum(1 for s in strains if s["status"] == "active"),
        "strains_by_species": by_species,
        "strains_by_demand": by_demand,
        "inoculations": len(inoculations),
        "inoculations_by_status": by_status,
        "inoculations_by_kind": by_kind,
        "fermenting_lots_without_inoculation": uncovered,
        "yan_assessments": len(assessments),
        "yan_by_verdict": by_verdict,
        "total_yan_deficit_mg_l": sum(int(a["deficit_mg_l"]) for a in assessments),
        "nutrient_additions": len(additions),
        "additions_by_product": by_product,
        "lots_overfed": sorted(
            code for code, state in lot_states.items() if state["overfed"]
        ),
        "interventions": len(interventions),
        "interventions_by_cause": by_cause,
        "interventions_by_status": by_outcome,
        "restart_success_pct": (
            percent(by_outcome["resolved"], closed) if closed else None
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "yeast", help="yeast strains, inoculation, YAN and stuck ferments"
    ).add_subparsers(dest="yeast_command", required=True)
    strain = top.add_parser("strain", help="yeast strains").add_subparsers(
        dest="strain_command", required=True
    )
    p = strain.add_parser("add", help="catalogue a yeast strain")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--species", required=True, choices=SPECIES)
    p.add_argument("--form", required=True, choices=FORMS)
    p.add_argument("--temp-min-c", required=True)
    p.add_argument("--temp-max-c", required=True)
    p.add_argument("--alcohol-tolerance-pct", required=True)
    p.add_argument("--nitrogen-demand", required=True, choices=DEMAND_CLASSES)
    p.add_argument("--so2-tolerance-mg-l", required=True)
    p.add_argument("--killer-factor", required=True, choices=KILLER_FACTORS)
    p.add_argument("--dose-min-g-hl", required=True)
    p.add_argument("--dose-max-g-hl", required=True)
    p.add_argument("--flocculation", required=True, choices=FLOCCULATIONS)
    p.add_argument("--supplier")
    p.add_argument("--notes")
    p.set_defaults(handler=add_strain)
    p = strain.add_parser("show", help="one strain and its inoculations")
    p.add_argument("code")
    p.set_defaults(handler=show_strain)
    p = strain.add_parser("list", help="list yeast strains")
    p.add_argument("--species", choices=SPECIES)
    p.add_argument("--demand", choices=DEMAND_CLASSES)
    p.add_argument("--status", choices=STRAIN_STATUSES)
    p.set_defaults(handler=list_strains)
    p = strain.add_parser("retire", help="retire a strain for good")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=retire_strain)
    inoculation = top.add_parser("inoculation", help="inoculations").add_subparsers(
        dest="inoculation_command", required=True
    )
    p = inoculation.add_parser("plan", help="plan an inoculation")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--kind", required=True, choices=INOCULATION_KINDS)
    p.add_argument("--role", required=True, choices=INOCULATION_ROLES)
    p.add_argument("--planned-on", required=True, help="YYYY-MM-DD")
    p.add_argument("--strain", help="cultured and pied de cuve only")
    p.add_argument("--dose-g-hl")
    p.add_argument("--must-temp-c")
    p.add_argument("--must-brix")
    p.add_argument("--must-so2-mg-l")
    p.add_argument("--override-reason")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_inoculation)
    p = inoculation.add_parser("rehydrate", help="rehydrate active dry yeast")
    p.add_argument("code")
    p.add_argument("--water-temp-c", required=True)
    p.add_argument("--minutes", required=True)
    p.add_argument("--protectant", required=True, choices=PROTECTANTS)
    p.add_argument("--acclimatisation-steps", required=True)
    p.add_argument("--on", help="rehydrated YYYY-MM-DD")
    p.set_defaults(handler=rehydrate_inoculation)
    p = inoculation.add_parser("pitch", help="pitch the inoculation")
    p.add_argument("code")
    p.add_argument("--must-temp-c")
    p.add_argument("--must-brix")
    p.add_argument("--must-so2-mg-l")
    p.add_argument("--viability-pct")
    p.add_argument("--override-reason")
    p.add_argument("--on", help="inoculated YYYY-MM-DD")
    p.set_defaults(handler=pitch_inoculation)
    p = inoculation.add_parser("establish", help="mark the ferment established")
    p.add_argument("code")
    p.add_argument("--current-brix")
    p.add_argument("--on", help="established YYYY-MM-DD")
    p.set_defaults(handler=establish_inoculation)
    p = inoculation.add_parser("fail", help="mark the inoculation failed")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=fail_inoculation)
    p = inoculation.add_parser("cancel", help="cancel a planned inoculation")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_inoculation)
    p = inoculation.add_parser("show", help="one inoculation")
    p.add_argument("code")
    p.set_defaults(handler=show_inoculation)
    p = inoculation.add_parser("list", help="list inoculations")
    p.add_argument("--lot")
    p.add_argument("--strain")
    p.add_argument("--status", choices=INOCULATION_STATUSES)
    p.add_argument("--role", choices=INOCULATION_ROLES)
    p.set_defaults(handler=list_inoculations)
    yan = top.add_parser("yan", help="YAN assessments").add_subparsers(
        dest="yan_command", required=True
    )
    p = yan.add_parser("add", help="assess must YAN against its sugar")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--yan-mg-l", required=True)
    p.add_argument("--brix", required=True)
    p.add_argument("--demand-class", choices=DEMAND_CLASSES)
    p.add_argument("--on", help="assessed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_yan)
    p = yan.add_parser("list", help="list YAN assessments")
    p.add_argument("--lot")
    p.add_argument("--verdict", choices=YAN_VERDICTS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_yan)
    p = yan.add_parser("void", help="void a mistaken assessment")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_yan)
    nutrient = top.add_parser("nutrient", help="nutrient additions").add_subparsers(
        dest="nutrient_command", required=True
    )
    p = nutrient.add_parser("add", help="record a nutrient addition")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--product", required=True, choices=PRODUCTS)
    p.add_argument("--dose-g-hl", required=True)
    p.add_argument("--timing", required=True, choices=TIMINGS)
    p.add_argument("--brix-at-addition")
    p.add_argument("--override-reason")
    p.add_argument("--on", help="added YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_nutrient)
    p = nutrient.add_parser("list", help="list nutrient additions")
    p.add_argument("--lot")
    p.add_argument("--product", choices=PRODUCTS)
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_nutrients)
    p = nutrient.add_parser("void", help="void a mistaken addition")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_nutrient)
    p = top.add_parser("lot", help="one lot's yeast and nutrition state")
    p.add_argument("--lot", required=True)
    p.set_defaults(handler=show_lot_nutrition)
    intervention = top.add_parser(
        "intervention", help="stuck-ferment interventions"
    ).add_subparsers(dest="intervention_command", required=True)
    p = intervention.add_parser("diagnose", help="diagnose a stuck ferment")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--cause", required=True, choices=CAUSES)
    p.add_argument("--residual-sugar-g-l", required=True)
    p.add_argument("--current-alcohol-pct", required=True)
    p.add_argument("--current-brix")
    p.add_argument("--va-g-l")
    p.add_argument("--on", help="diagnosed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=diagnose_intervention)
    p = intervention.add_parser("treat", help="start treatment")
    p.add_argument("code")
    p.add_argument("--treatment-plan", required=True)
    p.add_argument("--detox-hulls-g-hl")
    p.add_argument("--on", help="treating YYYY-MM-DD")
    p.set_defaults(handler=treat_intervention)
    p = intervention.add_parser("restart", help="restart with a pied de cuve")
    p.add_argument("code")
    p.add_argument("--restart-strain", required=True)
    p.add_argument("--pied-de-cuve-pct", required=True)
    p.add_argument("--override-reason")
    p.add_argument("--on", help="restarted YYYY-MM-DD")
    p.set_defaults(handler=restart_intervention)
    p = intervention.add_parser("resolve", help="resolve a restarted ferment")
    p.add_argument("code")
    p.add_argument("--final-residual-g-l", required=True)
    p.add_argument("--override-reason")
    p.add_argument("--on", help="resolved YYYY-MM-DD")
    p.set_defaults(handler=resolve_intervention)
    p = intervention.add_parser("abandon", help="abandon the rescue")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=abandon_intervention)
    p = intervention.add_parser("show", help="one intervention")
    p.add_argument("code")
    p.set_defaults(handler=show_intervention)
    p = intervention.add_parser("list", help="list interventions")
    p.add_argument("--lot")
    p.add_argument("--status", choices=INTERVENTION_STATUSES)
    p.add_argument("--cause", choices=CAUSES)
    p.set_defaults(handler=list_interventions)
    p = top.add_parser("kinds", help="species caps, YAN factors, protocols")
    p.set_defaults(handler=list_kinds)
    p = top.add_parser("report", help="yeast and nutrition summary")
    p.add_argument("--year")
    p.set_defaults(handler=report)
