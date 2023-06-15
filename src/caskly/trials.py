"""Vineyard research trials: treatments, replicates and results.

Cover crops, canopy regimes, rootstock comparisons -- the estate
runs small trials before committing a block, and a trial is only
worth the vines it ties up if the design holds:

* a trial states its question, its primary metric and the minimum
  replicates per treatment; treatments include exactly one
  control, and each treatment gets replicate plots (rows of vines)
  before the trial can start;
* design is frozen once running: treatments and plots can only be
  added while planned, so results cannot be quietly rebalanced
  mid-season;
* measurements are taken per plot against a fixed metric
  catalogue with sane ranges (Brix, yield per vine, pruning
  weight, cluster count, disease incidence), stored scaled so
  means are exact, and dated no earlier than the trial start;
* costs ledger against the trial, so a treatment that wins by a
  whisker at triple the spend reads as what it is;
* completion requires every treatment to carry at least the
  minimum replicates measured on the primary metric, plus a
  written conclusion; abandoning requires a reason, because a
  dropped trial is also a result;
* analysis reports per-treatment means, spread and count for
  every metric, with each treatment's delta against the control
  in absolute and percent terms.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.errors import (
    ConflictError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store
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

TRIAL_STATUSES = ("planned", "running", "completed", "abandoned")
# metric -> (unit, minimum x100, maximum x100)
METRICS: dict[str, tuple[str, int, int]] = {
    "brix": ("Bx", 0, 4000),
    "yield_kg_per_vine": ("kg/vine", 0, 3000),
    "pruning_weight_kg": ("kg/vine", 0, 1000),
    "clusters_per_vine": ("clusters/vine", 0, 20000),
    "disease_incidence_pct": ("%", 0, 10000),
    "berry_weight_g": ("g", 0, 1000),
}
SCALE = 100


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def get_trial(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM research_trials WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no research trial {ref!r}")
    return row


def get_treatment(store: Store, trial_id: int, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM trial_treatments WHERE trial_id = ?"
        " AND (code = ? COLLATE NOCASE OR id = ?)",
        (trial_id, ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no treatment {ref!r} on this trial")
    return row


def get_plot(store: Store, trial_id: int, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM trial_plots WHERE trial_id = ?"
        " AND (code = ? COLLATE NOCASE OR id = ?)",
        (trial_id, ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no plot {ref!r} on this trial")
    return row


def _treatments(store: Store, trial_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM trial_treatments WHERE trial_id = ?"
        " ORDER BY is_control DESC, code",
        (trial_id,),
    )


def _plot_count(store: Store, treatment_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COUNT(*) FROM trial_plots WHERE treatment_id = ?",
            (treatment_id,),
        )
        or 0
    )


def _measured_plots(store: Store, treatment_id: int, metric: str) -> int:
    return int(
        store.scalar(
            "SELECT COUNT(DISTINCT p.id) FROM trial_plots p"
            " JOIN trial_measurements m ON m.plot_id = p.id"
            " WHERE p.treatment_id = ? AND m.metric = ?",
            (treatment_id, metric),
        )
        or 0
    )


def _cost_cents(store: Store, trial_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM trial_costs"
            " WHERE trial_id = ?",
            (trial_id,),
        )
        or 0
    )


def treatment_view(
    store: Store, trial: sqlite3.Row, row: sqlite3.Row
) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "code": row["code"],
        "name": row["name"],
        "is_control": bool(row["is_control"]),
        "plots": _plot_count(store, int(row["id"])),
        "measured_plots_primary": _measured_plots(
            store, int(row["id"]), str(trial["primary_metric"])
        ),
        "description": row["description"],
    }


def trial_view(store: Store, trial: sqlite3.Row) -> dict[str, Any]:
    treatments = _treatments(store, int(trial["id"]))
    return {
        "id": int(trial["id"]),
        "code": trial["code"],
        "name": trial["name"],
        "question": trial["question"],
        "location": trial["location"],
        "primary_metric": trial["primary_metric"],
        "min_replicates": int(trial["min_replicates"]),
        "status": trial["status"],
        "starts_on": trial["starts_on"],
        "concluded_on": trial["concluded_on"],
        "conclusion": trial["conclusion"],
        "treatments": [treatment_view(store, trial, row) for row in treatments],
        "plots": sum(_plot_count(store, int(r["id"])) for r in treatments),
        "measurements": int(
            store.scalar(
                "SELECT COUNT(*) FROM trial_measurements m"
                " JOIN trial_plots p ON p.id = m.plot_id"
                " WHERE p.trial_id = ?",
                (trial["id"],),
            )
            or 0
        ),
        "cost_total": format_money(_cost_cents(store, int(trial["id"]))),
        "cost_total_cents": _cost_cents(store, int(trial["id"])),
    }


def trial_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    question = require_text(args.question, "question", max_len=500)
    metric = require_choice(args.primary_metric, "primary-metric", tuple(METRICS))
    min_replicates = require_int(
        args.min_replicates, "min-replicates", minimum=2, maximum=50
    )
    starts_on = (
        parse_date(args.starts_on, "starts-on") if args.starts_on else date.today()
    )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO research_trials (code, name, question,"
                " location, primary_metric, min_replicates, status,"
                " starts_on, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'planned', ?, ?, ?)",
                (
                    code,
                    name,
                    question,
                    optional_text(args.location),
                    metric,
                    min_replicates,
                    starts_on.isoformat(),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"research trial {code!r} already exists"
            ) from exc
        trial = get_trial(store, code)
        store.audit(
            args.actor,
            "trial_add",
            "research_trials",
            int(trial["id"]),
            {"code": code, "primary_metric": metric},
        )
    return {"trial": trial_view(store, get_trial(store, code))}


def _require_planned(trial: sqlite3.Row, what: str) -> None:
    if trial["status"] != "planned":
        raise TransitionError(
            f"trial {trial['code']} is {trial['status']}; {what} can"
            " only change while the design is planned"
        )


def treatment_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name")
    with store.write(args.actor):
        trial = get_trial(store, args.trial)
        _require_planned(trial, "treatments")
        if args.control:
            existing = store.one(
                "SELECT code FROM trial_treatments WHERE trial_id = ?"
                " AND is_control = 1",
                (trial["id"],),
            )
            if existing is not None:
                raise ConflictError(
                    f"trial {trial['code']} already has control"
                    f" {existing['code']}; a trial has exactly one"
                )
        try:
            store.conn.execute(
                "INSERT INTO trial_treatments (trial_id, code, name,"
                " is_control, description, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    trial["id"],
                    code,
                    name,
                    1 if args.control else 0,
                    optional_text(args.description),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"treatment {code!r} already exists on this trial"
            ) from exc
        store.audit(
            args.actor,
            "trial_treatment_add",
            "research_trials",
            int(trial["id"]),
            {"trial": trial["code"], "treatment": code, "control": bool(args.control)},
        )
    return {"trial": trial_view(store, get_trial(store, args.trial))}


def plot_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    vines = require_int(args.vines, "vines", minimum=1, maximum=100000)
    with store.write(args.actor):
        trial = get_trial(store, args.trial)
        _require_planned(trial, "plots")
        treatment = get_treatment(store, int(trial["id"]), args.treatment)
        try:
            store.conn.execute(
                "INSERT INTO trial_plots (trial_id, treatment_id, code,"
                " row_ref, vines, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    trial["id"],
                    treatment["id"],
                    code,
                    optional_text(args.row_ref),
                    vines,
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"plot {code!r} already exists on this trial"
            ) from exc
        store.audit(
            args.actor,
            "trial_plot_add",
            "research_trials",
            int(trial["id"]),
            {"trial": trial["code"], "plot": code, "treatment": treatment["code"]},
        )
    return {"trial": trial_view(store, get_trial(store, args.trial))}


def start(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        trial = get_trial(store, args.code)
        _require_planned(trial, "the start")
        treatments = _treatments(store, int(trial["id"]))
        if len(treatments) < 2:
            raise TransitionError(
                f"trial {trial['code']} has {len(treatments)}"
                " treatment(s); a comparison needs at least two"
            )
        controls = [r for r in treatments if r["is_control"]]
        if len(controls) != 1:
            raise TransitionError(
                f"trial {trial['code']} has {len(controls)} control"
                " treatment(s); exactly one is required"
            )
        minimum = int(trial["min_replicates"])
        short = [
            f"{r['code']} ({_plot_count(store, int(r['id']))})"
            for r in treatments
            if _plot_count(store, int(r["id"])) < minimum
        ]
        if short:
            raise TransitionError(
                f"trial {trial['code']} needs {minimum} replicate"
                f" plots per treatment; short: {', '.join(short)}"
            )
        store.conn.execute(
            "UPDATE research_trials SET status = 'running' WHERE id = ?",
            (trial["id"],),
        )
        store.audit(
            args.actor,
            "trial_start",
            "research_trials",
            int(trial["id"]),
            {"code": trial["code"]},
        )
    return {"trial": trial_view(store, get_trial(store, args.code))}


def measure(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    metric = require_choice(args.metric, "metric", tuple(METRICS))
    unit, minimum, maximum = METRICS[metric]
    value = parse_scaled(args.value, "value", SCALE, minimum=minimum, maximum=maximum)
    on = _on(args)
    with store.write(args.actor):
        trial = get_trial(store, args.trial)
        if trial["status"] != "running":
            raise TransitionError(
                f"trial {trial['code']} is {trial['status']};"
                " measurements are taken while it runs"
            )
        if on < date.fromisoformat(str(trial["starts_on"])):
            raise ValidationError("measurement date is before the trial start")
        plot = get_plot(store, int(trial["id"]), args.plot)
        store.conn.execute(
            "INSERT INTO trial_measurements (plot_id, metric,"
            " value_scaled, measured_on, notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                plot["id"],
                metric,
                value,
                on.isoformat(),
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        store.audit(
            args.actor,
            "trial_measure",
            "research_trials",
            int(trial["id"]),
            {
                "trial": trial["code"],
                "plot": plot["code"],
                "metric": metric,
                "value": format_scaled(value, SCALE),
            },
        )
    return {
        "trial": trial_view(store, get_trial(store, args.trial)),
        "measurement": {
            "plot": args.plot,
            "metric": metric,
            "value": format_scaled(value, SCALE),
            "unit": unit,
            "measured_on": on.isoformat(),
        },
    }


def cost(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    item = require_text(args.item, "item")
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    on = _on(args)
    with store.write(args.actor):
        trial = get_trial(store, args.trial)
        if trial["status"] not in ("planned", "running"):
            raise TransitionError(
                f"trial {trial['code']} is {trial['status']}; its"
                " cost book is closed"
            )
        store.conn.execute(
            "INSERT INTO trial_costs (trial_id, item, amount_cents,"
            " spent_on, actor, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (trial["id"], item, amount, on.isoformat(), args.actor, now_iso()),
        )
        store.audit(
            args.actor,
            "trial_cost",
            "research_trials",
            int(trial["id"]),
            {"trial": trial["code"], "item": item, "amount_cents": amount},
        )
    return {"trial": trial_view(store, get_trial(store, args.trial))}


def analysis(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    trial = get_trial(store, args.code)
    treatments = _treatments(store, int(trial["id"]))
    metrics: dict[str, Any] = {}
    for metric, (unit, _min, _max) in METRICS.items():
        per_treatment: dict[str, Any] = {}
        control_mean: int | None = None
        stats: dict[str, tuple[int, int, int, int]] = {}
        for row in treatments:
            agg = store.one(
                "SELECT COUNT(*) AS n, COALESCE(SUM(m.value_scaled), 0)"
                " AS total, MIN(m.value_scaled) AS low,"
                " MAX(m.value_scaled) AS high"
                " FROM trial_measurements m"
                " JOIN trial_plots p ON p.id = m.plot_id"
                " WHERE p.treatment_id = ? AND m.metric = ?",
                (row["id"], metric),
            )
            if agg is None:  # pragma: no cover - aggregate always rows
                continue
            count = int(agg["n"] or 0)
            if not count:
                continue
            total = int(agg["total"] or 0)
            mean = (total * 2 + count) // (2 * count)
            stats[str(row["code"])] = (
                count,
                mean,
                int(agg["low"] or 0),
                int(agg["high"] or 0),
            )
            if row["is_control"]:
                control_mean = mean
        for row in treatments:
            code = str(row["code"])
            if code not in stats:
                continue
            count, mean, low, high = stats[code]
            entry: dict[str, Any] = {
                "is_control": bool(row["is_control"]),
                "measurements": count,
                "mean": format_scaled(mean, SCALE),
                "mean_scaled": mean,
                "min": format_scaled(low, SCALE),
                "max": format_scaled(high, SCALE),
                "spread": format_scaled(high - low, SCALE),
            }
            if control_mean is not None and not row["is_control"]:
                entry["delta_vs_control"] = format_scaled(mean - control_mean, SCALE)
                entry["delta_percent_vs_control"] = percent(
                    mean - control_mean, control_mean
                )
            per_treatment[code] = entry
        if per_treatment:
            metrics[metric] = {"unit": unit, "treatments": per_treatment}
    return {
        "trial": trial_view(store, trial),
        "primary_metric": trial["primary_metric"],
        "metrics": metrics,
    }


def complete(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    conclusion = require_text(args.conclusion, "conclusion", max_len=1000)
    on = _on(args)
    with store.write(args.actor):
        trial = get_trial(store, args.code)
        if trial["status"] != "running":
            raise TransitionError(
                f"trial {trial['code']} is {trial['status']}; only a"
                " running trial completes"
            )
        minimum = int(trial["min_replicates"])
        metric = str(trial["primary_metric"])
        short = [
            f"{r['code']} ({_measured_plots(store, int(r['id']), metric)})"
            for r in _treatments(store, int(trial["id"]))
            if _measured_plots(store, int(r["id"]), metric) < minimum
        ]
        if short:
            raise TransitionError(
                f"trial {trial['code']} needs {minimum} plots per"
                f" treatment measured on {metric}; short:"
                f" {', '.join(short)}"
            )
        store.conn.execute(
            "UPDATE research_trials SET status = 'completed',"
            " concluded_on = ?, conclusion = ? WHERE id = ?",
            (on.isoformat(), conclusion, trial["id"]),
        )
        store.audit(
            args.actor,
            "trial_complete",
            "research_trials",
            int(trial["id"]),
            {"code": trial["code"]},
        )
    return {"trial": trial_view(store, get_trial(store, args.code))}


def abandon(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reason = require_text(args.reason, "reason", max_len=1000)
    on = _on(args)
    with store.write(args.actor):
        trial = get_trial(store, args.code)
        if trial["status"] not in ("planned", "running"):
            raise TransitionError(
                f"trial {trial['code']} is {trial['status']}; it"
                " cannot be abandoned now"
            )
        store.conn.execute(
            "UPDATE research_trials SET status = 'abandoned',"
            " concluded_on = ?, conclusion = ? WHERE id = ?",
            (on.isoformat(), reason, trial["id"]),
        )
        store.audit(
            args.actor,
            "trial_abandon",
            "research_trials",
            int(trial["id"]),
            {"code": trial["code"], "reason": reason},
        )
    return {"trial": trial_view(store, get_trial(store, args.code))}


def show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    trial = get_trial(store, args.code)
    plots = [
        {
            "plot": row["code"],
            "treatment": row["treatment_code"],
            "row_ref": row["row_ref"],
            "vines": int(row["vines"]),
            "measurements": int(row["n"] or 0),
        }
        for row in store.all(
            "SELECT p.*, t.code AS treatment_code,"
            " (SELECT COUNT(*) FROM trial_measurements m"
            "  WHERE m.plot_id = p.id) AS n"
            " FROM trial_plots p"
            " JOIN trial_treatments t ON t.id = p.treatment_id"
            " WHERE p.trial_id = ? ORDER BY t.code, p.code",
            (trial["id"],),
        )
    ]
    costs = [
        {
            "item": row["item"],
            "amount": format_money(int(row["amount_cents"])),
            "spent_on": row["spent_on"],
        }
        for row in store.all(
            "SELECT * FROM trial_costs WHERE trial_id = ? ORDER BY id",
            (trial["id"],),
        )
    ]
    return {"trial": trial_view(store, trial), "plots": plots, "costs": costs}


def trial_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM research_trials WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", TRIAL_STATUSES))
    rows = store.all(sql + " ORDER BY starts_on, code", tuple(params))
    views = [trial_view(store, row) for row in rows]
    return {"trials": views, "count": len(views)}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all("SELECT * FROM research_trials ORDER BY starts_on, code")
    views = [trial_view(store, row) for row in rows]
    return {
        "trials": len(views),
        "planned": sum(1 for v in views if v["status"] == "planned"),
        "running": sum(1 for v in views if v["status"] == "running"),
        "completed": sum(1 for v in views if v["status"] == "completed"),
        "abandoned": sum(1 for v in views if v["status"] == "abandoned"),
        "plots": sum(int(v["plots"]) for v in views),
        "measurements": sum(int(v["measurements"]) for v in views),
        "cost_total": format_money(sum(int(v["cost_total_cents"]) for v in views)),
        "running_trials": [
            {
                "code": v["code"],
                "name": v["name"],
                "primary_metric": v["primary_metric"],
                "measurements": v["measurements"],
            }
            for v in views
            if v["status"] == "running"
        ],
        "conclusions": [
            {"code": v["code"], "conclusion": v["conclusion"]}
            for v in views
            if v["status"] == "completed"
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    trial = sub.add_parser(
        "trial", help="vineyard research trials and results"
    ).add_subparsers(dest="trial_command", required=True)

    p = trial.add_parser("add", help="plan a research trial")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--question", required=True)
    p.add_argument("--location")
    p.add_argument(
        "--primary-metric", default="yield_kg_per_vine", choices=tuple(METRICS)
    )
    p.add_argument("--min-replicates", type=int, default=3)
    p.add_argument("--starts-on")
    p.set_defaults(handler=trial_add)

    p = trial.add_parser("treatment-add", help="add a treatment")
    p.add_argument("--trial", required=True)
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--control", action="store_true")
    p.add_argument("--description")
    p.set_defaults(handler=treatment_add)

    p = trial.add_parser("plot-add", help="add a replicate plot")
    p.add_argument("--trial", required=True)
    p.add_argument("--treatment", required=True)
    p.add_argument("code")
    p.add_argument("--row-ref")
    p.add_argument("--vines", type=int, default=20)
    p.set_defaults(handler=plot_add)

    p = trial.add_parser("start", help="start a designed trial")
    p.add_argument("code")
    p.set_defaults(handler=start)

    p = trial.add_parser("measure", help="record a plot measurement")
    p.add_argument("--trial", required=True)
    p.add_argument("--plot", required=True)
    p.add_argument("--metric", required=True, choices=tuple(METRICS))
    p.add_argument("--value", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=measure)

    p = trial.add_parser("cost", help="ledger a trial cost")
    p.add_argument("--trial", required=True)
    p.add_argument("--item", required=True)
    p.add_argument("--amount", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=cost)

    p = trial.add_parser("analysis", help="means and deltas vs control")
    p.add_argument("code")
    p.set_defaults(handler=analysis)

    p = trial.add_parser("complete", help="complete with a conclusion")
    p.add_argument("code")
    p.add_argument("--conclusion", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=complete)

    p = trial.add_parser("abandon", help="abandon with a reason")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=abandon)

    p = trial.add_parser("show", help="show a trial design")
    p.add_argument("code")
    p.set_defaults(handler=show)

    p = trial.add_parser("list", help="list trials")
    p.add_argument("--status")
    p.set_defaults(handler=trial_list)

    p = trial.add_parser("report", help="trial portfolio summary")
    p.set_defaults(handler=report)
