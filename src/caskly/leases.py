"""Vineyard land leases: rent schedules, escalation and renewal options.

Much of the world's vineyard is farmed on leased land, and a lease is
a long promise with arithmetic attached: rent that escalates every
anniversary, instalments by frequency, renewal options that must be
exercised before a notice deadline, and arrears that survive early
termination. This module keeps the promise and the arithmetic in one
place:

* a lease is drafted, then activated; two active leases cannot cover
  the same parcel over overlapping dates;
* activation generates the rent schedule -- each instalment priced
  from the annual rent (fixed, or per hectare), escalated by the
  agreed percent at every anniversary, split by payment frequency;
* payments are a ledger against instalments, never edits: partial
  payments leave a balance, overpayment is refused, and overdue is
  derived from the due date so arrears are always current;
* a market rent review reprices future unpaid instalments from its
  effective date and leaves paid history untouched;
* renewal consumes an option, extends the term and schedules the new
  years at the continuing escalation; exercising late needs an
  explicit override reason, because landlords count notice days;
* early termination cancels future instalments, optionally adds a
  termination fee, and keeps arrears on the books.
"""

from __future__ import annotations

import argparse
import calendar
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

RENT_BASES = ("fixed", "per_ha")
FREQUENCIES = ("annual", "semiannual", "quarterly", "monthly")
PERIODS_PER_YEAR = {"annual": 1, "semiannual": 2, "quarterly": 4, "monthly": 12}
LEASE_STATUSES = ("draft", "active", "terminated", "completed")


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def _add_months(day: date, months: int) -> date:
    month = day.month - 1 + months
    year = day.year + month // 12
    month = month % 12 + 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last))


def get_lease(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT l.*, b.code AS block_code FROM leases l"
        " LEFT JOIN blocks b ON b.id = l.block_id"
        " WHERE l.code = ? COLLATE NOCASE OR l.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no lease {ref!r}")
    return row


def _audit(
    store: Store, actor: str, action: str, entity: str, entity_id: int, **details: Any
) -> None:
    store.audit(actor, action, entity, entity_id, details)


def _annual_rent_cents(lease: sqlite3.Row) -> int:
    if lease["rent_basis"] == "per_ha":
        # rent_cents is per hectare; area is stored in centi-hectares.
        return (int(lease["rent_cents"]) * int(lease["area_centi_ha"]) + 50) // 100
    return int(lease["rent_cents"])


