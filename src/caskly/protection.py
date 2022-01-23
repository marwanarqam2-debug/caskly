"""Crop protection: scouting observations and spray applications.

Scouts record pest, disease, nutrition and weather observations per
block (optionally per planting) with a 0-5 severity scale. Sprays are
planned, then applied or cancelled; an applied spray carries a
withholding period (pre-harvest interval) during which the block may
not be picked. :func:`active_restrictions` is the single source of
truth for that rule — harvest checks it before accepting a pick, and
``spray check`` exposes it directly.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import get_block, get_planting
from caskly.errors import (
    ConflictError,
    NotFoundError,
    TransitionError,
    ValidationError,
    WithholdingError,
)
from caskly.store import Store, row_dict, rows_dict
from caskly.values import (
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    require_choice,
    require_int,
    require_text,
)

CATEGORIES = ("pest", "disease", "nutrition", "weather", "other")
STAGES = (
    "dormant",
    "budburst",
    "shoot_growth",
    "flowering",
    "fruit_set",
    "veraison",
    "ripening",
    "harvest",
    "post_harvest",
)
SPRAY_STATUSES = ("planned", "applied", "cancelled")


def _scout_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    incidence = data.pop("incidence_pct_x10")
    data["incidence_pct"] = (
        None if incidence is None else format_scaled(int(incidence), 10)
    )
    return data


def _spray_view(row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    rate = data.pop("rate_ml_per_ha")
    data["rate_l_per_ha"] = None if rate is None else format_scaled(int(rate), 1000)
    data["clearance_on"] = clearance_date(row)
    return data


def clearance_date(spray: sqlite3.Row) -> str | None:
    """First date the block may be harvested after this spray."""
    if spray["status"] != "applied" or not spray["applied_on"]:
        return None
    applied = date.fromisoformat(str(spray["applied_on"]))
    return (applied + timedelta(days=int(spray["withholding_days"]))).isoformat()


def active_restrictions(store: Store, block_id: int, on: date) -> list[dict[str, Any]]:
    """Applied sprays whose withholding period covers ``on``."""
    rows = store.all(
        "SELECT s.*, b.code AS block_code FROM spray_applications s"
        " JOIN blocks b ON b.id = s.block_id"
        " WHERE s.block_id = ? AND s.status = 'applied'"
        " AND s.applied_on <= ?"
        " AND date(s.applied_on, '+' || s.withholding_days || ' days') > ?"
        " ORDER BY s.applied_on",
        (block_id, on.isoformat(), on.isoformat()),
    )
    restrictions = []
    for row in rows:
        view = _spray_view(row)
        clear = date.fromisoformat(str(view["clearance_on"]))
        view["days_remaining"] = (clear - on).days
        restrictions.append(view)
    return restrictions


def assert_harvest_clear(store: Store, block_id: int, on: date) -> None:
    """Raise :class:`WithholdingError` if picking on ``on`` is barred."""
    restrictions = active_restrictions(store, block_id, on)
    if restrictions:
        first = restrictions[0]
        raise WithholdingError(
            f"block {first['block_code']} is inside the withholding period "
            f"for {first['product']} (applied {first['applied_on']}, "
            f"{first['withholding_days']} days); earliest harvest "
            f"{first['clearance_on']}"
        )


def _get_spray(store: Store, spray_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT s.*, b.code AS block_code FROM spray_applications s"
        " JOIN blocks b ON b.id = s.block_id WHERE s.id = ?",
        (spray_id,),
    )
    if row is None:
        raise NotFoundError(f"no spray {spray_id}")
    return row


def _require_live_block(block: sqlite3.Row, what: str) -> None:
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired; no {what}")


# ------------------------------------------------------------------ scouting


def add_scout(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    block = get_block(store, args.block)
    _require_live_block(block, "scouting")
    planting_id: int | None = None
    if args.planting is not None:
        planting = get_planting(store, args.planting)
        if int(planting["block_id"]) != int(block["id"]):
            raise ValidationError(
                f"planting {args.planting} is in block "
                f"{planting['block_code']}, not {block['code']}"
            )
        planting_id = args.planting
    severity = require_int(args.severity, "severity", minimum=0, maximum=5)
    notes = optional_text(args.notes)
    if severity >= 4 and not notes:
        raise ValidationError("severity 4-5 observations require --notes")
    incidence = (
        None
        if args.incidence_pct is None
        else parse_scaled(
            args.incidence_pct, "incidence-pct", 10, minimum=0, maximum=1000
        )
    )
    observed = parse_date(args.on, "on")
    with store.write(args.actor):
        cur = store.conn.execute(
            "INSERT INTO scout_observations"
            " (block_id, planting_id, observed_on, category, subject,"
            "  severity, incidence_pct_x10, growth_stage, scout, notes,"
            "  created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                block["id"],
                planting_id,
                observed.isoformat(),
                require_choice(args.category, "category", CATEGORIES),
                require_text(args.subject, "subject", max_len=120),
                severity,
                incidence,
                require_choice(args.stage, "stage", STAGES) if args.stage else None,
                optional_text(args.scout),
                notes,
                now_iso(),
            ),
        )
        scout_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "scout.add",
            "scout_observation",
            scout_id,
            {"block": block["code"], "severity": severity},
        )
    row = store.one(
        "SELECT o.*, b.code AS block_code FROM scout_observations o"
        " JOIN blocks b ON b.id = o.block_id WHERE o.id = ?",
        (scout_id,),
    )
    if row is None:  # pragma: no cover - just inserted
        raise NotFoundError(f"no observation {scout_id}")
    return {"observation": _scout_view(row)}


def list_scout(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT o.*, b.code AS block_code FROM scout_observations o"
        " JOIN blocks b ON b.id = o.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND o.block_id = ?"
        params.append(get_block(store, args.block)["id"])
    if args.category:
        sql += " AND o.category = ?"
        params.append(require_choice(args.category, "category", CATEGORIES))
    if args.min_severity is not None:
        sql += " AND o.severity >= ?"
        params.append(
            require_int(args.min_severity, "min-severity", minimum=0, maximum=5)
        )
    if args.since:
        sql += " AND o.observed_on >= ?"
        params.append(parse_date(args.since, "since").isoformat())
    rows = store.all(sql + " ORDER BY o.observed_on DESC, o.id DESC", tuple(params))
    return {"observations": [_scout_view(row) for row in rows]}


def scout_summary(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    since = parse_date(args.since, "since").isoformat() if args.since else "0000-01-01"
    by_block = store.all(
        "SELECT b.code AS block_code, COUNT(*) AS observations,"
        " MAX(o.severity) AS max_severity,"
        " SUM(CASE WHEN o.severity >= 4 THEN 1 ELSE 0 END) AS severe"
        " FROM scout_observations o JOIN blocks b ON b.id = o.block_id"
        " WHERE o.observed_on >= ? GROUP BY b.id"
        " ORDER BY max_severity DESC, b.code",
        (since,),
    )
    by_subject = store.all(
        "SELECT category, subject, COUNT(*) AS observations,"
        " MAX(severity) AS max_severity FROM scout_observations"
        " WHERE observed_on >= ? GROUP BY category, subject"
        " ORDER BY max_severity DESC, observations DESC",
        (since,),
    )
    return {
        "since": args.since,
        "by_block": rows_dict(by_block),
        "by_subject": rows_dict(by_subject),
    }


# -------------------------------------------------------------------- sprays


def plan_spray(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    block = get_block(store, args.block)
    _require_live_block(block, "spraying")
    scheduled = parse_date(args.on, "on")
    withholding = require_int(
        args.withholding_days, "withholding-days", minimum=0, maximum=365
    )
    rate = (
        None
        if args.rate_l_per_ha is None
        else parse_scaled(args.rate_l_per_ha, "rate-l-per-ha", 1000, minimum=1)
    )
    with store.write(args.actor):
        cur = store.conn.execute(
            "INSERT INTO spray_applications"
            " (block_id, scheduled_on, product, active_ingredient, target,"
            "  rate_ml_per_ha, withholding_days, operator, status, notes,"
            "  created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'planned', ?, ?)",
            (
                block["id"],
                scheduled.isoformat(),
                require_text(args.product, "product", max_len=120),
                optional_text(args.active_ingredient),
                optional_text(args.target),
                rate,
                withholding,
                optional_text(args.operator),
                optional_text(args.notes),
                now_iso(),
            ),
        )
        spray_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "spray.plan",
            "spray",
            spray_id,
            {"block": block["code"], "product": args.product},
        )
    return {"spray": _spray_view(_get_spray(store, spray_id))}


def apply_spray(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    spray = _get_spray(store, args.id)
    if spray["status"] != "planned":
        raise TransitionError(
            f"spray {args.id} is {spray['status']}; only planned sprays apply"
        )
    applied = parse_date(args.on, "on")
    with store.write(args.actor):
        duplicate = store.one(
            "SELECT id FROM spray_applications WHERE block_id = ?"
            " AND product = ? COLLATE NOCASE AND applied_on = ?"
            " AND status = 'applied' AND id != ?",
            (spray["block_id"], spray["product"], applied.isoformat(), args.id),
        )
        if duplicate is not None:
            raise ConflictError(
                f"{spray['product']} was already applied to "
                f"{spray['block_code']} on {applied.isoformat()} "
                f"(spray {duplicate['id']})"
            )
        store.conn.execute(
            "UPDATE spray_applications SET status = 'applied', applied_on = ?,"
            " operator = CASE WHEN ? != '' THEN ? ELSE operator END"
            " WHERE id = ?",
            (
                applied.isoformat(),
                optional_text(args.operator),
                optional_text(args.operator),
                args.id,
            ),
        )
        store.audit(
            args.actor,
            "spray.apply",
            "spray",
            args.id,
            {
                "applied_on": applied.isoformat(),
                "clearance_on": clearance_date(_get_spray(store, args.id)),
            },
        )
    return {"spray": _spray_view(_get_spray(store, args.id))}


def cancel_spray(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    spray = _get_spray(store, args.id)
    if spray["status"] != "planned":
        raise TransitionError(
            f"spray {args.id} is {spray['status']}; only planned sprays cancel"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE spray_applications SET status = 'cancelled' WHERE id = ?",
            (args.id,),
        )
        store.audit(args.actor, "spray.cancel", "spray", args.id, {})
    return {"spray": _spray_view(_get_spray(store, args.id))}


def list_sprays(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT s.*, b.code AS block_code FROM spray_applications s"
        " JOIN blocks b ON b.id = s.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND s.block_id = ?"
        params.append(get_block(store, args.block)["id"])
    if args.status:
        sql += " AND s.status = ?"
        params.append(require_choice(args.status, "status", SPRAY_STATUSES))
    rows = store.all(
        sql + " ORDER BY COALESCE(s.applied_on, s.scheduled_on), s.id",
        tuple(params),
    )
    return {"sprays": [_spray_view(row) for row in rows]}


def show_spray(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"spray": _spray_view(_get_spray(store, args.id))}


def check_spray(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Answer whether a block may be harvested on a date (exit 1 if not)."""
    block = get_block(store, args.block)
    on = parse_date(args.on, "on")
    restrictions = active_restrictions(store, int(block["id"]), on)
    if restrictions:
        assert_harvest_clear(store, int(block["id"]), on)
    upcoming = store.all(
        "SELECT s.*, b.code AS block_code FROM spray_applications s"
        " JOIN blocks b ON b.id = s.block_id"
        " WHERE s.block_id = ? AND s.status = 'planned'"
        " AND s.scheduled_on <= ? ORDER BY s.scheduled_on",
        (block["id"], on.isoformat()),
    )
    return {
        "block": block["code"],
        "on": on.isoformat(),
        "harvest_clear": True,
        "restrictions": restrictions,
        "planned_sprays_due": [_spray_view(row) for row in upcoming],
    }


