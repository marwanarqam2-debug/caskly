"""Grapevine trunk diseases: surveys, remedial surgery, recovery.

Esca, eutypa and botryosphaeria dieback, phomopsis and black foot
kill vines from the inside out: the fungus colonises the permanent
wood years before the canopy shows it, so by the time a block looks
sick a tenth of it may already be gone. There is no spray that
cures an infected trunk -- the honest tools are counting what is
actually symptomatic, cutting the disease out (curettage), renewing
the trunk from a sucker, retraining, or pulling the vine, and then
counting again to see whether any of it worked. This module runs
that loop with the counts tied together, because a remedial
programme nobody re-surveys is money buried in the row.

* A survey walks a sample of one planting and grades every vine
  inspected mild, severe or dead (the rest are healthy, or -- on a
  follow-up -- recovered). The grades must fit inside the vines
  inspected, and the sample may not exceed the planting. From the
  counts come incidence, mortality, a severity index that weights
  severe double and dead triple, a risk rating banded on
  incidence, and the symptomatic vines projected across the whole
  planting. A baseline survey cannot claim recovered vines;
  recovered vines only exist against a treatment that was actually
  completed before the follow-up, and never more than the
  symptomatic count the previous survey found.
* Treatments are planned, completed or cancelled with a reason.
  Remedial work -- curettage, trunk renewal, sucker retraining,
  vine removal -- is capped at the symptomatic vines the latest
  recorded survey found, and refuses to complete at all with no
  survey to justify it: you do not cut trunks on a guess.
  Wound protection, biocontrol and other preventive work may cover
  up to every vine in the planting. Completion records the vines
  actually treated and the actual cost (defaulting to budget), so
  cost per treated vine is always derivable.
* The planting summary puts the latest survey beside the one
  before it (incidence trend), the treatments by status, vines
  removed, total spend, and -- once a follow-up counts recovered
  vines -- the spend that preceded it per recovered vine, the
  number that decides whether surgery beats replanting. The
  report ranks plantings by risk from their latest survey, counts
  projected symptomatic vines still untreated since that survey,
  and lists overdue planned treatments and total spend.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, get_planting, on_date
from caskly.errors import (
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

SURVEY_KINDS = ("baseline", "follow_up")
DISEASES = (
    "esca",
    "eutypa",
    "botryosphaeria",
    "phomopsis",
    "black_foot",
    "mixed",
    "unknown",
)
TREATMENT_KINDS = (
    "curettage",
    "trunk_renewal",
    "sucker_retraining",
    "vine_removal",
    "wound_protection",
    "biocontrol",
    "other",
)
# Work that cuts disease out of vines already symptomatic; capped
# at the surveyed symptomatic count. The rest is preventive and
# may cover the whole planting.
REMEDIAL_KINDS = (
    "curettage",
    "trunk_renewal",
    "sucker_retraining",
    "vine_removal",
)
TREATMENT_STATUSES = ("planned", "done", "cancelled")
# Incidence bands, percent: below the bound earns the rating.
RISK_BANDS = ((2, "low"), (5, "moderate"), (10, "high"))
RISK_ORDER = ("severe", "high", "moderate", "low")

_audit = entity_auditor("trunk")


def risk_rating(symptomatic: int, inspected: int) -> str:
    """Band incidence without float edges: compare cross-multiplied."""
    for bound, rating in RISK_BANDS:
        if symptomatic * 100 < bound * inspected:
            return rating
    return "severe"


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def _planting_arg(store: Store, raw: str) -> sqlite3.Row:
    return get_planting(
        store,
        require_int(int(raw) if str(raw).isdigit() else -1, "planting", minimum=1),
    )


def _live_planting(store: Store, raw: str) -> sqlite3.Row:
    planting = _planting_arg(store, raw)
    if planting["status"] == "removed":
        raise TransitionError(f"planting {planting['id']} is removed")
    return planting


_SURVEY_SELECT = (
    "SELECT s.*, pl.vine_count AS planting_vines,"
    " b.code AS block_code, v.name AS variety_name"
    " FROM trunk_surveys s"
    " JOIN plantings pl ON pl.id = s.planting_id"
    " JOIN blocks b ON b.id = pl.block_id"
    " JOIN varieties v ON v.id = pl.variety_id"
)

_TREATMENT_SELECT = (
    "SELECT t.*, pl.vine_count AS planting_vines,"
    " b.code AS block_code, v.name AS variety_name,"
    " s.code AS survey_code"
    " FROM trunk_treatments t"
    " JOIN plantings pl ON pl.id = t.planting_id"
    " JOIN blocks b ON b.id = pl.block_id"
    " JOIN varieties v ON v.id = pl.variety_id"
    " LEFT JOIN trunk_surveys s ON s.id = t.survey_id"
)


def get_survey(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        _SURVEY_SELECT + " WHERE s.code = ? COLLATE NOCASE OR s.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no trunk survey {ref!r}")
    return row


def get_treatment(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        _TREATMENT_SELECT + " WHERE t.code = ? COLLATE NOCASE OR t.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no trunk treatment {ref!r}")
    return row


def _recorded_surveys(store: Store, planting_id: int) -> list[sqlite3.Row]:
    return store.all(
        _SURVEY_SELECT + " WHERE s.planting_id = ? AND s.status = 'recorded'"
        " ORDER BY s.surveyed_on DESC, s.id DESC",
        (planting_id,),
    )


def _latest_survey(store: Store, planting_id: int) -> sqlite3.Row | None:
    rows = _recorded_surveys(store, planting_id)
    return rows[0] if rows else None


def _symptomatic(row: sqlite3.Row) -> int:
    return int(row["mild"]) + int(row["severe"]) + int(row["dead"])


def survey_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    inspected = int(data["vines_inspected"])
    mild = int(data["mild"])
    severe = int(data["severe"])
    dead = int(data["dead"])
    recovered = int(data["recovered"])
    symptomatic = mild + severe + dead
    planting_vines = int(data["planting_vines"])
    data["symptomatic"] = symptomatic
    data["healthy"] = inspected - symptomatic - recovered
    data["incidence_pct"] = percent(symptomatic, inspected)
    data["mortality_pct"] = percent(dead, inspected)
    # Weighted 1/2/3 against the worst case of every vine dead.
    data["severity_index"] = round(
        (mild + 2 * severe + 3 * dead) * 100 / (3 * inspected), 1
    )
    data["recovered_pct"] = percent(recovered, inspected)
    data["risk"] = risk_rating(symptomatic, inspected)
    data["projected_symptomatic_vines"] = planting_vines * symptomatic // inspected
    data["projected_dead_vines"] = planting_vines * dead // inspected
    return data


def treatment_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    budget = data.pop("budget_cents")
    actual = data.pop("actual_cost_cents")
    data["budget"] = None if budget is None else format_money(int(budget))
    data["actual_cost"] = None if actual is None else format_money(int(actual))
    data["variance"] = (
        format_money(int(actual) - int(budget))
        if budget is not None and actual is not None
        else None
    )
    if actual is not None and data.get("vines_treated"):
        data["cost_per_vine"] = format_money(int(actual) // int(data["vines_treated"]))
    else:
        data["cost_per_vine"] = None
    return data


def add_survey(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    planting = _live_planting(store, args.planting)
    kind = require_choice(args.kind, "kind", SURVEY_KINDS)
    disease = require_choice(args.disease, "disease", DISEASES)
    surveyed_on = on_date(args)
    inspected = require_int(args.vines_inspected, "vines-inspected", minimum=1)
    mild = require_int(args.mild, "mild", minimum=0)
    severe = require_int(args.severe, "severe", minimum=0)
    dead = require_int(args.dead, "dead", minimum=0)
    recovered = require_int(args.recovered, "recovered", minimum=0)
    held = int(planting["vine_count"])
    if inspected > held:
        raise ValidationError(
            f"vines-inspected {inspected} exceeds the planting's {held} vines"
        )
    if mild + severe + dead + recovered > inspected:
        raise ValidationError(
            "mild + severe + dead + recovered cannot exceed vines-inspected"
        )
    if kind == "baseline" and recovered:
        raise ValidationError(
            "a baseline survey cannot claim recovered vines;"
            " recovery is counted on a follow_up after treatment"
        )
    if kind == "follow_up":
        done_before = store.scalar(
            "SELECT COUNT(*) FROM trunk_treatments"
            " WHERE planting_id = ? AND status = 'done'"
            " AND done_on < ?",
            (int(planting["id"]), surveyed_on.isoformat()),
        )
        if not done_before:
            raise TransitionError(
                f"planting {planting['id']} has no completed trunk"
                f" treatment before {surveyed_on.isoformat()};"
                " a follow_up survey follows remedial work"
            )
        earlier = [
            row
            for row in _recorded_surveys(store, int(planting["id"]))
            if str(row["surveyed_on"]) < surveyed_on.isoformat()
        ]
        prior_symptomatic = _symptomatic(earlier[0]) if earlier else 0
        if recovered > prior_symptomatic:
            raise TransitionError(
                f"recovered {recovered} exceeds the {prior_symptomatic}"
                " symptomatic vines the previous survey found;"
                " vines cannot recover from a disease they never showed"
            )
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO trunk_surveys (code, planting_id, kind,"
                " disease, surveyed_on, vines_inspected, mild, severe,"
                " dead, recovered, surveyor, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(planting["id"]),
                    kind,
                    disease,
                    surveyed_on.isoformat(),
                    inspected,
                    mild,
                    severe,
                    dead,
                    recovered,
                    optional_text(args.surveyor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"trunk survey {code} already exists"
            ) from exc
        view = survey_view(get_survey(store, code))
        _audit(
            store,
            args.actor,
            "survey.add",
            "trunk_surveys",
            int(cur.lastrowid or 0),
            code=code,
            planting=int(planting["id"]),
            block=planting["block_code"],
            variety=planting["variety_name"],
            kind=kind,
            disease=disease,
            incidence_pct=view["incidence_pct"],
            risk=view["risk"],
        )
    return {"survey": survey_view(get_survey(store, code))}


def void_survey(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_survey(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"survey {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE trunk_surveys SET status = 'void'," " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "survey.void",
            "trunk_surveys",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"survey": survey_view(get_survey(store, args.code))}


def list_surveys(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _SURVEY_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.planting:
        sql += " AND s.planting_id = ?"
        params.append(int(_planting_arg(store, args.planting)["id"]))
    if not args.include_void:
        sql += " AND s.status = 'recorded'"
    rows = store.all(sql + " ORDER BY s.surveyed_on DESC, s.id DESC", tuple(params))
    return {"surveys": [survey_view(row) for row in rows]}


def plan_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    planting = _live_planting(store, args.planting)
    kind = require_choice(args.kind, "kind", TREATMENT_KINDS)
    survey_id: int | None = None
    survey_code: str | None = None
    if args.survey:
        survey = get_survey(store, args.survey)
        if int(survey["planting_id"]) != int(planting["id"]):
            raise ValidationError(
                f"survey {survey['code']} belongs to planting"
                f" {survey['planting_id']}, not planting {planting['id']}"
            )
        if survey["status"] == "void":
            raise TransitionError(
                f"survey {survey['code']} is void and cannot" " justify a treatment"
            )
        survey_id = int(survey["id"])
        survey_code = str(survey["code"])
    planned_on = on_date(args)
    due_on = parse_date(args.due, "due") if args.due else None
    if due_on is not None and due_on < planned_on:
        raise ValidationError("due date must not be before the planned date")
    budget = _money(args.budget, "budget")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO trunk_treatments (code, planting_id,"
                " survey_id, kind, planned_on, due_on, budget_cents,"
                " contractor, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(planting["id"]),
                    survey_id,
                    kind,
                    planned_on.isoformat(),
                    due_on.isoformat() if due_on else None,
                    budget,
                    optional_text(args.contractor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"trunk treatment {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "treat.plan",
            "trunk_treatments",
            int(cur.lastrowid or 0),
            code=code,
            planting=int(planting["id"]),
            block=planting["block_code"],
            kind=kind,
            survey=survey_code,
        )
    return {"treatment": treatment_view(get_treatment(store, code))}


def complete_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_treatment(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"treatment {row['code']} is {row['status']}, not planned"
        )
    done_on = on_date(args)
    if done_on < parse_date(str(row["planned_on"])):
        raise ValidationError("completion must not predate planning")
    if args.vines_treated is None:
        raise ValidationError(
            "completing a treatment needs --vines-treated;"
            " the count is what the follow-up survey is judged against"
        )
    vines_treated = require_int(args.vines_treated, "vines-treated", minimum=0)
    kind = str(row["kind"])
    planting_id = int(row["planting_id"])
    if kind in REMEDIAL_KINDS:
        latest = _latest_survey(store, planting_id)
        if latest is None:
            raise TransitionError(
                f"planting {planting_id} has no recorded trunk survey;"
                f" {kind} cuts symptomatic vines, so count them first"
            )
        symptomatic = _symptomatic(latest)
        if vines_treated > symptomatic:
            raise TransitionError(
                f"{kind} on {vines_treated} vines exceeds the"
                f" {symptomatic} symptomatic vines survey"
                f" {latest['code']} found"
            )
    elif vines_treated > int(row["planting_vines"]):
        raise TransitionError(
            f"treating {vines_treated} vines exceeds the planting's"
            f" {row['planting_vines']} vines"
        )
    actual = _money(args.actual_cost, "actual-cost")
    if actual is None:
        actual = row["budget_cents"]
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE trunk_treatments SET status = 'done',"
            " done_on = ?, vines_treated = ?, actual_cost_cents = ?"
            " WHERE id = ?",
            (done_on.isoformat(), vines_treated, actual, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "treat.done",
            "trunk_treatments",
            int(row["id"]),
            code=row["code"],
            planting=planting_id,
            kind=kind,
            vines_treated=vines_treated,
            actual_cost_cents=actual,
        )
    return {"treatment": treatment_view(get_treatment(store, args.code))}


def cancel_treatment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_treatment(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(
            f"treatment {row['code']} is {row['status']}, not planned"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE trunk_treatments SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "treat.cancel",
            "trunk_treatments",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"treatment": treatment_view(get_treatment(store, args.code))}


def list_treatments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _TREATMENT_SELECT + " WHERE 1 = 1"
    params: list[Any] = []
    if args.planting:
        sql += " AND t.planting_id = ?"
        params.append(int(_planting_arg(store, args.planting)["id"]))
    if args.status:
        sql += " AND t.status = ?"
        params.append(require_choice(args.status, "status", TREATMENT_STATUSES))
    rows = store.all(sql + " ORDER BY t.planned_on DESC, t.id DESC", tuple(params))
    return {"treatments": [treatment_view(row) for row in rows]}


def _spend_cents(store: Store, planting_id: int, before: str | None = None) -> int:
    sql = (
        "SELECT COALESCE(SUM(actual_cost_cents), 0) FROM trunk_treatments"
        " WHERE planting_id = ? AND status = 'done'"
    )
    params: tuple[Any, ...] = (planting_id,)
    if before is not None:
        sql += " AND done_on <= ?"
        params = (planting_id, before)
    return int(store.scalar(sql, params) or 0)


def planting_summary(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    planting = _planting_arg(store, args.planting)
    planting_id = int(planting["id"])
    surveys = _recorded_surveys(store, planting_id)
    latest = survey_view(surveys[0]) if surveys else None
    previous = survey_view(surveys[1]) if len(surveys) > 1 else None
    delta = (
        round(float(latest["incidence_pct"]) - float(previous["incidence_pct"]), 1)
        if latest is not None and previous is not None
        else None
    )
    counts = {
        str(row["status"]): int(row["n"])
        for row in store.all(
            "SELECT status, COUNT(*) AS n FROM trunk_treatments"
            " WHERE planting_id = ? GROUP BY status",
            (planting_id,),
        )
    }
    removed = int(
        store.scalar(
            "SELECT COALESCE(SUM(vines_treated), 0) FROM trunk_treatments"
            " WHERE planting_id = ? AND status = 'done'"
            " AND kind = 'vine_removal'",
            (planting_id,),
        )
        or 0
    )
    spend = _spend_cents(store, planting_id)
    follow_up = next((row for row in surveys if row["kind"] == "follow_up"), None)
    cost_per_recovered: str | None = None
    recovered = int(follow_up["recovered"]) if follow_up is not None else 0
    if follow_up is not None and recovered:
        # Only spend completed by the follow-up can have caused
        # the recovery it counted.
        caused = _spend_cents(store, planting_id, str(follow_up["surveyed_on"]))
        cost_per_recovered = format_money(caused // recovered)
    return {
        "planting_id": planting_id,
        "block_code": planting["block_code"],
        "variety_name": planting["variety_name"],
        "planting_status": planting["status"],
        "vine_count": int(planting["vine_count"]),
        "surveys_recorded": len(surveys),
        "latest_survey": latest,
        "risk": None if latest is None else latest["risk"],
        "previous_survey": previous,
        "incidence_delta_pct": delta,
        "treatments_planned": counts.get("planned", 0),
        "treatments_done": counts.get("done", 0),
        "treatments_cancelled": counts.get("cancelled", 0),
        "vines_removed": removed,
        "spend": format_money(spend),
        "recovered_vines": recovered if follow_up is not None else None,
        "cost_per_recovered_vine": cost_per_recovered,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    planting_ids = [
        int(row["planting_id"])
        for row in store.all(
            "SELECT DISTINCT planting_id FROM trunk_surveys"
            " WHERE status = 'recorded'"
        )
    ]
    entries: list[dict[str, Any]] = []
    by_risk: dict[str, int] = {}
    untreated_total = 0
    for planting_id in planting_ids:
        latest_row = _latest_survey(store, planting_id)
        if latest_row is None:  # pragma: no cover - DISTINCT came from surveys
            continue
        view = survey_view(latest_row)
        remedial_since = int(
            store.scalar(
                "SELECT COALESCE(SUM(vines_treated), 0)"
                " FROM trunk_treatments WHERE planting_id = ?"
                " AND status = 'done' AND done_on > ?"
                " AND kind IN ('curettage', 'trunk_renewal',"
                " 'sucker_retraining', 'vine_removal')",
                (planting_id, str(latest_row["surveyed_on"])),
            )
            or 0
        )
        untreated = max(0, int(view["projected_symptomatic_vines"]) - remedial_since)
        untreated_total += untreated
        by_risk[str(view["risk"])] = by_risk.get(str(view["risk"]), 0) + 1
        entries.append(
            {
                "planting_id": planting_id,
                "block_code": view["block_code"],
                "variety_name": view["variety_name"],
                "vine_count": view["planting_vines"],
                "risk": view["risk"],
                "incidence_pct": view["incidence_pct"],
                "severity_index": view["severity_index"],
                "projected_symptomatic_vines": view["projected_symptomatic_vines"],
                "remedial_treated_since_survey": remedial_since,
                "untreated_symptomatic_vines": untreated,
                "latest_survey": view,
            }
        )
    entries.sort(
        key=lambda entry: (
            RISK_ORDER.index(str(entry["risk"])),
            -float(entry["incidence_pct"]),
            int(entry["planting_id"]),
        )
    )
    overdue = [
        treatment_view(row)
        for row in store.all(
            _TREATMENT_SELECT + " WHERE t.status = 'planned' AND t.due_on IS NOT NULL"
            " AND t.due_on < ? ORDER BY t.due_on, t.id",
            (as_of.isoformat(),),
        )
    ]
    spend = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0)"
        " FROM trunk_treatments WHERE status = 'done'"
    )
    surveys_count = store.scalar(
        "SELECT COUNT(*) FROM trunk_surveys WHERE status = 'recorded'"
    )
    return {
        "as_of": as_of.isoformat(),
        "plantings_surveyed": len(entries),
        "plantings_by_risk": by_risk,
        "plantings": entries,
        "untreated_symptomatic_vines": untreated_total,
        "overdue_treatments": overdue,
        "spend": format_money(int(spend or 0)),
        "surveys_recorded": int(surveys_count or 0),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "trunk", help="trunk diseases and remedial surgery"
    ).add_subparsers(dest="trunk_command", required=True)
    survey = top.add_parser("survey", help="disease surveys").add_subparsers(
        dest="survey_command", required=True
    )
    p = survey.add_parser("add", help="record a survey of one planting")
    p.add_argument("code")
    p.add_argument("--planting", required=True, help="planting id")
    p.add_argument("--kind", default="baseline", choices=SURVEY_KINDS)
    p.add_argument("--disease", default="unknown", choices=DISEASES)
    p.add_argument("--vines-inspected", required=True, type=int)
    p.add_argument("--mild", type=int, default=0)
    p.add_argument("--severe", type=int, default=0)
    p.add_argument("--dead", type=int, default=0)
    p.add_argument("--recovered", type=int, default=0)
    p.add_argument("--surveyor")
    p.add_argument("--on", help="surveyed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_survey)
    p = survey.add_parser("void", help="void a mistaken survey")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_survey)
    p = survey.add_parser("list", help="list surveys")
    p.add_argument("--planting", help="planting id")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_surveys)
    treat = top.add_parser("treat", help="remedial treatments").add_subparsers(
        dest="treat_command", required=True
    )
    p = treat.add_parser("plan", help="plan a treatment")
    p.add_argument("code")
    p.add_argument("--planting", required=True, help="planting id")
    p.add_argument("--kind", required=True, choices=TREATMENT_KINDS)
    p.add_argument("--survey", help="survey code justifying the work")
    p.add_argument("--budget", help="USD")
    p.add_argument("--due", help="due YYYY-MM-DD")
    p.add_argument("--contractor")
    p.add_argument("--on", help="planned YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_treatment)
    p = treat.add_parser("done", help="complete a planned treatment")
    p.add_argument("code")
    p.add_argument("--vines-treated", type=int)
    p.add_argument("--actual-cost", help="USD; defaults to budget")
    p.add_argument("--on", help="completed YYYY-MM-DD")
    p.set_defaults(handler=complete_treatment)
    p = treat.add_parser("cancel", help="cancel a planned treatment")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_treatment)
    p = treat.add_parser("list", help="list treatments")
    p.add_argument("--planting", help="planting id")
    p.add_argument("--status", choices=TREATMENT_STATUSES)
    p.set_defaults(handler=list_treatments)
    p = top.add_parser("planting", help="one planting's disease summary")
    p.add_argument("--planting", required=True, help="planting id")
    p.set_defaults(handler=planting_summary)
    p = top.add_parser("report", help="risk by planting, untreated, overdue")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
