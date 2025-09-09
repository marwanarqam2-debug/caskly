"""Closures: cork and screwcap lots judged before they touch wine.

A bad cork lot does not announce itself until the bottle is
opened a year later, so closure lots are quarantined on arrival
and released only by evidence:

* Acceptance sampling follows the lot size: the sample drawn and
  the accept/reject numbers for critical, major and minor defects
  come from a fixed plan table (in the spirit of ISO 2859 single
  sampling), not from whoever is on shift. A lot too small to
  sample is inspected whole.
* The defect classes mean different things: critical defects
  (cracked, mouldy, contaminated) fail a lot on the second one;
  major defects (chipped, misshapen, wrong dimensions) and minor
  ones (cosmetic) each carry their own allowance.
* Natural cork also answers for chemistry: releasable TCA from
  the soak test against a parts-per-trillion ceiling, moisture
  inside its band (dry corks crumble, wet corks mould), and
  dimensions against the bore they must seal. Screwcap liners
  answer for torque and liner integrity instead.
* Only an accepted lot may be drawn against a bottling run, the
  draw cannot pass what the lot holds, and a lot that later
  draws a taint complaint can be recalled -- what remains is
  frozen, what was used is counted, and the supplier claim is
  bounded by the lot's value.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import by_code, entity_auditor, insert_row, int_field, on_date
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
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
    require_text,
)

STATUSES = (
    "quarantined",
    "accepted",
    "rejected",
    "depleted",
    "recalled",
    "closed",
)
# kind -> (needs TCA soak, moisture band % x10 or None,
#          torque band cN.m or None)
KINDS: dict[str, tuple[bool, tuple[int, int] | None, tuple[int, int] | None]] = {
    "natural-cork": (True, (40, 80), None),
    "technical-cork": (True, (40, 80), None),
    "synthetic": (False, None, None),
    "screwcap": (False, None, (80, 160)),
    "glass-stopper": (False, None, None),
    "crown-cap": (False, None, None),
}
# lot-size ceiling -> (sample, critical Ac, major Ac, minor Ac);
# reject number is Ac + 1 in every class.
SAMPLING_PLAN: tuple[tuple[int, int, int, int, int], ...] = (
    (500, 50, 0, 1, 3),
    (3_200, 80, 0, 2, 5),
    (10_000, 125, 1, 3, 7),
    (35_000, 200, 1, 5, 10),
    (150_000, 315, 2, 7, 14),
    (10**9, 500, 3, 10, 21),
)
TCA_CEILING_PPT_X10 = 15  # 1.5 ppt releasable TCA
CLAIM_WINDOW_DAYS = 180

_audit = entity_auditor("closures")
_fmt = format_scaled


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def _status(row: sqlite3.Row, allowed: tuple[str, ...], what: str) -> None:
    if row["status"] not in allowed:
        raise TransitionError(f"closure lot {row['code']} is {row['status']}; {what}")


def get_lot(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "closure_lots", ref, "closure lot")


def sampling_plan(quantity: int) -> tuple[int, int, int, int]:
    """(sample size, critical Ac, major Ac, minor Ac) for a lot."""
    for ceiling, sample, critical, major, minor in SAMPLING_PLAN:
        if quantity <= ceiling:
            return min(sample, quantity), critical, major, minor
    raise AssertionError("unreachable: plan table is open-ended")


def _inspections(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM closure_inspections WHERE lot_id = ? ORDER BY id",
        (lot_id,),
    )


def _draws(store: Store, lot_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM closure_draws WHERE lot_id = ? ORDER BY drawn_on, id",
        (lot_id,),
    )


def lot_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    inspections = _inspections(store, int(row["id"]))
    draws = _draws(store, int(row["id"]))
    data = row_dict(row) or {}
    for field in list(data):
        if field.endswith("_cents"):
            value = data.pop(field)
            data[field[: -len("_cents")]] = (
                None if value is None else format_money(int(value))
            )
    sample, critical_ac, major_ac, minor_ac = sampling_plan(int(row["quantity"]))
    data["sampling_plan"] = {
        "sample_size": sample,
        "critical_accept": critical_ac,
        "major_accept": major_ac,
        "minor_accept": minor_ac,
    }
    data["remaining"] = int(row["quantity"]) - int(row["used"])
    data["used_pct"] = percent(int(row["used"]), int(row["quantity"]))
    data["inspections"] = [
        {
            "inspected_on": item["inspected_on"],
            "sampled": item["sampled"],
            "critical": item["critical_defects"],
            "major": item["major_defects"],
            "minor": item["minor_defects"],
            "tca_ppt": (
                None
                if item["tca_ppt_x10"] is None
                else _fmt(int(item["tca_ppt_x10"]), 10)
            ),
            "moisture_pct": (
                None
                if item["moisture_pct_x10"] is None
                else _fmt(int(item["moisture_pct_x10"]), 10)
            ),
            "torque_cnm": item["torque_cnm"],
            "verdict": item["verdict"],
            "failures": item["failures"],
        }
        for item in inspections
    ]
    data["draws"] = len(draws)
    flags: list[str] = []
    if row["status"] == "quarantined":
        age = (today - parse_date(str(row["received_on"]))).days
        if age > 30:
            flags.append("quarantine-stale")
    if row["status"] == "accepted" and data["remaining"] * 10 <= int(row["quantity"]):
        flags.append("running-low")
    if row["status"] == "recalled" and not row["claim_cents"]:
        recalled = parse_date(str(row["recalled_on"]))
        if (today - recalled).days > CLAIM_WINDOW_DAYS:
            flags.append("claim-window-closed")
    data["flags"] = flags
    return data


def _save(
    store: Store,
    args: argparse.Namespace,
    row: sqlite3.Row,
    action: str,
    as_of: date | None = None,
    audit: dict[str, Any] | None = None,
    **columns: Any,
) -> dict[str, Any]:
    if not all(name.isidentifier() for name in columns):
        raise ValueError(f"unsafe column names {sorted(columns)!r}")
    assignments = ", ".join(f"{name} = ?" for name in columns)
    with store.write(args.actor):
        store.conn.execute(
            f"UPDATE closure_lots SET {assignments} WHERE id = ?",  # noqa: S608
            (*columns.values(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            action,
            "closure_lots",
            int(row["id"]),
            code=row["code"],
            **(audit or {}),
        )
    return {"lot": lot_view(store, get_lot(store, str(row["code"])), as_of)}


def receive(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", tuple(KINDS))
    quantity = int_field(args.quantity, "quantity", minimum=1, maximum=10_000_000)
    unit_cost = parse_money(args.unit_cost, "unit-cost")
    _check(unit_cost > 0, "unit-cost must be positive")
    received = on_date(args)
    with store.write(args.actor):
        try:
            lot_id = insert_row(
                store,
                "closure_lots",
                code=code,
                kind=kind,
                supplier=require_text(args.supplier, "supplier"),
                quantity=quantity,
                unit_cost_cents=unit_cost,
                received_on=received.isoformat(),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"closure lot {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "closures.receive",
            "closure_lots",
            lot_id,
            code=code,
            kind=kind,
            quantity=quantity,
        )
    return {"lot": lot_view(store, get_lot(store, code), received)}


def inspect(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _status(row, ("quarantined",), "inspection releases quarantine")
    inspected = on_date(args)
    _check(
        inspected >= parse_date(str(row["received_on"])),
        "inspection precedes receipt",
    )
    sample, critical_ac, major_ac, minor_ac = sampling_plan(int(row["quantity"]))
    sampled = int_field(args.sampled, "sampled", minimum=1, maximum=10_000_000)
    _check(
        sampled >= sample,
        f"the plan for {row['quantity']} closures samples {sample};"
        f" {sampled} does not judge the lot",
    )
    _check(sampled <= int(row["quantity"]), "sampled more than the lot holds")
    defects = {
        name: int_field(getattr(args, name), name, minimum=0, maximum=sampled)
        for name in ("critical", "major", "minor")
    }
    _check(
        sum(defects.values()) <= sampled,
        "more defects than closures sampled",
    )
    needs_tca, moisture_band, torque_band = KINDS[str(row["kind"])]
    tca = moisture = torque = None
    failures: list[str] = []
    if defects["critical"] > critical_ac:
        failures.append(
            f"critical defects {defects['critical']} past accept {critical_ac}"
        )
    if defects["major"] > major_ac:
        failures.append(f"major defects {defects['major']} past accept {major_ac}")
    if defects["minor"] > minor_ac:
        failures.append(f"minor defects {defects['minor']} past accept {minor_ac}")
    if needs_tca:
        _check(args.tca_ppt is not None, f"{row['kind']} declares --tca-ppt")
        tca = parse_scaled(args.tca_ppt, "tca-ppt", 10, minimum=0, maximum=1000)
        if tca > TCA_CEILING_PPT_X10:
            failures.append(
                f"releasable TCA {_fmt(tca, 10)} ppt past the"
                f" {_fmt(TCA_CEILING_PPT_X10, 10)} ppt ceiling"
            )
    if moisture_band is not None:
        _check(args.moisture_pct is not None, f"{row['kind']} declares --moisture-pct")
        moisture = parse_scaled(
            args.moisture_pct, "moisture-pct", 10, minimum=0, maximum=1000
        )
        if not moisture_band[0] <= moisture <= moisture_band[1]:
            failures.append(
                f"moisture {_fmt(moisture, 10)}% outside"
                f" {_fmt(moisture_band[0], 10)}-{_fmt(moisture_band[1], 10)}%"
            )
    if torque_band is not None:
        _check(args.torque_cnm is not None, f"{row['kind']} declares --torque-cnm")
        torque = int_field(args.torque_cnm, "torque-cnm", minimum=0, maximum=1000)
        if not torque_band[0] <= torque <= torque_band[1]:
            failures.append(
                f"torque {torque} cN.m outside {torque_band[0]}-{torque_band[1]}"
            )
    verdict = "rejected" if failures else "accepted"
    with store.write(args.actor):
        insert_row(
            store,
            "closure_inspections",
            lot_id=int(row["id"]),
            inspected_on=inspected.isoformat(),
            sampled=sampled,
            critical_defects=defects["critical"],
            major_defects=defects["major"],
            minor_defects=defects["minor"],
            tca_ppt_x10=tca,
            moisture_pct_x10=moisture,
            torque_cnm=torque,
            verdict=verdict,
            failures="; ".join(failures),
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        store.conn.execute(
            "UPDATE closure_lots SET status = ?, decided_on = ? WHERE id = ?",
            (verdict, inspected.isoformat(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            f"closures.{verdict}",
            "closure_lots",
            int(row["id"]),
            code=row["code"],
            sampled=sampled,
            failures=failures,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), inspected)}


def draw(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _status(row, ("accepted",), "only an accepted lot feeds a bottling run")
    count = int_field(args.count, "count", minimum=1, maximum=10_000_000)
    remaining = int(row["quantity"]) - int(row["used"])
    _check(
        count <= remaining,
        f"drawing {count} from {remaining} remaining closures",
    )
    drawn = on_date(args)
    _check(
        drawn >= parse_date(str(row["decided_on"])),
        "the draw precedes acceptance",
    )
    used = int(row["used"]) + count
    status = "depleted" if used == int(row["quantity"]) else "accepted"
    with store.write(args.actor):
        insert_row(
            store,
            "closure_draws",
            lot_id=int(row["id"]),
            drawn_on=drawn.isoformat(),
            count=count,
            bottling_ref=require_text(args.bottling_ref, "bottling-ref"),
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        store.conn.execute(
            "UPDATE closure_lots SET used = ?, status = ? WHERE id = ?",
            (used, status, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "closures.draw",
            "closure_lots",
            int(row["id"]),
            code=row["code"],
            count=count,
            remaining=int(row["quantity"]) - used,
        )
    return {"lot": lot_view(store, get_lot(store, args.code), drawn)}


def recall(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _status(
        row,
        ("accepted", "depleted"),
        "recall follows acceptance; a rejected lot never shipped",
    )
    recalled = on_date(args)
    _check(
        recalled >= parse_date(str(row["received_on"])),
        "recall precedes receipt",
    )
    return _save(
        store,
        args,
        row,
        "closures.recall",
        recalled,
        audit={"used": int(row["used"])},
        status="recalled",
        recalled_on=recalled.isoformat(),
        decision_reason=require_text(args.reason, "reason"),
    )


def claim(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _status(row, ("recalled", "rejected"), "a claim follows rejection or recall")
    _check(not row["claim_cents"], "a claim already stands on this lot")
    claimed = on_date(args)
    since = parse_date(str(row["recalled_on"] or row["decided_on"]))
    _check(claimed >= since, "the claim precedes the verdict")
    _check(
        (claimed - since).days <= CLAIM_WINDOW_DAYS,
        f"claimed {(claimed - since).days} days after the verdict;"
        f" suppliers allow {CLAIM_WINDOW_DAYS}",
    )
    amount = parse_money(args.amount, "amount")
    _check(amount > 0, "amount must be positive")
    lot_value = int(row["quantity"]) * int(row["unit_cost_cents"])
    _check(
        amount <= lot_value,
        f"claim {format_money(amount)} is past the lot value"
        f" {format_money(lot_value)}",
    )
    return _save(
        store,
        args,
        row,
        "closures.claim",
        claimed,
        audit={"amount": format_money(amount)},
        claim_cents=amount,
        claimed_on=claimed.isoformat(),
    )


def settle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_lot(store, args.code)
    _check(bool(row["claim_cents"]), "settlement follows a claim")
    _status(row, ("recalled", "rejected"), "settlement closes a claimed lot")
    settled = on_date(args)
    _check(
        settled >= parse_date(str(row["claimed_on"])),
        "settlement precedes the claim",
    )
    amount = parse_money(args.amount, "amount")
    _check(amount >= 0, "amount cannot be negative")
    _check(
        amount <= int(row["claim_cents"]),
        f"settlement {format_money(amount)} is past the claim"
        f" {format_money(int(row['claim_cents']))}",
    )
    return _save(
        store,
        args,
        row,
        "closures.settle",
        settled,
        audit={"amount": format_money(amount)},
        status="closed",
        settled_cents=amount,
        settled_on=settled.isoformat(),
    )


def list_lots(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM closure_lots WHERE 1 = 1"
    params: list[Any] = []
    for value, column, choices in (
        (args.status, "status", STATUSES),
        (args.kind, "kind", tuple(KINDS)),
        (args.supplier, "supplier", ()),
    ):
        if value:
            sql += f" AND {column} = ?"
            params.append(require_choice(value, column, choices) if choices else value)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY received_on, id", tuple(params))
    return {"lots": [lot_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "kinds": {
            name: {
                "tca_soak": needs_tca,
                "moisture_band_pct": (
                    None
                    if moisture is None
                    else [_fmt(moisture[0], 10), _fmt(moisture[1], 10)]
                ),
                "torque_band_cnm": None if torque is None else list(torque),
            }
            for name, (needs_tca, moisture, torque) in KINDS.items()
        },
        "sampling_plan": [
            {
                "lot_up_to": ceiling if ceiling < 10**9 else None,
                "sample": sample,
                "critical_accept": critical,
                "major_accept": major,
                "minor_accept": minor,
            }
            for ceiling, sample, critical, major, minor in SAMPLING_PLAN
        ],
        "tca_ceiling_ppt": _fmt(TCA_CEILING_PPT_X10, 10),
        "claim_window_days": CLAIM_WINDOW_DAYS,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all("SELECT * FROM closure_lots ORDER BY received_on, id")
    views = [lot_view(store, row, as_of) for row in rows]
    return {
        "as_of": as_of.isoformat(),
        "lots": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in STATUSES},
        "closures_on_hand": sum(
            v["remaining"] for v in views if v["status"] == "accepted"
        ),
        "closures_used": sum(int(r["used"]) for r in rows),
        "claimed": format_money(sum(int(r["claim_cents"] or 0) for r in rows)),
        "settled": format_money(sum(int(r["settled_cents"] or 0) for r in rows)),
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "closures", help="closures: sampling plans, TCA soak, draws, recalls"
    ).add_subparsers(dest="closures_command", required=True)
    p = top.add_parser("receive", help="receive a lot into quarantine")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=tuple(KINDS))
    p.add_argument("--supplier", required=True)
    p.add_argument("--quantity", required=True)
    p.add_argument("--unit-cost", required=True)
    p.add_argument("--on", help="received YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=receive)
    p = top.add_parser("inspect", help="judge the lot against its plan")
    p.add_argument("code")
    p.add_argument("--sampled", required=True)
    p.add_argument("--critical", required=True)
    p.add_argument("--major", required=True)
    p.add_argument("--minor", required=True)
    p.add_argument("--tca-ppt", help="releasable TCA, cork kinds")
    p.add_argument("--moisture-pct", help="cork moisture")
    p.add_argument("--torque-cnm", help="screwcap application torque")
    p.add_argument("--on", help="inspected YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=inspect)
    p = top.add_parser("draw", help="draw closures for a bottling run")
    p.add_argument("code")
    p.add_argument("--count", required=True)
    p.add_argument("--bottling-ref", required=True)
    p.add_argument("--on", help="drawn YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=draw)
    p = top.add_parser("recall", help="freeze a lot after a taint complaint")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on", help="recalled YYYY-MM-DD")
    p.set_defaults(handler=recall)
    p = top.add_parser("claim", help="claim against the supplier")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--on", help="claimed YYYY-MM-DD")
    p.set_defaults(handler=claim)
    p = top.add_parser("settle", help="record the supplier settlement")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--on", help="settled YYYY-MM-DD")
    p.set_defaults(handler=settle)
    p = top.add_parser("list", help="list closure lots")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--kind", choices=tuple(KINDS))
    p.add_argument("--supplier")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_lots)
    p = top.add_parser("kinds", help="kinds, plans and ceilings")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="closures across lots")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