def restrictions_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = parse_date(args.on, "on") if args.on else date.today()
    blocks = store.all("SELECT * FROM blocks WHERE status != 'retired' ORDER BY code")
    report = []
    for block in blocks:
        active = active_restrictions(store, int(block["id"]), on)
        report.append(
            {
                "block": block["code"],
                "harvest_clear": not active,
                "restrictions": active,
            }
        )
    return {"on": on.isoformat(), "blocks": report}


# ---------------------------------------------------------------------- CLI


def register(sub: argparse._SubParsersAction[Any]) -> None:
    scout = sub.add_parser("scout", help="pest/disease scouting").add_subparsers(
        dest="scout_command", required=True
    )
    p = scout.add_parser("add", help="record an observation")
    p.add_argument("--block", required=True)
    p.add_argument("--planting", type=int)
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--category", required=True, choices=CATEGORIES)
    p.add_argument("--subject", required=True, help="e.g. powdery mildew")
    p.add_argument("--severity", type=int, required=True, help="0-5")
    p.add_argument("--incidence-pct")
    p.add_argument("--stage", choices=STAGES)
    p.add_argument("--scout")
    p.add_argument("--notes")
    p.set_defaults(handler=add_scout)
    p = scout.add_parser("list", help="list observations")
    p.add_argument("--block")
    p.add_argument("--category", choices=CATEGORIES)
    p.add_argument("--min-severity", type=int)
    p.add_argument("--since")
    p.set_defaults(handler=list_scout)
    p = scout.add_parser("summary", help="severity rollup by block/subject")
    p.add_argument("--since")
    p.set_defaults(handler=scout_summary)

    spray = sub.add_parser("spray", help="spray applications").add_subparsers(
        dest="spray_command", required=True
    )
    p = spray.add_parser("plan", help="plan a spray")
    p.add_argument("--block", required=True)
    p.add_argument("--on", required=True, help="scheduled date YYYY-MM-DD")
    p.add_argument("--product", required=True)
    p.add_argument("--active-ingredient")
    p.add_argument("--target")
    p.add_argument("--rate-l-per-ha")
    p.add_argument("--withholding-days", type=int, required=True)
    p.add_argument("--operator")
    p.add_argument("--notes")
    p.set_defaults(handler=plan_spray)
    p = spray.add_parser("apply", help="mark a planned spray applied")
    p.add_argument("id", type=int)
    p.add_argument("--on", required=True, help="applied date YYYY-MM-DD")
    p.add_argument("--operator")
    p.set_defaults(handler=apply_spray)
    p = spray.add_parser("cancel", help="cancel a planned spray")
    p.add_argument("id", type=int)
    p.set_defaults(handler=cancel_spray)
    p = spray.add_parser("list", help="list sprays")
    p.add_argument("--block")
    p.add_argument("--status", choices=SPRAY_STATUSES)
    p.set_defaults(handler=list_sprays)
    p = spray.add_parser("show", help="show one spray")
    p.add_argument("id", type=int)
    p.set_defaults(handler=show_spray)
    p = spray.add_parser("check", help="may this block be harvested on a date?")
    p.add_argument("--block", required=True)
    p.add_argument("--on", required=True)
    p.set_defaults(handler=check_spray)
    p = spray.add_parser("restrictions", help="withholding report, all blocks")
    p.add_argument("--on")
    p.set_defaults(handler=restrictions_report)
