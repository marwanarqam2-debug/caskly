"""Soil erosion and drainage: features, RUSLE assessments, works.

Vineyards sit on slopes because slopes drain and catch sun; the
same slope moves soil downhill every storm. This module tracks
where the soil is going, how fast, and what was done about it.

* A feature is one observed erosion site on one block: gully, rill,
  sheet wash, bank slip, track wash, blocked drain or sediment
  build-up, with measured length/width/depth and affected area.
  Its volume is derived from the dimensions, never typed. Status
  moves open -> monitored -> remediated -> closed (or open ->
  remediated); closing is gated, see below.
* An assessment is a RUSLE estimate for a feature:
  A = R x K x LS x C x P (rainfall erosivity, soil erodibility,
  slope length/steepness, cover, practice), stored as scaled
  integers and computed exactly, giving tonnes per hectare per
  year. Risk bands (tolerable / moderate / high / severe) come
  from that rate against the usual ~5 t/ha/yr tolerable soil loss,
  and the feature's annual soil loss is rate x affected area.
  Factors are range-checked to their published domains, so a
  mistyped K of 3.5 instead of 0.35 is refused, not averaged in.
* Works are remediation: cover crop, mulching, drain cutting,
  check dams, regrading, riprap, silt fence, grassed waterway.
  Planned with a due date and budget, completed with an actual
  cost, or cancelled with a reason.
* Closing a feature requires evidence: at least one completed
  work and a latest assessment at tolerable risk -- or an explicit
  override reason, which is recorded and audited. A feature whose
  latest assessment is high/severe with no planned or completed
  work is reported as unaddressed, which is the list that matters
  before winter.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, get_block, on_date
from caskly.errors import (
    NotFoundError,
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

FEATURE_KINDS = (
    "gully",
    "rill",
    "sheet_wash",
    "bank_slip",
    "track_wash",
    "blocked_drain",
    "sediment",
    "other",
)
WORK_KINDS = (
    "cover_crop",
    "mulching",
    "drain_cut",
    "check_dam",
    "regrading",
    "riprap",
    "silt_fence",
    "grassed_waterway",
    "other",
)
STATUSES = ("open", "monitored", "remediated", "closed")
# (minimum t/ha/yr x100, risk), worst-first. Tolerable soil loss is
# conventionally about 5 t/ha/yr; above 25 the site is losing soil
# far faster than it forms.
RISK_BANDS = (
    (2500, "severe"),
    (1000, "high"),
    (500, "moderate"),
    (0, "tolerable"),
)
# RUSLE factor domains (scaled): R plain, K x1000, LS x100, C x100,
# P x100.
FACTOR_RANGES = {
    "r_factor": (1, 2000, 1),
    "k_factor": (1, 700, 1000),
    "ls_factor": (1, 5000, 100),
    "c_factor": (1, 100, 100),
    "p_factor": (1, 100, 100),
}

_audit = entity_auditor("erosion")


def risk(rate_centi: int) -> str:
    for minimum, label in RISK_BANDS:
        if rate_centi >= minimum:
            return label
    return "tolerable"  # pragma: no cover - bands end at 0


def rusle_centi(r: int, k_milli: int, ls_centi: int, c_centi: int, p_centi: int) -> int:
    """A = R*K*LS*C*P in centi-tonnes/ha/yr, exact integer maths."""
    numerator = r * k_milli * ls_centi * c_centi * p_centi
    # Scales: 1000 * 100 * 100 * 100 = 10^9; result wants x100.
    return (numerator + 5_000_000) // 10_000_000


def _money(value: str | None, field: str) -> int | None:
    if not value:
        return None
    cents = parse_money(value, field)
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def get_feature(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT f.*, b.code AS block_code FROM erosion_features f"
        " JOIN blocks b ON b.id = f.block_id"
        " WHERE f.code = ? COLLATE NOCASE OR f.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no erosion feature {ref!r}")
    return row


def get_work(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT w.*, f.code AS feature_code FROM erosion_works w"
        " JOIN erosion_features f ON f.id = w.feature_id"
        " WHERE w.code = ? COLLATE NOCASE OR w.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no erosion work {ref!r}")
    return row


def _latest_assessment(store: Store, feature_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT * FROM erosion_assessments WHERE feature_id = ?"
        " AND status = 'recorded'"
        " ORDER BY assessed_on DESC, id DESC LIMIT 1",
        (feature_id,),
    )


def assessment_view(row: sqlite3.Row, area_centi_ha: int) -> dict[str, Any]:
    data = row_dict(row) or {}
    rate = rusle_centi(
        int(data.pop("r_factor")),
        int(data["k_milli"]),
        int(data["ls_centi"]),
        int(data["c_centi"]),
        int(data["p_centi"]),
    )
    data["k_factor"] = format_scaled(int(data.pop("k_milli")), 1000)
    data["ls_factor"] = format_scaled(int(data.pop("ls_centi")), 100)
    data["c_factor"] = format_scaled(int(data.pop("c_centi")), 100)
    data["p_factor"] = format_scaled(int(data.pop("p_centi")), 100)
    data["soil_loss_t_ha_yr"] = format_scaled(rate, 100)
    data["risk"] = risk(rate)
    # rate (centi t/ha) x area (centi ha) -> centi tonnes x100.
    annual_centi_t = rate * area_centi_ha // 100
    data["annual_loss_t"] = format_scaled(annual_centi_t, 100)
    return data


def feature_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    length_cm = int(data.pop("length_cm"))
    width_cm = data.pop("width_cm")
    depth_cm = data.pop("depth_cm")
    area_centi_ha = int(data.pop("area_centi_ha"))
    data["length_m"] = format_scaled(length_cm, 100)
    data["width_m"] = None if width_cm is None else format_scaled(int(width_cm), 100)
    data["depth_m"] = None if depth_cm is None else format_scaled(int(depth_cm), 100)
    data["area_ha"] = format_scaled(area_centi_ha, 100)
    if width_cm is not None and depth_cm is not None:
        # Triangular-ish channel cross-section: half the box volume.
        volume_litres = length_cm * int(width_cm) * int(depth_cm) // 2000
        data["estimated_volume_m3"] = format_scaled(volume_litres, 1000)
    else:
        data["estimated_volume_m3"] = None
    latest = _latest_assessment(store, int(row["id"]))
    data["latest_assessment"] = (
        None if latest is None else assessment_view(latest, area_centi_ha)
    )
    works = store.all(
        "SELECT status, COUNT(*) AS n FROM erosion_works"
        " WHERE feature_id = ? GROUP BY status",
        (int(row["id"]),),
    )
    counts = {str(w["status"]): int(w["n"]) for w in works}
    data["works_planned"] = counts.get("planned", 0)
    data["works_done"] = counts.get("done", 0)
    return data


def work_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    budget = data.pop("budget_cents")
    actual = data.pop("actual_cost_cents")
    data["budget"] = None if budget is None else format_money(int(budget))
    data["actual_cost"] = None if actual is None else format_money(int(actual))
    if budget is not None and actual is not None:
        data["variance"] = format_money(int(actual) - int(budget))
    else:
        data["variance"] = None
    return data


def add_feature(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired")
    kind = require_choice(args.kind, "kind", FEATURE_KINDS)
    discovered_on = on_date(args)
    length_cm = parse_scaled(args.length_m, "length-m", 100, minimum=1)
    width_cm = (
        None
        if not args.width_m
        else parse_scaled(args.width_m, "width-m", 100, minimum=1)
    )
    depth_cm = (
        None
        if not args.depth_m
        else parse_scaled(args.depth_m, "depth-m", 100, minimum=1)
    )
    if (width_cm is None) != (depth_cm is None):
        raise ValidationError("width-m and depth-m belong together (both or neither)")
    area_centi_ha = parse_scaled(args.area_ha, "area-ha", 100, minimum=1)
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO erosion_features (code, block_id, kind,"
                " discovered_on, length_cm, width_cm, depth_cm,"
                " area_centi_ha, location, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    kind,
                    discovered_on.isoformat(),
                    length_cm,
                    width_cm,
                    depth_cm,
                    area_centi_ha,
                    optional_text(args.location, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"erosion feature {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "feature.add",
            "erosion_features",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            kind=kind,
        )
    return {"feature": feature_view(store, get_feature(store, code))}


def set_status(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_feature(store, args.code)
    target = require_choice(args.status, "status", STATUSES)
    current = str(row["status"])
    allowed = {
        "open": ("monitored", "remediated", "closed"),
        "monitored": ("open", "remediated", "closed"),
        "remediated": ("closed", "open"),
        "closed": ("open",),
    }
    if target == current:
        raise TransitionError(f"feature {row['code']} is already {current}")
    if target not in allowed[current]:
        raise TransitionError(
            f"feature {row['code']} cannot go from {current} to {target}"
        )
    override = optional_text(args.override_reason)
    if target == "closed" and not override:
        view = feature_view(store, row)
        latest = view["latest_assessment"]
        if view["works_done"] == 0:
            raise TransitionError(
                f"feature {row['code']} has no completed remediation"
                " work; close it only with --override-reason"
            )
        if latest is None or latest["risk"] != "tolerable":
            raise TransitionError(
                f"feature {row['code']} latest assessment is"
                f" {latest['risk'] if latest else 'missing'}, not"
                " tolerable; reassess after the works or close with"
                " --override-reason"
            )
    if target == "remediated":
        done = store.scalar(
            "SELECT COUNT(*) FROM erosion_works WHERE feature_id = ?"
            " AND status = 'done'",
            (int(row["id"]),),
        )
        if not done:
            raise TransitionError(
                f"feature {row['code']} has no completed work to be" " remediated by"
            )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE erosion_features SET status = ?, close_override = ?"
            " WHERE id = ?",
            (target, override if target == "closed" else "", int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "feature.status",
            "erosion_features",
            int(row["id"]),
            code=row["code"],
            from_status=current,
            to_status=target,
            override_reason=override,
        )
    return {"feature": feature_view(store, get_feature(store, args.code))}


def list_features(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT f.*, b.code AS block_code FROM erosion_features f"
        " JOIN blocks b ON b.id = f.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND f.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.kind:
        sql += " AND f.kind = ?"
        params.append(require_choice(args.kind, "kind", FEATURE_KINDS))
    if args.status:
        sql += " AND f.status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    elif not args.include_closed:
        sql += " AND f.status != 'closed'"
    rows = store.all(sql + " ORDER BY f.discovered_on DESC, f.id DESC", tuple(params))
    views = [feature_view(store, row) for row in rows]
    if args.min_risk:
        order = ("tolerable", "moderate", "high", "severe")
        floor = order.index(require_choice(args.min_risk, "min-risk", order))
        views = [
            v
            for v in views
            if v["latest_assessment"] is not None
            and order.index(str(v["latest_assessment"]["risk"])) >= floor
        ]
    return {"features": views}


def show_feature(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"feature": feature_view(store, get_feature(store, args.code))}


def _factor(value: str, name: str) -> int:
    low, high, scale = FACTOR_RANGES[name]
    field = name.replace("_", "-")
    return parse_scaled(value, field, scale, minimum=low, maximum=high)


def add_assessment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    feature = get_feature(store, args.feature)
    if feature["status"] == "closed":
        raise TransitionError(
            f"feature {feature['code']} is closed; reopen it before" " reassessing"
        )
    assessed_on = on_date(args)
    if assessed_on < parse_date(str(feature["discovered_on"])):
        raise ValidationError("assessment must not predate discovery")
    r = _factor(args.r_factor, "r_factor")
    k = _factor(args.k_factor, "k_factor")
    ls = _factor(args.ls_factor, "ls_factor")
    c = _factor(args.c_factor, "c_factor")
    p = _factor(args.p_factor, "p_factor")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO erosion_assessments (code, feature_id,"
                " assessed_on, r_factor, k_milli, ls_centi, c_centi,"
                " p_centi, assessor, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(feature["id"]),
                    assessed_on.isoformat(),
                    r,
                    k,
                    ls,
                    c,
                    p,
                    optional_text(args.assessor, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"erosion assessment {code} already exists"
            ) from exc
        row = store.one(
            "SELECT * FROM erosion_assessments WHERE id = ?",
            (int(cur.lastrowid or 0),),
        )
        view = assessment_view(row, int(feature["area_centi_ha"]))  # type: ignore[arg-type]
        _audit(
            store,
            args.actor,
            "assess",
            "erosion_assessments",
            int(cur.lastrowid or 0),
            code=code,
            feature=feature["code"],
            soil_loss_t_ha_yr=view["soil_loss_t_ha_yr"],
            risk=view["risk"],
        )
    row = store.one(
        "SELECT * FROM erosion_assessments WHERE code = ? COLLATE NOCASE",
        (code,),
    )
    return {
        "assessment": assessment_view(row, int(feature["area_centi_ha"]))  # type: ignore[arg-type]
    }


def void_assessment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = store.one(
        "SELECT a.*, f.area_centi_ha FROM erosion_assessments a"
        " JOIN erosion_features f ON f.id = a.feature_id"
        " WHERE a.code = ? COLLATE NOCASE OR a.id = ?",
        (args.code, int(args.code) if args.code.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no erosion assessment {args.code!r}")
    if row["status"] == "void":
        raise TransitionError(f"assessment {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE erosion_assessments SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "assess.void",
            "erosion_assessments",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    fresh = store.one(
        "SELECT * FROM erosion_assessments WHERE id = ?", (int(row["id"]),)
    )
    return {
        "assessment": assessment_view(fresh, int(row["area_centi_ha"]))  # type: ignore[arg-type]
    }


def list_assessments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT a.*, f.code AS feature_code, f.area_centi_ha"
        " FROM erosion_assessments a"
        " JOIN erosion_features f ON f.id = a.feature_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.feature:
        sql += " AND a.feature_id = ?"
        params.append(int(get_feature(store, args.feature)["id"]))
    if not args.include_void:
        sql += " AND a.status = 'recorded'"
    rows = store.all(sql + " ORDER BY a.assessed_on DESC, a.id DESC", tuple(params))
    views = []
    for row in rows:
        view = assessment_view(row, int(row["area_centi_ha"]))
        view["feature_code"] = row["feature_code"]
        views.append(view)
    return {"assessments": views}


def plan_work(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    feature = get_feature(store, args.feature)
    if feature["status"] == "closed":
        raise TransitionError(f"feature {feature['code']} is closed")
    kind = require_choice(args.kind, "kind", WORK_KINDS)
    planned_on = on_date(args)
    due_on = parse_date(args.due, "due") if args.due else None
    if due_on is not None and due_on < planned_on:
        raise ValidationError("due date must not be before the planned date")
    budget = _money(args.budget, "budget")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO erosion_works (code, feature_id, kind,"
                " planned_on, due_on, budget_cents, contractor, notes,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(feature["id"]),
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
                exc, f"erosion work {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "work.plan",
            "erosion_works",
            int(cur.lastrowid or 0),
            code=code,
            feature=feature["code"],
            kind=kind,
        )
    return {"work": work_view(get_work(store, code))}


def complete_work(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_work(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(f"work {row['code']} is {row['status']}, not planned")
    done_on = on_date(args)
    if done_on < parse_date(str(row["planned_on"])):
        raise ValidationError("completion must not predate planning")
    actual = _money(args.actual_cost, "actual-cost")
    if actual is None:
        actual = row["budget_cents"]
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE erosion_works SET status = 'done', done_on = ?,"
            " actual_cost_cents = ? WHERE id = ?",
            (done_on.isoformat(), actual, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "work.done",
            "erosion_works",
            int(row["id"]),
            code=row["code"],
            actual_cost_cents=actual,
        )
    return {"work": work_view(get_work(store, args.code))}


def cancel_work(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_work(store, args.code)
    if row["status"] != "planned":
        raise TransitionError(f"work {row['code']} is {row['status']}, not planned")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE erosion_works SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "work.cancel",
            "erosion_works",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"work": work_view(get_work(store, args.code))}


def list_works(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT w.*, f.code AS feature_code FROM erosion_works w"
        " JOIN erosion_features f ON f.id = w.feature_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.feature:
        sql += " AND w.feature_id = ?"
        params.append(int(get_feature(store, args.feature)["id"]))
    if args.status:
        sql += " AND w.status = ?"
        params.append(
            require_choice(args.status, "status", ("planned", "done", "cancelled"))
        )
    rows = store.all(sql + " ORDER BY w.planned_on DESC, w.id DESC", tuple(params))
    return {"works": [work_view(row) for row in rows]}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        "SELECT f.*, b.code AS block_code FROM erosion_features f"
        " JOIN blocks b ON b.id = f.block_id WHERE f.status != 'closed'"
        " ORDER BY f.code"
    )
    views = [feature_view(store, row) for row in rows]
    by_risk: dict[str, int] = {}
    total_annual_centi = 0
    unaddressed = []
    unassessed = []
    for view in views:
        latest = view["latest_assessment"]
        if latest is None:
            unassessed.append(view)
            by_risk["unassessed"] = by_risk.get("unassessed", 0) + 1
            continue
        by_risk[str(latest["risk"])] = by_risk.get(str(latest["risk"]), 0) + 1
        total_annual_centi += int(
            parse_scaled(str(latest["annual_loss_t"]), "annual", 100)
        )
        if (
            latest["risk"] in ("high", "severe")
            and not view["works_planned"]
            and not view["works_done"]
        ):
            unaddressed.append(view)
    overdue = [
        work_view(row)
        for row in store.all(
            "SELECT w.*, f.code AS feature_code FROM erosion_works w"
            " JOIN erosion_features f ON f.id = w.feature_id"
            " WHERE w.status = 'planned' AND w.due_on IS NOT NULL"
            " AND w.due_on < ? ORDER BY w.due_on",
            (as_of.isoformat(),),
        )
    ]
    planned_budget = store.scalar(
        "SELECT COALESCE(SUM(budget_cents), 0) FROM erosion_works"
        " WHERE status = 'planned'"
    )
    spent = store.scalar(
        "SELECT COALESCE(SUM(actual_cost_cents), 0) FROM erosion_works"
        " WHERE status = 'done'"
    )
    return {
        "as_of": as_of.isoformat(),
        "open_features": len(views),
        "features_by_risk": by_risk,
        "estimated_annual_soil_loss_t": format_scaled(total_annual_centi, 100),
        "unaddressed_high_risk": unaddressed,
        "unassessed": unassessed,
        "overdue_works": overdue,
        "planned_budget": format_money(int(planned_budget or 0)),
        "remediation_spend": format_money(int(spent or 0)),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    erosion = sub.add_parser(
        "erosion", help="soil erosion features, RUSLE assessments, works"
    ).add_subparsers(dest="erosion_command", required=True)
    feature = erosion.add_parser("feature", help="erosion features").add_subparsers(
        dest="feature_command", required=True
    )
    p = feature.add_parser("add", help="record an erosion feature")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--kind", required=True, choices=FEATURE_KINDS)
    p.add_argument("--length-m", required=True)
    p.add_argument("--width-m")
    p.add_argument("--depth-m")
    p.add_argument("--area-ha", required=True, help="affected area")
    p.add_argument("--location")
    p.add_argument("--on", help="discovered YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_feature)
    p = feature.add_parser("status", help="move a feature's status")
    p.add_argument("code")
    p.add_argument("--status", required=True, choices=STATUSES)
    p.add_argument("--override-reason", help="close without full evidence")
    p.set_defaults(handler=set_status)
    p = feature.add_parser("list", help="list erosion features")
    p.add_argument("--block")
    p.add_argument("--kind", choices=FEATURE_KINDS)
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--min-risk", choices=("tolerable", "moderate", "high", "severe"))
    p.add_argument("--include-closed", action="store_true")
    p.set_defaults(handler=list_features)
    p = feature.add_parser("show", help="show one erosion feature")
    p.add_argument("code")
    p.set_defaults(handler=show_feature)
    assess = erosion.add_parser("assess", help="RUSLE assessments").add_subparsers(
        dest="assess_command", required=True
    )
    p = assess.add_parser("add", help="record a RUSLE assessment")
    p.add_argument("code")
    p.add_argument("--feature", required=True)
    p.add_argument("--r-factor", required=True, help="rainfall erosivity")
    p.add_argument("--k-factor", required=True, help="soil erodibility 0-0.7")
    p.add_argument("--ls-factor", required=True, help="slope length/steepness")
    p.add_argument("--c-factor", required=True, help="cover 0-1")
    p.add_argument("--p-factor", required=True, help="practice 0-1")
    p.add_argument("--assessor")
    p.add_argument("--on", help="assessed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_assessment)
    p = assess.add_parser("void", help="void a mistaken assessment")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_assessment)
    p = assess.add_parser("list", help="list assessments")
    p.add_argument("--feature")
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_assessments)
    work = erosion.add_parser("work", help="remediation works").add_subparsers(
        dest="work_command", required=True
    )
    p = work.add_parser("plan", help="plan remediation work")
    p.add_argument("code")
    p.add_argument("--feature", required=True)
    p.add_argument("--kind", required=True, choices=WORK_KINDS)
    p.add_argument("--budget", help="USD")
    p.add_argument("--due", help="due YYYY-MM-DD")
    p.add_argument("--contractor")
    p.add_argument("--on", help="planned YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_work)
    p = work.add_parser("done", help="complete planned work")
    p.add_argument("code")
    p.add_argument("--actual-cost", help="USD; defaults to budget")
    p.add_argument("--on", help="completed YYYY-MM-DD")
    p.set_defaults(handler=complete_work)
    p = work.add_parser("cancel", help="cancel planned work")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=cancel_work)
    p = work.add_parser("list", help="list remediation works")
    p.add_argument("--feature")
    p.add_argument("--status", choices=("planned", "done", "cancelled"))
    p.set_defaults(handler=list_works)
    p = erosion.add_parser("report", help="risk, unaddressed and spend report")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
