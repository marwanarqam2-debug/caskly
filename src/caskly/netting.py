"""Vineyard netting: bird, hail, shade and insect nets as assets.

Netting is expensive, seasonal and easy to lose track of: a bird net
goes out at veraison, comes in after harvest with tears nobody wrote
down, and next year it is deployed over a block it cannot cover.
This module treats each net as a tracked asset with a life cycle:

* a net is registered by kind (bird, hail, shade, insect), mesh,
  dimensions, purchase cost and expected seasons of service;
* deployment links a stored net to a block, refusing retired nets,
  nets with an open major repair, a second live deployment, and a
  covered area larger than either the net or the block;
* removal closes the deployment, records crew hours and damage, and
  wears the net's condition down by the damage found -- a net worn
  to zero cannot go out again until repaired;
* repairs are reported and completed as a ledger; completing one
  restores condition (never above new) and returns a net that was
  held in the workshop to storage;
* retirement records salvage and is refused while deployed;
* the report carries deployed coverage against block area, book
  value on straight-line seasons adjusted for condition, nets
  deployed implausibly long, and open repair exposure.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import get_block
from caskly.errors import (
    InsufficientError,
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

KINDS = ("bird", "hail", "shade", "insect")
STATUSES = ("stored", "deployed", "repair", "retired")
REPAIR_KINDS = ("tear", "edge", "clips", "uv", "seam")
SEVERITIES = ("minor", "major")
# Condition points a completed repair restores, by severity.
REPAIR_RESTORE = {"minor": 10, "major": 30}
LONG_DEPLOYMENT_DAYS = 240


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def get_net(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM nets WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no net {ref!r}")
    return row


def _area_m2(net: sqlite3.Row) -> int:
    return int(net["length_cm"]) * int(net["width_cm"]) // 10000


def _open_repairs(store: Store, net_id: int, severity: str | None = None) -> int:
    sql = "SELECT COUNT(*) FROM net_repairs WHERE net_id = ? AND status = 'open'"
    params: list[Any] = [net_id]
    if severity:
        sql += " AND severity = ?"
        params.append(severity)
    return int(store.scalar(sql, tuple(params)) or 0)


def _live_deployment(store: Store, net_id: int) -> sqlite3.Row | None:
    return store.one(
        "SELECT d.*, b.code AS block_code FROM net_deployments d"
        " JOIN blocks b ON b.id = d.block_id"
        " WHERE d.net_id = ? AND d.removed_on IS NULL",
        (net_id,),
    )


def _seasons_used(store: Store, net_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COUNT(DISTINCT substr(deployed_on, 1, 4))"
            " FROM net_deployments WHERE net_id = ?",
            (net_id,),
        )
        or 0
    )


def book_value_cents(store: Store, net: sqlite3.Row) -> int:
    """Straight-line over expected seasons, scaled by condition."""
    if net["status"] == "retired":
        return int(net["salvage_cents"])
    seasons = min(_seasons_used(store, int(net["id"])), int(net["expected_seasons"]))
    remaining = int(net["expected_seasons"]) - seasons
    value = int(net["cost_cents"]) * remaining // int(net["expected_seasons"])
    return value * int(net["condition_percent"]) // 100


def net_view(store: Store, net: sqlite3.Row, on: date) -> dict[str, Any]:
    live = _live_deployment(store, int(net["id"]))
    repair_cost = int(
        store.scalar(
            "SELECT COALESCE(SUM(cost_cents), 0) FROM net_repairs"
            " WHERE net_id = ? AND status = 'done'",
            (net["id"],),
        )
        or 0
    )
    deployments = int(
        store.scalar(
            "SELECT COUNT(*) FROM net_deployments WHERE net_id = ?", (net["id"],)
        )
        or 0
    )
    return {
        "id": int(net["id"]),
        "code": net["code"],
        "kind": net["kind"],
        "material": net["material"],
        "mesh_mm": format_scaled(int(net["mesh_mm_x10"]), 10),
        "length_m": format_scaled(int(net["length_cm"]), 100),
        "width_m": format_scaled(int(net["width_cm"]), 100),
        "area_m2": _area_m2(net),
        "purchased_on": net["purchased_on"],
        "cost": format_money(int(net["cost_cents"])),
        "expected_seasons": int(net["expected_seasons"]),
        "seasons_used": _seasons_used(store, int(net["id"])),
        "deployments": deployments,
        "status": net["status"],
        "condition_percent": int(net["condition_percent"]),
        "open_repairs": _open_repairs(store, int(net["id"])),
        "repair_spend": format_money(repair_cost),
        "book_value": format_money(book_value_cents(store, net)),
        "deployed_block": live["block_code"] if live else None,
        "deployed_on": live["deployed_on"] if live else None,
        "days_deployed": (
            (on - date.fromisoformat(str(live["deployed_on"]))).days if live else None
        ),
        "retired_on": net["retired_on"],
        "salvage": format_money(int(net["salvage_cents"])),
        "notes": net["notes"],
    }


def net_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", KINDS)
    mesh = parse_scaled(args.mesh_mm, "mesh-mm", 10, minimum=1, maximum=1000)
    length = parse_scaled(args.length_m, "length-m", 100, minimum=100)
    width = parse_scaled(args.width_m, "width-m", 100, minimum=100)
    purchased = parse_date(args.purchased, "purchased")
    cost = parse_money(args.cost, "cost")
    if cost <= 0:
        raise ValidationError("cost must be positive")
    seasons = require_int(
        args.expected_seasons, "expected-seasons", minimum=1, maximum=40
    )
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO nets (code, kind, material, mesh_mm_x10,"
                " length_cm, width_cm, purchased_on, cost_cents,"
                " expected_seasons, status, condition_percent, notes,"
                " actor, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " 'stored', 100, ?, ?, ?)",
                (
                    code,
                    kind,
                    require_text(args.material, "material"),
                    mesh,
                    length,
                    width,
                    purchased.isoformat(),
                    cost,
                    seasons,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"net {code!r} already exists") from exc
        net = get_net(store, code)
        store.audit(
            args.actor,
            "net_add",
            "nets",
            int(net["id"]),
            {"code": code, "kind": kind, "area_m2": _area_m2(net)},
        )
    return {"net": net_view(store, get_net(store, code), purchased)}


def net_deploy(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    area = parse_scaled(args.area_ha, "area-ha", 100, minimum=1)
    rows = require_int(args.rows, "rows", minimum=1, maximum=10000)
    with store.write(args.actor):
        net = get_net(store, args.code)
        if net["status"] != "stored":
            raise TransitionError(
                f"net {net['code']} is {net['status']}; only a stored net"
                " can be deployed"
            )
        if int(net["condition_percent"]) <= 0:
            raise TransitionError(
                f"net {net['code']} is worn out (condition 0%); repair it"
                " before deploying"
            )
        if _open_repairs(store, int(net["id"]), "major"):
            raise TransitionError(
                f"net {net['code']} has an open major repair; complete it"
                " before deploying"
            )
        if on.isoformat() < net["purchased_on"]:
            raise ValidationError("deployment date is before the purchase date")
        block = get_block(store, args.block)
        if block["status"] == "retired":
            raise TransitionError(f"block {block['code']} is retired")
        covered_m2 = area * 100  # centi-hectares to m2
        if covered_m2 > _area_m2(net):
            raise InsufficientError(
                f"net {net['code']} covers {_area_m2(net)} m2; it cannot"
                f" cover {covered_m2} m2"
            )
        if covered_m2 > int(block["area_m2"]):
            raise ValidationError(
                f"covered area {covered_m2} m2 exceeds block"
                f" {block['code']} at {block['area_m2']} m2"
            )
        store.conn.execute(
            "INSERT INTO net_deployments (net_id, block_id, deployed_on,"
            " rows_covered, area_centi_ha, notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                net["id"],
                block["id"],
                on.isoformat(),
                rows,
                area,
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        store.conn.execute(
            "UPDATE nets SET status = 'deployed' WHERE id = ?", (net["id"],)
        )
        store.audit(
            args.actor,
            "net_deploy",
            "nets",
            int(net["id"]),
            {
                "code": net["code"],
                "block": block["code"],
                "on": on.isoformat(),
                "area_centi_ha": area,
            },
        )
    return {"net": net_view(store, get_net(store, args.code), on)}


def net_remove(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    damage = require_int(args.damage_percent, "damage-percent", minimum=0, maximum=100)
    hours = parse_scaled(args.crew_hours, "crew-hours", 100, minimum=0)
    with store.write(args.actor):
        net = get_net(store, args.code)
        live = _live_deployment(store, int(net["id"]))
        if live is None:
            raise TransitionError(f"net {net['code']} is not deployed")
        if on.isoformat() < live["deployed_on"]:
            raise ValidationError("removal date is before the deployment date")
        store.conn.execute(
            "UPDATE net_deployments SET removed_on = ?,"
            " crew_hours_centi = ?, damage_percent = ? WHERE id = ?",
            (on.isoformat(), hours, damage, live["id"]),
        )
        condition = max(0, int(net["condition_percent"]) - damage)
        store.conn.execute(
            "UPDATE nets SET status = 'stored', condition_percent = ?" " WHERE id = ?",
            (condition, net["id"]),
        )
        store.audit(
            args.actor,
            "net_remove",
            "nets",
            int(net["id"]),
            {
                "code": net["code"],
                "on": on.isoformat(),
                "damage_percent": damage,
                "condition_percent": condition,
            },
        )
    view = net_view(store, get_net(store, args.code), on)
    view["days_out"] = (on - date.fromisoformat(str(live["deployed_on"]))).days
    return {"net": view}


def net_repair(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    kind = require_choice(args.kind, "kind", REPAIR_KINDS)
    severity = require_choice(args.severity, "severity", SEVERITIES)
    with store.write(args.actor):
        net = get_net(store, args.code)
        if net["status"] == "retired":
            raise TransitionError(f"net {net['code']} is retired")
        if net["status"] == "deployed" and severity == "major":
            raise TransitionError(
                f"net {net['code']} is deployed; remove it before a major" " repair"
            )
        cursor = store.conn.execute(
            "INSERT INTO net_repairs (net_id, reported_on, kind, severity,"
            " status, notes, actor, created_at)"
            " VALUES (?, ?, ?, ?, 'open', ?, ?, ?)",
            (
                net["id"],
                on.isoformat(),
                kind,
                severity,
                optional_text(args.notes),
                args.actor,
                now_iso(),
            ),
        )
        repair_id = int(cursor.lastrowid or 0)
        if net["status"] == "stored" and severity == "major":
            store.conn.execute(
                "UPDATE nets SET status = 'repair' WHERE id = ?", (net["id"],)
            )
        store.audit(
            args.actor,
            "net_repair",
            "nets",
            int(net["id"]),
            {
                "code": net["code"],
                "repair_id": repair_id,
                "kind": kind,
                "severity": severity,
            },
        )
    view = net_view(store, get_net(store, args.code), on)
    view["repair_id"] = repair_id
    return {"net": view}


def net_repair_done(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    cost = parse_money(args.cost, "cost")
    if cost < 0:
        raise ValidationError("cost cannot be negative")
    with store.write(args.actor):
        net = get_net(store, args.code)
        repair = store.one(
            "SELECT * FROM net_repairs WHERE id = ? AND net_id = ?",
            (args.repair, net["id"]),
        )
        if repair is None:
            raise NotFoundError(f"no repair {args.repair} on net {net['code']}")
        if repair["status"] != "open":
            raise TransitionError(f"repair {args.repair} is already done")
        if on.isoformat() < repair["reported_on"]:
            raise ValidationError("completion date is before the report date")
        store.conn.execute(
            "UPDATE net_repairs SET status = 'done', done_on = ?,"
            " cost_cents = ? WHERE id = ?",
            (on.isoformat(), cost, repair["id"]),
        )
        condition = min(
            100, int(net["condition_percent"]) + REPAIR_RESTORE[str(repair["severity"])]
        )
        status = str(net["status"])
        if status == "repair" and not _open_repairs(store, int(net["id"]), "major"):
            status = "stored"
        store.conn.execute(
            "UPDATE nets SET condition_percent = ?, status = ? WHERE id = ?",
            (condition, status, net["id"]),
        )
        store.audit(
            args.actor,
            "net_repair_done",
            "nets",
            int(net["id"]),
            {
                "code": net["code"],
                "repair_id": int(repair["id"]),
                "cost_cents": cost,
                "condition_percent": condition,
            },
        )
    return {"net": net_view(store, get_net(store, args.code), on)}


def net_retire(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    salvage = parse_money(args.salvage, "salvage") if args.salvage else 0
    if salvage < 0:
        raise ValidationError("salvage cannot be negative")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        net = get_net(store, args.code)
        live = _live_deployment(store, int(net["id"]))
        if net["status"] == "deployed" and live is not None:
            raise TransitionError(
                f"net {net['code']} is deployed on {live['block_code']};"
                " remove it before retiring"
            )
        if net["status"] == "retired":
            raise TransitionError(f"net {net['code']} is already retired")
        store.conn.execute(
            "UPDATE nets SET status = 'retired', retired_on = ?,"
            " salvage_cents = ? WHERE id = ?",
            (on.isoformat(), salvage, net["id"]),
        )
        store.audit(
            args.actor,
            "net_retire",
            "nets",
            int(net["id"]),
            {
                "code": net["code"],
                "on": on.isoformat(),
                "salvage_cents": salvage,
                "reason": reason,
            },
        )
    return {"net": net_view(store, get_net(store, args.code), on)}


def net_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    net = get_net(store, args.code)
    history = store.all(
        "SELECT d.*, b.code AS block_code FROM net_deployments d"
        " JOIN blocks b ON b.id = d.block_id WHERE d.net_id = ?"
        " ORDER BY d.deployed_on, d.id",
        (net["id"],),
    )
    repairs = store.all(
        "SELECT * FROM net_repairs WHERE net_id = ? ORDER BY reported_on, id",
        (net["id"],),
    )
    return {
        "net": net_view(store, net, on),
        "deployments": [
            {
                "id": int(r["id"]),
                "block": r["block_code"],
                "deployed_on": r["deployed_on"],
                "removed_on": r["removed_on"],
                "rows_covered": int(r["rows_covered"]),
                "area_ha": format_scaled(int(r["area_centi_ha"]), 100),
                "crew_hours": format_scaled(int(r["crew_hours_centi"]), 100),
                "damage_percent": int(r["damage_percent"]),
            }
            for r in history
        ],
        "repairs": [
            {
                "id": int(r["id"]),
                "reported_on": r["reported_on"],
                "kind": r["kind"],
                "severity": r["severity"],
                "status": r["status"],
                "done_on": r["done_on"],
                "cost": format_money(int(r["cost_cents"])),
            }
            for r in repairs
        ],
    }


def net_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    sql = "SELECT * FROM nets WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    if args.kind:
        sql += " AND kind = ?"
        params.append(require_choice(args.kind, "kind", KINDS))
    rows = store.all(sql + " ORDER BY kind, code", tuple(params))
    views = [net_view(store, row, on) for row in rows]
    return {"nets": views, "count": len(views), "as_of": on.isoformat()}


def netting_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    rows = store.all("SELECT * FROM nets ORDER BY kind, code")
    views = [net_view(store, row, on) for row in rows]
    live = store.all(
        "SELECT d.*, b.code AS block_code, b.area_m2 AS block_area_m2,"
        " n.code AS net_code, n.kind AS net_kind FROM net_deployments d"
        " JOIN blocks b ON b.id = d.block_id JOIN nets n ON n.id = d.net_id"
        " WHERE d.removed_on IS NULL ORDER BY b.code, n.code"
    )
    covered_m2 = sum(int(r["area_centi_ha"]) * 100 for r in live)
    block_area = int(
        store.scalar(
            "SELECT COALESCE(SUM(area_m2), 0) FROM blocks" " WHERE status != 'retired'"
        )
        or 0
    )
    long_out = [
        {
            "net": r["net_code"],
            "block": r["block_code"],
            "deployed_on": r["deployed_on"],
            "days": (on - date.fromisoformat(str(r["deployed_on"]))).days,
        }
        for r in live
        if (on - date.fromisoformat(str(r["deployed_on"]))).days > LONG_DEPLOYMENT_DAYS
    ]
    worn = [
        {"net": v["code"], "condition_percent": v["condition_percent"]}
        for v in views
        if v["status"] != "retired" and int(v["condition_percent"]) < 40
    ]
    return {
        "as_of": on.isoformat(),
        "nets": len(views),
        "by_status": {
            status: sum(1 for v in views if v["status"] == status)
            for status in STATUSES
        },
        "by_kind": {kind: sum(1 for v in views if v["kind"] == kind) for kind in KINDS},
        "deployed_area_ha": format_scaled(covered_m2 // 100, 100),
        "vineyard_area_ha": format_scaled(block_area // 100, 100),
        "coverage_percent": percent(covered_m2, block_area),
        "total_book_value": format_money(
            sum(book_value_cents(store, row) for row in rows)
        ),
        "repair_spend_total": format_money(
            int(
                store.scalar(
                    "SELECT COALESCE(SUM(cost_cents), 0) FROM net_repairs"
                    " WHERE status = 'done'"
                )
                or 0
            )
        ),
        "open_repairs": int(
            store.scalar("SELECT COUNT(*) FROM net_repairs WHERE status = 'open'") or 0
        ),
        "open_major_repairs": int(
            store.scalar(
                "SELECT COUNT(*) FROM net_repairs WHERE status = 'open'"
                " AND severity = 'major'"
            )
            or 0
        ),
        "deployed_over_240_days": long_out,
        "worn_nets_under_40_percent": worn,
        "deployments_live": [
            {
                "net": r["net_code"],
                "kind": r["net_kind"],
                "block": r["block_code"],
                "area_ha": format_scaled(int(r["area_centi_ha"]), 100),
                "block_coverage_percent": percent(
                    int(r["area_centi_ha"]) * 100, int(r["block_area_m2"])
                ),
                "deployed_on": r["deployed_on"],
            }
            for r in live
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    nets = sub.add_parser(
        "netting", help="bird, hail, shade and insect nets"
    ).add_subparsers(dest="netting_command", required=True)

    p = nets.add_parser("add", help="register a net")
    p.add_argument("code")
    p.add_argument("--kind", default="bird")
    p.add_argument("--material", default="HDPE")
    p.add_argument("--mesh-mm", required=True)
    p.add_argument("--length-m", required=True)
    p.add_argument("--width-m", required=True)
    p.add_argument("--purchased", required=True)
    p.add_argument("--cost", required=True)
    p.add_argument("--expected-seasons", type=int, default=8)
    p.add_argument("--notes")
    p.set_defaults(handler=net_add)

    p = nets.add_parser("deploy", help="deploy a stored net over a block")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--area-ha", required=True)
    p.add_argument("--rows", type=int, required=True)
    p.add_argument("--notes")
    p.add_argument("--on")
    p.set_defaults(handler=net_deploy)

    p = nets.add_parser("remove", help="remove a deployed net")
    p.add_argument("code")
    p.add_argument("--damage-percent", type=int, default=0)
    p.add_argument("--crew-hours", default="0")
    p.add_argument("--on")
    p.set_defaults(handler=net_remove)

    p = nets.add_parser("repair", help="report a repair")
    p.add_argument("code")
    p.add_argument("--kind", default="tear")
    p.add_argument("--severity", default="minor")
    p.add_argument("--notes")
    p.add_argument("--on")
    p.set_defaults(handler=net_repair)

    p = nets.add_parser("repair-done", help="complete a repair")
    p.add_argument("code")
    p.add_argument("--repair", type=int, required=True)
    p.add_argument("--cost", default="0")
    p.add_argument("--on")
    p.set_defaults(handler=net_repair_done)

    p = nets.add_parser("retire", help="retire a net")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--salvage")
    p.add_argument("--on")
    p.set_defaults(handler=net_retire)

    p = nets.add_parser("show", help="show one net with history")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=net_show)

    p = nets.add_parser("list", help="list nets")
    p.add_argument("--status")
    p.add_argument("--kind")
    p.add_argument("--on")
    p.set_defaults(handler=net_list)

    p = nets.add_parser("report", help="coverage, value and repair exposure")
    p.add_argument("--on")
    p.set_defaults(handler=netting_report)