def _escalated_annual(lease: sqlite3.Row, year_index: int) -> int:
    """Annual rent in lease year ``year_index`` (0-based), escalated."""
    base = _annual_rent_cents(lease)
    esc_bp = int(lease["escalation_bp"])
    if esc_bp == 0 or year_index == 0:
        return base
    numerator = base * (10000 + esc_bp) ** year_index
    denominator = 10000**year_index
    return int((numerator + denominator // 2) // denominator)


def _instalment_amount(lease: sqlite3.Row, due: date) -> int:
    start = date.fromisoformat(str(lease["start_on"]))
    months = (due.year - start.year) * 12 + (due.month - start.month)
    annual = _escalated_annual(lease, max(0, months // 12))
    periods = PERIODS_PER_YEAR[str(lease["frequency"])]
    return (annual + periods // 2) // periods


def _schedule(store: Store, lease: sqlite3.Row, from_due: date, until: date) -> int:
    """Generate rent instalments with due dates in [from_due, until)."""
    step = 12 // PERIODS_PER_YEAR[str(lease["frequency"])]
    start = date.fromisoformat(str(lease["start_on"]))
    created = 0
    due = start
    while due < until:
        if due >= from_due:
            exists = store.one(
                "SELECT id FROM lease_instalments WHERE lease_id = ?"
                " AND due_on = ? AND kind = 'rent'",
                (lease["id"], due.isoformat()),
            )
            if exists is None:
                store.conn.execute(
                    "INSERT INTO lease_instalments (lease_id, kind, due_on,"
                    " amount_cents, status, created_at)"
                    " VALUES (?, 'rent', ?, ?, 'open', ?)",
                    (
                        lease["id"],
                        due.isoformat(),
                        _instalment_amount(lease, due),
                        now_iso(),
                    ),
                )
                created += 1
        due = _add_months(due, step)
    return created


def _paid_cents(store: Store, instalment_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM lease_payments"
            " WHERE instalment_id = ?",
            (instalment_id,),
        )
        or 0
    )


def instalment_view(store: Store, row: sqlite3.Row, on: date) -> dict[str, Any]:
    paid = _paid_cents(store, int(row["id"]))
    amount = int(row["amount_cents"])
    if row["status"] == "cancelled":
        status = "cancelled"
    elif paid >= amount:
        status = "paid"
    elif on.isoformat() > row["due_on"]:
        status = "overdue"
    elif paid > 0:
        status = "part_paid"
    else:
        status = "open"
    return {
        "id": int(row["id"]),
        "kind": row["kind"],
        "due_on": row["due_on"],
        "amount": format_money(amount),
        "paid": format_money(paid),
        "balance": format_money(max(0, amount - paid)),
        "status": status,
    }


def lease_view(store: Store, lease: sqlite3.Row, on: date) -> dict[str, Any]:
    rows = store.all(
        "SELECT * FROM lease_instalments WHERE lease_id = ? ORDER BY due_on, id",
        (lease["id"],),
    )
    arrears = 0
    outstanding = 0
    for row in rows:
        if row["status"] == "cancelled":
            continue
        balance = int(row["amount_cents"]) - _paid_cents(store, int(row["id"]))
        if balance > 0:
            outstanding += balance
            if row["due_on"] < on.isoformat():
                arrears += balance
    end = date.fromisoformat(str(lease["end_on"]))
    notice_deadline = end - timedelta(days=int(lease["notice_days"]))
    return {
        "id": int(lease["id"]),
        "code": lease["code"],
        "landlord": lease["landlord"],
        "parcel": lease["parcel"],
        "block": lease["block_code"],
        "area_ha": format_scaled(int(lease["area_centi_ha"]), 100),
        "start_on": lease["start_on"],
        "end_on": lease["end_on"],
        "status": lease["status"],
        "rent_basis": lease["rent_basis"],
        "rent": format_money(int(lease["rent_cents"])),
        "annual_rent": format_money(_annual_rent_cents(lease)),
        "rent_per_ha": format_money(
            (_annual_rent_cents(lease) * 100) // max(1, int(lease["area_centi_ha"]))
        ),
        "escalation_percent": format_scaled(int(lease["escalation_bp"]), 100),
        "frequency": lease["frequency"],
        "notice_days": int(lease["notice_days"]),
        "notice_deadline": notice_deadline.isoformat(),
        "renewal_options_left": int(lease["renewal_options"])
        - int(lease["renewals_used"]),
        "renewal_years": int(lease["renewal_years"]),
        "instalments": len(rows),
        "outstanding": format_money(outstanding),
        "arrears": format_money(arrears),
        "terminated_on": lease["terminated_on"],
        "termination_reason": lease["termination_reason"],
        "notes": lease["notes"],
    }


def lease_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    landlord = require_text(args.landlord, "landlord")
    parcel = require_text(args.parcel, "parcel", max_len=120)
    area = parse_scaled(args.area_ha, "area-ha", 100, minimum=1)
    start = parse_date(args.start, "start")
    end = parse_date(args.end, "end")
    if end <= start:
        raise ValidationError("end must be after start")
    if (end - start).days < 28:
        raise ValidationError("a lease term under four weeks is not a lease")
    basis = require_choice(args.rent_basis, "rent-basis", RENT_BASES)
    rent = parse_money(args.rent, "rent")
    if rent <= 0:
        raise ValidationError("rent must be positive")
    escalation_bp = parse_scaled(
        args.escalation_percent, "escalation-percent", 100, minimum=0, maximum=2500
    )
    frequency = require_choice(args.frequency, "frequency", FREQUENCIES)
    notice_days = require_int(args.notice_days, "notice-days", minimum=0, maximum=730)
    options = require_int(
        args.renewal_options, "renewal-options", minimum=0, maximum=10
    )
    renewal_years = require_int(
        args.renewal_years, "renewal-years", minimum=1, maximum=30
    )
    with store.write(args.actor):
        block_id = None
        if args.block:
            block_id = int(get_block(store, args.block)["id"])
        try:
            store.conn.execute(
                "INSERT INTO leases (code, landlord, parcel, block_id,"
                " area_centi_ha, start_on, end_on, rent_basis, rent_cents,"
                " escalation_bp, frequency, notice_days, renewal_options,"
                " renewal_years, status, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft',"
                " ?, ?, ?)",
                (
                    code,
                    landlord,
                    parcel,
                    block_id,
                    area,
                    start.isoformat(),
                    end.isoformat(),
                    basis,
                    rent,
                    escalation_bp,
                    frequency,
                    notice_days,
                    options,
                    renewal_years,
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(exc, f"lease {code!r} already exists") from exc
        lease = get_lease(store, code)
        _audit(
            store,
            args.actor,
            "lease_add",
            "leases",
            int(lease["id"]),
            code=code,
            parcel=parcel,
            landlord=landlord,
        )
    return {"lease": lease_view(store, get_lease(store, code), start)}


def lease_activate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        lease = get_lease(store, args.code)
        if lease["status"] != "draft":
            raise TransitionError(
                f"lease {lease['code']} is {lease['status']};"
                " only a draft lease can be activated"
            )
        clash = store.one(
            "SELECT code FROM leases WHERE id != ? AND parcel = ? COLLATE NOCASE"
            " AND status = 'active' AND start_on < ? AND end_on > ?",
            (lease["id"], lease["parcel"], lease["end_on"], lease["start_on"]),
        )
        if clash is not None:
            raise ConflictError(
                f"parcel {lease['parcel']!r} is already leased under"
                f" {clash['code']} over overlapping dates"
            )
        store.conn.execute(
            "UPDATE leases SET status = 'active' WHERE id = ?", (lease["id"],)
        )
        created = _schedule(
            store,
            lease,
            date.fromisoformat(str(lease["start_on"])),
            date.fromisoformat(str(lease["end_on"])),
        )
        _audit(
            store,
            args.actor,
            "lease_activate",
            "leases",
            int(lease["id"]),
            code=lease["code"],
            on=on.isoformat(),
            instalments=created,
        )
    view = lease_view(store, get_lease(store, args.code), on)
    view["instalments_created"] = created
    return {"lease": view}


def lease_schedule(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    lease = get_lease(store, args.code)
    rows = store.all(
        "SELECT * FROM lease_instalments WHERE lease_id = ? ORDER BY due_on, id",
        (lease["id"],),
    )
    views = [instalment_view(store, row, on) for row in rows]
    if args.status:
        wanted = require_choice(
            args.status,
            "status",
            ("open", "part_paid", "paid", "overdue", "cancelled"),
        )
        views = [v for v in views if v["status"] == wanted]
    return {
        "lease": lease["code"],
        "as_of": on.isoformat(),
        "instalments": views,
        "count": len(views),
    }


def lease_pay(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    with store.write(args.actor):
        lease = get_lease(store, args.code)
        if lease["status"] == "draft":
            raise TransitionError(
                f"lease {lease['code']} is still a draft; activate it"
                " before paying rent"
            )
        if args.instalment:
            row = store.one(
                "SELECT * FROM lease_instalments WHERE id = ? AND lease_id = ?",
                (args.instalment, lease["id"]),
            )
            if row is None:
                raise NotFoundError(
                    f"no instalment {args.instalment} on lease {lease['code']}"
                )
        else:
            row = store.one(
                "SELECT i.* FROM lease_instalments i WHERE i.lease_id = ?"
                " AND i.status = 'open'"
                " AND i.amount_cents > COALESCE((SELECT SUM(amount_cents)"
                "   FROM lease_payments WHERE instalment_id = i.id), 0)"
                " ORDER BY i.due_on, i.id LIMIT 1",
                (lease["id"],),
            )
            if row is None:
                raise InsufficientError(
                    f"lease {lease['code']} has no unpaid instalment"
                )
        if row["status"] == "cancelled":
            raise TransitionError(
                f"instalment {row['id']} was cancelled and cannot be paid"
            )
        balance = int(row["amount_cents"]) - _paid_cents(store, int(row["id"]))
        if amount > balance:
            raise InsufficientError(
                f"payment {format_money(amount)} exceeds the instalment"
                f" balance {format_money(balance)}; pay instalments"
                " separately so the ledger stays exact"
            )
        store.conn.execute(
            "INSERT INTO lease_payments (instalment_id, amount_cents, paid_on,"
            " actor, created_at) VALUES (?, ?, ?, ?, ?)",
            (row["id"], amount, on.isoformat(), args.actor, now_iso()),
        )
        _audit(
            store,
            args.actor,
            "lease_pay",
            "leases",
            int(lease["id"]),
            code=lease["code"],
            instalment=int(row["id"]),
            amount_cents=amount,
            on=on.isoformat(),
        )
        instalment_id = int(row["id"])
    row = store.one("SELECT * FROM lease_instalments WHERE id = ?", (instalment_id,))
    if row is None:  # pragma: no cover - just paid above
        raise NotFoundError(f"no instalment {instalment_id}")
    return {
        "lease": lease_view(store, get_lease(store, args.code), on),
        "instalment": instalment_view(store, row, on),
    }


def lease_review(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Market rent review: reprice future unpaid instalments."""
    effective = parse_date(args.effective, "effective")
    new_rent = parse_money(args.new_rent, "new-rent")
    if new_rent <= 0:
        raise ValidationError("new-rent must be positive")
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        lease = get_lease(store, args.code)
        if lease["status"] != "active":
            raise TransitionError(
                f"lease {lease['code']} is {lease['status']};"
                " only an active lease can be reviewed"
            )
        if not lease["start_on"] <= effective.isoformat() < lease["end_on"]:
            raise ValidationError(
                "effective date must fall inside the lease term"
                f" {lease['start_on']} to {lease['end_on']}"
            )
        last = store.one(
            "SELECT MAX(effective_on) AS latest FROM lease_reviews"
            " WHERE lease_id = ?",
            (lease["id"],),
        )
        if (
            last is not None
            and last["latest"]
            and effective.isoformat() <= last["latest"]
        ):
            raise ValidationError(
                f"a review already took effect {last['latest']};"
                " reviews move forward only"
            )
        old_rent = int(lease["rent_cents"])
        store.conn.execute(
            "UPDATE leases SET rent_cents = ? WHERE id = ?",
            (new_rent, lease["id"]),
        )
        store.conn.execute(
            "INSERT INTO lease_reviews (lease_id, effective_on, old_rent_cents,"
            " new_rent_cents, reason, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                lease["id"],
                effective.isoformat(),
                old_rent,
                new_rent,
                reason,
                args.actor,
                now_iso(),
            ),
        )
        refreshed = get_lease(store, args.code)
        repriced = 0
        skipped = 0
        rows = store.all(
            "SELECT * FROM lease_instalments WHERE lease_id = ?"
            " AND kind = 'rent' AND status = 'open' AND due_on >= ?",
            (lease["id"], effective.isoformat()),
        )
        for row in rows:
            if _paid_cents(store, int(row["id"])) > 0:
                skipped += 1
                continue
            store.conn.execute(
                "UPDATE lease_instalments SET amount_cents = ? WHERE id = ?",
                (
                    _instalment_amount(
                        refreshed, date.fromisoformat(str(row["due_on"]))
                    ),
                    row["id"],
                ),
            )
            repriced += 1
        _audit(
            store,
            args.actor,
            "lease_review",
            "leases",
            int(lease["id"]),
            code=lease["code"],
            effective_on=effective.isoformat(),
            old_rent_cents=old_rent,
            new_rent_cents=new_rent,
            repriced=repriced,
        )
    view = lease_view(store, get_lease(store, args.code), effective)
    view["repriced_instalments"] = repriced
    view["skipped_part_paid"] = skipped
    return {"lease": view}


def lease_renew(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    override = optional_text(args.override_reason)
    with store.write(args.actor):
        lease = get_lease(store, args.code)
        if lease["status"] != "active":
            raise TransitionError(
                f"lease {lease['code']} is {lease['status']};"
                " only an active lease can be renewed"
            )
        left = int(lease["renewal_options"]) - int(lease["renewals_used"])
        if left <= 0:
            raise TransitionError(
                f"lease {lease['code']} has no renewal options left;"
                " negotiate a new lease"
            )
        end = date.fromisoformat(str(lease["end_on"]))
        deadline = end - timedelta(days=int(lease["notice_days"]))
        if on > deadline and not override:
            raise TransitionError(
                f"renewal notice was due by {deadline.isoformat()}"
                f" ({lease['notice_days']} days before expiry);"
                " pass --override-reason if the landlord agreed late notice"
            )
        new_end = _add_months(end, 12 * int(lease["renewal_years"]))
        store.conn.execute(
            "UPDATE leases SET end_on = ?, renewals_used = renewals_used + 1"
            " WHERE id = ?",
            (new_end.isoformat(), lease["id"]),
        )
        refreshed = get_lease(store, args.code)
        created = _schedule(store, refreshed, end, new_end)
        _audit(
            store,
            args.actor,
            "lease_renew",
            "leases",
            int(lease["id"]),
            code=lease["code"],
            on=on.isoformat(),
            new_end_on=new_end.isoformat(),
            override_reason=override,
            instalments=created,
        )
    view = lease_view(store, get_lease(store, args.code), on)
    view["instalments_created"] = created
    return {"lease": view}


def lease_terminate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    reason = require_text(args.reason, "reason")
    fee = parse_money(args.fee, "fee") if args.fee else 0
    if fee < 0:
        raise ValidationError("fee cannot be negative")
    with store.write(args.actor):
        lease = get_lease(store, args.code)
        if lease["status"] not in ("draft", "active"):
            raise TransitionError(
                f"lease {lease['code']} is {lease['status']};"
                " it cannot be terminated again"
            )
        if on.isoformat() < lease["start_on"] and lease["status"] == "active":
            raise ValidationError(
                "termination date is before the lease start;"
                " cancel the draft instead"
            )
        cursor = store.conn.execute(
            "UPDATE lease_instalments SET status = 'cancelled'"
            " WHERE lease_id = ? AND status = 'open' AND due_on > ?",
            (lease["id"], on.isoformat()),
        )
        cancelled = cursor.rowcount
        if fee > 0:
            store.conn.execute(
                "INSERT INTO lease_instalments (lease_id, kind, due_on,"
                " amount_cents, status, created_at)"
                " VALUES (?, 'termination_fee', ?, ?, 'open', ?)",
                (lease["id"], on.isoformat(), fee, now_iso()),
            )
        store.conn.execute(
            "UPDATE leases SET status = 'terminated', terminated_on = ?,"
            " termination_reason = ? WHERE id = ?",
            (on.isoformat(), reason, lease["id"]),
        )
        _audit(
            store,
            args.actor,
            "lease_terminate",
            "leases",
            int(lease["id"]),
            code=lease["code"],
            on=on.isoformat(),
            reason=reason,
            fee_cents=fee,
            cancelled_instalments=cancelled,
        )
    view = lease_view(store, get_lease(store, args.code), on)
    view["cancelled_instalments"] = cancelled
    return {"lease": view}


def lease_complete(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        lease = get_lease(store, args.code)
        if lease["status"] != "active":
            raise TransitionError(
                f"lease {lease['code']} is {lease['status']};"
                " only an active lease can complete"
            )
        if on.isoformat() < lease["end_on"]:
            raise TransitionError(
                f"lease {lease['code']} runs to {lease['end_on']};"
                " it has not expired yet"
            )
        unpaid = store.all(
            "SELECT i.* FROM lease_instalments i WHERE i.lease_id = ?"
            " AND i.status = 'open'"
            " AND i.amount_cents > COALESCE((SELECT SUM(amount_cents)"
            "   FROM lease_payments WHERE instalment_id = i.id), 0)",
            (lease["id"],),
        )
        if unpaid:
            total = sum(
                int(r["amount_cents"]) - _paid_cents(store, int(r["id"]))
                for r in unpaid
            )
            raise InsufficientError(
                f"lease {lease['code']} still owes {format_money(total)}"
                f" across {len(unpaid)} instalment(s); settle arrears"
                " before completing"
            )
        store.conn.execute(
            "UPDATE leases SET status = 'completed' WHERE id = ?",
            (lease["id"],),
        )
        _audit(
            store,
            args.actor,
            "lease_complete",
            "leases",
            int(lease["id"]),
            code=lease["code"],
            on=on.isoformat(),
        )
    return {"lease": lease_view(store, get_lease(store, args.code), on)}


def lease_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    return {"lease": lease_view(store, get_lease(store, args.code), on)}


def lease_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    sql = (
        "SELECT l.*, b.code AS block_code FROM leases l"
        " LEFT JOIN blocks b ON b.id = l.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.status:
        sql += " AND l.status = ?"
        params.append(require_choice(args.status, "status", LEASE_STATUSES))
    if args.landlord:
        sql += " AND l.landlord = ? COLLATE NOCASE"
        params.append(require_text(args.landlord, "landlord"))
    rows = store.all(sql + " ORDER BY l.end_on, l.code", tuple(params))
    views = [lease_view(store, row, on) for row in rows]
    return {"leases": views, "count": len(views), "as_of": on.isoformat()}


def leases_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    rows = store.all(
        "SELECT l.*, b.code AS block_code FROM leases l"
        " LEFT JOIN blocks b ON b.id = l.block_id ORDER BY l.end_on, l.code"
    )
    views = [lease_view(store, row, on) for row in rows]
    active = [v for v in views if v["status"] == "active"]
    horizon = (on + timedelta(days=365)).isoformat()
    commitments = int(
        store.scalar(
            "SELECT COALESCE(SUM(i.amount_cents - COALESCE(("
            "  SELECT SUM(amount_cents) FROM lease_payments"
            "  WHERE instalment_id = i.id), 0)), 0)"
            " FROM lease_instalments i JOIN leases l ON l.id = i.lease_id"
            " WHERE l.status = 'active' AND i.status = 'open'"
            " AND i.due_on >= ? AND i.due_on < ?",
            (on.isoformat(), horizon),
        )
        or 0
    )
    arrears_rows = store.all(
        "SELECT l.code, i.due_on,"
        " i.amount_cents - COALESCE((SELECT SUM(amount_cents)"
        "   FROM lease_payments WHERE instalment_id = i.id), 0) AS balance"
        " FROM lease_instalments i JOIN leases l ON l.id = i.lease_id"
        " WHERE i.status = 'open' AND i.due_on < ?"
        " AND i.amount_cents > COALESCE((SELECT SUM(amount_cents)"
        "   FROM lease_payments WHERE instalment_id = i.id), 0)"
        " ORDER BY i.due_on",
        (on.isoformat(),),
    )
    expiring = [
        {
            "lease": v["code"],
            "parcel": v["parcel"],
            "end_on": v["end_on"],
            "notice_deadline": v["notice_deadline"],
            "renewal_options_left": v["renewal_options_left"],
        }
        for v in active
        if v["notice_deadline"] <= (on + timedelta(days=180)).isoformat()
    ]
    area_centi = sum(int(r["area_centi_ha"]) for r in rows if r["status"] == "active")
    annual = sum(_annual_rent_cents(r) for r in rows if r["status"] == "active")
    return {
        "as_of": on.isoformat(),
        "leases": len(views),
        "active": len(active),
        "leased_area_ha": format_scaled(area_centi, 100),
        "annual_rent_commitment": format_money(annual),
        "average_rent_per_ha": format_money(
            (annual * 100) // area_centi if area_centi else 0
        ),
        "due_next_12_months": format_money(commitments),
        "arrears": format_money(sum(int(r["balance"]) for r in arrears_rows)),
        "arrears_instalments": len(arrears_rows),
        "oldest_arrears_due": arrears_rows[0]["due_on"] if arrears_rows else None,
        "notice_deadlines_within_180_days": expiring,
        "by_status": {
            status: sum(1 for v in views if v["status"] == status)
            for status in LEASE_STATUSES
        },
        "arrears_share_of_annual_percent": percent(
            sum(int(r["balance"]) for r in arrears_rows), annual
        ),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    leases = sub.add_parser(
        "leases", help="vineyard land leases and rent schedules"
    ).add_subparsers(dest="leases_command", required=True)

    p = leases.add_parser("add", help="draft a land lease")
    p.add_argument("code")
    p.add_argument("--landlord", required=True)
    p.add_argument("--parcel", required=True)
    p.add_argument("--block")
    p.add_argument("--area-ha", required=True)
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--rent", required=True)
    p.add_argument("--rent-basis", default="fixed")
    p.add_argument("--escalation-percent", default="0")
    p.add_argument("--frequency", default="annual")
    p.add_argument("--notice-days", type=int, default=90)
    p.add_argument("--renewal-options", type=int, default=0)
    p.add_argument("--renewal-years", type=int, default=5)
    p.add_argument("--notes")
    p.set_defaults(handler=lease_add)

    p = leases.add_parser("activate", help="activate and schedule rent")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=lease_activate)

    p = leases.add_parser("schedule", help="rent instalments for a lease")
    p.add_argument("code")
    p.add_argument("--status")
    p.add_argument("--on")
    p.set_defaults(handler=lease_schedule)

    p = leases.add_parser("pay", help="pay a rent instalment")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--instalment", type=int)
    p.add_argument("--on")
    p.set_defaults(handler=lease_pay)

    p = leases.add_parser("review", help="market rent review")
    p.add_argument("code")
    p.add_argument("--new-rent", required=True)
    p.add_argument("--effective", required=True)
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=lease_review)

    p = leases.add_parser("renew", help="exercise a renewal option")
    p.add_argument("code")
    p.add_argument("--override-reason")
    p.add_argument("--on")
    p.set_defaults(handler=lease_renew)

    p = leases.add_parser("terminate", help="terminate a lease early")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--fee")
    p.add_argument("--on")
    p.set_defaults(handler=lease_terminate)

    p = leases.add_parser("complete", help="complete an expired lease")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=lease_complete)

    p = leases.add_parser("show", help="show one lease")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=lease_show)

    p = leases.add_parser("list", help="list leases")
    p.add_argument("--status")
    p.add_argument("--landlord")
    p.add_argument("--on")
    p.set_defaults(handler=lease_list)

    p = leases.add_parser("report", help="lease commitments and arrears")
    p.add_argument("--on")
    p.set_defaults(handler=leases_report)
