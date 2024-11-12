"""Fining and cellar additions: agents, bench trials, additions.

What goes into a wine is a labelling, stability and flavour
decision, not a diary note. This module records the evidence and
the arithmetic around every addition:

* Agents are catalogued by category -- protein, mineral and
  synthetic finings, adsorbent carbon, tannin, enzyme, nutrient,
  acidulant, deacidifier, antioxidant, preservative and colour --
  each stating its form, its allergen source and the purposes it
  is actually for. A protein fining (egg white, casein, isinglass,
  chitosan, pea/soy protein) must declare which allergen it
  carries, because that declaration is what later puts "contains
  egg/milk/fish" on the label; mineral and synthetic finings and
  carbon carry none and may not invent one. The category/allergen
  and category/purpose compatibility tables below are the whole
  rule, mirrored as schema CHECKs where a single row can carry
  them. Every agent states a maximum dose in g/hL -- the legal or
  practical cap -- and any typical range must sit inside it.
  Adsorbent carbon must be for colour stripping or aroma, the two
  jobs it does; it is not a general fining.
* Bench trials are a dose ladder against one lot and agent: each
  trialled dose is scored 0-5 against the stated purpose, and the
  recommended dose is derived as the lowest dose meeting the
  target score, never asserted. A set moves open -> concluded
  (choosing a trialled dose, or recording an override for any
  other) or abandoned. Duplicate doses in one set are refused --
  a ladder with two rungs at the same height proves nothing.
* Additions move planned -> applied -> racked, with a cancelled
  exit from planned only (once it is in the wine it cannot be
  un-added, only racked off). Planning derives the total grams
  from the lot's volume, refuses a dose past the agent's cap
  without an override, and refuses a dose more than 25% away from
  a concluded bench trial's chosen dose for the same lot and
  agent without one either -- bench work that planning ignores is
  theatre. One un-racked fining addition per lot at a time:
  stacking a second fining on unsettled lees is the classic
  cellar error, while nutrients, acid and the like may stack.
  Applying records the actual grams (variance past 10% is
  flagged), requires a preparation note for powder finings
  (hydration is where bentonite and gelatin succeed or fail) and
  settling days for fining categories, deriving the earliest
  rack-off date; racking before it needs an override.
* A lot's additions state is derived, never stored: the allergens
  its applied additions oblige it to label, any rack-off still
  pending with its earliest date, the last addition, and the
  count and spend. Cost derives from the agent's price per kilo
  and the grams actually used unless an actual cost overrides it.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.cellar import get_lot
from caskly.common import entity_auditor, litres, on_date, resolve_ref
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

CATEGORIES = (
    "fining_protein",
    "fining_mineral",
    "fining_synthetic",
    "adsorbent",
    "tannin",
    "enzyme",
    "nutrient",
    "acidulant",
    "deacidifier",
    "antioxidant",
    "preservative",
    "colour",
    "other",
)
FINING_CATEGORIES = ("fining_protein", "fining_mineral", "fining_synthetic")
FORMS = ("powder", "liquid", "granule", "sheet")
ALLERGEN_SOURCES = ("none", "egg", "milk", "fish", "crustacean", "soy")
PURPOSES = (
    "protein_stability",
    "clarity",
    "phenolic_softening",
    "colour_stripping",
    "aroma",
    "microbial",
    "oxidation",
    "acidity_up",
    "acidity_down",
    "fermentation_nutrition",
    "other",
)
AGENT_STATUSES = ("active", "retired")
TRIAL_STATUSES = ("open", "concluded", "abandoned")
ADDITION_STATUSES = ("planned", "applied", "racked", "cancelled")
CLOSED_LOT_STATUSES = ("bottled", "archived")

# Which allergen sources each category may honestly declare. A
# protein fining is made of egg, milk, fish, crustacean or soy
# protein and must say which; bentonite, PVPP, carbon, tannin,
# enzymes, acids and sulfite carry no declarable allergen from
# this list, so "none" is the only honest entry. Nutrients may be
# soy-peptone based. "other" is the escape hatch and may declare
# anything, which is why it is not the default for real agents.
ALLERGEN_COMPATIBILITY: dict[str, tuple[str, ...]] = {
    "fining_protein": ("egg", "milk", "fish", "crustacean", "soy"),
    "fining_mineral": ("none",),
    "fining_synthetic": ("none",),
    "adsorbent": ("none",),
    "tannin": ("none",),
    "enzyme": ("none",),
    "nutrient": ("none", "soy"),
    "acidulant": ("none",),
    "deacidifier": ("none",),
    "antioxidant": ("none",),
    "preservative": ("none",),
    "colour": ("none",),
    "other": ALLERGEN_SOURCES,
}

# At least one stated purpose must be a job the category actually
# does: carbon strips colour or aroma, an acidulant raises
# acidity, a nutrient feeds a ferment. Extra purposes alongside
# are the cataloguer's claim and are recorded as stated.
PURPOSE_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "fining_protein": ("protein_stability", "clarity", "phenolic_softening"),
    "fining_mineral": ("protein_stability", "clarity"),
    "fining_synthetic": ("phenolic_softening", "clarity", "colour_stripping"),
    "adsorbent": ("colour_stripping", "aroma"),
    "tannin": ("phenolic_softening", "other"),
    "enzyme": ("clarity", "aroma", "fermentation_nutrition"),
    "nutrient": ("fermentation_nutrition",),
    "acidulant": ("acidity_up",),
    "deacidifier": ("acidity_down",),
    "antioxidant": ("oxidation",),
    "preservative": ("microbial", "oxidation"),
    "colour": ("other", "colour_stripping"),
    "other": PURPOSES,
}

# Doses are centi-g/hL (10 g/hL is 1000). No cellar addition in
# these categories is dosed past 1000 g/hL (10 g/L); a bigger
# number is a units error, most likely g/L typed as g/hL.
DOSE_MAX_CENTI = 100_000
# Bench scores run 0 (no effect) to 5 (target fully met); the
# default target a dose must reach to be recommended.
SCORE_MAX = 5
DEFAULT_TARGET_SCORE = 4
# Planning may drift this far from a concluded bench dose before
# it needs an override; applying may drift this far from the
# planned grams before the variance is flagged.
BENCH_DEVIATION_PCT = 25
VARIANCE_FLAG_PCT = 10
SETTLING_MAX_DAYS = 60

_audit = entity_auditor("additions")


def _dose(value: str | None, field: str) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 100, minimum=1, maximum=DOSE_MAX_CENTI)


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def _grams_mg(value: str | None, field: str) -> int | None:
    if value is None:
        return None
    return parse_scaled(value, field, 1000, minimum=1)


def _require_open_lot(lot: sqlite3.Row, action: str) -> None:
    if lot["status"] in CLOSED_LOT_STATUSES:
        raise TransitionError(
            f"lot {lot['code']} is {lot['status']}; it cannot be {action}"
        )


def planned_mg(dose_centi: int, volume_ml: int) -> int:
    """Total milligrams a g/hL dose means for a lot's volume."""
    return (dose_centi * volume_ml + 5000) // 10_000


