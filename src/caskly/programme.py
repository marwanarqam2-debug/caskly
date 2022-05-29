"""Season spray programmes: a plan that becomes planned sprays.

A programme is a dated sequence of steps for one block and season --
growth stage, product, active ingredient, target, rate and
withholding period -- checked as a whole before anything is sprayed:

* every step's withholding period must clear the expected harvest
  date (a step that cannot clear is refused, not warned about);
* the same active ingredient twice in a row is flagged, because
  rotating chemistry is how resistance is managed;
* steps must be in date order and inside the season.

Activating a programme materialises its steps as planned
``spray_applications`` (the existing spray machinery then applies,
cancels and enforces withholding at harvest). Activation is
once-only and refuses to duplicate a planned spray already on the
books for the same block, date and product. A draft programme can be
cancelled; an activated one is history.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import timedelta
from typing import Any

from caskly.common import get_block
from caskly.errors import (
    ConflictError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store, row_dict
from caskly.values import (
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    require_choice,
    require_code,
    require_int,
    require_text,
)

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
STATUSES = ("draft", "active", "cancelled")


def get_programme(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT pr.*, b.code AS block_code FROM spray_programmes pr"
        " JOIN blocks b ON b.id = pr.block_id"
        " WHERE pr.code = ? COLLATE NOCASE OR pr.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no spray programme {ref!r}")
    return row


def _steps(store: Store, programme_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM spray_programme_steps WHERE programme_id = ?"
        " ORDER BY planned_on, seq",
        (programme_id,),
    )


def programme_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    steps = []
    warnings: list[str] = []
    previous_active = ""
    harvest = parse_date(str(row["expected_harvest_on"]))
    for step in _steps(store, int(row["id"])):
        view = row_dict(step) or {}
        rate = view.pop("rate_ml_per_ha")
        view["rate_l_per_ha"] = None if rate is None else format_scaled(int(rate), 1000)
        planned = parse_date(str(step["planned_on"]))
        clearance = planned + timedelta(days=int(step["withholding_days"]))
        view["clearance_on"] = clearance.isoformat()
        view["clears_harvest"] = clearance <= harvest
        view["days_before_harvest"] = (harvest - planned).days
        active = str(step["active_ingredient"]).strip().lower()
        if active and active == previous_active:
            warnings.append(
                f"step {step['seq']} repeats active ingredient"
                f" {step['active_ingredient']!r} from the previous step;"
                " rotate chemistry to manage resistance"
            )
        if active:
            previous_active = active
        if not view["clears_harvest"]:
            warnings.append(
                f"step {step['seq']} withholding clears {clearance},"
                f" after expected harvest {harvest}"
            )
        steps.append(view)
    data["steps"] = steps
    data["step_count"] = len(steps)
    data["warnings"] = warnings
    return data


def add_programme(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired")
    season = require_int(args.season, "season", minimum=1900, maximum=2100)
    harvest = parse_date(args.expected_harvest, "expected-harvest")
    if harvest.year != season:
        raise ValidationError(f"expected harvest {harvest} is not in season {season}")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO spray_programmes (code, block_id, season,"
                " expected_harvest_on, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    code,
                    block["id"],
                    season,
                    harvest.isoformat(),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"spray programme {code} already exists"
            ) from exc
        store.audit(
            args.actor,
            "programme.add",
            "spray_programmes",
            int(cur.lastrowid or 0),
            {"code": code, "block": block["code"], "season": season},
        )
    return {"programme": programme_view(store, get_programme(store, code))}


def add_step(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    programme = get_programme(store, args.code)
    if programme["status"] != "draft":
        raise TransitionError(
            f"programme {programme['code']} is {programme['status']};"
            " steps can only be added to a draft"
        )
    planned = parse_date(args.on, "on")
    if planned.year != int(programme["season"]):
        raise ValidationError(
            f"step date {planned} is not in season {programme['season']}"
        )
    harvest = parse_date(str(programme["expected_harvest_on"]))
    if planned > harvest:
        raise ValidationError(
            f"step date {planned} is after expected harvest {harvest}"
        )
    stage = require_choice(args.stage, "stage", STAGES)
    product = require_text(args.product, "product", max_len=200)
    withholding = require_int(
        args.withholding_days, "withholding-days", minimum=0, maximum=365
    )
    clearance = planned + timedelta(days=withholding)
    if clearance > harvest:
        raise ValidationError(
            f"withholding period clears {clearance}, after expected"
            f" harvest {harvest}; move the step earlier or shorten it"
        )
    rate_ml = (
        None
        if args.rate_l_per_ha is None
        else parse_scaled(args.rate_l_per_ha, "rate-l-per-ha", 1000, minimum=1)
    )
    with store.write(args.actor):
        duplicate = store.one(
            "SELECT seq FROM spray_programme_steps WHERE programme_id = ?"
            " AND planned_on = ? AND product = ? COLLATE NOCASE LIMIT 1",
            (programme["id"], planned.isoformat(), product),
        )
        if duplicate is not None:
            raise ConflictError(
                f"{product} is already step {duplicate['seq']} on {planned}"
            )
        seq = int(
            store.scalar(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM spray_programme_steps"
                " WHERE programme_id = ?",
                (programme["id"],),
            )
            or 1
        )
        cur = store.conn.execute(
            "INSERT INTO spray_programme_steps (programme_id, seq,"
            " planned_on, growth_stage, product, active_ingredient,"
            " target, rate_ml_per_ha, withholding_days, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                programme["id"],
                seq,
                planned.isoformat(),
                stage,
                product,
                optional_text(args.active_ingredient, max_len=200),
                optional_text(args.target, max_len=200),
                rate_ml,
                withholding,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        store.audit(
            args.actor,
            "programme.step_add",
            "spray_programme_steps",
            int(cur.lastrowid or 0),
            {"programme": programme["code"], "seq": seq, "product": product},
        )
    return {"programme": programme_view(store, get_programme(store, args.code))}


def activate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    programme = get_programme(store, args.code)
    if programme["status"] != "draft":
        raise TransitionError(
            f"programme {programme['code']} is {programme['status']}," " not draft"
        )
    steps = _steps(store, int(programme["id"]))
    if not steps:
        raise ValidationError(f"programme {programme['code']} has no steps to activate")
    created: list[dict[str, Any]] = []
    with store.write(args.actor):
        for step in steps:
            duplicate = store.one(
                "SELECT id FROM spray_applications WHERE block_id = ?"
                " AND scheduled_on = ? AND product = ? COLLATE NOCASE"
                " AND status != 'cancelled' LIMIT 1",
                (programme["block_id"], step["planned_on"], step["product"]),
            )
            if duplicate is not None:
                raise ConflictError(
                    f"{step['product']} on {step['planned_on']} is already"
                    f" planned for block {programme['block_code']}"
                    f" (spray {duplicate['id']}); activation rolled back"
                )
            cur = store.conn.execute(
                "INSERT INTO spray_applications (block_id, scheduled_on,"
                " product, active_ingredient, target, rate_ml_per_ha,"
                " withholding_days, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    programme["block_id"],
                    step["planned_on"],
                    step["product"],
                    step["active_ingredient"],
                    step["target"],
                    step["rate_ml_per_ha"],
                    step["withholding_days"],
                    f"from programme {programme['code']} step {step['seq']}",
                    now_iso(),
                ),
            )
            spray_id = int(cur.lastrowid or 0)
            store.conn.execute(
                "UPDATE spray_programme_steps SET spray_id = ? WHERE id = ?",
                (spray_id, step["id"]),
            )
            created.append(
                {
                    "seq": int(step["seq"]),
                    "spray_id": spray_id,
                    "product": step["product"],
                    "scheduled_on": step["planned_on"],
                }
            )
        store.conn.execute(
            "UPDATE spray_programmes SET status = 'active' WHERE id = ?",
            (programme["id"],),
        )
        store.audit(
            args.actor,
            "programme.activate",
            "spray_programmes",
            int(programme["id"]),
            {"code": programme["code"], "sprays_created": len(created)},
        )
    view = programme_view(store, get_programme(store, args.code))
    view["sprays_created"] = created
    return {"programme": view}


def cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    programme = get_programme(store, args.code)
    if programme["status"] != "draft":
        raise TransitionError(
            f"programme {programme['code']} is {programme['status']};"
            " only a draft can be cancelled (cancel its sprays instead)"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE spray_programmes SET status = 'cancelled' WHERE id = ?",
            (programme["id"],),
        )
        store.audit(
            args.actor,
            "programme.cancel",
            "spray_programmes",
            int(programme["id"]),
            {"code": programme["code"]},
        )
    return {"programme": programme_view(store, get_programme(store, args.code))}


def list_programmes(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT pr.*, b.code AS block_code FROM spray_programmes pr"
        " JOIN blocks b ON b.id = pr.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND pr.block_id = ?"
        params.append(get_block(store, args.block)["id"])
    if args.season:
        sql += " AND pr.season = ?"
        params.append(args.season)
    if args.status:
        sql += " AND pr.status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    rows = store.all(sql + " ORDER BY pr.season DESC, pr.id DESC", tuple(params))
    return {"programmes": [programme_view(store, row) for row in rows]}


def show_programme(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"programme": programme_view(store, get_programme(store, args.code))}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    season = require_int(args.season, "season", minimum=1900, maximum=2100)
    rows = store.all(
        "SELECT pr.*, b.code AS block_code FROM spray_programmes pr"
        " JOIN blocks b ON b.id = pr.block_id WHERE pr.season = ?"
        " ORDER BY b.code",
        (season,),
    )
    programmes = [programme_view(store, row) for row in rows]
    progress = []
    for row, view in zip(rows, programmes, strict=True):
        counts = store.all(
            "SELECT s.status, COUNT(*) AS n FROM spray_programme_steps st"
            " JOIN spray_applications s ON s.id = st.spray_id"
            " WHERE st.programme_id = ? GROUP BY s.status",
            (row["id"],),
        )
        progress.append(
            {
                "code": view["code"],
                "block_code": view["block_code"],
                "status": view["status"],
                "steps": view["step_count"],
                "sprays_by_status": {str(c["status"]): int(c["n"]) for c in counts},
                "warnings": view["warnings"],
            }
        )
    unprogrammed = store.all(
        "SELECT b.code FROM blocks b WHERE b.status != 'retired'"
        " AND NOT EXISTS (SELECT 1 FROM spray_programmes pr"
        "   WHERE pr.block_id = b.id AND pr.season = ?"
        "   AND pr.status = 'active') ORDER BY b.code",
        (season,),
    )
    return {
        "season": season,
        "programmes": progress,
        "blocks_without_active_programme": [str(r["code"]) for r in unprogrammed],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    prog = sub.add_parser("programme", help="season spray programmes").add_subparsers(
        dest="programme_command", required=True
    )
    p = prog.add_parser("add", help="start a draft programme")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--season", type=int, required=True)
    p.add_argument("--expected-harvest", required=True, help="YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_programme)
    p = prog.add_parser("step", help="add a step to a draft programme")
    p.add_argument("code")
    p.add_argument("--on", required=True, help="planned YYYY-MM-DD")
    p.add_argument("--stage", choices=STAGES, required=True)
    p.add_argument("--product", required=True)
    p.add_argument("--active-ingredient")
    p.add_argument("--target")
    p.add_argument("--rate-l-per-ha")
    p.add_argument("--withholding-days", type=int, required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=add_step)
    p = prog.add_parser("activate", help="create planned sprays from steps")
    p.add_argument("code")
    p.set_defaults(handler=activate)
    p = prog.add_parser("cancel", help="cancel a draft programme")
    p.add_argument("code")
    p.set_defaults(handler=cancel)
    p = prog.add_parser("list", help="list programmes")
    p.add_argument("--block")
    p.add_argument("--season", type=int)
    p.add_argument("--status", choices=STATUSES)
    p.set_defaults(handler=list_programmes)
    p = prog.add_parser("show", help="show one programme with steps")
    p.add_argument("code")
    p.set_defaults(handler=show_programme)
    p = prog.add_parser("report", help="season programme progress")
    p.add_argument("--season", type=int, required=True)
    p.set_defaults(handler=report)
