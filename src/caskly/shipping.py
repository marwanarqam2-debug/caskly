"""Direct-to-consumer shipping compliance: permits, caps and dry areas.

Selling wine across a state line is a privilege each destination
grants separately, and the rules differ by state: a permit with an
expiry date, a cap on how much one recipient may receive in a year,
sometimes a cap on the whole state's volume, a tax rate to collect,
and dry areas where no shipment may land at all. This module keeps
those rules next to the shipments they govern:

* a shipment can only be planned under a permit that is active and
  unexpired on the ship date, into the permit's own state, outside
  every dry-area ZIP prefix, with adult age verification recorded;
* recipient and state annual caps count planned, shipped and
  delivered volume, so a planned shipment reserves its headroom and
  a refused or returned one frees it again;
* dispatch re-checks the permit on the actual dispatch date, because
  a permit suspended or expired between planning and the truck
  leaving must stop the truck;
* tax is computed from the permit rate at planning time and frozen
  on the shipment, so a later rate change never rewrites history;
* the report totals volume, value and tax by state and year and
  flags permits expiring soon, which is the renewal diary.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.common import litres, parse_litres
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

CHANNELS = ("dtc", "wholesale", "retail")
PERMIT_STATUSES = ("active", "suspended", "revoked")
SHIPMENT_STATUSES = (
    "planned",
    "shipped",
    "delivered",
    "refused",
    "returned",
    "cancelled",
)
CAP_STATUSES = ("planned", "shipped", "delivered")
_STATE_RE = re.compile(r"^[A-Z]{2}$")
_ZIP_RE = re.compile(r"^\d{5}(-\d{4})?$")
_PREFIX_RE = re.compile(r"^\d{1,5}$")


def _state(value: str) -> str:
    state = require_text(value, "state", max_len=2).upper()
    if not _STATE_RE.match(state):
        raise ValidationError(f"state {value!r} must be a two-letter code")
    return state


def _zip(value: str) -> str:
    code = require_text(value, "zip", max_len=10)
    if not _ZIP_RE.match(code):
        raise ValidationError(f"zip {value!r} must be five digits")
    return code


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def get_permit(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM ship_permits WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no shipping permit {ref!r}")
    return row


def get_shipment(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT s.*, p.code AS permit_code, p.state AS permit_state"
        " FROM shipments s JOIN ship_permits p ON p.id = s.permit_id"
        " WHERE s.code = ? COLLATE NOCASE OR s.id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no shipment {ref!r}")
    return row


def _audit(
    store: Store, actor: str, action: str, entity: str, entity_id: int, **details: Any
) -> None:
    store.audit(actor, action, entity, entity_id, details)


def _derived_status(permit: sqlite3.Row, on: date) -> str:
    if permit["status"] != "active":
        return str(permit["status"])
    if on.isoformat() < permit["issued_on"]:
        return "not_yet_issued"
    if on.isoformat() > permit["expires_on"]:
        return "expired"
    return "active"


def permit_view(store: Store, permit: sqlite3.Row, on: date) -> dict[str, Any]:
    year = str(on.year)
    used = int(
        store.scalar(
            "SELECT COALESCE(SUM(volume_ml), 0) FROM shipments"
            " WHERE permit_id = ? AND substr(ship_on, 1, 4) = ?"
            " AND status IN ('planned', 'shipped', 'delivered')",
            (permit["id"], year),
        )
        or 0
    )
    view: dict[str, Any] = {
        "id": int(permit["id"]),
        "code": permit["code"],
        "state": permit["state"],
        "channel": permit["channel"],
        "permit_no": permit["permit_no"],
        "issued_on": permit["issued_on"],
        "expires_on": permit["expires_on"],
        "status": _derived_status(permit, on),
        "stored_status": permit["status"],
        "recipient_cap_l": litres(int(permit["recipient_cap_ml"])),
        "state_cap_l": (
            litres(int(permit["state_cap_ml"]))
            if permit["state_cap_ml"] is not None
            else None
        ),
        "tax_percent": format_scaled(int(permit["tax_bp"]), 100),
        "fee": format_money(int(permit["fee_cents"])),
        "year_volume_l": litres(used),
        "shipments": int(
            store.scalar(
                "SELECT COUNT(*) FROM shipments WHERE permit_id = ?",
                (permit["id"],),
            )
            or 0
        ),
        "notes": permit["notes"],
    }
    if permit["state_cap_ml"] is not None:
        view["state_cap_used_percent"] = percent(used, int(permit["state_cap_ml"]))
    return view


def shipment_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "code": row["code"],
        "permit": row["permit_code"],
        "state": row["permit_state"],
        "recipient": row["recipient"],
        "zip": row["zip"],
        "cases": int(row["cases"]),
        "bottles_per_case": int(row["bottles_per_case"]),
        "bottle_ml": int(row["bottle_ml"]),
        "bottles": int(row["cases"]) * int(row["bottles_per_case"]),
        "volume_l": litres(int(row["volume_ml"])),
        "value": format_money(int(row["value_cents"])),
        "tax": format_money(int(row["tax_cents"])),
        "tax_percent": format_scaled(int(row["tax_bp"]), 100),
        "age_verified": bool(row["age_verified"]),
        "carrier": row["carrier"],
        "tracking": row["tracking"],
        "status": row["status"],
        "ship_on": row["ship_on"],
        "dispatched_on": row["dispatched_on"],
        "delivered_on": row["delivered_on"],
        "closed_on": row["closed_on"],
        "close_reason": row["close_reason"],
        "notes": row["notes"],
    }


def _dry_area(store: Store, state: str, zip_code: str) -> sqlite3.Row | None:
    rows = store.all(
        "SELECT * FROM ship_dry_areas WHERE state = ? ORDER BY zip_prefix",
        (state,),
    )
    for row in rows:
        if zip_code.startswith(str(row["zip_prefix"])):
            return row
    return None


def _recipient_used_ml(
    store: Store, permit: sqlite3.Row, recipient: str, year: int, exclude_id: int = -1
) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(volume_ml), 0) FROM shipments"
            " WHERE permit_id = ? AND recipient = ? COLLATE NOCASE"
            " AND substr(ship_on, 1, 4) = ? AND id != ?"
            " AND status IN ('planned', 'shipped', 'delivered')",
            (permit["id"], recipient, str(year), exclude_id),
        )
        or 0
    )


def _state_used_ml(
    store: Store, permit: sqlite3.Row, year: int, exclude_id: int = -1
) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(volume_ml), 0) FROM shipments"
            " WHERE permit_id = ? AND substr(ship_on, 1, 4) = ? AND id != ?"
            " AND status IN ('planned', 'shipped', 'delivered')",
            (permit["id"], str(year), exclude_id),
        )
        or 0
    )


def _eligibility(
    store: Store,
    permit: sqlite3.Row,
    *,
    recipient: str,
    zip_code: str,
    volume_ml: int,
    on: date,
    age_verified: bool,
    exclude_id: int = -1,
) -> list[str]:
    """Every reason this shipment may not go, empty when it may."""
    reasons: list[str] = []
    status = _derived_status(permit, on)
    if status != "active":
        reasons.append(
            f"permit {permit['code']} is {status} on {on.isoformat()}"
            f" (issued {permit['issued_on']}, expires {permit['expires_on']})"
        )
    dry = _dry_area(store, str(permit["state"]), zip_code)
    if dry is not None:
        reasons.append(
            f"zip {zip_code} is in a dry area of {permit['state']}"
            f" (prefix {dry['zip_prefix']})"
        )
    if not age_verified:
        reasons.append("adult age verification has not been recorded")
    recipient_cap = int(permit["recipient_cap_ml"])
    used = _recipient_used_ml(store, permit, recipient, on.year, exclude_id)
    if used + volume_ml > recipient_cap:
        reasons.append(
            f"recipient {recipient!r} would reach"
            f" {litres(used + volume_ml)} l in {on.year}, over the"
            f" {litres(recipient_cap)} l per-recipient cap"
            f" ({litres(max(0, recipient_cap - used))} l of headroom left)"
        )
    if permit["state_cap_ml"] is not None:
        state_cap = int(permit["state_cap_ml"])
        state_used = _state_used_ml(store, permit, on.year, exclude_id)
        if state_used + volume_ml > state_cap:
            reasons.append(
                f"{permit['state']} volume would reach"
                f" {litres(state_used + volume_ml)} l in {on.year}, over"
                f" the {litres(state_cap)} l state cap"
            )
    return reasons


def permit_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    state = _state(args.state)
    channel = require_choice(args.channel, "channel", CHANNELS)
    permit_no = require_text(args.permit_no, "permit-no", max_len=64)
    issued = parse_date(args.issued, "issued")
    expires = parse_date(args.expires, "expires")
    if expires <= issued:
        raise ValidationError("expires must be after issued")
    recipient_cap = parse_litres(args.recipient_cap_l, "recipient-cap-l")
    if recipient_cap <= 0:
        raise ValidationError("recipient-cap-l must be positive")
    state_cap = None
    if args.state_cap_l:
        state_cap = parse_litres(args.state_cap_l, "state-cap-l")
        if state_cap < recipient_cap:
            raise ValidationError(
                "state-cap-l cannot be below the per-recipient cap;"
                " no recipient could ever reach their allowance"
            )
    tax_bp = parse_scaled(args.tax_percent, "tax-percent", 100, minimum=0, maximum=3000)
    fee = parse_money(args.fee, "fee") if args.fee else 0
    if fee < 0:
        raise ValidationError("fee cannot be negative")
    with store.write(args.actor):
        clash = store.one(
            "SELECT code FROM ship_permits WHERE state = ? AND channel = ?"
            " AND status != 'revoked' AND issued_on <= ? AND expires_on >= ?",
            (state, channel, expires.isoformat(), issued.isoformat()),
        )
        if clash is not None:
            raise ConflictError(
                f"permit {clash['code']} already covers {state} {channel}"
                " over overlapping dates; revoke or let it expire first"
            )
        try:
            store.conn.execute(
                "INSERT INTO ship_permits (code, state, channel, permit_no,"
                " issued_on, expires_on, recipient_cap_ml, state_cap_ml,"
                " tax_bp, fee_cents, status, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
                (
                    code,
                    state,
                    channel,
                    permit_no,
                    issued.isoformat(),
                    expires.isoformat(),
                    recipient_cap,
                    state_cap,
                    tax_bp,
                    fee,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"shipping permit {code!r} already exists"
            ) from exc
        permit = get_permit(store, code)
        _audit(
            store,
            args.actor,
            "permit_add",
            "ship_permits",
            int(permit["id"]),
            code=code,
            state=state,
            channel=channel,
        )
    return {"permit": permit_view(store, get_permit(store, code), issued)}


def _permit_transition(
    store: Store,
    args: argparse.Namespace,
    *,
    action: str,
    from_statuses: tuple[str, ...],
    to_status: str,
    reason_required: bool = False,
) -> dict[str, Any]:
    on = _on(args)
    reason = optional_text(getattr(args, "reason", None))
    if reason_required and not reason:
        raise ValidationError(f"--reason is required to {action} a permit")
    with store.write(args.actor):
        permit = get_permit(store, args.code)
        if permit["status"] not in from_statuses:
            raise TransitionError(
                f"permit {permit['code']} is {permit['status']};" f" cannot {action} it"
            )
        store.conn.execute(
            "UPDATE ship_permits SET status = ? WHERE id = ?",
            (to_status, permit["id"]),
        )
        _audit(
            store,
            args.actor,
            f"permit_{action}",
            "ship_permits",
            int(permit["id"]),
            code=permit["code"],
            on=on.isoformat(),
            reason=reason,
        )
    return {"permit": permit_view(store, get_permit(store, args.code), on)}


def permit_suspend(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _permit_transition(
        store,
        args,
        action="suspend",
        from_statuses=("active",),
        to_status="suspended",
        reason_required=True,
    )


def permit_reinstate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        permit = get_permit(store, args.code)
        if permit["status"] != "suspended":
            raise TransitionError(
                f"permit {permit['code']} is {permit['status']};"
                " only a suspended permit can be reinstated"
            )
        if on.isoformat() > permit["expires_on"]:
            raise TransitionError(
                f"permit {permit['code']} expired {permit['expires_on']};"
                " renew it before reinstating"
            )
        store.conn.execute(
            "UPDATE ship_permits SET status = 'active' WHERE id = ?",
            (permit["id"],),
        )
        _audit(
            store,
            args.actor,
            "permit_reinstate",
            "ship_permits",
            int(permit["id"]),
            code=permit["code"],
            on=on.isoformat(),
        )
    return {"permit": permit_view(store, get_permit(store, args.code), on)}


def permit_revoke(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _permit_transition(
        store,
        args,
        action="revoke",
        from_statuses=("active", "suspended"),
        to_status="revoked",
        reason_required=True,
    )


def permit_renew(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    expires = parse_date(args.expires, "expires")
    fee = parse_money(args.fee, "fee") if args.fee else None
    if fee is not None and fee < 0:
        raise ValidationError("fee cannot be negative")
    with store.write(args.actor):
        permit = get_permit(store, args.code)
        if permit["status"] == "revoked":
            raise TransitionError(
                f"permit {permit['code']} is revoked; a revoked permit"
                " cannot be renewed, apply for a new one"
            )
        if expires.isoformat() <= permit["expires_on"]:
            raise ValidationError(
                f"new expiry {expires.isoformat()} does not extend the"
                f" current expiry {permit['expires_on']}"
            )
        if fee is None:
            store.conn.execute(
                "UPDATE ship_permits SET expires_on = ? WHERE id = ?",
                (expires.isoformat(), permit["id"]),
            )
        else:
            store.conn.execute(
                "UPDATE ship_permits SET expires_on = ?, fee_cents = ?" " WHERE id = ?",
                (expires.isoformat(), fee, permit["id"]),
            )
        _audit(
            store,
            args.actor,
            "permit_renew",
            "ship_permits",
            int(permit["id"]),
            code=permit["code"],
            on=on.isoformat(),
            expires_on=expires.isoformat(),
        )
    return {"permit": permit_view(store, get_permit(store, args.code), on)}


def permit_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    sql = "SELECT * FROM ship_permits WHERE 1 = 1"
    params: list[Any] = []
    if args.state:
        sql += " AND state = ?"
        params.append(_state(args.state))
    if args.channel:
        sql += " AND channel = ?"
        params.append(require_choice(args.channel, "channel", CHANNELS))
    rows = store.all(sql + " ORDER BY state, channel, code", tuple(params))
    views = [permit_view(store, row, on) for row in rows]
    if args.status:
        wanted = require_choice(
            args.status,
            "status",
            PERMIT_STATUSES + ("expired", "not_yet_issued"),
        )
        views = [v for v in views if v["status"] == wanted]
    return {"permits": views, "count": len(views), "as_of": on.isoformat()}


def dry_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    state = _state(args.state)
    prefix = require_text(args.zip_prefix, "zip-prefix", max_len=5)
    if not _PREFIX_RE.match(prefix):
        raise ValidationError("zip-prefix must be one to five digits")
    with store.write(args.actor):
        try:
            cursor = store.conn.execute(
                "INSERT INTO ship_dry_areas (state, zip_prefix, note, created_at)"
                " VALUES (?, ?, ?, ?)",
                (state, prefix, optional_text(args.note), now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"dry area {state} {prefix} already recorded"
            ) from exc
        _audit(
            store,
            args.actor,
            "dry_add",
            "ship_dry_areas",
            int(cursor.lastrowid or 0),
            state=state,
            zip_prefix=prefix,
        )
    return {"dry_area": {"state": state, "zip_prefix": prefix}}


def dry_remove(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    state = _state(args.state)
    prefix = require_text(args.zip_prefix, "zip-prefix", max_len=5)
    with store.write(args.actor):
        row = store.one(
            "SELECT * FROM ship_dry_areas WHERE state = ? AND zip_prefix = ?",
            (state, prefix),
        )
        if row is None:
            raise NotFoundError(f"no dry area {state} {prefix}")
        store.conn.execute("DELETE FROM ship_dry_areas WHERE id = ?", (row["id"],))
        _audit(
            store,
            args.actor,
            "dry_remove",
            "ship_dry_areas",
            int(row["id"]),
            state=state,
            zip_prefix=prefix,
        )
    return {"dry_area": {"state": state, "zip_prefix": prefix, "removed": True}}


def dry_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM ship_dry_areas WHERE 1 = 1"
    params: list[Any] = []
    if args.state:
        sql += " AND state = ?"
        params.append(_state(args.state))
    rows = store.all(sql + " ORDER BY state, zip_prefix", tuple(params))
    areas = [
        {"state": r["state"], "zip_prefix": r["zip_prefix"], "note": r["note"]}
        for r in rows
    ]
    return {"dry_areas": areas, "count": len(areas)}


def shipping_check(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    """Answer whether a shipment may go, without recording anything."""
    on = _on(args)
    permit = get_permit(store, args.permit)
    recipient = require_text(args.recipient, "recipient")
    zip_code = _zip(args.zip)
    volume_ml = parse_litres(args.volume_l, "volume-l")
    if volume_ml <= 0:
        raise ValidationError("volume-l must be positive")
    reasons = _eligibility(
        store,
        permit,
        recipient=recipient,
        zip_code=zip_code,
        volume_ml=volume_ml,
        on=on,
        age_verified=bool(args.age_verified),
    )
    used = _recipient_used_ml(store, permit, recipient, on.year)
    return {
        "eligible": not reasons,
        "reasons": reasons,
        "permit": permit["code"],
        "state": permit["state"],
        "recipient": recipient,
        "zip": zip_code,
        "volume_l": litres(volume_ml),
        "recipient_year_volume_l": litres(used),
        "recipient_headroom_l": litres(max(0, int(permit["recipient_cap_ml"]) - used)),
        "as_of": on.isoformat(),
    }


def shipment_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    recipient = require_text(args.recipient, "recipient")
    zip_code = _zip(args.zip)
    cases = require_int(args.cases, "cases", minimum=1, maximum=100000)
    bottles = require_int(
        args.bottles_per_case, "bottles-per-case", minimum=1, maximum=48
    )
    bottle_ml = require_int(args.bottle_ml, "bottle-ml", minimum=50, maximum=3000)
    volume_ml = cases * bottles * bottle_ml
    on = _on(args)
    value = parse_money(args.value, "value") if args.value else 0
    if value < 0:
        raise ValidationError("value cannot be negative")
    with store.write(args.actor):
        permit = get_permit(store, args.permit)
        if args.state and _state(args.state) != permit["state"]:
            raise ValidationError(
                f"permit {permit['code']} covers {permit['state']}, not"
                f" {_state(args.state)}; a shipment needs its own state's"
                " permit"
            )
        reasons = _eligibility(
            store,
            permit,
            recipient=recipient,
            zip_code=zip_code,
            volume_ml=volume_ml,
            on=on,
            age_verified=bool(args.age_verified),
        )
        if reasons:
            raise InsufficientError("shipment may not go: " + "; ".join(reasons))
        tax_bp = int(permit["tax_bp"])
        tax_cents = (value * tax_bp + 5000) // 10000
        try:
            store.conn.execute(
                "INSERT INTO shipments (code, permit_id, recipient, zip,"
                " cases, bottles_per_case, bottle_ml, volume_ml, value_cents,"
                " tax_bp, tax_cents, age_verified, carrier, tracking, status,"
                " ship_on, notes, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'planned',"
                " ?, ?, ?, ?)",
                (
                    code,
                    permit["id"],
                    recipient,
                    zip_code,
                    cases,
                    bottles,
                    bottle_ml,
                    volume_ml,
                    value,
                    tax_bp,
                    tax_cents,
                    1 if args.age_verified else 0,
                    optional_text(args.carrier, max_len=100),
                    optional_text(args.tracking, max_len=100),
                    on.isoformat(),
                    optional_text(args.notes),
                    args.actor,
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"shipment {code!r} already exists"
            ) from exc
        shipment = get_shipment(store, code)
        _audit(
            store,
            args.actor,
            "shipment_add",
            "shipments",
            int(shipment["id"]),
            code=code,
            permit=permit["code"],
            recipient=recipient,
            volume_ml=volume_ml,
        )
    return {"shipment": shipment_view(get_shipment(store, code))}


def shipment_dispatch(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    with store.write(args.actor):
        shipment = get_shipment(store, args.code)
        if shipment["status"] != "planned":
            raise TransitionError(
                f"shipment {shipment['code']} is {shipment['status']};"
                " only a planned shipment can be dispatched"
            )
        permit = get_permit(store, str(shipment["permit_id"]))
        reasons = _eligibility(
            store,
            permit,
            recipient=str(shipment["recipient"]),
            zip_code=str(shipment["zip"]),
            volume_ml=int(shipment["volume_ml"]),
            on=on,
            age_verified=bool(shipment["age_verified"]),
            exclude_id=int(shipment["id"]),
        )
        if reasons:
            raise InsufficientError(
                "shipment may not be dispatched: " + "; ".join(reasons)
            )
        carrier = optional_text(args.carrier, max_len=100) or shipment["carrier"]
        tracking = optional_text(args.tracking, max_len=100) or shipment["tracking"]
        store.conn.execute(
            "UPDATE shipments SET status = 'shipped', dispatched_on = ?,"
            " carrier = ?, tracking = ? WHERE id = ?",
            (on.isoformat(), carrier, tracking, shipment["id"]),
        )
        _audit(
            store,
            args.actor,
            "shipment_dispatch",
            "shipments",
            int(shipment["id"]),
            code=shipment["code"],
            on=on.isoformat(),
            carrier=carrier,
            tracking=tracking,
        )
    return {"shipment": shipment_view(get_shipment(store, args.code))}


def _shipment_close(
    store: Store,
    args: argparse.Namespace,
    *,
    action: str,
    from_statuses: tuple[str, ...],
    to_status: str,
    reason_required: bool = False,
) -> dict[str, Any]:
    on = _on(args)
    reason = optional_text(getattr(args, "reason", None))
    if reason_required and not reason:
        raise ValidationError(f"--reason is required to {action} a shipment")
    with store.write(args.actor):
        shipment = get_shipment(store, args.code)
        if shipment["status"] not in from_statuses:
            raise TransitionError(
                f"shipment {shipment['code']} is {shipment['status']};"
                f" cannot {action} it"
            )
        if to_status == "delivered":
            dispatched = shipment["dispatched_on"] or shipment["ship_on"]
            if on.isoformat() < dispatched:
                raise ValidationError(
                    f"delivery date {on.isoformat()} is before dispatch"
                    f" {dispatched}"
                )
            store.conn.execute(
                "UPDATE shipments SET status = 'delivered', delivered_on = ?"
                " WHERE id = ?",
                (on.isoformat(), shipment["id"]),
            )
        else:
            store.conn.execute(
                "UPDATE shipments SET status = ?, closed_on = ?,"
                " close_reason = ? WHERE id = ?",
                (to_status, on.isoformat(), reason, shipment["id"]),
            )
        _audit(
            store,
            args.actor,
            f"shipment_{action}",
            "shipments",
            int(shipment["id"]),
            code=shipment["code"],
            on=on.isoformat(),
            reason=reason,
        )
    return {"shipment": shipment_view(get_shipment(store, args.code))}


def shipment_deliver(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _shipment_close(
        store,
        args,
        action="deliver",
        from_statuses=("shipped",),
        to_status="delivered",
    )


def shipment_refuse(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _shipment_close(
        store,
        args,
        action="refuse",
        from_statuses=("shipped",),
        to_status="refused",
        reason_required=True,
    )


def shipment_return(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _shipment_close(
        store,
        args,
        action="return",
        from_statuses=("shipped", "delivered"),
        to_status="returned",
        reason_required=True,
    )


def shipment_cancel(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return _shipment_close(
        store,
        args,
        action="cancel",
        from_statuses=("planned",),
        to_status="cancelled",
    )


def shipment_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"shipment": shipment_view(get_shipment(store, args.code))}


def shipment_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT s.*, p.code AS permit_code, p.state AS permit_state"
        " FROM shipments s JOIN ship_permits p ON p.id = s.permit_id"
        " WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.state:
        sql += " AND p.state = ?"
        params.append(_state(args.state))
    if args.status:
        sql += " AND s.status = ?"
        params.append(require_choice(args.status, "status", SHIPMENT_STATUSES))
    if args.year:
        year = require_int(args.year, "year", minimum=1900, maximum=9999)
        sql += " AND substr(s.ship_on, 1, 4) = ?"
        params.append(str(year))
    if args.recipient:
        sql += " AND s.recipient = ? COLLATE NOCASE"
        params.append(require_text(args.recipient, "recipient"))
    rows = store.all(sql + " ORDER BY s.ship_on, s.code", tuple(params))
    views = [shipment_view(row) for row in rows]
    return {"shipments": views, "count": len(views)}


def shipping_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    year = (
        require_int(args.year, "year", minimum=1900, maximum=9999)
        if args.year
        else on.year
    )
    permits = store.all("SELECT * FROM ship_permits ORDER BY state, channel, code")
    by_state: list[dict[str, Any]] = []
    totals = {"shipments": 0, "volume_ml": 0, "value_cents": 0, "tax_cents": 0}
    for permit in permits:
        rows = store.all(
            "SELECT status, COUNT(*) AS n, COALESCE(SUM(volume_ml),0) AS vol,"
            " COALESCE(SUM(value_cents),0) AS val,"
            " COALESCE(SUM(tax_cents),0) AS tax FROM shipments"
            " WHERE permit_id = ? AND substr(ship_on, 1, 4) = ?"
            " GROUP BY status",
            (permit["id"], str(year)),
        )
        counts = {str(r["status"]): int(r["n"]) for r in rows}
        live = [r for r in rows if r["status"] in CAP_STATUSES]
        volume = sum(int(r["vol"]) for r in live)
        value = sum(int(r["val"]) for r in live)
        tax = sum(int(r["tax"]) for r in live)
        entry: dict[str, Any] = {
            "permit": permit["code"],
            "state": permit["state"],
            "channel": permit["channel"],
            "status": _derived_status(permit, on),
            "expires_on": permit["expires_on"],
            "shipments_by_status": counts,
            "volume_l": litres(volume),
            "value": format_money(value),
            "tax_due": format_money(tax),
            "recipients": int(
                store.scalar(
                    "SELECT COUNT(DISTINCT recipient COLLATE NOCASE)"
                    " FROM shipments WHERE permit_id = ?"
                    " AND substr(ship_on, 1, 4) = ?"
                    " AND status IN ('planned', 'shipped', 'delivered')",
                    (permit["id"], str(year)),
                )
                or 0
            ),
        }
        if permit["state_cap_ml"] is not None:
            entry["state_cap_used_percent"] = percent(
                volume, int(permit["state_cap_ml"])
            )
        by_state.append(entry)
        totals["shipments"] += sum(counts.values())
        totals["volume_ml"] += volume
        totals["value_cents"] += value
        totals["tax_cents"] += tax
    horizon = (on + timedelta(days=60)).isoformat()
    expiring = [
        {
            "permit": p["code"],
            "state": p["state"],
            "expires_on": p["expires_on"],
            "status": _derived_status(p, on),
        }
        for p in permits
        if p["status"] != "revoked" and p["expires_on"] <= horizon
    ]
    refused = int(
        store.scalar(
            "SELECT COUNT(*) FROM shipments WHERE status = 'refused'"
            " AND substr(ship_on, 1, 4) = ?",
            (str(year),),
        )
        or 0
    )
    dispatched = int(
        store.scalar(
            "SELECT COUNT(*) FROM shipments WHERE dispatched_on IS NOT NULL"
            " AND substr(ship_on, 1, 4) = ?",
            (str(year),),
        )
        or 0
    )
    return {
        "year": year,
        "as_of": on.isoformat(),
        "by_permit": by_state,
        "totals": {
            "shipments": totals["shipments"],
            "volume_l": litres(totals["volume_ml"]),
            "value": format_money(totals["value_cents"]),
            "tax_due": format_money(totals["tax_cents"]),
        },
        "refused": refused,
        "refusal_rate_percent": percent(refused, dispatched),
        "permits_expiring_within_60_days": expiring,
        "dry_areas": int(store.scalar("SELECT COUNT(*) FROM ship_dry_areas") or 0),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    shipping = sub.add_parser(
        "shipping", help="DTC shipping permits, caps and shipments"
    ).add_subparsers(dest="shipping_command", required=True)

    p = shipping.add_parser("permit-add", help="record a state shipping permit")
    p.add_argument("code")
    p.add_argument("--state", required=True)
    p.add_argument("--channel", default="dtc")
    p.add_argument("--permit-no", required=True)
    p.add_argument("--issued", required=True)
    p.add_argument("--expires", required=True)
    p.add_argument("--recipient-cap-l", default="108")
    p.add_argument("--state-cap-l")
    p.add_argument("--tax-percent", default="0")
    p.add_argument("--fee")
    p.add_argument("--notes")
    p.set_defaults(handler=permit_add)

    for name, handler, help_text in (
        ("permit-suspend", permit_suspend, "suspend a permit"),
        ("permit-revoke", permit_revoke, "revoke a permit for good"),
    ):
        p = shipping.add_parser(name, help=help_text)
        p.add_argument("code")
        p.add_argument("--reason")
        p.add_argument("--on")
        p.set_defaults(handler=handler)

    p = shipping.add_parser("permit-reinstate", help="reinstate a suspended permit")
    p.add_argument("code")
    p.add_argument("--on")
    p.set_defaults(handler=permit_reinstate)

    p = shipping.add_parser("permit-renew", help="extend a permit's expiry")
    p.add_argument("code")
    p.add_argument("--expires", required=True)
    p.add_argument("--fee")
    p.add_argument("--on")
    p.set_defaults(handler=permit_renew)

    p = shipping.add_parser("permits", help="list shipping permits")
    p.add_argument("--state")
    p.add_argument("--channel")
    p.add_argument("--status")
    p.add_argument("--on")
    p.set_defaults(handler=permit_list)

    p = shipping.add_parser("dry-add", help="record a dry-area ZIP prefix")
    p.add_argument("--state", required=True)
    p.add_argument("--zip-prefix", required=True)
    p.add_argument("--note")
    p.set_defaults(handler=dry_add)

    p = shipping.add_parser("dry-remove", help="remove a dry-area ZIP prefix")
    p.add_argument("--state", required=True)
    p.add_argument("--zip-prefix", required=True)
    p.set_defaults(handler=dry_remove)

    p = shipping.add_parser("dry", help="list dry areas")
    p.add_argument("--state")
    p.set_defaults(handler=dry_list)

    p = shipping.add_parser("check", help="may this shipment go?")
    p.add_argument("--permit", required=True)
    p.add_argument("--recipient", required=True)
    p.add_argument("--zip", required=True)
    p.add_argument("--volume-l", required=True)
    p.add_argument("--age-verified", action="store_true")
    p.add_argument("--on")
    p.set_defaults(handler=shipping_check)

    p = shipping.add_parser("ship-add", help="plan a compliant shipment")
    p.add_argument("code")
    p.add_argument("--permit", required=True)
    p.add_argument("--recipient", required=True)
    p.add_argument("--zip", required=True)
    p.add_argument("--state")
    p.add_argument("--cases", type=int, required=True)
    p.add_argument("--bottles-per-case", type=int, default=12)
    p.add_argument("--bottle-ml", type=int, default=750)
    p.add_argument("--value")
    p.add_argument("--carrier")
    p.add_argument("--tracking")
    p.add_argument("--age-verified", action="store_true")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=shipment_add)

    p = shipping.add_parser("ship-dispatch", help="dispatch a planned shipment")
    p.add_argument("code")
    p.add_argument("--carrier")
    p.add_argument("--tracking")
    p.add_argument("--on")
    p.set_defaults(handler=shipment_dispatch)

    for name, handler, help_text, reason in (
        ("ship-deliver", shipment_deliver, "record delivery", False),
        ("ship-refuse", shipment_refuse, "record a refused delivery", True),
        ("ship-return", shipment_return, "record a returned shipment", True),
        ("ship-cancel", shipment_cancel, "cancel a planned shipment", False),
    ):
        p = shipping.add_parser(name, help=help_text)
        p.add_argument("code")
        if reason:
            p.add_argument("--reason")
        p.add_argument("--on")
        p.set_defaults(handler=handler)

    p = shipping.add_parser("ship-show", help="show one shipment")
    p.add_argument("code")
    p.set_defaults(handler=shipment_show)

    p = shipping.add_parser("shipments", help="list shipments")
    p.add_argument("--state")
    p.add_argument("--status")
    p.add_argument("--year", type=int)
    p.add_argument("--recipient")
    p.set_defaults(handler=shipment_list)

    p = shipping.add_parser("report", help="shipping compliance totals")
    p.add_argument("--year", type=int)
    p.add_argument("--on")
    p.set_defaults(handler=shipping_report)