def derived_cost_cents(unit_cost_cents_per_kg: int | None, mg: int) -> int | None:
    if unit_cost_cents_per_kg is None:
        return None
    return unit_cost_cents_per_kg * mg // 1_000_000


def get_agent(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, "SELECT * FROM addition_agents", ref, "addition agent")


def get_trial(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT t.*, l.code AS lot_code, a.code AS agent_code,"
        " a.category AS agent_category, a.allergen_source,"
        " a.max_dose_centi_g_hl AS agent_max_dose_centi"
        " FROM bench_trial_sets t"
        " JOIN wine_lots l ON l.id = t.lot_id"
        " JOIN addition_agents a ON a.id = t.agent_id",
        ref,
        "bench trial",
        key="t.code",
    )


def get_addition(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT d.*, l.code AS lot_code, l.status AS lot_status,"
        " l.volume_ml AS lot_volume_ml, a.code AS agent_code,"
        " a.category AS agent_category, a.form AS agent_form,"
        " a.allergen_source, a.max_dose_centi_g_hl AS agent_max_dose_centi,"
        " a.unit_cost_cents_per_kg"
        " FROM addition_records d"
        " JOIN wine_lots l ON l.id = d.lot_id"
        " JOIN addition_agents a ON a.id = d.agent_id",
        ref,
        "cellar addition",
        key="d.code",
    )


def agent_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    for field in (
        "max_dose_centi_g_hl",
        "typical_min_centi_g_hl",
        "typical_max_centi_g_hl",
    ):
        value = data.pop(field)
        data[field.replace("_centi_g_hl", "_g_hl")] = (
            None if value is None else format_scaled(int(value), 100)
        )
    cost = data.pop("unit_cost_cents_per_kg")
    data["unit_cost_per_kg"] = None if cost is None else format_money(int(cost))
    data["purposes"] = [p for p in str(data.pop("purposes")).split(",") if p]
    data["labelling_required"] = data["allergen_source"] != "none"
    usage = store.one(
        "SELECT COUNT(*) AS additions,"
        " SUM(CASE WHEN status IN ('applied', 'racked') THEN 1 ELSE 0 END)"
        "   AS applied,"
        " COALESCE(SUM(CASE WHEN status IN ('applied', 'racked')"
        "   THEN COALESCE(actual_mg, 0) ELSE 0 END), 0) AS mg"
        " FROM addition_records WHERE agent_id = ?",
        (int(row["id"]),),
    )
    data["additions"] = int(usage["additions"]) if usage is not None else 0
    data["additions_applied"] = int(usage["applied"] or 0) if usage else 0
    mg = int(usage["mg"]) if usage is not None else 0
    data["grams_used"] = format_scaled(mg, 1000)
    spend = derived_cost_cents(None if cost is None else int(cost), mg)
    data["derived_spend"] = None if spend is None else format_money(spend)
    return data


def _trial_doses(store: Store, set_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM bench_trial_doses WHERE set_id = ?" " ORDER BY dose_centi_g_hl",
        (set_id,),
    )


def recommended_dose_centi(doses: list[sqlite3.Row], target_score: int) -> int | None:
    """Lowest trialled dose meeting the target score, if any."""
    for dose in doses:  # already ordered by dose ascending
        if int(dose["score"]) >= target_score:
            return int(dose["dose_centi_g_hl"])
    return None


def trial_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    max_dose = int(data.pop("agent_max_dose_centi"))
    chosen = data.pop("chosen_dose_centi_g_hl")
    data["chosen_dose_g_hl"] = (
        None if chosen is None else format_scaled(int(chosen), 100)
    )
    data["labelling_required"] = data["allergen_source"] != "none"
    doses = _trial_doses(store, int(row["id"]))
    data["doses"] = [
        {
            "dose_g_hl": format_scaled(int(d["dose_centi_g_hl"]), 100),
            "score": int(d["score"]),
            "meets_target": int(d["score"]) >= int(row["target_score"]),
            "assessed_on": d["assessed_on"],
            "assessor": d["assessor"],
            "notes": d["notes"],
        }
        for d in doses
    ]
    recommended = recommended_dose_centi(doses, int(row["target_score"]))
    data["recommended_dose_g_hl"] = (
        None if recommended is None else format_scaled(recommended, 100)
    )
    data["recommended_over_agent_max"] = bool(
        recommended is not None and recommended > max_dose
    )
    return data


