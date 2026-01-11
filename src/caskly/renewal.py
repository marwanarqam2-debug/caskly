"""Block renewal: block renewal planned as economics, not nostalgia.

Vines decline. A block that yielded eight tonnes a hectare at
fifteen years yields four at thirty-five, with virus, trunk
disease and missing vines compounding, while its costs stay
whole. Renewal is the largest capital decision a vineyard
makes -- grubbing, fallowing, soil preparation, new vines,
trellis, and three to five years before a commercial crop --
and it is usually made on sentiment ("the old vines are
special") or panic ("the block collapsed"). This module makes
it arithmetic:

* A renewal plan names the block, the reason (decline, disease,
  variety change, spacing, rootstock), the current yield and
  margin per hectare, and the staged programme: grub year,
  fallow years, plant year, first crop year, full crop year.
  The stages must run in order and the fallow must be real --
  renewaling into tired, nematode-loaded soil the same winter
  is how estates buy the same problem twice.
* Costs are ledgered by stage (grubbing, soil work, vines,
  trellis, irrigation, establishment years) so the capital
  total is a sum of records, not a guess, and the plan cannot
  be approved with an empty ledger.
* The yield ramp is explicit: first crop at a stated fraction
  of mature yield, rising to full by the full-crop year. The
  appraisal compares renewing against keeping the old block at
  its declining margin, year by year, and reports the payback
  year -- the first year the cumulative renewed position
  passes keeping -- or says plainly that it never pays back
  inside the horizon.
* Approval is a gate: a plan whose payback sits beyond the
  stated horizon needs a recorded override reason, the same
  discipline library releases use. Execution then tracks the
  stages as they happen (grubbed, fallowed, planted,
  established, complete), each dated, none skippable.
* The report carries capital committed by stage, plans in
  flight, blocks due a decision (old plantings with no plan),
  and realised versus planned cost on completed renewals.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import (
    entity_auditor,
    get_block,
    insert_row,
    int_field,
    on_date,
    resolve_ref,
)
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
from caskly.store import Store, row_dict
from caskly.values import (
    format_money,
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    percent,
    require_choice,
    require_code,
    require_text,
)

REASONS = ("decline", "disease", "variety-change", "spacing", "rootstock", "quality")
PLAN_STATUSES = (
    "draft",
    "approved",
    "grubbed",
    "fallowed",
    "planted",
    "established",
    "complete",
    "abandoned",
)
COST_STAGES = (
    "grubbing",
    "soil-work",
    "vines",
    "trellis",
    "irrigation",
    "establishment",
    "other",
)
EXECUTION_ORDER = (
    "approved",
    "grubbed",
    "fallowed",
    "planted",
    "established",
    "complete",
)
MIN_FALLOW_YEARS = 1
DEFAULT_HORIZON_YEARS = 25

_audit = entity_auditor("renewal")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def appraisal(
    *,
    capital_cents: int,
    grub_year: int,
    plant_year: int,
    first_crop_year: int,
    full_crop_year: int,
    first_crop_pct: int,
    mature_margin_cents: int,
    old_margin_cents: int,
    old_decline_pct: int,
    horizon_years: int = DEFAULT_HORIZON_YEARS,
) -> dict[str, Any]:
    """Renew versus keep, year by year from the grub year.

    Pure integer arithmetic. Keeping earns the old margin
    declining by ``old_decline_pct`` a year (floored at zero --
    a dead block earns nothing, not a negative). Renewing earns
    nothing until the first crop, then ramps linearly from
    ``first_crop_pct`` of mature margin to full at the
    full-crop year; the capital is spent at planting. Payback
    is the first year the cumulative renewed position, capital
    included, passes the cumulative keep position, or None if
    that never happens inside the horizon.
    """
    keep_cum = 0
    renew_cum = -capital_cents
    old = old_margin_cents
    payback: int | None = None
    rows: list[dict[str, Any]] = []
    for offset in range(horizon_years + 1):
        year = grub_year + offset
        keep_cum += old
        if year < first_crop_year:
            margin = 0
        elif year >= full_crop_year:
            margin = mature_margin_cents
        else:
            span = full_crop_year - first_crop_year
            step = year - first_crop_year
            pct = first_crop_pct + (100 - first_crop_pct) * step // span
            margin = mature_margin_cents * pct // 100
        renew_cum += margin
        rows.append(
            {
                "year": year,
                "keep_margin": format_money(old),
                "renew_margin": format_money(margin),
                "keep_cumulative": format_money(keep_cum),
                "renew_cumulative": format_money(renew_cum),
            }
        )
        if payback is None and renew_cum > keep_cum:
            payback = year
        old = max(0, old * (100 - old_decline_pct) // 100)
    return {
        "payback_year": payback,
        "payback_years_from_grub": (payback - grub_year) if payback else None,
        "horizon_years": horizon_years,
        "keep_total": format_money(keep_cum),
        "renew_total": format_money(renew_cum),
        "advantage": format_money(renew_cum - keep_cum),
        "years": rows,
    }


def get_plan(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(
        store,
        "SELECT p.*, b.code AS block_code, b.area_m2 AS block_area_m2"
        " FROM renewal_plans p JOIN blocks b ON b.id = p.block_id",
        ref,
        "renewal plan",
        key="p.code",
    )


def _costs(store: Store, plan_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM renewal_costs WHERE plan_id = ? ORDER BY stage, id",
        (plan_id,),
    )


def _capital(store: Store, plan_id: int, kind: str) -> int:
    row = store.one(
        "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM renewal_costs"
        " WHERE plan_id = ? AND kind = ?",
        (plan_id, kind),
    )
    return int(row["total"]) if row else 0


def _appraise(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    area_ha_milli = int(row["block_area_m2"]) * 1000 // 10_000
    capital = _capital(store, int(row["id"]), "planned")
    return appraisal(
        capital_cents=capital,
        grub_year=int(row["grub_year"]),
        plant_year=int(row["plant_year"]),
        first_crop_year=int(row["first_crop_year"]),
        full_crop_year=int(row["full_crop_year"]),
        first_crop_pct=int(row["first_crop_pct"]),
        mature_margin_cents=int(row["mature_margin_cents_ha"]) * area_ha_milli // 1000,
        old_margin_cents=int(row["old_margin_cents_ha"]) * area_ha_milli // 1000,
        old_decline_pct=int(row["old_decline_pct"]),
        horizon_years=int(row["horizon_years"]),
    )


def plan_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    data = row_dict(row) or {}
    data["area_ha"] = format_scaled(int(data.pop("block_area_m2")), 10_000)
    data["old_margin_ha"] = format_money(int(data.pop("old_margin_cents_ha")))
    data["mature_margin_ha"] = format_money(int(data.pop("mature_margin_cents_ha")))
    planned = _capital(store, int(row["id"]), "planned")
    actual = _capital(store, int(row["id"]), "actual")
    data["capital_planned"] = format_money(planned)
    data["capital_actual"] = format_money(actual)
    data["capital_variance_pct"] = (
        percent(actual - planned, planned) if planned and actual else None
    )
    result = _appraise(store, row)
    data["payback_year"] = result["payback_year"]
    data["advantage_over_horizon"] = result["advantage"]
    flags: list[str] = []
    if row["status"] == "draft" and result["payback_year"] is None:
        flags.append("never-pays-back")
    if row["status"] == "approved" and today.year > int(row["grub_year"]):
        flags.append("grub-overdue")
    if row["status"] in ("grubbed", "fallowed") and today.year > int(row["plant_year"]):
        flags.append("plant-overdue")
    if actual and planned and actual > planned * 5 // 4:
        flags.append("capital-overrun")
    data["flags"] = flags
    return data


def add_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    reason = require_choice(args.reason, "reason", REASONS)
    grub = int_field(args.grub_year, "grub-year", minimum=2000, maximum=2100)
    plant = int_field(args.plant_year, "plant-year", minimum=2000, maximum=2100)
    first = int_field(
        args.first_crop_year, "first-crop-year", minimum=2000, maximum=2100
    )
    full = int_field(args.full_crop_year, "full-crop-year", minimum=2000, maximum=2100)
    _check(
        plant - grub >= MIN_FALLOW_YEARS,
        f"planting {plant} follows grubbing {grub} with no fallow;"
        " the soil needs at least a year clear",
    )
    _check(first > plant, "first crop cannot precede planting")
    _check(full >= first, "full crop precedes first crop")
    first_pct = int_field(args.first_crop_pct, "first-crop-pct", minimum=1, maximum=100)
    decline = int_field(args.old_decline_pct, "old-decline-pct", minimum=0, maximum=100)
    horizon = int_field(args.horizon_years, "horizon-years", minimum=5, maximum=60)
    old_margin = parse_money(args.old_margin_ha, "old-margin-ha")
    mature_margin = parse_money(args.mature_margin_ha, "mature-margin-ha")
    _check(mature_margin > 0, "mature margin must be positive")
    with store.write(args.actor):
        try:
            plan_id = insert_row(
                store,
                "renewal_plans",
                code=code,
                block_id=int(block["id"]),
                reason=reason,
                new_variety=optional_text(args.new_variety),
                grub_year=grub,
                plant_year=plant,
                first_crop_year=first,
                full_crop_year=full,
                first_crop_pct=first_pct,
                old_margin_cents_ha=old_margin,
                mature_margin_cents_ha=mature_margin,
                old_decline_pct=decline,
                horizon_years=horizon,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"renewal plan {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "add",
            "renewal_plans",
            plan_id,
            code=code,
            block=block["code"],
            reason=reason,
            grub_year=grub,
        )
    return {"plan": plan_view(store, get_plan(store, code))}


def add_cost(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_plan(store, args.code)
    if row["status"] in ("complete", "abandoned"):
        raise TransitionError(
            f"plan {row['code']} is {row['status']}; its ledger is closed"
        )
    stage = require_choice(args.stage, "stage", COST_STAGES)
    kind = require_choice(args.kind, "kind", ("planned", "actual"))
    if kind == "planned" and row["status"] != "draft":
        raise TransitionError(
            "planned costs are set while drafting; after approval"
            " only actuals are ledgered, so the appraisal stands"
        )
    amount = parse_money(args.amount, "amount")
    _check(amount > 0, "amount must be positive")
    with store.write(args.actor):
        insert_row(
            store,
            "renewal_costs",
            plan_id=int(row["id"]),
            stage=stage,
            kind=kind,
            amount_cents=amount,
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        _audit(
            store,
            args.actor,
            "cost",
            "renewal_plans",
            int(row["id"]),
            code=row["code"],
            stage=stage,
            kind=kind,
            amount=format_money(amount),
        )
    return {"plan": plan_view(store, get_plan(store, args.code))}


def appraise_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_plan(store, args.code)
    return {"plan": plan_view(store, row), "appraisal": _appraise(store, row)}


def approve_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_plan(store, args.code)
    if row["status"] != "draft":
        raise TransitionError(
            f"plan {row['code']} is {row['status']}; only a draft approves"
        )
    _check(
        _capital(store, int(row["id"]), "planned") > 0,
        "the cost ledger is empty; approve arithmetic, not intentions",
    )
    result = _appraise(store, row)
    override = optional_text(args.override_reason)
    if result["payback_year"] is None and not override:
        raise ValidationError(
            f"renewing {row['block_code']} never pays back inside"
            f" {row['horizon_years']} years; approving needs"
            " --override-reason on the record"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE renewal_plans SET status = 'approved',"
            " override_reason = ? WHERE id = ?",
            (override, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "approve",
            "renewal_plans",
            int(row["id"]),
            code=row["code"],
            payback_year=result["payback_year"],
            override_reason=override,
        )
    return {"plan": plan_view(store, get_plan(store, args.code))}


def advance_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_plan(store, args.code)
    target = require_choice(args.to, "to", EXECUTION_ORDER[1:] + ("abandoned",))
    if target == "abandoned":
        if row["status"] in ("complete", "abandoned"):
            raise TransitionError(f"plan {row['code']} is already {row['status']}")
        require_text(args.reason, "reason")
    else:
        index = (
            EXECUTION_ORDER.index(str(row["status"]))
            if row["status"] in EXECUTION_ORDER
            else -1
        )
        _check(
            index >= 0 and EXECUTION_ORDER.index(target) == index + 1,
            f"plan {row['code']} is {row['status']}; stages run"
            f" {' -> '.join(EXECUTION_ORDER)} without skipping",
        )
    occurred_on = on_date(args)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE renewal_plans SET status = ? WHERE id = ?",
            (target, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "advance",
            "renewal_plans",
            int(row["id"]),
            code=row["code"],
            to=target,
            on=occurred_on.isoformat(),
            reason=optional_text(args.reason),
        )
    return {"plan": plan_view(store, get_plan(store, args.code), occurred_on)}


def list_plans(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT p.*, b.code AS block_code, b.area_m2 AS block_area_m2"
        " FROM renewal_plans p JOIN blocks b ON b.id = p.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND p.status = ?"
        params.append(require_choice(args.status, "status", PLAN_STATUSES))
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY p.grub_year, p.code", tuple(params))
    return {"plans": [plan_view(store, row, as_of) for row in rows]}


def show_plan(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_plan(store, args.code)
    costs = []
    for cost in _costs(store, int(row["id"])):
        data = row_dict(cost) or {}
        data["amount"] = format_money(int(data.pop("amount_cents")))
        costs.append(data)
    return {"plan": plan_view(store, row), "costs": costs}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "reasons": list(REASONS),
        "statuses": list(PLAN_STATUSES),
        "cost_stages": list(COST_STAGES),
        "execution_order": list(EXECUTION_ORDER),
        "min_fallow_years": MIN_FALLOW_YEARS,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT p.*, b.code AS block_code, b.area_m2 AS block_area_m2"
        " FROM renewal_plans p JOIN blocks b ON b.id = p.block_id"
        " ORDER BY p.grub_year, p.code"
    )
    views = [plan_view(store, row, as_of) for row in rows]
    by_stage: dict[str, dict[str, str]] = {}
    for stage in COST_STAGES:
        planned = store.one(
            "SELECT COALESCE(SUM(amount_cents), 0) AS t FROM renewal_costs"
            " WHERE stage = ? AND kind = 'planned'",
            (stage,),
        )
        actual = store.one(
            "SELECT COALESCE(SUM(amount_cents), 0) AS t FROM renewal_costs"
            " WHERE stage = ? AND kind = 'actual'",
            (stage,),
        )
        by_stage[stage] = {
            "planned": format_money(int(planned["t"]) if planned else 0),
            "actual": format_money(int(actual["t"]) if actual else 0),
        }
    planned_blocks = {int(r["block_id"]) for r in rows if r["status"] != "abandoned"}
    undecided = [
        str(b["code"])
        for b in store.all(
            "SELECT b.id, b.code FROM blocks b"
            " JOIN plantings pl ON pl.block_id = b.id"
            " WHERE b.status = 'active' AND pl.status = 'producing'"
            " AND CAST(substr(pl.planted_on, 1, 4) AS INTEGER) <= ?"
            " GROUP BY b.id, b.code",
            (as_of.year - 30,),
        )
        if int(b["id"]) not in planned_blocks
    ]
    return {
        "as_of": as_of.isoformat(),
        "plans": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in PLAN_STATUSES},
        "capital_by_stage": by_stage,
        "old_blocks_without_plan": undecided,
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "renewal", help="block renewal: staged plans, costs, payback"
    ).add_subparsers(dest="renewal_command", required=True)
    p = top.add_parser("add", help="draft a renewal plan for a block")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--reason", required=True, choices=REASONS)
    p.add_argument("--new-variety")
    p.add_argument("--grub-year", required=True)
    p.add_argument("--plant-year", required=True)
    p.add_argument("--first-crop-year", required=True)
    p.add_argument("--full-crop-year", required=True)
    p.add_argument("--first-crop-pct", default="40")
    p.add_argument("--old-margin-ha", required=True, help="current margin per hectare")
    p.add_argument(
        "--mature-margin-ha", required=True, help="renewed margin per hectare"
    )
    p.add_argument("--old-decline-pct", default="5")
    p.add_argument("--horizon-years", default=str(DEFAULT_HORIZON_YEARS))
    p.add_argument("--notes")
    p.set_defaults(handler=add_plan)
    p = top.add_parser("cost", help="ledger a planned or actual stage cost")
    p.add_argument("code")
    p.add_argument("--stage", required=True, choices=COST_STAGES)
    p.add_argument("--kind", required=True, choices=("planned", "actual"))
    p.add_argument("--amount", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=add_cost)
    p = top.add_parser("appraise", help="renew versus keep, year by year")
    p.add_argument("code")
    p.set_defaults(handler=appraise_plan)
    p = top.add_parser("approve", help="approve a drafted plan")
    p.add_argument("code")
    p.add_argument("--override-reason")
    p.set_defaults(handler=approve_plan)
    p = top.add_parser("advance", help="move execution to the next stage")
    p.add_argument("code")
    p.add_argument("--to", required=True)
    p.add_argument("--reason")
    p.add_argument("--on")
    p.set_defaults(handler=advance_plan)
    p = top.add_parser("list", help="list renewal plans")
    p.add_argument("--status", choices=PLAN_STATUSES)
    p.add_argument("--as-of")
    p.set_defaults(handler=list_plans)
    p = top.add_parser("show", help="one plan with its cost ledger")
    p.add_argument("code")
    p.set_defaults(handler=show_plan)
    p = top.add_parser("kinds", help="reasons, stages and execution order")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="capital by stage and undecided old blocks")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
