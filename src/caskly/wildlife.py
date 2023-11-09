"""Vertebrate pest monitoring: birds, deer and other grape thieves.

Netting (see :mod:`caskly.netting`) is one answer to wildlife; this
module is the evidence layer that says whether any answer is needed
and whether it is working.

* Observations are transect counts per block: species, animals seen,
  clusters sampled and clusters damaged. Damage incidence is always
  derived (damaged / sampled), never typed, and severity bands
  (none / low / moderate / high / severe) come from that incidence.
  A zero count with zero damage is real monitoring evidence and is
  kept; damage with no animals seen is possible (night feeding) and
  also kept, but damaged clusters can never exceed sampled ones.
* Where the block's expected yield and a grape price are recorded,
  the observation derives an estimated loss in kilograms and money
  -- incidence applied to expected yield -- so a 6% starling
  incidence is a number the harvest plan can argue with. These are
  estimates and the view labels them as such.
* Deterrents (gas cannons, acoustic units, kites, falconry,
  electric fencing, guard dogs, reflective tape) are assets with a
  service interval; deployments place one deterrent on one block
  for a period, with no overlapping deployments of the same unit.
  An observation knows whether a deterrent covered its block on its
  date, which is what makes the effectiveness comparison in the
  report -- average incidence with and without cover, per species --
  a query instead of an opinion. Habituation is visible there:
  cover that stops working shows incidence converging.
* Control actions record what was done about a problem. Lethal
  kinds (trapping, shooting) require a permit reference; the
  module refuses to record them without one. Non-lethal actions
  (fence repair, habitat work, extra patrols) need none.
* The report lists high/severe observations, blocks whose latest
  observation is high or worse with no deterrent currently
  deployed, deterrents due or overdue for service, species totals
  with estimated losses, and the with/without-cover comparison.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import entity_auditor, get_block, on_date
from caskly.errors import (
    ConflictError,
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
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

SPECIES = (
    "starling",
    "blackbird",
    "pigeon",
    "parrot",
    "deer",
    "rabbit",
    "hare",
    "boar",
    "possum",
    "kangaroo",
    "badger",
    "fox",
    "other",
)
DETERRENT_KINDS = (
    "gas_cannon",
    "acoustic",
    "kite",
    "falconry",
    "electric_fence",
    "mesh_fence",
    "guard_dogs",
    "reflective_tape",
    "scarecrow",
    "other",
)
ACTION_KINDS = (
    "fence_repair",
    "habitat_work",
    "extra_patrol",
    "deterrent_move",
    "trapping",
    "shooting",
    "other",
)
LETHAL_ACTIONS = ("trapping", "shooting")
# (minimum incidence percent, severity), best-first.
SEVERITY_BANDS = (
    (10.0, "severe"),
    (5.0, "high"),
    (2.0, "moderate"),
    (0.01, "low"),
    (0.0, "none"),
)
ALERT_INCIDENCE_PCT = 5.0

_audit = entity_auditor("wildlife")


def severity(incidence_pct: float) -> str:
    for minimum, label in SEVERITY_BANDS:
        if incidence_pct >= minimum:
            return label
    return "none"  # pragma: no cover - bands end at 0


def get_deterrent(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM wildlife_deterrents" " WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no deterrent {ref!r}")
    return row


def _observation_sql() -> str:
    return (
        "SELECT o.*, b.code AS block_code FROM wildlife_observations o"
        " JOIN blocks b ON b.id = o.block_id"
    )


def get_observation(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        _observation_sql() + " WHERE o.code = ? COLLATE NOCASE OR o.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no wildlife observation {ref!r}")
    return row


def _covering_deterrents(store: Store, block_id: int, on: date) -> list[dict[str, Any]]:
    rows = store.all(
        "SELECT d.code, d.kind, p.deployed_from, p.deployed_to"
        " FROM wildlife_deployments p"
        " JOIN wildlife_deterrents d ON d.id = p.deterrent_id"
        " WHERE p.block_id = ? AND p.deployed_from <= ?"
        " AND (p.deployed_to IS NULL OR p.deployed_to >= ?)"
        " ORDER BY d.code",
        (block_id, on.isoformat(), on.isoformat()),
    )
    return [row_dict(row) or {} for row in rows]


def deterrent_view(store: Store, row: sqlite3.Row, as_of: date) -> dict[str, Any]:
    data = row_dict(row) or {}
    cost = data.pop("cost_cents")
    data["cost"] = None if cost is None else format_money(int(cost))
    last = data.get("last_serviced_on") or data.get("installed_on")
    due = None
    if last and data.get("service_interval_days"):
        due = parse_date(str(last)) + timedelta(days=int(data["service_interval_days"]))
    data["service_due_on"] = due.isoformat() if due else None
    data["service_overdue"] = bool(due and data["status"] == "active" and due < as_of)
    live = store.one(
        "SELECT p.*, b.code AS block_code FROM wildlife_deployments p"
        " JOIN blocks b ON b.id = p.block_id"
        " WHERE p.deterrent_id = ? AND p.deployed_to IS NULL"
        " ORDER BY p.deployed_from DESC LIMIT 1",
        (int(row["id"]),),
    )
    data["deployed_on_block"] = None if live is None else live["block_code"]
    data["deployed_from"] = None if live is None else live["deployed_from"]
    return data


def observation_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    data = row_dict(row) or {}
    sampled = int(data["clusters_sampled"])
    damaged = int(data["clusters_damaged"])
    incidence = percent(damaged, sampled)
    data["incidence_pct"] = incidence
    data["severity"] = severity(incidence)
    expected_g = data.pop("expected_yield_g")
    price_cents = data.pop("grape_price_cents_per_kg")
    data["expected_yield_kg"] = (
        None if expected_g is None else format_scaled(int(expected_g), 1000)
    )
    data["grape_price_per_kg"] = (
        None if price_cents is None else format_money(int(price_cents))
    )
    if expected_g is None or sampled == 0:
        data["estimated_loss_kg"] = None
        data["estimated_loss_value"] = None
    else:
        loss_g = int(expected_g) * damaged // sampled
        data["estimated_loss_kg"] = format_scaled(loss_g, 1000)
        data["estimated_loss_value"] = (
            None
            if price_cents is None
            else format_money(loss_g * int(price_cents) // 1000)
        )
    cover = _covering_deterrents(
        store, int(data["block_id"]), parse_date(str(data["observed_on"]))
    )
    data["deterrent_cover"] = cover
    data["covered"] = bool(cover)
    return data


def add_deterrent(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", DETERRENT_KINDS)
    installed_on = on_date(args)
    interval = (
        None
        if args.service_interval_days is None
        else require_int(
            args.service_interval_days,
            "service-interval-days",
            minimum=1,
            maximum=3650,
        )
    )
    cost = None
    if args.cost:
        cost = parse_money(args.cost, "cost")
        if cost < 0:
            raise ValidationError("cost must not be negative")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO wildlife_deterrents (code, kind, name,"
                " installed_on, service_interval_days, last_serviced_on,"
                " cost_cents, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    kind,
                    optional_text(args.name, max_len=200),
                    installed_on.isoformat(),
                    interval,
                    installed_on.isoformat(),
                    cost,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"deterrent {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "deterrent.add",
            "wildlife_deterrents",
            int(cur.lastrowid or 0),
            code=code,
            kind=kind,
        )
    return {
        "deterrent": deterrent_view(store, get_deterrent(store, code), installed_on)
    }


def service_deterrent(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_deterrent(store, args.code)
    if row["status"] != "active":
        raise TransitionError(f"deterrent {row['code']} is retired")
    serviced_on = on_date(args)
    if serviced_on < parse_date(str(row["installed_on"])):
        raise ValidationError("service date must not be before installation")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE wildlife_deterrents SET last_serviced_on = ? WHERE id = ?",
            (serviced_on.isoformat(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "deterrent.service",
            "wildlife_deterrents",
            int(row["id"]),
            code=row["code"],
            serviced_on=serviced_on.isoformat(),
        )
    return {
        "deterrent": deterrent_view(store, get_deterrent(store, args.code), serviced_on)
    }


def retire_deterrent(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_deterrent(store, args.code)
    if row["status"] != "active":
        raise TransitionError(f"deterrent {row['code']} is already retired")
    live = store.one(
        "SELECT id FROM wildlife_deployments"
        " WHERE deterrent_id = ? AND deployed_to IS NULL LIMIT 1",
        (int(row["id"]),),
    )
    if live is not None:
        raise TransitionError(
            f"deterrent {row['code']} is still deployed; end the"
            " deployment before retiring it"
        )
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE wildlife_deterrents SET status = 'retired',"
            " retire_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "deterrent.retire",
            "wildlife_deterrents",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {
        "deterrent": deterrent_view(
            store, get_deterrent(store, args.code), date.today()
        )
    }


def list_deterrents(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    sql = "SELECT * FROM wildlife_deterrents WHERE 1 = 1"
    params: list[Any] = []
    if args.kind:
        sql += " AND kind = ?"
        params.append(require_choice(args.kind, "kind", DETERRENT_KINDS))
    if not args.include_retired:
        sql += " AND status = 'active'"
    rows = store.all(sql + " ORDER BY code", tuple(params))
    return {"deterrents": [deterrent_view(store, row, as_of) for row in rows]}


def show_deterrent(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    return {"deterrent": deterrent_view(store, get_deterrent(store, args.code), as_of)}


def deploy_deterrent(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    deterrent = get_deterrent(store, args.code)
    if deterrent["status"] != "active":
        raise TransitionError(f"deterrent {deterrent['code']} is retired")
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired")
    deployed_from = on_date(args)
    deployed_to = parse_date(args.to, "to") if args.to else None
    if deployed_to is not None and deployed_to < deployed_from:
        raise ValidationError("deployment end must not be before its start")
    with store.write(args.actor):
        overlap = store.one(
            "SELECT p.id, b.code AS block_code FROM wildlife_deployments p"
            " JOIN blocks b ON b.id = p.block_id"
            " WHERE p.deterrent_id = ? AND p.deployed_from <= ?"
            " AND (p.deployed_to IS NULL OR p.deployed_to >= ?)"
            " ORDER BY p.deployed_from LIMIT 1",
            (
                int(deterrent["id"]),
                (deployed_to or date.max).isoformat(),
                deployed_from.isoformat(),
            ),
        )
        if overlap is not None:
            raise ConflictError(
                f"deterrent {deterrent['code']} is already deployed on"
                f" block {overlap['block_code']} over that period"
            )
        cur = store.conn.execute(
            "INSERT INTO wildlife_deployments (deterrent_id, block_id,"
            " deployed_from, deployed_to, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                int(deterrent["id"]),
                int(block["id"]),
                deployed_from.isoformat(),
                deployed_to.isoformat() if deployed_to else None,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "deploy",
            "wildlife_deployments",
            int(cur.lastrowid or 0),
            code=deterrent["code"],
            block=block["code"],
            deployed_from=deployed_from.isoformat(),
        )
    return {
        "deterrent": deterrent_view(
            store, get_deterrent(store, args.code), deployed_from
        )
    }


def end_deployment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    deterrent = get_deterrent(store, args.code)
    ended_on = on_date(args)
    with store.write(args.actor):
        live = store.one(
            "SELECT * FROM wildlife_deployments"
            " WHERE deterrent_id = ? AND deployed_to IS NULL"
            " ORDER BY deployed_from DESC LIMIT 1",
            (int(deterrent["id"]),),
        )
        if live is None:
            raise TransitionError(
                f"deterrent {deterrent['code']} has no live deployment"
            )
        if ended_on < parse_date(str(live["deployed_from"])):
            raise ValidationError("end date must not be before deployment start")
        store.conn.execute(
            "UPDATE wildlife_deployments SET deployed_to = ? WHERE id = ?",
            (ended_on.isoformat(), int(live["id"])),
        )
        _audit(
            store,
            args.actor,
            "deploy.end",
            "wildlife_deployments",
            int(live["id"]),
            code=deterrent["code"],
            ended_on=ended_on.isoformat(),
        )
    return {
        "deterrent": deterrent_view(store, get_deterrent(store, args.code), ended_on)
    }


def add_observation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    if block["status"] == "retired":
        raise TransitionError(f"block {block['code']} is retired")
    species = require_choice(args.species, "species", SPECIES)
    observed_on = on_date(args)
    count = require_int(args.count, "count", minimum=0, maximum=1000000)
    sampled = require_int(args.sampled, "sampled", minimum=1, maximum=1000000)
    damaged = require_int(args.damaged, "damaged", minimum=0, maximum=1000000)
    if damaged > sampled:
        raise ValidationError(
            f"damaged clusters ({damaged}) cannot exceed sampled ({sampled})"
        )
    if count == 0 and damaged > 0 and not args.notes:
        raise ValidationError(
            "damage with no animals seen needs --notes"
            " (for example: night feeding, fresh droppings)"
        )
    expected_g = (
        None
        if not args.expected_yield_kg
        else parse_scaled(args.expected_yield_kg, "expected-yield-kg", 1000, minimum=1)
    )
    price_cents = None
    if args.grape_price_per_kg:
        price_cents = parse_money(args.grape_price_per_kg, "grape-price-per-kg")
        if price_cents < 0:
            raise ValidationError("grape-price-per-kg must not be negative")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO wildlife_observations (code, block_id,"
                " observed_on, species, animal_count, clusters_sampled,"
                " clusters_damaged, expected_yield_g,"
                " grape_price_cents_per_kg, observer, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    observed_on.isoformat(),
                    species,
                    count,
                    sampled,
                    damaged,
                    expected_g,
                    price_cents,
                    optional_text(args.observer, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"observation {code} already exists"
            ) from exc
        view = observation_view(store, get_observation(store, code))
        _audit(
            store,
            args.actor,
            "observe",
            "wildlife_observations",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            species=species,
            incidence_pct=view["incidence_pct"],
            severity=view["severity"],
        )
    return {"observation": observation_view(store, get_observation(store, code))}


def void_observation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_observation(store, args.code)
    if row["status"] == "void":
        raise TransitionError(f"observation {row['code']} is already void")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE wildlife_observations SET status = 'void',"
            " void_reason = ? WHERE id = ?",
            (reason, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "observe.void",
            "wildlife_observations",
            int(row["id"]),
            code=row["code"],
            reason=reason,
        )
    return {"observation": observation_view(store, get_observation(store, args.code))}


def list_observations(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = _observation_sql() + " WHERE 1 = 1"
    params: list[Any] = []
    if args.block:
        sql += " AND o.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.species:
        sql += " AND o.species = ?"
        params.append(require_choice(args.species, "species", SPECIES))
    if not args.include_void:
        sql += " AND o.status = 'recorded'"
    rows = store.all(sql + " ORDER BY o.observed_on DESC, o.id DESC", tuple(params))
    views = [observation_view(store, row) for row in rows]
    if args.min_severity:
        order = ("none", "low", "moderate", "high", "severe")
        floor = order.index(require_choice(args.min_severity, "min-severity", order))
        views = [v for v in views if order.index(str(v["severity"])) >= floor]
    return {"observations": views}


def show_observation(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"observation": observation_view(store, get_observation(store, args.code))}


def add_action(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    block = get_block(store, args.block)
    kind = require_choice(args.kind, "kind", ACTION_KINDS)
    species = require_choice(args.species, "species", SPECIES) if args.species else ""
    permit_ref = optional_text(args.permit_ref, max_len=200)
    if kind in LETHAL_ACTIONS and not permit_ref:
        raise ValidationError(
            f"{kind} is lethal control and needs --permit-ref;"
            " unpermitted lethal control is not recorded here"
        )
    done_on = on_date(args)
    cost = None
    if args.cost:
        cost = parse_money(args.cost, "cost")
        if cost < 0:
            raise ValidationError("cost must not be negative")
    removed = (
        None
        if args.removed is None
        else require_int(args.removed, "removed", minimum=0, maximum=1000000)
    )
    if removed is not None and kind not in LETHAL_ACTIONS:
        raise ValidationError("--removed only belongs to trapping/shooting")
    with store.write(args.actor):
        try:
            cur = store.conn.execute(
                "INSERT INTO wildlife_actions (code, block_id, kind,"
                " species, done_on, permit_ref, animals_removed,"
                " cost_cents, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    int(block["id"]),
                    kind,
                    species,
                    done_on.isoformat(),
                    permit_ref,
                    removed,
                    cost,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"wildlife action {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "action",
            "wildlife_actions",
            int(cur.lastrowid or 0),
            code=code,
            block=block["code"],
            kind=kind,
            permit_ref=permit_ref,
        )
    row = store.one(
        "SELECT a.*, b.code AS block_code FROM wildlife_actions a"
        " JOIN blocks b ON b.id = a.block_id WHERE a.code = ? COLLATE NOCASE",
        (code,),
    )
    data = row_dict(row) or {}
    cost_cents = data.pop("cost_cents")
    data["cost"] = None if cost_cents is None else format_money(int(cost_cents))
    return {"action": data}


def list_actions(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT a.*, b.code AS block_code FROM wildlife_actions a"
        " JOIN blocks b ON b.id = a.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.block:
        sql += " AND a.block_id = ?"
        params.append(int(get_block(store, args.block)["id"]))
    if args.kind:
        sql += " AND a.kind = ?"
        params.append(require_choice(args.kind, "kind", ACTION_KINDS))
    rows = store.all(sql + " ORDER BY a.done_on DESC, a.id DESC", tuple(params))
    actions = []
    for row in rows:
        data = row_dict(row) or {}
        cost_cents = data.pop("cost_cents")
        data["cost"] = None if cost_cents is None else format_money(int(cost_cents))
        actions.append(data)
    return {"actions": actions}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(
        _observation_sql() + " WHERE o.status = 'recorded'"
        " ORDER BY o.observed_on DESC, o.id DESC"
    )
    views = [observation_view(store, row) for row in rows]
    alerts = [v for v in views if float(v["incidence_pct"]) >= ALERT_INCIDENCE_PCT]
    species_totals: list[dict[str, Any]] = []
    for species in SPECIES:
        own = [v for v in views if v["species"] == species]
        if not own:
            continue
        covered = [v for v in own if v["covered"]]
        uncovered = [v for v in own if not v["covered"]]

        def avg(group: list[dict[str, Any]]) -> float | None:
            if not group:
                return None
            return round(sum(float(v["incidence_pct"]) for v in group) / len(group), 2)

        loss_kg = sum(
            float(v["estimated_loss_kg"])
            for v in own
            if v["estimated_loss_kg"] is not None
        )
        species_totals.append(
            {
                "species": species,
                "observations": len(own),
                "animals_seen": sum(int(v["animal_count"]) for v in own),
                "worst_incidence_pct": max(float(v["incidence_pct"]) for v in own),
                "average_incidence_pct": avg(own),
                "estimated_loss_kg": round(loss_kg, 1) if loss_kg else None,
                "covered_observations": len(covered),
                "covered_average_incidence_pct": avg(covered),
                "uncovered_observations": len(uncovered),
                "uncovered_average_incidence_pct": avg(uncovered),
            }
        )
    latest_by_block: dict[str, dict[str, Any]] = {}
    for view in views:  # newest first
        latest_by_block.setdefault(str(view["block_code"]), view)
    unprotected = []
    for block_code, view in sorted(latest_by_block.items()):
        if float(view["incidence_pct"]) < ALERT_INCIDENCE_PCT:
            continue
        cover_now = _covering_deterrents(store, int(view["block_id"]), as_of)
        if not cover_now:
            unprotected.append(
                {
                    "block": block_code,
                    "species": view["species"],
                    "incidence_pct": view["incidence_pct"],
                    "severity": view["severity"],
                    "observed_on": view["observed_on"],
                }
            )
    deterrents = store.all(
        "SELECT * FROM wildlife_deterrents WHERE status = 'active' ORDER BY code"
    )
    due = [
        deterrent_view(store, row, as_of)
        for row in deterrents
        if deterrent_view(store, row, as_of)["service_overdue"]
    ]
    return {
        "as_of": as_of.isoformat(),
        "observations": len(views),
        "alerts": alerts,
        "species": species_totals,
        "unprotected_high_damage_blocks": unprotected,
        "deterrents_overdue_for_service": due,
        "deterrents_deployed": sum(
            1
            for row in deterrents
            if deterrent_view(store, row, as_of)["deployed_on_block"]
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    wildlife = sub.add_parser(
        "wildlife", help="vertebrate pest monitoring and deterrents"
    ).add_subparsers(dest="wildlife_command", required=True)
    deterrent = wildlife.add_parser(
        "deterrent", help="deterrent assets"
    ).add_subparsers(dest="deterrent_command", required=True)
    p = deterrent.add_parser("add", help="register a deterrent")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=DETERRENT_KINDS)
    p.add_argument("--name")
    p.add_argument("--cost", help="USD")
    p.add_argument("--service-interval-days", type=int)
    p.add_argument("--on", help="installed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_deterrent)
    p = deterrent.add_parser("list", help="list deterrents")
    p.add_argument("--kind", choices=DETERRENT_KINDS)
    p.add_argument("--include-retired", action="store_true")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_deterrents)
    p = deterrent.add_parser("show", help="show one deterrent")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_deterrent)
    p = deterrent.add_parser("service", help="record a service")
    p.add_argument("code")
    p.add_argument("--on", help="serviced YYYY-MM-DD")
    p.set_defaults(handler=service_deterrent)
    p = deterrent.add_parser("retire", help="retire a deterrent")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=retire_deterrent)
    p = wildlife.add_parser("deploy", help="deploy a deterrent on a block")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--on", help="deployed from YYYY-MM-DD")
    p.add_argument("--to", help="deployed until YYYY-MM-DD (omit if open)")
    p.add_argument("--notes")
    p.set_defaults(handler=deploy_deterrent)
    p = wildlife.add_parser("undeploy", help="end a live deployment")
    p.add_argument("code")
    p.add_argument("--on", help="ended YYYY-MM-DD")
    p.set_defaults(handler=end_deployment)
    observe = wildlife.add_parser(
        "observe", help="damage transect observations"
    ).add_subparsers(dest="observe_command", required=True)
    p = observe.add_parser("add", help="record a transect observation")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--species", required=True, choices=SPECIES)
    p.add_argument("--count", type=int, required=True, help="animals seen")
    p.add_argument("--sampled", type=int, required=True, help="clusters sampled")
    p.add_argument("--damaged", type=int, required=True, help="clusters damaged")
    p.add_argument("--expected-yield-kg")
    p.add_argument("--grape-price-per-kg", help="USD")
    p.add_argument("--observer")
    p.add_argument("--on", help="observed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_observation)
    p = observe.add_parser("void", help="void a mistaken observation")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=void_observation)
    p = observe.add_parser("list", help="list observations")
    p.add_argument("--block")
    p.add_argument("--species", choices=SPECIES)
    p.add_argument(
        "--min-severity",
        choices=("none", "low", "moderate", "high", "severe"),
    )
    p.add_argument("--include-void", action="store_true")
    p.set_defaults(handler=list_observations)
    p = observe.add_parser("show", help="show one observation")
    p.add_argument("code")
    p.set_defaults(handler=show_observation)
    action = wildlife.add_parser("action", help="control actions").add_subparsers(
        dest="action_command", required=True
    )
    p = action.add_parser("add", help="record a control action")
    p.add_argument("code")
    p.add_argument("--block", required=True)
    p.add_argument("--kind", required=True, choices=ACTION_KINDS)
    p.add_argument("--species", choices=SPECIES)
    p.add_argument("--permit-ref", help="required for trapping/shooting")
    p.add_argument("--removed", type=int)
    p.add_argument("--cost", help="USD")
    p.add_argument("--on", help="done YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_action)
    p = action.add_parser("list", help="list control actions")
    p.add_argument("--block")
    p.add_argument("--kind", choices=ACTION_KINDS)
    p.set_defaults(handler=list_actions)
    p = wildlife.add_parser(
        "report", help="alerts, species totals, cover effectiveness"
    )
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