def addition_view(row: sqlite3.Row, as_of: date | None = None) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("lot_status", None)
    lot_volume_ml = int(data.pop("lot_volume_ml"))
    max_dose = int(data.pop("agent_max_dose_centi"))
    unit_cost = data.pop("unit_cost_cents_per_kg")
    dose = int(data.pop("dose_centi_g_hl"))
    data["dose_g_hl"] = format_scaled(dose, 100)
    data["agent_max_dose_g_hl"] = format_scaled(max_dose, 100)
    data["dose_over_agent_max"] = dose > max_dose
    planned = int(data.pop("planned_mg"))
    actual = data.pop("actual_mg")
    data["planned_grams"] = format_scaled(planned, 1000)
    data["actual_grams"] = None if actual is None else format_scaled(int(actual), 1000)
    data["variance_pct"] = (
        percent(int(actual) - planned, planned) if actual is not None else None
    )
    data["variance_flag"] = bool(
        actual is not None
        and abs(int(actual) - planned) * 100 > planned * VARIANCE_FLAG_PCT
    )
    planned_cost = derived_cost_cents(
        None if unit_cost is None else int(unit_cost), planned
    )
    data["planned_cost"] = None if planned_cost is None else format_money(planned_cost)
    override_cost = data.pop("actual_cost_cents")
    if override_cost is not None:
        effective: int | None = int(override_cost)
        data["cost_source"] = "override"
    elif actual is not None:
        effective = derived_cost_cents(
            None if unit_cost is None else int(unit_cost), int(actual)
        )
        data["cost_source"] = "derived" if effective is not None else None
    else:
        effective = None
        data["cost_source"] = None
    data["actual_cost"] = None if effective is None else format_money(effective)
    data["labelling_required"] = data["allergen_source"] != "none"
    earliest = None
    if data.get("applied_on") and data.get("settling_days") is not None:
        earliest = parse_date(str(data["applied_on"])) + timedelta(
            days=int(data["settling_days"])
        )
    data["earliest_rack_on"] = None if earliest is None else earliest.isoformat()
    today = as_of or date.today()
    data["rack_overdue"] = bool(
        data["status"] == "applied" and earliest is not None and earliest < today
    )
    data["lot_volume_l"] = litres(lot_volume_ml)
    return data


def _validate_agent(
    category: str,
    form: str,
    allergen: str,
    purposes: list[str],
    max_dose: int,
    typical_min: int | None,
    typical_max: int | None,
) -> None:
    allowed = ALLERGEN_COMPATIBILITY[category]
    if allergen not in allowed:
        if category == "fining_protein":
            raise ValidationError(
                "a protein fining must declare its allergen source"
                f" (one of: {', '.join(allowed)}); that declaration"
                " is what the label will carry"
            )
        raise ValidationError(
            f"{category} agents declare allergen source"
            f" {' or '.join(allowed)}, not {allergen}"
        )
    if form == "sheet" and category not in FINING_CATEGORIES:
        raise ValidationError(
            f"sheet form is a fining sheet; {category} is not dosed as one"
        )
    required = PURPOSE_REQUIREMENTS[category]
    if not any(purpose in required for purpose in purposes):
        raise ValidationError(
            f"a {category} agent must state at least one of its real"
            f" purposes: {', '.join(required)}"
        )
    if (typical_min is None) != (typical_max is None):
        raise ValidationError(
            "a typical dose range needs both --typical-min-g-hl"
            " and --typical-max-g-hl"
        )
    if typical_min is not None and typical_max is not None:
        if typical_min > typical_max:
            raise ValidationError("typical-min-g-hl cannot exceed typical-max-g-hl")
        if typical_max > max_dose:
            raise ValidationError(
                f"typical-max-g-hl {format_scaled(typical_max, 100)} passes"
                f" the agent's own max dose {format_scaled(max_dose, 100)} g/hL"
            )


