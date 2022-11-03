"""Crop insurance: policies over vineyard blocks and loss claims.

A policy insures named blocks against one peril (or several, as
``multi_peril``) for a fixed term. Each covered block carries its
own insured value, and the sum of those values may not exceed the
policy's aggregate limit, so the limit is a real ceiling rather
than decoration. A policy is drafted, covered block by block, then
activated; activation refuses double insurance -- another active
policy covering the same block against the same peril over
overlapping dates.

Claims follow the money honestly:

* The incident must fall inside the policy term, on a covered
  block, for a covered peril, and be filed within ninety days of
  the term ending; the claimed loss may not exceed the block's
  insured value.
* Assessment fixes the loss at no more than was claimed.
  Approval applies the deductible first, then caps the payout at
  the block's insured value and at what remains of the aggregate
  limit after earlier approved claims.
* Payment is in tranches capped at the approved payout; a claim
  below the deductible cannot be approved at all and must be
  denied instead, so the ledger never shows a zero payout.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import get_block
from caskly.errors import (
    ConflictError,
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store
from caskly.values import (
    format_money,
    now_iso,
    optional_text,
    parse_date,
    parse_money,
    percent,
    require_choice,
    require_code,
    require_text,
)

PERILS = ("hail", "frost", "fire", "flood", "drought", "disease", "multi_peril")
POLICY_STATUSES = ("draft", "active", "cancelled", "expired")
CLAIM_STATUSES = (
    "filed",
    "assessed",
    "approved",
    "partially_paid",
    "paid",
    "denied",
    "withdrawn",
)
OPEN_CLAIM_STATUSES = ("filed", "assessed", "approved")
FILING_GRACE_DAYS = 90
METHODS = ("bank", "cheque", "other")


def get_policy(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM insurance_policies WHERE code = ? COLLATE NOCASE", (ref,)
    )
    if row is None:
        raise NotFoundError(f"insurance policy {ref!r} not found")
    return row


def get_claim(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT c.*, p.code AS policy_code, b.code AS block_code"
        " FROM insurance_claims c"
        " JOIN insurance_policies p ON p.id = c.policy_id"
        " JOIN blocks b ON b.id = c.block_id"
        " WHERE c.code = ? COLLATE NOCASE",
        (ref,),
    )
    if row is None:
        raise NotFoundError(f"insurance claim {ref!r} not found")
    return row


def _covered_blocks(store: Store, policy_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT pb.*, b.code AS block_code, b.name AS block_name,"
        " b.status AS block_status FROM policy_blocks pb"
        " JOIN blocks b ON b.id = pb.block_id"
        " WHERE pb.policy_id = ? ORDER BY b.code",
        (policy_id,),
    )


def _paid_cents(store: Store, claim_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM claim_payments"
            " WHERE claim_id = ?",
            (claim_id,),
        )
    )


def _committed_cents(store: Store, policy_id: int, exclude_claim: int = -1) -> int:
    """Payouts already approved against the aggregate limit."""
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(payout_cents), 0) FROM insurance_claims"
            " WHERE policy_id = ? AND id != ?"
            " AND status IN ('approved', 'paid')",
            (policy_id, exclude_claim),
        )
    )


def _claim_status(store: Store, row: sqlite3.Row) -> str:
    if row["status"] == "approved":
        paid = _paid_cents(store, int(row["id"]))
        if 0 < paid < int(row["payout_cents"] or 0):
            return "partially_paid"
    return str(row["status"])


def policy_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    blocks = _covered_blocks(store, int(row["id"]))
    insured_total = sum(int(b["insured_value_cents"]) for b in blocks)
    committed = _committed_cents(store, int(row["id"]))
    claims = store.all(
        "SELECT status, COUNT(*) AS n FROM insurance_claims"
        " WHERE policy_id = ? GROUP BY status",
        (row["id"],),
    )
    return {
        "code": row["code"],
        "insurer": row["insurer"],
        "peril": row["peril"],
        "status": row["status"],
        "starts_on": row["starts_on"],
        "ends_on": row["ends_on"],
        "premium": format_money(int(row["premium_cents"])),
        "premium_cents": int(row["premium_cents"]),
        "deductible": format_money(int(row["deductible_cents"])),
        "deductible_cents": int(row["deductible_cents"]),
        "aggregate_limit": format_money(int(row["aggregate_limit_cents"])),
        "aggregate_limit_cents": int(row["aggregate_limit_cents"]),
        "insured_total": format_money(insured_total),
        "insured_total_cents": insured_total,
        "committed_payouts": format_money(committed),
        "committed_payouts_cents": committed,
        "remaining_limit": format_money(int(row["aggregate_limit_cents"]) - committed),
        "remaining_limit_cents": int(row["aggregate_limit_cents"]) - committed,
        "cancel_reason": row["cancel_reason"],
        "notes": row["notes"],
        "blocks": [
            {
                "block": b["block_code"],
                "block_name": b["block_name"],
                "block_status": b["block_status"],
                "insured_value": format_money(int(b["insured_value_cents"])),
                "insured_value_cents": int(b["insured_value_cents"]),
            }
            for b in blocks
        ],
        "claims_by_status": {str(c["status"]): int(c["n"]) for c in claims},
    }


def claim_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    paid = _paid_cents(store, int(row["id"]))
    payout = row["payout_cents"]
    payments = store.all(
        "SELECT * FROM claim_payments WHERE claim_id = ? ORDER BY id",
        (row["id"],),
    )
    return {
        "code": row["code"],
        "policy": row["policy_code"],
        "block": row["block_code"],
        "peril": row["peril"],
        "status": _claim_status(store, row),
        "incident_on": row["incident_on"],
        "filed_on": row["filed_on"],
        "description": row["description"],
        "claimed_loss": format_money(int(row["claimed_loss_cents"])),
        "claimed_loss_cents": int(row["claimed_loss_cents"]),
        "assessed_loss": (
            format_money(int(row["assessed_loss_cents"]))
            if row["assessed_loss_cents"] is not None
            else None
        ),
        "assessed_loss_cents": row["assessed_loss_cents"],
        "assessor": row["assessor"],
        "payout": format_money(int(payout)) if payout is not None else None,
        "payout_cents": payout,
        "paid": format_money(paid),
        "paid_cents": paid,
        "outstanding_cents": (int(payout) - paid) if payout is not None else None,
        "denial_reason": row["denial_reason"],
        "notes": row["notes"],
        "payments": [
            {
                "amount": format_money(int(p["amount_cents"])),
                "amount_cents": int(p["amount_cents"]),
                "method": p["method"],
                "reference": p["reference"],
                "paid_on": p["paid_on"],
                "actor": p["actor"],
            }
            for p in payments
        ],
    }


def _audit(
    store: Store, actor: str, action: str, entity: str, row: sqlite3.Row, **d: Any
) -> None:
    store.audit(actor, f"insurance.{action}", entity, int(row["id"]), d)


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def policy_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    insurer = require_text(args.insurer, "insurer")
    peril = require_choice(args.peril, "peril", PERILS)
    starts = parse_date(args.starts, "starts")
    ends = parse_date(args.ends, "ends")
    if ends <= starts:
        raise ValidationError("--ends must be after --starts")
    premium = parse_money(args.premium, "premium")
    if premium <= 0:
        raise ValidationError("premium must be positive")
    deductible = parse_money(args.deductible, "deductible")
    if deductible < 0:
        raise ValidationError("deductible must not be negative")
    limit = parse_money(args.limit, "limit")
    if limit <= 0:
        raise ValidationError("limit must be positive")
    if deductible >= limit:
        raise ValidationError("deductible must be below the aggregate limit")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO insurance_policies (code, insurer, peril,"
                " starts_on, ends_on, premium_cents, deductible_cents,"
                " aggregate_limit_cents, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    insurer,
                    peril,
                    starts.isoformat(),
                    ends.isoformat(),
                    premium,
                    deductible,
                    limit,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"insurance policy {code!r} already exists"
            ) from exc
        policy = get_policy(store, code)
        _audit(
            store,
            args.actor,
            "policy_add",
            "insurance_policies",
            policy,
            code=code,
            peril=peril,
        )
    return {"policy": policy_view(store, get_policy(store, code))}


def policy_cover(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    value = parse_money(args.insured_value, "insured-value")
    if value <= 0:
        raise ValidationError("insured-value must be positive")
    with store.write(args.actor):
        policy = get_policy(store, args.policy)
        if policy["status"] != "draft":
            raise TransitionError(
                f"policy {policy['code']} is {policy['status']};"
                " blocks can only be covered while it is a draft"
            )
        block = get_block(store, args.block)
        if block["status"] == "retired":
            raise TransitionError(
                f"block {block['code']} is retired and cannot be insured"
            )
        existing = _covered_blocks(store, int(policy["id"]))
        insured_total = sum(int(b["insured_value_cents"]) for b in existing)
        if insured_total + value > int(policy["aggregate_limit_cents"]):
            raise InsufficientError(
                f"covering {block['code']} for {format_money(value)} would"
                f" take insured values to"
                f" {format_money(insured_total + value)}, above the"
                f" aggregate limit"
                f" {format_money(int(policy['aggregate_limit_cents']))}"
            )
        try:
            store.conn.execute(
                "INSERT INTO policy_blocks (policy_id, block_id,"
                " insured_value_cents, created_at) VALUES (?, ?, ?, ?)",
                (policy["id"], block["id"], value, now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc,
                f"block {block['code']} is already covered by"
                f" policy {policy['code']}",
            ) from exc
        _audit(
            store,
            args.actor,
            "cover",
            "insurance_policies",
            policy,
            block=block["code"],
            insured_value_cents=value,
        )
    return {"policy": policy_view(store, get_policy(store, args.policy))}


def policy_activate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        policy = get_policy(store, args.code)
        if policy["status"] != "draft":
            raise TransitionError(
                f"policy {policy['code']} is {policy['status']};"
                " only a draft can be activated"
            )
        blocks = _covered_blocks(store, int(policy["id"]))
        if not blocks:
            raise TransitionError(
                f"policy {policy['code']} covers no blocks;"
                " cover at least one before activating"
            )
        for covered in blocks:
            clash = store.one(
                "SELECT p.code FROM insurance_policies p"
                " JOIN policy_blocks pb ON pb.policy_id = p.id"
                " WHERE p.id != ? AND p.status = 'active'"
                " AND pb.block_id = ?"
                " AND (p.peril = ? OR p.peril = 'multi_peril'"
                "      OR ? = 'multi_peril')"
                " AND p.starts_on <= ? AND p.ends_on >= ?",
                (
                    policy["id"],
                    covered["block_id"],
                    policy["peril"],
                    policy["peril"],
                    policy["ends_on"],
                    policy["starts_on"],
                ),
            )
            if clash is not None:
                raise ConflictError(
                    f"block {covered['block_code']} is already insured"
                    f" against {policy['peril']} by active policy"
                    f" {clash['code']} over overlapping dates"
                )
        store.conn.execute(
            "UPDATE insurance_policies SET status = 'active' WHERE id = ?",
            (policy["id"],),
        )
        _audit(
            store,
            args.actor,
            "activate",
            "insurance_policies",
            policy,
            code=policy["code"],
        )
    return {"policy": policy_view(store, get_policy(store, args.code))}


def _open_claims(store: Store, policy_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COUNT(*) FROM insurance_claims WHERE policy_id = ?"
            " AND status IN ('filed', 'assessed', 'approved')",
            (policy_id,),
        )
    )


def policy_cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        policy = get_policy(store, args.code)
        if policy["status"] in ("cancelled", "expired"):
            raise TransitionError(
                f"policy {policy['code']} is already {policy['status']}"
            )
        open_claims = _open_claims(store, int(policy["id"]))
        if open_claims:
            raise TransitionError(
                f"policy {policy['code']} has {open_claims} open claim(s);"
                " settle or withdraw them before cancelling"
            )
        store.conn.execute(
            "UPDATE insurance_policies SET status = 'cancelled',"
            " cancel_reason = ? WHERE id = ?",
            (reason, policy["id"]),
        )
        _audit(store, args.actor, "cancel", "insurance_policies", policy, reason=reason)
    return {"policy": policy_view(store, get_policy(store, args.code))}


def policy_expire_sweep(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    expired: list[str] = []
    skipped: list[dict[str, Any]] = []
    with store.write(args.actor):
        rows = store.all(
            "SELECT * FROM insurance_policies WHERE status = 'active'"
            " AND ends_on < ? ORDER BY ends_on, code",
            (as_of.isoformat(),),
        )
        for policy in rows:
            open_claims = _open_claims(store, int(policy["id"]))
            if open_claims:
                skipped.append({"code": policy["code"], "open_claims": open_claims})
                continue
            store.conn.execute(
                "UPDATE insurance_policies SET status = 'expired'" " WHERE id = ?",
                (policy["id"],),
            )
            _audit(
                store,
                args.actor,
                "expire",
                "insurance_policies",
                policy,
                code=policy["code"],
            )
            expired.append(str(policy["code"]))
    return {"as_of": as_of.isoformat(), "expired": expired, "skipped": skipped}


def policy_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"policy": policy_view(store, get_policy(store, args.code))}


def policy_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM insurance_policies WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", POLICY_STATUSES))
    if args.peril:
        sql += " AND peril = ?"
        params.append(require_choice(args.peril, "peril", PERILS))
    rows = store.all(sql + " ORDER BY starts_on, code", tuple(params))
    views = []
    for row in rows:
        view = policy_view(store, row)
        views.append(
            {
                key: view[key]
                for key in (
                    "code",
                    "insurer",
                    "peril",
                    "status",
                    "starts_on",
                    "ends_on",
                    "premium",
                    "aggregate_limit",
                    "remaining_limit",
                    "remaining_limit_cents",
                )
            }
        )
    return {"policies": views, "count": len(views)}


def claim_file(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    peril = require_choice(args.peril, "peril", PERILS[:-1])
    incident = parse_date(args.incident_on, "incident-on")
    filed = _on(args)
    claimed = parse_money(args.claimed_loss, "claimed-loss")
    if claimed <= 0:
        raise ValidationError("claimed-loss must be positive")
    description = require_text(args.description, "description", max_len=1000)
    with store.write(args.actor):
        policy = get_policy(store, args.policy)
        if policy["status"] in ("draft", "cancelled"):
            raise TransitionError(
                f"policy {policy['code']} is {policy['status']};"
                " claims need an active or expired policy"
            )
        if policy["peril"] != "multi_peril" and policy["peril"] != peril:
            raise ValidationError(
                f"policy {policy['code']} covers {policy['peril']}," f" not {peril}"
            )
        starts = date.fromisoformat(policy["starts_on"])
        ends = date.fromisoformat(policy["ends_on"])
        if not starts <= incident <= ends:
            raise ValidationError(
                f"incident {incident.isoformat()} is outside the policy"
                f" term {policy['starts_on']} to {policy['ends_on']}"
            )
        if filed < incident:
            raise ValidationError("filing date is before the incident")
        if filed > ends + timedelta(days=FILING_GRACE_DAYS):
            raise TransitionError(
                f"claims must be filed within {FILING_GRACE_DAYS} days"
                f" of the term ending {policy['ends_on']}"
            )
        block = get_block(store, args.block)
        covered = store.one(
            "SELECT * FROM policy_blocks WHERE policy_id = ? AND block_id = ?",
            (policy["id"], block["id"]),
        )
        if covered is None:
            raise ValidationError(
                f"block {block['code']} is not covered by" f" policy {policy['code']}"
            )
        if claimed > int(covered["insured_value_cents"]):
            raise ValidationError(
                f"claimed loss {format_money(claimed)} exceeds the"
                f" insured value of {block['code']}"
                f" ({format_money(int(covered['insured_value_cents']))})"
            )
        duplicate = store.one(
            "SELECT code FROM insurance_claims WHERE policy_id = ?"
            " AND block_id = ? AND incident_on = ?"
            " AND status NOT IN ('denied', 'withdrawn')",
            (policy["id"], block["id"], incident.isoformat()),
        )
        if duplicate is not None:
            raise ConflictError(
                f"claim {duplicate['code']} already covers block"
                f" {block['code']} for the {incident.isoformat()} incident"
            )
        try:
            store.conn.execute(
                "INSERT INTO insurance_claims (code, policy_id, block_id,"
                " peril, incident_on, filed_on, description,"
                " claimed_loss_cents, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    policy["id"],
                    block["id"],
                    peril,
                    incident.isoformat(),
                    filed.isoformat(),
                    description,
                    claimed,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"insurance claim {code!r} already exists"
            ) from exc
        claim = get_claim(store, code)
        _audit(
            store,
            args.actor,
            "claim_file",
            "insurance_claims",
            claim,
            code=code,
            policy=policy["code"],
            block=block["code"],
        )
    return {"claim": claim_view(store, get_claim(store, code))}


def claim_assess(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    assessed = parse_money(args.assessed_loss, "assessed-loss")
    if assessed < 0:
        raise ValidationError("assessed-loss must not be negative")
    assessor = require_text(args.assessor, "assessor")
    with store.write(args.actor):
        claim = get_claim(store, args.code)
        if claim["status"] != "filed":
            raise TransitionError(
                f"claim {claim['code']} is {_claim_status(store, claim)};"
                " only a filed claim can be assessed"
            )
        if assessed > int(claim["claimed_loss_cents"]):
            raise ValidationError(
                f"assessed loss {format_money(assessed)} exceeds the"
                f" claimed {format_money(int(claim['claimed_loss_cents']))}"
            )
        store.conn.execute(
            "UPDATE insurance_claims SET status = 'assessed',"
            " assessed_loss_cents = ?, assessor = ? WHERE id = ?",
            (assessed, assessor, claim["id"]),
        )
        _audit(
            store,
            args.actor,
            "claim_assess",
            "insurance_claims",
            claim,
            assessed_loss_cents=assessed,
            assessor=assessor,
        )
    return {"claim": claim_view(store, get_claim(store, args.code))}


def claim_approve(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        claim = get_claim(store, args.code)
        if claim["status"] != "assessed":
            raise TransitionError(
                f"claim {claim['code']} is {_claim_status(store, claim)};"
                " only an assessed claim can be approved"
            )
        policy = get_policy(store, str(claim["policy_code"]))
        covered = store.one(
            "SELECT * FROM policy_blocks WHERE policy_id = ? AND block_id = ?",
            (policy["id"], claim["block_id"]),
        )
        assessed = int(claim["assessed_loss_cents"] or 0)
        deductible = int(policy["deductible_cents"])
        if assessed <= deductible:
            raise TransitionError(
                f"assessed loss {format_money(assessed)} does not exceed"
                f" the {format_money(deductible)} deductible;"
                " deny the claim instead of approving a zero payout"
            )
        remaining = int(policy["aggregate_limit_cents"]) - _committed_cents(
            store, int(policy["id"]), exclude_claim=int(claim["id"])
        )
        if remaining <= 0:
            raise InsufficientError(
                f"policy {policy['code']} aggregate limit is exhausted"
                " by earlier approved claims"
            )
        insured_cap = int(covered["insured_value_cents"]) if covered is not None else 0
        payout = min(assessed - deductible, insured_cap, remaining)
        store.conn.execute(
            "UPDATE insurance_claims SET status = 'approved',"
            " payout_cents = ? WHERE id = ?",
            (payout, claim["id"]),
        )
        _audit(
            store,
            args.actor,
            "claim_approve",
            "insurance_claims",
            claim,
            payout_cents=payout,
            deductible_cents=deductible,
        )
    return {"claim": claim_view(store, get_claim(store, args.code))}


def claim_deny(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reason = require_text(args.reason, "reason", max_len=1000)
    with store.write(args.actor):
        claim = get_claim(store, args.code)
        if claim["status"] not in ("filed", "assessed"):
            raise TransitionError(
                f"claim {claim['code']} is {_claim_status(store, claim)};"
                " only a filed or assessed claim can be denied"
            )
        store.conn.execute(
            "UPDATE insurance_claims SET status = 'denied',"
            " denial_reason = ? WHERE id = ?",
            (reason, claim["id"]),
        )
        _audit(
            store, args.actor, "claim_deny", "insurance_claims", claim, reason=reason
        )
    return {"claim": claim_view(store, get_claim(store, args.code))}


def claim_withdraw(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        claim = get_claim(store, args.code)
        if claim["status"] not in ("filed", "assessed"):
            raise TransitionError(
                f"claim {claim['code']} is {_claim_status(store, claim)};"
                " only a filed or assessed claim can be withdrawn"
            )
        store.conn.execute(
            "UPDATE insurance_claims SET status = 'withdrawn' WHERE id = ?",
            (claim["id"],),
        )
        _audit(
            store,
            args.actor,
            "claim_withdraw",
            "insurance_claims",
            claim,
            code=claim["code"],
        )
    return {"claim": claim_view(store, get_claim(store, args.code))}


def claim_pay(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    method = require_choice(args.method, "method", METHODS)
    paid_on = _on(args)
    with store.write(args.actor):
        claim = get_claim(store, args.code)
        if claim["status"] != "approved":
            raise TransitionError(
                f"claim {claim['code']} is {_claim_status(store, claim)};"
                " only an approved claim can be paid"
            )
        if paid_on < date.fromisoformat(claim["filed_on"]):
            raise ValidationError("payment date is before the claim was filed")
        paid = _paid_cents(store, int(claim["id"]))
        payout = int(claim["payout_cents"] or 0)
        if paid + amount > payout:
            raise InsufficientError(
                f"paying {format_money(amount)} would exceed the approved"
                f" payout {format_money(payout)}"
                f" ({format_money(paid)} already paid)"
            )
        store.conn.execute(
            "INSERT INTO claim_payments (claim_id, amount_cents, method,"
            " reference, paid_on, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                claim["id"],
                amount,
                method,
                optional_text(args.ref, max_len=200),
                paid_on.isoformat(),
                args.actor,
                now_iso(),
            ),
        )
        if paid + amount == payout:
            store.conn.execute(
                "UPDATE insurance_claims SET status = 'paid' WHERE id = ?",
                (claim["id"],),
            )
        _audit(
            store,
            args.actor,
            "claim_pay",
            "insurance_claims",
            claim,
            amount_cents=amount,
            paid_cents=paid + amount,
        )
    return {"claim": claim_view(store, get_claim(store, args.code))}


def claim_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"claim": claim_view(store, get_claim(store, args.code))}


def claim_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT c.*, p.code AS policy_code, b.code AS block_code"
        " FROM insurance_claims c"
        " JOIN insurance_policies p ON p.id = c.policy_id"
        " JOIN blocks b ON b.id = c.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.policy:
        sql += " AND p.code = ? COLLATE NOCASE"
        params.append(args.policy)
    if args.peril:
        sql += " AND c.peril = ?"
        params.append(require_choice(args.peril, "peril", PERILS[:-1]))
    rows = store.all(sql + " ORDER BY c.filed_on, c.code", tuple(params))
    views = []
    for row in rows:
        view = claim_view(store, row)
        views.append(
            {
                key: view[key]
                for key in (
                    "code",
                    "policy",
                    "block",
                    "peril",
                    "status",
                    "incident_on",
                    "claimed_loss",
                    "payout",
                    "paid",
                    "outstanding_cents",
                )
            }
        )
    if args.status:
        wanted = require_choice(args.status, "status", CLAIM_STATUSES)
        views = [view for view in views if view["status"] == wanted]
    return {"claims": views, "count": len(views)}


def insurance_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    policies = store.all("SELECT * FROM insurance_policies ORDER BY code")
    by_status: dict[str, int] = {}
    for policy in policies:
        by_status[str(policy["status"])] = by_status.get(str(policy["status"]), 0) + 1
    premium = sum(int(p["premium_cents"]) for p in policies if p["status"] != "draft")
    claims = store.all(
        "SELECT c.*, p.code AS policy_code, b.code AS block_code"
        " FROM insurance_claims c"
        " JOIN insurance_policies p ON p.id = c.policy_id"
        " JOIN blocks b ON b.id = c.block_id"
    )
    claim_counts: dict[str, int] = {}
    for claim in claims:
        status = _claim_status(store, claim)
        claim_counts[status] = claim_counts.get(status, 0) + 1
    claimed = sum(int(c["claimed_loss_cents"]) for c in claims)
    assessed = sum(int(c["assessed_loss_cents"] or 0) for c in claims)
    approved = sum(int(c["payout_cents"] or 0) for c in claims)
    paid = int(
        store.scalar("SELECT COALESCE(SUM(amount_cents), 0) FROM claim_payments")
    )
    by_peril: dict[str, dict[str, Any]] = {}
    for claim in claims:
        bucket = by_peril.setdefault(
            str(claim["peril"]), {"claims": 0, "paid_cents": 0}
        )
        bucket["claims"] += 1
        bucket["paid_cents"] += _paid_cents(store, int(claim["id"]))
    for bucket in by_peril.values():
        bucket["paid"] = format_money(bucket["paid_cents"])
    active = [p for p in policies if p["status"] == "active"]
    return {
        "policies": len(policies),
        "policies_by_status": by_status,
        "premium": format_money(premium),
        "premium_cents": premium,
        "active_aggregate_limit": format_money(
            sum(int(p["aggregate_limit_cents"]) for p in active)
        ),
        "active_remaining_limit": format_money(
            sum(
                int(p["aggregate_limit_cents"]) - _committed_cents(store, int(p["id"]))
                for p in active
            )
        ),
        "claims": len(claims),
        "claims_by_status": claim_counts,
        "claimed_loss": format_money(claimed),
        "assessed_loss": format_money(assessed),
        "approved_payouts": format_money(approved),
        "paid": format_money(paid),
        "paid_cents": paid,
        "outstanding": format_money(approved - paid),
        "loss_ratio_percent": percent(paid, premium),
        "by_peril": by_peril,
        "open_claims": [
            {
                "code": c["code"],
                "policy": c["policy_code"],
                "block": c["block_code"],
                "status": _claim_status(store, c),
                "filed_on": c["filed_on"],
            }
            for c in claims
            if c["status"] in OPEN_CLAIM_STATUSES
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    ins = sub.add_parser(
        "insurance", help="crop insurance policies and claims"
    ).add_subparsers(dest="insurance_command", required=True)

    p = ins.add_parser("policy-add", help="draft a policy")
    p.add_argument("code")
    p.add_argument("--insurer", required=True)
    p.add_argument("--peril", required=True, choices=PERILS)
    p.add_argument("--starts", required=True)
    p.add_argument("--ends", required=True)
    p.add_argument("--premium", required=True)
    p.add_argument("--deductible", default="0")
    p.add_argument("--limit", required=True, help="aggregate limit")
    p.add_argument("--notes")
    p.set_defaults(handler=policy_add)

    p = ins.add_parser("cover", help="cover a block under a draft policy")
    p.add_argument("policy")
    p.add_argument("--block", required=True)
    p.add_argument("--insured-value", required=True)
    p.set_defaults(handler=policy_cover)

    p = ins.add_parser("activate", help="activate a covered draft policy")
    p.add_argument("code")
    p.set_defaults(handler=policy_activate)

    p = ins.add_parser("cancel", help="cancel a policy with no open claims")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=policy_cancel)

    p = ins.add_parser("expire-sweep", help="expire past-term active policies")
    p.add_argument("--as-of")
    p.set_defaults(handler=policy_expire_sweep)

    p = ins.add_parser("show", help="show a policy and its covered blocks")
    p.add_argument("code")
    p.set_defaults(handler=policy_show)

    p = ins.add_parser("list", help="list policies")
    p.add_argument("--status")
    p.add_argument("--peril")
    p.set_defaults(handler=policy_list)

    p = ins.add_parser("claim-file", help="file a loss claim")
    p.add_argument("code")
    p.add_argument("--policy", required=True)
    p.add_argument("--block", required=True)
    p.add_argument("--peril", required=True)
    p.add_argument("--incident-on", required=True)
    p.add_argument("--claimed-loss", required=True)
    p.add_argument("--description", required=True)
    p.add_argument("--on", help="filing date (default today)")
    p.add_argument("--notes")
    p.set_defaults(handler=claim_file)

    p = ins.add_parser("claim-assess", help="assess a filed claim's loss")
    p.add_argument("code")
    p.add_argument("--assessed-loss", required=True)
    p.add_argument("--assessor", required=True)
    p.set_defaults(handler=claim_assess)

    p = ins.add_parser("claim-approve", help="approve an assessed claim")
    p.add_argument("code")
    p.set_defaults(handler=claim_approve)

    p = ins.add_parser("claim-deny", help="deny a filed or assessed claim")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=claim_deny)

    p = ins.add_parser("claim-withdraw", help="withdraw an open claim")
    p.add_argument("code")
    p.set_defaults(handler=claim_withdraw)

    p = ins.add_parser("claim-pay", help="pay a tranche of an approved claim")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--method", default="bank", choices=METHODS)
    p.add_argument("--ref")
    p.add_argument("--on")
    p.set_defaults(handler=claim_pay)

    p = ins.add_parser("claim-show", help="show a claim and its payments")
    p.add_argument("code")
    p.set_defaults(handler=claim_show)

    p = ins.add_parser("claims", help="list claims")
    p.add_argument("--policy")
    p.add_argument("--status")
    p.add_argument("--peril")
    p.set_defaults(handler=claim_list)

    p = ins.add_parser("report", help="premium, payouts and loss ratio")
    p.set_defaults(handler=insurance_report)
