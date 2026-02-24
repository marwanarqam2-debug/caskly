"""Lab proficiency: the lab's own results, judged blind.

A winery lab that only ever checks itself drifts. Proficiency
testing sends the same wine to many labs and judges each against
the assigned value -- the consensus or reference result -- with
a z-score: how many standard deviations for proficiency
assessment (SDPA) the lab's result sits from the assigned
value. Inside two is satisfactory, two to three is a warning,
past three is action. This module keeps that discipline:

* A scheme is a provider programme (wine chemistry, microbiology,
  sensory) and a round is one distribution: sample, analyte,
  unit, assigned value, SDPA, and the dates that matter --
  received, results due, reported. The lab's own result is
  recorded before the assigned value is revealed in the view,
  the blind discipline the exercise depends on: a round with no
  result yet does not show its answer.
* The z-score is exact scaled-integer arithmetic, signed, to
  two decimals, and classified satisfactory / warning / action
  at the conventional bands. Where the lab reports its own
  measurement uncertainty, an En score is computed alongside --
  the difference over the combined uncertainty -- because a lab
  can pass z and still claim an uncertainty it does not have.
* Warning and action scores open a corrective action with a
  root-cause category (calibration, method, analyst, sample
  handling, transcription, equipment) that must be closed with
  what changed before the next round of the same analyte is
  reported -- the same finding twice is a system, not luck.
* The report is the lab's track record: rounds by classification,
  per-analyte bias (mean signed z -- a lab always high on
  volatile acidity has a method problem, not noise), open
  corrective actions, and overdue results.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import by_code, entity_auditor, insert_row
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
    require_text,
)

SCHEME_KINDS = ("chemistry", "microbiology", "sensory", "physical")
ANALYTES = (
    "alcohol",
    "ph",
    "titratable-acidity",
    "volatile-acidity",
    "free-so2",
    "total-so2",
    "residual-sugar",
    "malic-acid",
    "lactic-acid",
    "glucose-fructose",
    "density",
    "turbidity",
    "dissolved-o2",
    "co2",
    "colour-density",
    "total-phenolics",
    "yeast-count",
    "bacteria-count",
    "other",
)
ROUND_STATUSES = ("received", "reported", "closed")
CLASSIFICATIONS = ("satisfactory", "warning", "action")
CAUSES = (
    "calibration",
    "method",
    "analyst",
    "sample-handling",
    "transcription",
    "equipment",
    "reagent",
    "unknown",
)
# Results and assigned values are stored in milli-units of the
# analyte's unit; z-scores in centi-units.
VALUE_SCALE = 1000

_audit = entity_auditor("proficiency")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def z_score_centi(result_milli: int, assigned_milli: int, sdpa_milli: int) -> int:
    """Signed z in centi-units, half-up on magnitude."""
    diff = result_milli - assigned_milli
    sign = -1 if diff < 0 else 1
    magnitude = (2 * abs(diff) * 100 + sdpa_milli) // (2 * sdpa_milli)
    return sign * magnitude


def classify(z_centi: int) -> str:
    magnitude = abs(z_centi)
    if magnitude <= 200:
        return "satisfactory"
    if magnitude <= 300:
        return "warning"
    return "action"


def en_score_centi(
    result_milli: int,
    assigned_milli: int,
    lab_uncertainty_milli: int,
    assigned_uncertainty_milli: int,
) -> int:
    """En in centi-units: difference over combined uncertainty.

    The denominator is the root-sum-square of the two expanded
    uncertainties; computed with integer square root so the
    score is reproducible to the centi-unit.
    """
    from math import isqrt

    combined = isqrt(lab_uncertainty_milli**2 + assigned_uncertainty_milli**2)
    if combined == 0:
        return 0
    diff = result_milli - assigned_milli
    sign = -1 if diff < 0 else 1
    magnitude = (2 * abs(diff) * 100 + combined) // (2 * combined)
    return sign * magnitude


def get_scheme(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "proficiency_schemes", ref, "proficiency scheme")


def get_round(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT r.*, s.code AS scheme_code FROM proficiency_rounds r"
        " JOIN proficiency_schemes s ON s.id = r.scheme_id"
        " WHERE r.code = ? COLLATE NOCASE OR r.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        from caskly.errors import NotFoundError

        raise NotFoundError(f"no proficiency round {ref!r}")
    return row


def round_view(row: sqlite3.Row, as_of: date | None = None) -> dict[str, Any]:
    today = as_of or date.today()
    data = row_dict(row) or {}
    assigned = int(data.pop("assigned_milli"))
    sdpa = int(data.pop("sdpa_milli"))
    result = data.pop("result_milli")
    lab_u = data.pop("lab_uncertainty_milli")
    assigned_u = data.pop("assigned_uncertainty_milli")
    data["sdpa"] = format_scaled(sdpa, VALUE_SCALE)
    # Blind discipline: the assigned value is not shown until
    # the lab has reported its own result.
    if result is None:
        data["assigned"] = None
        data["result"] = None
        data["z_score"] = None
        data["classification"] = None
        data["en_score"] = None
    else:
        z = z_score_centi(int(result), assigned, sdpa)
        data["assigned"] = format_scaled(assigned, VALUE_SCALE)
        data["result"] = format_scaled(int(result), VALUE_SCALE)
        data["z_score"] = format_scaled(z, 100)
        data["classification"] = classify(z)
        data["en_score"] = (
            format_scaled(
                en_score_centi(int(result), assigned, int(lab_u), int(assigned_u or 0)),
                100,
            )
            if lab_u is not None
            else None
        )
    flags: list[str] = []
    if row["status"] == "received" and today.isoformat() > str(row["due_on"]):
        flags.append("result-overdue")
    if data["classification"] in ("warning", "action"):
        flags.append(data["classification"])
    if (
        data["en_score"] is not None
        and abs(
            en_score_centi(
                int(result or 0), assigned, int(lab_u or 0), int(assigned_u or 0)
            )
        )
        > 100
    ):
        flags.append("en-fail")
    data["flags"] = flags
    return data


def add_scheme(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", SCHEME_KINDS)
    provider = require_text(args.provider, "provider")
    with store.write(args.actor):
        try:
            scheme_id = insert_row(
                store,
                "proficiency_schemes",
                code=code,
                provider=provider,
                kind=kind,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"proficiency scheme {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "scheme_add",
            "proficiency_schemes",
            scheme_id,
            code=code,
            provider=provider,
        )
    scheme = get_scheme(store, code)
    return {"scheme": row_dict(scheme)}


def add_round(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    scheme = get_scheme(store, args.scheme)
    analyte = require_choice(args.analyte, "analyte", ANALYTES)
    unit = require_text(args.unit, "unit", max_len=30)
    assigned = parse_scaled(args.assigned, "assigned", VALUE_SCALE)
    sdpa = parse_scaled(args.sdpa, "sdpa", VALUE_SCALE, minimum=1)
    received = parse_date(args.received_on, "received-on")
    due = parse_date(args.due_on, "due-on")
    _check(due >= received, "results are due before the sample arrives")
    assigned_u = (
        parse_scaled(
            args.assigned_uncertainty,
            "assigned-uncertainty",
            VALUE_SCALE,
            minimum=0,
        )
        if args.assigned_uncertainty is not None
        else None
    )
    with store.write(args.actor):
        try:
            round_id = insert_row(
                store,
                "proficiency_rounds",
                code=code,
                scheme_id=int(scheme["id"]),
                analyte=analyte,
                unit=unit,
                assigned_milli=assigned,
                sdpa_milli=sdpa,
                assigned_uncertainty_milli=assigned_u,
                received_on=received.isoformat(),
                due_on=due.isoformat(),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"proficiency round {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "round_add",
            "proficiency_rounds",
            round_id,
            code=code,
            scheme=scheme["code"],
            analyte=analyte,
        )
    return {"round": round_view(get_round(store, code))}


def report_result(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_round(store, args.code)
    if row["status"] != "received":
        raise TransitionError(
            f"round {row['code']} is {row['status']}; a reported"
            " result stands -- proficiency is not re-marked"
        )
    # An open corrective action on the same analyte blocks the
    # next report: the finding must be closed first.
    open_action = store.one(
        "SELECT a.id FROM proficiency_actions a"
        " JOIN proficiency_rounds r ON r.id = a.round_id"
        " WHERE r.analyte = ? AND a.status = 'open' AND r.id != ?",
        (row["analyte"], int(row["id"])),
    )
    if open_action is not None:
        raise TransitionError(
            f"an open corrective action on {row['analyte']} blocks"
            " reporting the next round; close it with what changed"
        )
    result = parse_scaled(args.result, "result", VALUE_SCALE)
    lab_u = (
        parse_scaled(args.uncertainty, "uncertainty", VALUE_SCALE, minimum=1)
        if args.uncertainty is not None
        else None
    )
    reported_on = parse_date(args.on, "on") if args.on else date.today()
    _check(
        reported_on.isoformat() >= str(row["received_on"]),
        "result reported before the sample arrived",
    )
    z = z_score_centi(result, int(row["assigned_milli"]), int(row["sdpa_milli"]))
    classification = classify(z)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE proficiency_rounds SET result_milli = ?,"
            " lab_uncertainty_milli = ?, reported_on = ?,"
            " status = 'reported' WHERE id = ?",
            (result, lab_u, reported_on.isoformat(), int(row["id"])),
        )
        if classification != "satisfactory":
            insert_row(
                store,
                "proficiency_actions",
                round_id=int(row["id"]),
                classification=classification,
                status="open",
                created_at=now_iso(),
            )
        _audit(
            store,
            args.actor,
            "report",
            "proficiency_rounds",
            int(row["id"]),
            code=row["code"],
            z_score=format_scaled(z, 100),
            classification=classification,
        )
    return {"round": round_view(get_round(store, args.code))}


def close_action(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_round(store, args.code)
    action = store.one(
        "SELECT * FROM proficiency_actions WHERE round_id = ?" " AND status = 'open'",
        (int(row["id"]),),
    )
    if action is None:
        raise TransitionError(f"round {row['code']} has no open corrective action")
    cause = require_choice(args.cause, "cause", CAUSES)
    change = require_text(args.change, "change")
    closed_on = parse_date(args.on, "on") if args.on else date.today()
    _check(
        row["reported_on"] is None or closed_on.isoformat() >= str(row["reported_on"]),
        "corrective action closed before the result was reported",
    )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE proficiency_actions SET status = 'closed',"
            " cause = ?, change_made = ?, closed_on = ? WHERE id = ?",
            (cause, change, closed_on.isoformat(), int(action["id"])),
        )
        store.conn.execute(
            "UPDATE proficiency_rounds SET status = 'closed'" " WHERE id = ?",
            (int(row["id"]),),
        )
        _audit(
            store,
            args.actor,
            "close_action",
            "proficiency_rounds",
            int(row["id"]),
            code=row["code"],
            cause=cause,
        )
    return {"round": round_view(get_round(store, args.code))}


def list_rounds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT r.*, s.code AS scheme_code FROM proficiency_rounds r"
        " JOIN proficiency_schemes s ON s.id = r.scheme_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.analyte:
        sql += " AND r.analyte = ?"
        params.append(require_choice(args.analyte, "analyte", ANALYTES))
    if args.status:
        sql += " AND r.status = ?"
        params.append(require_choice(args.status, "status", ROUND_STATUSES))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY r.due_on, r.code", tuple(params))
    return {"rounds": [round_view(row, as_of) for row in rows]}


def show_round(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_round(store, args.code)
    actions = [
        row_dict(a) or {}
        for a in store.all(
            "SELECT * FROM proficiency_actions WHERE round_id = ?" " ORDER BY id",
            (int(row["id"]),),
        )
    ]
    return {"round": round_view(row), "actions": actions}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "scheme_kinds": list(SCHEME_KINDS),
        "analytes": list(ANALYTES),
        "classifications": list(CLASSIFICATIONS),
        "causes": list(CAUSES),
        "bands": {
            "satisfactory": "|z| <= 2",
            "warning": "2 < |z| <= 3",
            "action": "|z| > 3",
        },
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT r.*, s.code AS scheme_code FROM proficiency_rounds r"
        " JOIN proficiency_schemes s ON s.id = r.scheme_id"
        " ORDER BY r.due_on, r.code"
    )
    views = [round_view(row, as_of) for row in rows]
    scored = [v for v in views if v["classification"] is not None]
    by_analyte: dict[str, list[int]] = {}
    for row in rows:
        if row["result_milli"] is None:
            continue
        z = z_score_centi(
            int(row["result_milli"]),
            int(row["assigned_milli"]),
            int(row["sdpa_milli"]),
        )
        by_analyte.setdefault(str(row["analyte"]), []).append(z)
    bias = {}
    for analyte, scores in sorted(by_analyte.items()):
        total = sum(scores)
        sign = -1 if total < 0 else 1
        mean = sign * ((2 * abs(total) + len(scores)) // (2 * len(scores)))
        bias[analyte] = {
            "rounds": len(scores),
            "mean_z": format_scaled(mean, 100),
            "bias": ("high" if mean > 100 else "low" if mean < -100 else "centred"),
        }
    open_actions = store.one(
        "SELECT COUNT(*) AS n FROM proficiency_actions" " WHERE status = 'open'"
    )
    return {
        "as_of": as_of.isoformat(),
        "rounds": len(views),
        "scored": len(scored),
        **{
            c: sum(1 for v in scored if v["classification"] == c)
            for c in CLASSIFICATIONS
        },
        "satisfactory_pct": percent(
            sum(1 for v in scored if v["classification"] == "satisfactory"),
            len(scored),
        ),
        "open_corrective_actions": int(open_actions["n"]) if open_actions else 0,
        "overdue": [v["code"] for v in views if "result-overdue" in v["flags"]],
        "bias_by_analyte": bias,
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "proficiency", help="lab proficiency rounds, z-scores, actions"
    ).add_subparsers(dest="proficiency_command", required=True)
    p = top.add_parser("scheme-add", help="register a proficiency scheme")
    p.add_argument("code")
    p.add_argument("--provider", required=True)
    p.add_argument("--kind", required=True, choices=SCHEME_KINDS)
    p.add_argument("--notes")
    p.set_defaults(handler=add_scheme)
    p = top.add_parser("round-add", help="record a received round (blind)")
    p.add_argument("code")
    p.add_argument("--scheme", required=True)
    p.add_argument("--analyte", required=True, choices=ANALYTES)
    p.add_argument("--unit", required=True)
    p.add_argument("--assigned", required=True)
    p.add_argument("--sdpa", required=True)
    p.add_argument("--assigned-uncertainty")
    p.add_argument("--received-on", required=True)
    p.add_argument("--due-on", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=add_round)
    p = top.add_parser("report-result", help="report the lab's own result")
    p.add_argument("code")
    p.add_argument("--result", required=True)
    p.add_argument("--uncertainty", help="lab's expanded uncertainty")
    p.add_argument("--on")
    p.set_defaults(handler=report_result)
    p = top.add_parser("close-action", help="close a corrective action")
    p.add_argument("code")
    p.add_argument("--cause", required=True, choices=CAUSES)
    p.add_argument("--change", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=close_action)
    p = top.add_parser("list", help="list proficiency rounds")
    p.add_argument("--analyte", choices=ANALYTES)
    p.add_argument("--status", choices=ROUND_STATUSES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_rounds)
    p = top.add_parser("show", help="one round with its corrective actions")
    p.add_argument("code")
    p.set_defaults(handler=show_round)
    p = top.add_parser("kinds", help="analytes, bands and causes")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="track record, bias and open actions")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