def add_agent(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    category = require_choice(args.category, "category", CATEGORIES)
    form = require_choice(args.form, "form", FORMS)
    allergen = require_choice(
        args.allergen_source or "none", "allergen-source", ALLERGEN_SOURCES
    )
    purposes: list[str] = []
    for purpose in args.purpose or []:
        require_choice(purpose, "purpose", PURPOSES)
        if purpose not in purposes:
            purposes.append(purpose)
    if not purposes:
        raise ValidationError("an agent needs at least one --purpose")
    max_dose = _dose(args.max_dose_g_hl, "max-dose-g-hl")
    if max_dose is None:
        raise ValidationError("max-dose-g-hl is required")
    typical_min = _dose(args.typical_min_g_hl, "typical-min-g-hl")
    typical_max = _dose(args.typical_max_g_hl, "typical-max-g-hl")
    _validate_agent(
        category, form, allergen, purposes, max_dose, typical_min, typical_max
    )
    unit_cost = _money(args.unit_cost_per_kg, "unit-cost-per-kg")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO addition_agents (code, name, category, form,"
                " allergen_source, purposes, max_dose_centi_g_hl,"
                " typical_min_centi_g_hl, typical_max_centi_g_hl,"
                " unit_cost_cents_per_kg, supplier, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    require_text(args.name, "name"),
                    category,
                    form,
                    allergen,
                    ",".join(purposes),
                    max_dose,
                    typical_min,
                    typical_max,
                    unit_cost,
                    optional_text(args.supplier, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"addition agent {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "agent.add",
            "addition_agents",
            int(cur.lastrowid or 0),
            code=code,
            category=category,
            allergen_source=allergen,
            max_dose_g_hl=format_scaled(max_dose, 100),
        )
    return {"agent": agent_view(store, get_agent(store, code))}


def retire_agent(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_agent(store, args.code)
    if row["status"] == "retired":
        raise TransitionError(f"addition agent {row['code']} is already retired")
    reason = require_text(args.reason, "reason")
    live = store.scalar(
        "SELECT (SELECT COUNT(*) FROM addition_records"
        "        WHERE agent_id = ? AND status IN ('planned', 'applied'))"
        "     + (SELECT COUNT(*) FROM bench_trial_sets"
        "        WHERE agent_id = ? AND status = 'open')",
        (int(row["id"]), int(row["id"])),
    )
    if int(live or 0) > 0:
        raise TransitionError(
            f"addition agent {row['code']} has {live} live addition(s) or"
            " open bench trial(s); finish or cancel them before retiring it"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE addition_agents SET status = 'retired', retire_reason = ?"
            " WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "agent.retire",
            "addition_agents",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"agent": agent_view(store, get_agent(store, args.code))}


def list_agents(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM addition_agents WHERE 1 = 1"
    params: list[Any] = []
    if args.category:
        sql += " AND category = ?"
        params.append(require_choice(args.category, "category", CATEGORIES))
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", AGENT_STATUSES))
    if args.allergen_source:
        sql += " AND allergen_source = ?"
        params.append(
            require_choice(args.allergen_source, "allergen-source", ALLERGEN_SOURCES)
        )
    if args.labelling_required:
        sql += " AND allergen_source != 'none'"
    rows = store.all(sql + " ORDER BY category, code", tuple(params))
    return {"agents": [agent_view(store, row) for row in rows]}


def _require_agent_purpose(agent: sqlite3.Row, purpose: str) -> None:
    stated = [p for p in str(agent["purposes"]).split(",") if p]
    if purpose not in stated:
        raise ValidationError(
            f"agent {agent['code']} is catalogued for"
            f" {', '.join(stated)}, not {purpose}; catalogue the"
            " purpose on the agent before using it for that job"
        )


def open_trial(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "bench-trialled")
    agent = get_agent(store, args.agent)
    if agent["status"] != "active":
        raise TransitionError(
            f"addition agent {agent['code']} is {agent['status']};"
            " it cannot be bench-trialled"
        )
    purpose = require_choice(args.purpose, "purpose", PURPOSES)
    _require_agent_purpose(agent, purpose)
    target = require_int(
        args.target_score, "target-score", minimum=1, maximum=SCORE_MAX
    )
    opened_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO bench_trial_sets (code, lot_id, agent_id,"
                " purpose, target_score, opened_on, assessor, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    int(agent["id"]),
                    purpose,
                    target,
                    opened_on.isoformat(),
                    optional_text(args.assessor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"bench trial {code} already exists (or lot {lot['code']}"
                f" already has an open trial for {agent['code']})",
            ) from exc
        _audit(
            store,
            args.actor,
            "trial.open",
            "bench_trial_sets",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            agent=agent["code"],
            purpose=purpose,
            target_score=target,
        )
    return {"trial": trial_view(store, get_trial(store, code))}


def add_trial_dose(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_trial(store, args.code)
    if row["status"] != "open":
        raise TransitionError(f"bench trial {row['code']} is {row['status']}, not open")
    lot = get_lot(store, str(row["lot_code"]))
    _require_open_lot(lot, "bench-trialled")
    dose = _dose(args.dose_g_hl, "dose-g-hl")
    if dose is None:
        raise ValidationError("dose-g-hl is required")
    score = require_int(args.score, "score", minimum=0, maximum=SCORE_MAX)
    assessed_on = on_date(args)
    if assessed_on < parse_date(str(row["opened_on"])):
        raise ValidationError("a dose cannot be assessed before the trial opened")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO bench_trial_doses (set_id, dose_centi_g_hl,"
                " score, assessed_on, assessor, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    dose,
                    score,
                    assessed_on.isoformat(),
                    optional_text(args.assessor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"bench trial {row['code']} already has a"
                f" {format_scaled(dose, 100)} g/hL rung; a ladder"
                " cannot have two rungs at the same height",
            ) from exc
        _audit(
            store,
            args.actor,
            "trial.dose",
            "bench_trial_sets",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            agent=row["agent_code"],
            dose_g_hl=format_scaled(dose, 100),
            score=score,
        )
        _ = cur
    return {"trial": trial_view(store, get_trial(store, args.code))}


def conclude_trial(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_trial(store, args.code)
    if row["status"] != "open":
        raise TransitionError(f"bench trial {row['code']} is {row['status']}, not open")
    doses = _trial_doses(store, int(row["id"]))
    if len(doses) < 2:
        raise ValidationError(
            "a bench ladder needs at least two trialled doses before"
            " it can conclude; one rung is a guess, not a ladder"
        )
    override = optional_text(args.override)
    recommended = recommended_dose_centi(doses, int(row["target_score"]))
    chosen = _dose(args.chosen_dose_g_hl, "chosen-dose-g-hl")
    if chosen is None:
        if recommended is None:
            raise ValidationError(
                f"no trialled dose met the target score"
                f" {row['target_score']}; state --chosen-dose-g-hl"
                " with an --override, or abandon the trial"
            )
        chosen = recommended
    trialled = {int(d["dose_centi_g_hl"]) for d in doses}
    if chosen not in trialled and not override:
        raise ValidationError(
            f"chosen dose {format_scaled(chosen, 100)} g/hL was not"
            " trialled; pick a rung of the ladder or record --override"
        )
    if recommended is None and not override:
        raise ValidationError(
            f"no trialled dose met the target score {row['target_score']};"
            " concluding anyway needs an --override saying why"
        )
    max_dose = int(row["agent_max_dose_centi"])
    if chosen > max_dose and not override:
        raise ValidationError(
            f"chosen dose {format_scaled(chosen, 100)} g/hL passes"
            f" {row['agent_code']}'s max dose"
            f" {format_scaled(max_dose, 100)} g/hL; record --override"
            " to conclude above the cap"
        )
    closed_on = on_date(args)
    if closed_on < parse_date(str(row["opened_on"])):
        raise ValidationError("a trial cannot conclude before it opened")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE bench_trial_sets SET status = 'concluded',"
            " chosen_dose_centi_g_hl = ?, closed_on = ?,"
            " override_reason = ? WHERE id = ?",
            (chosen, closed_on.isoformat(), override, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "trial.conclude",
            "bench_trial_sets",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            agent=row["agent_code"],
            chosen_dose_g_hl=format_scaled(chosen, 100),
            recommended_dose_g_hl=(
                None if recommended is None else format_scaled(recommended, 100)
            ),
            override=override or None,
        )
    return {"trial": trial_view(store, get_trial(store, args.code))}


def abandon_trial(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_trial(store, args.code)
    if row["status"] != "open":
        raise TransitionError(f"bench trial {row['code']} is {row['status']}, not open")
    reason = require_text(args.reason, "reason")
    closed_on = on_date(args)
    if closed_on < parse_date(str(row["opened_on"])):
        raise ValidationError("a trial cannot be abandoned before it opened")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE bench_trial_sets SET status = 'abandoned',"
            " closed_on = ?, abandon_reason = ? WHERE id = ?",
            (closed_on.isoformat(), reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "trial.abandon",
            "bench_trial_sets",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            agent=row["agent_code"],
            reason=reason,
        )
    return {"trial": trial_view(store, get_trial(store, args.code))}


def list_trials(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT t.*, l.code AS lot_code, a.code AS agent_code,"
        " a.category AS agent_category, a.allergen_source,"
        " a.max_dose_centi_g_hl AS agent_max_dose_centi"
        " FROM bench_trial_sets t"
        " JOIN wine_lots l ON l.id = t.lot_id"
        " JOIN addition_agents a ON a.id = t.agent_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.lot:
        sql += " AND t.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.agent:
        sql += " AND t.agent_id = ?"
        params.append(int(get_agent(store, args.agent)["id"]))
    if args.status:
        sql += " AND t.status = ?"
        params.append(require_choice(args.status, "status", TRIAL_STATUSES))
    rows = store.all(sql + " ORDER BY t.opened_on DESC, t.id DESC", tuple(params))
    return {"trials": [trial_view(store, row) for row in rows]}


def _latest_concluded_trial(
    store: Store, lot_id: int, agent_id: int
) -> sqlite3.Row | None:
    return store.one(
        "SELECT * FROM bench_trial_sets WHERE lot_id = ? AND agent_id = ?"
        " AND status = 'concluded' ORDER BY closed_on DESC, id DESC LIMIT 1",
        (lot_id, agent_id),
    )


def plan_addition(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    lot = get_lot(store, args.lot)
    _require_open_lot(lot, "added to")
    if int(lot["volume_ml"]) <= 0:
        raise ValidationError(
            f"lot {lot['code']} holds no wine; a dose per hectolitre"
            " of nothing is not a plan"
        )
    agent = get_agent(store, args.agent)
    if agent["status"] != "active":
        raise TransitionError(
            f"addition agent {agent['code']} is {agent['status']};"
            " it cannot be planned"
        )
    purpose = require_choice(args.purpose, "purpose", PURPOSES)
    _require_agent_purpose(agent, purpose)
    dose = _dose(args.dose_g_hl, "dose-g-hl")
    if dose is None:
        raise ValidationError("dose-g-hl is required")
    override = optional_text(args.override)
    max_dose = int(agent["max_dose_centi_g_hl"])
    if dose > max_dose and not override:
        raise ValidationError(
            f"dose {format_scaled(dose, 100)} g/hL passes"
            f" {agent['code']}'s max dose {format_scaled(max_dose, 100)}"
            " g/hL; record --override to plan above the cap"
        )
    trial = _latest_concluded_trial(store, int(lot["id"]), int(agent["id"]))
    if trial is not None and trial["chosen_dose_centi_g_hl"] is not None:
        chosen = int(trial["chosen_dose_centi_g_hl"])
        if abs(dose - chosen) * 100 > chosen * BENCH_DEVIATION_PCT and not override:
            raise ValidationError(
                f"dose {format_scaled(dose, 100)} g/hL is more than"
                f" {BENCH_DEVIATION_PCT}% away from bench trial"
                f" {trial['code']}'s chosen"
                f" {format_scaled(chosen, 100)} g/hL for this lot and"
                " agent; follow the bench or record --override"
            )
    if str(agent["category"]) in FINING_CATEGORIES:
        live = store.one(
            "SELECT d.code, a.category FROM addition_records d"
            " JOIN addition_agents a ON a.id = d.agent_id"
            " WHERE d.lot_id = ? AND d.status IN ('planned', 'applied')"
            " AND a.category IN ('fining_protein', 'fining_mineral',"
            "                    'fining_synthetic')"
            " ORDER BY d.id LIMIT 1",
            (int(lot["id"]),),
        )
        if live is not None:
            raise ConflictError(
                f"lot {lot['code']} already has un-racked fining"
                f" addition {live['code']} ({live['category']}); rack"
                " it off before stacking another fining on the lees"
            )
    grams_mg = planned_mg(dose, int(lot["volume_ml"]))
    planned_on = on_date(args)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO addition_records (code, lot_id, agent_id,"
                " bench_trial_set_id, purpose, dose_centi_g_hl,"
                " planned_mg, planned_on, override_reason, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(lot["id"]),
                    int(agent["id"]),
                    None if trial is None else int(trial["id"]),
                    purpose,
                    dose,
                    grams_mg,
                    planned_on.isoformat(),
                    override,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"cellar addition {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "addition.plan",
            "addition_records",
            int(cur.lastrowid or 0),
            code=code,
            lot=lot["code"],
            agent=agent["code"],
            purpose=purpose,
            dose_g_hl=format_scaled(dose, 100),
            planned_grams=format_scaled(grams_mg, 1000),
            bench_trial=None if trial is None else trial["code"],
            override=override or None,
        )
    return {"addition": addition_view(get_addition(store, code))}


def apply_addition(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_addition(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"cellar addition {row['code']} is {row['status']}, not planned"
        )
    lot = get_lot(store, str(row["lot_code"]))
    _require_open_lot(lot, "added to")
    applied_on = on_date(args)
    if applied_on < parse_date(str(row["planned_on"])):
        raise ValidationError("an addition cannot be applied before it was planned")
    actual_mg = _grams_mg(args.actual_grams, "actual-grams")
    if actual_mg is None:
        actual_mg = int(row["planned_mg"])
    preparation = optional_text(args.preparation_note)
    if (
        str(row["agent_form"]) == "powder"
        and str(row["agent_category"]) in FINING_CATEGORIES
        and not preparation
    ):
        raise ValidationError(
            f"{row['agent_code']} is a powder fining; applying it needs"
            " a --preparation-note (hydration medium, temperature and"
            " rest), where powder finings succeed or fail"
        )
    settling = args.settling_days
    if settling is not None:
        settling = require_int(
            settling, "settling-days", minimum=1, maximum=SETTLING_MAX_DAYS
        )
    if str(row["agent_category"]) in FINING_CATEGORIES and settling is None:
        raise ValidationError(
            f"a {row['agent_category']} addition needs --settling-days"
            " so its earliest rack-off date is derived, not remembered"
        )
    cost = _money(args.actual_cost, "actual-cost")
    variance = percent(actual_mg - int(row["planned_mg"]), int(row["planned_mg"]))
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE addition_records SET status = 'applied',"
            " applied_on = ?, actual_mg = ?, preparation_note = ?,"
            " settling_days = ?, actual_cost_cents = ? WHERE id = ?",
            (
                applied_on.isoformat(),
                actual_mg,
                preparation,
                settling,
                cost,
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "addition.apply",
            "addition_records",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            agent=row["agent_code"],
            actual_grams=format_scaled(actual_mg, 1000),
            variance_pct=variance,
            settling_days=settling,
            allergen_source=row["allergen_source"],
        )
    return {"addition": addition_view(get_addition(store, args.code))}


def rack_addition(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_addition(store, args.code)
    if row["status"] != "applied":
        raise TransitionError(
            f"cellar addition {row['code']} is {row['status']}, not applied;"
            " only an applied addition can be racked off"
        )
    racked_on = on_date(args)
    if racked_on < parse_date(str(row["applied_on"])):
        raise ValidationError("rack-off must not predate the application")
    override = optional_text(args.override)
    if row["settling_days"] is not None:
        earliest = parse_date(str(row["applied_on"])) + timedelta(
            days=int(row["settling_days"])
        )
        if racked_on < earliest and not override:
            raise ValidationError(
                f"{row['code']} was applied {row['applied_on']} with"
                f" {row['settling_days']} settling days; earliest"
                f" rack-off is {earliest.isoformat()} -- racking"
                " unsettled fining back into the wine needs --override"
            )
    merged = "; ".join(
        part
        for part in (
            None if row["override_reason"] is None else str(row["override_reason"]),
            override,
        )
        if part
    )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE addition_records SET status = 'racked', racked_on = ?,"
            " override_reason = ? WHERE id = ?",
            (racked_on.isoformat(), merged, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "addition.rack",
            "addition_records",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            agent=row["agent_code"],
            override=override or None,
        )
    return {"addition": addition_view(get_addition(store, args.code))}


def cancel_addition(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_addition(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"cellar addition {row['code']} is {row['status']}, not planned;"
            " an applied addition is in the wine and can only be racked off"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE addition_records SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "addition.cancel",
            "addition_records",
            int(row["id"]),
            code=row["code"],
            lot=row["lot_code"],
            agent=row["agent_code"],
            reason=reason,
        )
    return {"addition": addition_view(get_addition(store, args.code))}


def list_additions(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT d.*, l.code AS lot_code, l.status AS lot_status,"
        " l.volume_ml AS lot_volume_ml, a.code AS agent_code,"
        " a.category AS agent_category, a.form AS agent_form,"
        " a.allergen_source, a.max_dose_centi_g_hl AS agent_max_dose_centi,"
        " a.unit_cost_cents_per_kg"
        " FROM addition_records d"
        " JOIN wine_lots l ON l.id = d.lot_id"
        " JOIN addition_agents a ON a.id = d.agent_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.lot:
        sql += " AND d.lot_id = ?"
        params.append(int(get_lot(store, args.lot)["id"]))
    if args.agent:
        sql += " AND d.agent_id = ?"
        params.append(int(get_agent(store, args.agent)["id"]))
    if args.category:
        sql += " AND a.category = ?"
        params.append(require_choice(args.category, "category", CATEGORIES))
    if args.status:
        sql += " AND d.status = ?"
        params.append(require_choice(args.status, "status", ADDITION_STATUSES))
    rows = store.all(sql + " ORDER BY d.planned_on DESC, d.id DESC", tuple(params))
    return {"additions": [addition_view(row) for row in rows]}


def lot_state(store: Store, lot_id: int, as_of: date | None = None) -> dict[str, Any]:
    """Derive a lot's additions state: labelling, rack-offs, spend."""
    today = as_of or date.today()
    rows = store.all(
        "SELECT d.*, l.code AS lot_code, l.status AS lot_status,"
        " l.volume_ml AS lot_volume_ml, a.code AS agent_code,"
        " a.category AS agent_category, a.form AS agent_form,"
        " a.allergen_source, a.max_dose_centi_g_hl AS agent_max_dose_centi,"
        " a.unit_cost_cents_per_kg"
        " FROM addition_records d"
        " JOIN wine_lots l ON l.id = d.lot_id"
        " JOIN addition_agents a ON a.id = d.agent_id"
        " WHERE d.lot_id = ? ORDER BY d.planned_on DESC, d.id DESC",
        (lot_id,),
    )
    views = [addition_view(row, today) for row in rows]
    applied = [v for v in views if v["status"] in ("applied", "racked")]
    allergens = sorted(
        {str(v["allergen_source"]) for v in applied if v["labelling_required"]}
    )
    pending = [v for v in views if v["status"] == "applied"]
    planned = [v for v in views if v["status"] == "planned"]
    if any(v["agent_category"] in FINING_CATEGORIES for v in pending):
        state = "settling"
    elif pending:
        state = "applied"
    elif planned:
        state = "planned"
    elif applied:
        state = "racked"
    else:
        state = "none"
    spend_row = store.one(
        "SELECT COALESCE(SUM(COALESCE(d.actual_cost_cents,"
        "   a.unit_cost_cents_per_kg * d.actual_mg / 1000000)), 0) AS cents,"
        " SUM(CASE WHEN d.actual_cost_cents IS NOT NULL"
        "   OR a.unit_cost_cents_per_kg IS NOT NULL THEN 1 ELSE 0 END)"
        "   AS priced"
        " FROM addition_records d"
        " JOIN addition_agents a ON a.id = d.agent_id"
        " WHERE d.lot_id = ? AND d.status IN ('applied', 'racked')",
        (lot_id,),
    )
    spend_cents = int(spend_row["cents"]) if spend_row is not None else 0
    spend_known = bool(spend_row is not None and spend_row["priced"])
    return {
        "additions_state": state,
        "labelling_allergens": allergens,
        "labelling_required": bool(allergens),
        "pending_rack_offs": pending,
        "overdue_rack_offs": [v for v in pending if v["rack_overdue"]],
        "planned_additions": planned,
        "last_addition": views[0] if views else None,
        "additions": views,
        "additions_total": len(views),
        "additions_applied": len(applied),
        "spend": format_money(spend_cents) if spend_known else None,
    }


def show_lot(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    lot = get_lot(store, args.lot)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    state = lot_state(store, int(lot["id"]), as_of)
    return {
        "lot": {
            "code": lot["code"],
            "name": lot["name"],
            "vintage": int(lot["vintage"]),
            "style": lot["style"],
            "status": lot["status"],
            "volume_l": litres(int(lot["volume_ml"])),
            "variety_name": lot["variety_name"],
        },
        "as_of": as_of.isoformat(),
        **state,
    }


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "categories": list(CATEGORIES),
        "fining_categories": list(FINING_CATEGORIES),
        "forms": list(FORMS),
        "allergen_sources": list(ALLERGEN_SOURCES),
        "purposes": list(PURPOSES),
        "allergen_compatibility": {
            category: list(allowed)
            for category, allowed in ALLERGEN_COMPATIBILITY.items()
        },
        "purpose_requirements": {
            category: list(required)
            for category, required in PURPOSE_REQUIREMENTS.items()
        },
        "bench_score_range": f"0-{SCORE_MAX}",
        "default_target_score": DEFAULT_TARGET_SCORE,
        "bench_deviation_override_pct": BENCH_DEVIATION_PCT,
        "variance_flag_pct": VARIANCE_FLAG_PCT,
        "max_dose_g_hl": format_scaled(DOSE_MAX_CENTI, 100),
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    pending = [
        addition_view(row, as_of)
        for row in store.all(
            "SELECT d.*, l.code AS lot_code, l.status AS lot_status,"
            " l.volume_ml AS lot_volume_ml, a.code AS agent_code,"
            " a.category AS agent_category, a.form AS agent_form,"
            " a.allergen_source,"
            " a.max_dose_centi_g_hl AS agent_max_dose_centi,"
            " a.unit_cost_cents_per_kg"
            " FROM addition_records d"
            " JOIN wine_lots l ON l.id = d.lot_id"
            " JOIN addition_agents a ON a.id = d.agent_id"
            " WHERE d.status = 'applied'"
            " AND l.status NOT IN ('bottled', 'archived')"
            " ORDER BY d.applied_on, d.id"
        )
    ]
    allergen_lots = [
        {
            "lot_code": row["lot_code"],
            "status": row["status"],
            "volume_l": litres(int(row["volume_ml"])),
            "allergens": sorted(str(row["allergens"]).split(",")),
        }
        for row in store.all(
            "SELECT l.code AS lot_code, l.status, l.volume_ml,"
            " GROUP_CONCAT(DISTINCT a.allergen_source) AS allergens"
            " FROM addition_records d"
            " JOIN wine_lots l ON l.id = d.lot_id"
            " JOIN addition_agents a ON a.id = d.agent_id"
            " WHERE d.status IN ('applied', 'racked')"
            " AND a.allergen_source != 'none'"
            " AND l.status NOT IN ('bottled', 'archived')"
            " GROUP BY l.id ORDER BY l.code"
        )
    ]
    spend_rows = store.all(
        "SELECT a.category, COUNT(*) AS applied,"
        " COALESCE(SUM(d.actual_mg), 0) AS mg,"
        " COALESCE(SUM(COALESCE(d.actual_cost_cents,"
        "   a.unit_cost_cents_per_kg * d.actual_mg / 1000000, 0)), 0)"
        "   AS cents,"
        " SUM(CASE WHEN d.actual_cost_cents IS NULL"
        "   AND a.unit_cost_cents_per_kg IS NULL THEN 1 ELSE 0 END)"
        "   AS unpriced"
        " FROM addition_records d"
        " JOIN addition_agents a ON a.id = d.agent_id"
        " WHERE d.status IN ('applied', 'racked')"
        " GROUP BY a.category ORDER BY a.category"
    )
    spend_by_category = {
        str(row["category"]): {
            "additions_applied": int(row["applied"]),
            "grams_used": format_scaled(int(row["mg"]), 1000),
            "spend": format_money(int(row["cents"])),
            "spend_unpriced": int(row["unpriced"] or 0),
        }
        for row in spend_rows
    }
    totals = store.one(
        "SELECT COUNT(*) AS additions,"
        " SUM(CASE WHEN status = 'planned' THEN 1 ELSE 0 END) AS planned,"
        " SUM(CASE WHEN status = 'applied' THEN 1 ELSE 0 END) AS applied,"
        " SUM(CASE WHEN status = 'racked' THEN 1 ELSE 0 END) AS racked,"
        " SUM(CASE WHEN status = 'cancelled' THEN 1 ELSE 0 END) AS cancelled"
        " FROM addition_records"
    )
    trials = store.one(
        "SELECT SUM(CASE WHEN status = 'open' THEN 1 ELSE 0 END) AS open,"
        " SUM(CASE WHEN status = 'concluded' THEN 1 ELSE 0 END) AS concluded,"
        " SUM(CASE WHEN status = 'abandoned' THEN 1 ELSE 0 END) AS abandoned"
        " FROM bench_trial_sets"
    )
    open_lots = int(
        store.scalar(
            "SELECT COUNT(*) FROM wine_lots"
            " WHERE status NOT IN ('bottled', 'archived')"
        )
        or 0
    )
    return {
        "as_of": as_of.isoformat(),
        "open_lots": open_lots,
        "additions": int(totals["additions"]) if totals is not None else 0,
        "additions_planned": int(totals["planned"] or 0) if totals else 0,
        "additions_applied": int(totals["applied"] or 0) if totals else 0,
        "additions_racked": int(totals["racked"] or 0) if totals else 0,
        "additions_cancelled": int(totals["cancelled"] or 0) if totals else 0,
        "pending_rack_offs": pending,
        "overdue_rack_offs": [v for v in pending if v["rack_overdue"]],
        "allergen_lots": allergen_lots,
        "spend_by_category": spend_by_category,
        "spend": format_money(sum(int(row["cents"]) for row in spend_rows)),
        "trials_open": int(trials["open"] or 0) if trials else 0,
        "trials_concluded": int(trials["concluded"] or 0) if trials else 0,
        "trials_abandoned": int(trials["abandoned"] or 0) if trials else 0,
        "agents": [
            agent_view(store, row)
            for row in store.all(
                "SELECT * FROM addition_agents WHERE status = 'active'"
                " ORDER BY category, code"
            )
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "additions", help="fining and cellar additions, agents and bench trials"
    ).add_subparsers(dest="additions_command", required=True)
    agent = top.add_parser("agent", help="addition agents catalogue").add_subparsers(
        dest="agent_command", required=True
    )
    p = agent.add_parser("add", help="catalogue an addition agent")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--category", required=True, choices=CATEGORIES)
    p.add_argument("--form", required=True, choices=FORMS)
    p.add_argument("--allergen-source", choices=ALLERGEN_SOURCES)
    p.add_argument("--purpose", action="append", choices=PURPOSES, required=True)
    p.add_argument("--max-dose-g-hl", required=True, help="dose cap, g/hL")
    p.add_argument("--typical-min-g-hl")
    p.add_argument("--typical-max-g-hl")
    p.add_argument("--unit-cost-per-kg", help="USD per kg")
    p.add_argument("--supplier")
    p.add_argument("--notes")
    p.set_defaults(handler=add_agent)
    p = agent.add_parser("retire", help="retire an agent with nothing live")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=retire_agent)
    p = agent.add_parser("list", help="list addition agents")
    p.add_argument("--category", choices=CATEGORIES)
    p.add_argument("--status", choices=AGENT_STATUSES)
    p.add_argument("--allergen-source", choices=ALLERGEN_SOURCES)
    p.add_argument("--labelling-required", action="store_true")
    p.set_defaults(handler=list_agents)
    trial = top.add_parser("trial", help="bench trial dose ladders").add_subparsers(
        dest="trial_command", required=True
    )
    p = trial.add_parser("open", help="open a bench trial for a lot and agent")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--agent", required=True)
    p.add_argument("--purpose", required=True, choices=PURPOSES)
    p.add_argument("--target-score", type=int, default=DEFAULT_TARGET_SCORE)
    p.add_argument("--assessor")
    p.add_argument("--on", help="opened YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=open_trial)
    p = trial.add_parser("dose", help="score one rung of the ladder")
    p.add_argument("code")
    p.add_argument("--dose-g-hl", required=True)
    p.add_argument("--score", type=int, required=True, help="0-5 against purpose")
    p.add_argument("--assessor")
    p.add_argument("--on", help="assessed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_trial_dose)
    p = trial.add_parser("conclude", help="conclude with a chosen dose")
    p.add_argument("code")
    p.add_argument("--chosen-dose-g-hl", help="default: lowest dose on target")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="concluded YYYY-MM-DD")
    p.set_defaults(handler=conclude_trial)
    p = trial.add_parser("abandon", help="abandon an open bench trial")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on", help="abandoned YYYY-MM-DD")
    p.set_defaults(handler=abandon_trial)
    p = trial.add_parser("list", help="list bench trials")
    p.add_argument("--lot")
    p.add_argument("--agent")
    p.add_argument("--status", choices=TRIAL_STATUSES)
    p.set_defaults(handler=list_trials)
    p = top.add_parser("plan", help="plan a cellar addition")
    p.add_argument("code")
    p.add_argument("--lot", required=True)
    p.add_argument("--agent", required=True)
    p.add_argument("--purpose", required=True, choices=PURPOSES)
    p.add_argument("--dose-g-hl", required=True)
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="planned YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_addition)
    p = top.add_parser("apply", help="apply a planned addition")
    p.add_argument("code")
    p.add_argument("--actual-grams", help="default: the planned grams")
    p.add_argument("--preparation-note", help="hydration for powder finings")
    p.add_argument("--settling-days", type=int)
    p.add_argument("--actual-cost", help="USD, overrides derived cost")
    p.add_argument("--on", help="applied YYYY-MM-DD")
    p.set_defaults(handler=apply_addition)
    p = top.add_parser("rack", help="rack an applied addition off")
    p.add_argument("code")
    p.add_argument("--override", help="recorded reason for racking early")
    p.add_argument("--on", help="racked YYYY-MM-DD")
    p.set_defaults(handler=rack_addition)
    p = top.add_parser("cancel", help="cancel a planned addition")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_addition)
    p = top.add_parser("list", help="list cellar additions")
    p.add_argument("--lot")
    p.add_argument("--agent")
    p.add_argument("--category", choices=CATEGORIES)
    p.add_argument("--status", choices=ADDITION_STATUSES)
    p.set_defaults(handler=list_additions)
    p = top.add_parser("lot", help="one lot's additions state and labelling")
    p.add_argument("--lot", required=True)
    p.add_argument("--as-of")
    p.set_defaults(handler=show_lot)
    p = top.add_parser("kinds", help="categories, allergens and compatibility")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="additions across open lots")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
