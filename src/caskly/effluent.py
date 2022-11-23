"""Effluent discharge permits, sampling and breach escalation.

The winery discharges treated wastewater under a permit that caps
the daily volume and sets quality limits -- biochemical oxygen
demand (BOD), suspended solids (TSS) and a pH band. Two different
kinds of rule meet here:

* Volume is preventive: a discharge that would take the day's
  total past the permit cap is refused outright, as is any
  discharge while the permit is draft, suspended or expired, or
  outside its term.
* Quality is detective: a lab sample is recorded as measured, and
  every parameter outside its limit becomes a breach row with a
  severity -- major when the measurement is more than half again
  the limit (or a full pH unit outside the band). Breaches are
  acknowledged, then resolved with the corrective action taken.

Escalation is automatic: when three breaches stand open at once
the permit suspends itself, and it can only be reinstated once
every breach is resolved, so a run of bad samples stops discharge
until the treatment plant is demonstrably fixed.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.errors import (
    InsufficientError,
    NotFoundError,
    TransitionError,
    ValidationError,
    conflict_or_validation,
)
from caskly.store import Store
from caskly.values import (
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)

PERMIT_STATUSES = ("draft", "active", "suspended", "expired")
BREACH_STATUSES = ("open", "acknowledged", "resolved")
PARAMETERS = ("bod", "tss", "ph")
AUTO_SUSPEND_OPEN_BREACHES = 3


def get_permit(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM discharge_permits WHERE code = ? COLLATE NOCASE",
        (ref,),
    )
    if row is None:
        raise NotFoundError(f"discharge permit {ref!r} not found")
    return row


def _open_breaches(store: Store, permit_id: int) -> int:
    return int(
        store.scalar(
            "SELECT COUNT(*) FROM effluent_breaches b"
            " JOIN effluent_samples s ON s.id = b.sample_id"
            " WHERE s.permit_id = ? AND b.status != 'resolved'",
            (permit_id,),
        )
    )


def _volume_on(store: Store, permit_id: int, day: str) -> int:
    return int(
        store.scalar(
            "SELECT COALESCE(SUM(volume_l), 0) FROM effluent_discharges"
            " WHERE permit_id = ? AND discharged_on = ?",
            (permit_id, day),
        )
    )


def permit_view(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    samples = int(
        store.scalar(
            "SELECT COUNT(*) FROM effluent_samples WHERE permit_id = ?",
            (row["id"],),
        )
    )
    breaching_samples = int(
        store.scalar(
            "SELECT COUNT(DISTINCT b.sample_id) FROM effluent_breaches b"
            " JOIN effluent_samples s ON s.id = b.sample_id"
            " WHERE s.permit_id = ?",
            (row["id"],),
        )
    )
    total_volume = int(
        store.scalar(
            "SELECT COALESCE(SUM(volume_l), 0) FROM effluent_discharges"
            " WHERE permit_id = ?",
            (row["id"],),
        )
    )
    open_breaches = _open_breaches(store, int(row["id"]))
    return {
        "code": row["code"],
        "authority": row["authority"],
        "discharge_point": row["discharge_point"],
        "status": row["status"],
        "starts_on": row["starts_on"],
        "ends_on": row["ends_on"],
        "max_daily_volume_l": int(row["max_daily_volume_l"]),
        "bod_limit_mg_l": format_scaled(int(row["bod_limit_x10"]), 10),
        "tss_limit_mg_l": format_scaled(int(row["tss_limit_x10"]), 10),
        "ph_min": format_scaled(int(row["ph_min_x100"]), 100),
        "ph_max": format_scaled(int(row["ph_max_x100"]), 100),
        "suspension_reason": row["suspension_reason"],
        "samples": samples,
        "samples_in_breach": breaching_samples,
        "compliance_percent": percent(samples - breaching_samples, samples),
        "open_breaches": open_breaches,
        "escalation": (
            "suspended"
            if row["status"] == "suspended"
            else "warning"
            if open_breaches
            else "none"
        ),
        "total_discharged_l": total_volume,
        "notes": row["notes"],
    }


def _breach_view(row: sqlite3.Row) -> dict[str, Any]:
    scale = 100 if row["parameter"] == "ph" else 10
    return {
        "id": int(row["id"]),
        "permit": row["permit_code"],
        "sampled_on": row["sampled_on"],
        "parameter": row["parameter"],
        "measured": format_scaled(int(row["measured_x"]), scale),
        "limit": row["limit_text"],
        "severity": row["severity"],
        "status": row["status"],
        "acknowledged_by": row["acknowledged_by"],
        "corrective_action": row["corrective_action"],
        "resolved_on": row["resolved_on"],
    }


def _audit(
    store: Store, actor: str, action: str, entity: str, row_id: int, **d: Any
) -> None:
    store.audit(actor, f"effluent.{action}", entity, row_id, d)


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def permit_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    authority = require_text(args.authority, "authority")
    point = require_text(args.discharge_point, "discharge-point")
    starts = parse_date(args.starts, "starts")
    ends = parse_date(args.ends, "ends")
    if ends <= starts:
        raise ValidationError("--ends must be after --starts")
    max_daily = require_int(args.max_daily_volume_l, "max-daily-volume-l", minimum=1)
    bod = parse_scaled(args.bod_limit, "bod-limit", 10, minimum=1)
    tss = parse_scaled(args.tss_limit, "tss-limit", 10, minimum=1)
    ph_min = parse_scaled(args.ph_min, "ph-min", 100, minimum=0, maximum=1400)
    ph_max = parse_scaled(args.ph_max, "ph-max", 100, minimum=0, maximum=1400)
    if ph_max <= ph_min:
        raise ValidationError("--ph-max must be above --ph-min")
    with store.write(args.actor):
        try:
            store.conn.execute(
                "INSERT INTO discharge_permits (code, authority,"
                " discharge_point, starts_on, ends_on,"
                " max_daily_volume_l, bod_limit_x10, tss_limit_x10,"
                " ph_min_x100, ph_max_x100, notes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    authority,
                    point,
                    starts.isoformat(),
                    ends.isoformat(),
                    max_daily,
                    bod,
                    tss,
                    ph_min,
                    ph_max,
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"discharge permit {code!r} already exists"
            ) from exc
        permit = get_permit(store, code)
        _audit(
            store,
            args.actor,
            "permit_add",
            "discharge_permits",
            int(permit["id"]),
            code=code,
        )
    return {"permit": permit_view(store, get_permit(store, code))}


def permit_activate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        permit = get_permit(store, args.code)
        if permit["status"] != "draft":
            raise TransitionError(
                f"permit {permit['code']} is {permit['status']};"
                " only a draft can be activated"
            )
        clash = store.one(
            "SELECT code FROM discharge_permits WHERE id != ?"
            " AND status = 'active' AND discharge_point = ? COLLATE NOCASE"
            " AND starts_on <= ? AND ends_on >= ?",
            (
                permit["id"],
                permit["discharge_point"],
                permit["ends_on"],
                permit["starts_on"],
            ),
        )
        if clash is not None:
            raise TransitionError(
                f"discharge point {permit['discharge_point']!r} already"
                f" has active permit {clash['code']} over overlapping dates"
            )
        store.conn.execute(
            "UPDATE discharge_permits SET status = 'active' WHERE id = ?",
            (permit["id"],),
        )
        _audit(
            store,
            args.actor,
            "activate",
            "discharge_permits",
            int(permit["id"]),
            code=permit["code"],
        )
    return {"permit": permit_view(store, get_permit(store, args.code))}


def permit_suspend(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reason = require_text(args.reason, "reason", max_len=1000)
    with store.write(args.actor):
        permit = get_permit(store, args.code)
        if permit["status"] != "active":
            raise TransitionError(
                f"permit {permit['code']} is {permit['status']};"
                " only an active permit can be suspended"
            )
        store.conn.execute(
            "UPDATE discharge_permits SET status = 'suspended',"
            " suspension_reason = ? WHERE id = ?",
            (reason, permit["id"]),
        )
        _audit(
            store,
            args.actor,
            "suspend",
            "discharge_permits",
            int(permit["id"]),
            reason=reason,
        )
    return {"permit": permit_view(store, get_permit(store, args.code))}


def permit_reinstate(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        permit = get_permit(store, args.code)
        if permit["status"] != "suspended":
            raise TransitionError(
                f"permit {permit['code']} is {permit['status']};"
                " only a suspended permit can be reinstated"
            )
        open_breaches = _open_breaches(store, int(permit["id"]))
        if open_breaches:
            raise TransitionError(
                f"permit {permit['code']} still has {open_breaches}"
                " unresolved breach(es); resolve them before reinstating"
            )
        store.conn.execute(
            "UPDATE discharge_permits SET status = 'active',"
            " suspension_reason = '' WHERE id = ?",
            (permit["id"],),
        )
        _audit(
            store,
            args.actor,
            "reinstate",
            "discharge_permits",
            int(permit["id"]),
            code=permit["code"],
        )
    return {"permit": permit_view(store, get_permit(store, args.code))}


def permit_expire_sweep(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    expired: list[str] = []
    with store.write(args.actor):
        rows = store.all(
            "SELECT * FROM discharge_permits"
            " WHERE status IN ('active', 'suspended') AND ends_on < ?"
            " ORDER BY ends_on, code",
            (as_of.isoformat(),),
        )
        for permit in rows:
            store.conn.execute(
                "UPDATE discharge_permits SET status = 'expired'" " WHERE id = ?",
                (permit["id"],),
            )
            _audit(
                store,
                args.actor,
                "expire",
                "discharge_permits",
                int(permit["id"]),
                code=permit["code"],
            )
            expired.append(str(permit["code"]))
    return {"as_of": as_of.isoformat(), "expired": expired}


def permit_show(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"permit": permit_view(store, get_permit(store, args.code))}


def permit_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM discharge_permits WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", PERMIT_STATUSES))
    rows = store.all(sql + " ORDER BY starts_on, code", tuple(params))
    views = []
    for row in rows:
        view = permit_view(store, row)
        views.append(
            {
                key: view[key]
                for key in (
                    "code",
                    "authority",
                    "discharge_point",
                    "status",
                    "starts_on",
                    "ends_on",
                    "max_daily_volume_l",
                    "open_breaches",
                    "compliance_percent",
                )
            }
        )
    return {"permits": views, "count": len(views)}


def _require_dischargeable(permit: sqlite3.Row, on: date, what: str) -> None:
    if permit["status"] != "active":
        raise TransitionError(
            f"permit {permit['code']} is {permit['status']};"
            f" {what} needs an active permit"
        )
    if not (
        date.fromisoformat(permit["starts_on"])
        <= on
        <= date.fromisoformat(permit["ends_on"])
    ):
        raise ValidationError(
            f"{what} date {on.isoformat()} is outside the permit term"
            f" {permit['starts_on']} to {permit['ends_on']}"
        )


def discharge_record(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    volume = require_int(args.volume_l, "volume-l", minimum=1)
    on = _on(args)
    with store.write(args.actor):
        permit = get_permit(store, args.permit)
        _require_dischargeable(permit, on, "discharge")
        already = _volume_on(store, int(permit["id"]), on.isoformat())
        cap = int(permit["max_daily_volume_l"])
        if already + volume > cap:
            raise InsufficientError(
                f"discharging {volume} L would take {on.isoformat()} to"
                f" {already + volume} L, above the permit cap of"
                f" {cap} L/day ({already} L already discharged)"
            )
        cursor = store.conn.execute(
            "INSERT INTO effluent_discharges (permit_id, discharged_on,"
            " volume_l, source, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                permit["id"],
                on.isoformat(),
                volume,
                optional_text(args.source, max_len=200),
                args.actor,
                now_iso(),
            ),
        )
        _audit(
            store,
            args.actor,
            "discharge",
            "effluent_discharges",
            int(cursor.lastrowid or 0),
            permit=permit["code"],
            volume_l=volume,
            day_total_l=already + volume,
        )
    return {
        "permit": permit_view(store, get_permit(store, args.permit)),
        "discharged_on": on.isoformat(),
        "volume_l": volume,
        "day_total_l": already + volume,
        "day_remaining_l": cap - already - volume,
    }


def discharge_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    permit = get_permit(store, args.permit)
    rows = store.all(
        "SELECT discharged_on, SUM(volume_l) AS volume_l, COUNT(*) AS n"
        " FROM effluent_discharges WHERE permit_id = ?"
        " GROUP BY discharged_on ORDER BY discharged_on",
        (permit["id"],),
    )
    days = [
        {
            "discharged_on": r["discharged_on"],
            "volume_l": int(r["volume_l"]),
            "discharges": int(r["n"]),
            "cap_percent": percent(
                int(r["volume_l"]), int(permit["max_daily_volume_l"])
            ),
        }
        for r in rows
    ]
    return {"permit": permit["code"], "days": days, "count": len(days)}


def sample_add(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    on = _on(args)
    bod = parse_scaled(args.bod, "bod", 10, minimum=0) if args.bod else None
    tss = parse_scaled(args.tss, "tss", 10, minimum=0) if args.tss else None
    ph = parse_scaled(args.ph, "ph", 100, minimum=0, maximum=1400) if args.ph else None
    if bod is None and tss is None and ph is None:
        raise ValidationError("a sample needs at least one of --bod, --tss or --ph")
    with store.write(args.actor):
        permit = get_permit(store, args.permit)
        if permit["status"] in ("draft", "expired"):
            raise TransitionError(
                f"permit {permit['code']} is {permit['status']};"
                " samples belong to an active or suspended permit"
            )
        if not (
            date.fromisoformat(permit["starts_on"])
            <= on
            <= date.fromisoformat(permit["ends_on"])
        ):
            raise ValidationError(
                f"sample date {on.isoformat()} is outside the permit"
                f" term {permit['starts_on']} to {permit['ends_on']}"
            )
        cursor = store.conn.execute(
            "INSERT INTO effluent_samples (permit_id, sampled_on,"
            " bod_x10, tss_x10, ph_x100, lab, actor, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                permit["id"],
                on.isoformat(),
                bod,
                tss,
                ph,
                optional_text(args.lab, max_len=200),
                args.actor,
                now_iso(),
            ),
        )
        sample_id = int(cursor.lastrowid or 0)
        breaches: list[dict[str, Any]] = []

        def breach(
            parameter: str, measured: int, limit_text: str, severity: str
        ) -> None:
            store.conn.execute(
                "INSERT INTO effluent_breaches (sample_id, parameter,"
                " measured_x, limit_text, severity, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (sample_id, parameter, measured, limit_text, severity, now_iso()),
            )
            breaches.append(
                {"parameter": parameter, "severity": severity, "limit": limit_text}
            )

        if bod is not None and bod > int(permit["bod_limit_x10"]):
            limit = int(permit["bod_limit_x10"])
            breach(
                "bod",
                bod,
                f"max {format_scaled(limit, 10)} mg/L",
                "major" if bod * 2 > limit * 3 else "minor",
            )
        if tss is not None and tss > int(permit["tss_limit_x10"]):
            limit = int(permit["tss_limit_x10"])
            breach(
                "tss",
                tss,
                f"max {format_scaled(limit, 10)} mg/L",
                "major" if tss * 2 > limit * 3 else "minor",
            )
        if ph is not None and not (
            int(permit["ph_min_x100"]) <= ph <= int(permit["ph_max_x100"])
        ):
            deviation = max(
                int(permit["ph_min_x100"]) - ph,
                ph - int(permit["ph_max_x100"]),
            )
            breach(
                "ph",
                ph,
                f"{format_scaled(int(permit['ph_min_x100']), 100)}-"
                f"{format_scaled(int(permit['ph_max_x100']), 100)}",
                "major" if deviation > 100 else "minor",
            )
        auto_suspended = False
        if (
            permit["status"] == "active"
            and _open_breaches(store, int(permit["id"])) >= AUTO_SUSPEND_OPEN_BREACHES
        ):
            store.conn.execute(
                "UPDATE discharge_permits SET status = 'suspended',"
                " suspension_reason = ? WHERE id = ?",
                (
                    f"auto-suspended: {AUTO_SUSPEND_OPEN_BREACHES} or"
                    " more unresolved breaches",
                    permit["id"],
                ),
            )
            auto_suspended = True
        _audit(
            store,
            args.actor,
            "sample",
            "effluent_samples",
            sample_id,
            permit=permit["code"],
            breaches=breaches,
            auto_suspended=auto_suspended,
        )
    return {
        "permit": permit_view(store, get_permit(store, args.permit)),
        "sampled_on": on.isoformat(),
        "breaches": breaches,
        "auto_suspended": auto_suspended,
    }


def breach_list(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT b.*, s.sampled_on, p.code AS permit_code"
        " FROM effluent_breaches b"
        " JOIN effluent_samples s ON s.id = b.sample_id"
        " JOIN discharge_permits p ON p.id = s.permit_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.permit:
        sql += " AND p.code = ? COLLATE NOCASE"
        params.append(args.permit)
    if args.status:
        sql += " AND b.status = ?"
        params.append(require_choice(args.status, "status", BREACH_STATUSES))
    if args.parameter:
        sql += " AND b.parameter = ?"
        params.append(require_choice(args.parameter, "parameter", PARAMETERS))
    rows = store.all(sql + " ORDER BY s.sampled_on, b.id", tuple(params))
    views = [_breach_view(r) for r in rows]
    return {"breaches": views, "count": len(views)}


def _get_breach(store: Store, breach_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT b.*, s.sampled_on, p.code AS permit_code"
        " FROM effluent_breaches b"
        " JOIN effluent_samples s ON s.id = b.sample_id"
        " JOIN discharge_permits p ON p.id = s.permit_id"
        " WHERE b.id = ?",
        (breach_id,),
    )
    if row is None:
        raise NotFoundError(f"effluent breach {breach_id} not found")
    return row


def breach_ack(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        breach = _get_breach(store, args.id)
        if breach["status"] != "open":
            raise TransitionError(
                f"breach {breach['id']} is {breach['status']};"
                " only an open breach can be acknowledged"
            )
        store.conn.execute(
            "UPDATE effluent_breaches SET status = 'acknowledged',"
            " acknowledged_by = ? WHERE id = ?",
            (args.actor, breach["id"]),
        )
        _audit(
            store,
            args.actor,
            "breach_ack",
            "effluent_breaches",
            int(breach["id"]),
            parameter=breach["parameter"],
        )
    return {"breach": _breach_view(_get_breach(store, args.id))}


def breach_resolve(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    action = require_text(args.corrective_action, "corrective-action", max_len=1000)
    on = _on(args)
    with store.write(args.actor):
        breach = _get_breach(store, args.id)
        if breach["status"] == "resolved":
            raise TransitionError(f"breach {breach['id']} is already resolved")
        if on < date.fromisoformat(breach["sampled_on"]):
            raise ValidationError("resolution date is before the sample was taken")
        store.conn.execute(
            "UPDATE effluent_breaches SET status = 'resolved',"
            " corrective_action = ?, resolved_on = ? WHERE id = ?",
            (action, on.isoformat(), breach["id"]),
        )
        _audit(
            store,
            args.actor,
            "breach_resolve",
            "effluent_breaches",
            int(breach["id"]),
            corrective_action=action,
        )
    return {"breach": _breach_view(_get_breach(store, args.id))}


def effluent_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    permits = store.all("SELECT * FROM discharge_permits ORDER BY code")
    by_status: dict[str, int] = {}
    for permit in permits:
        by_status[str(permit["status"])] = by_status.get(str(permit["status"]), 0) + 1
    samples = int(store.scalar("SELECT COUNT(*) FROM effluent_samples"))
    breaching = int(
        store.scalar("SELECT COUNT(DISTINCT sample_id) FROM effluent_breaches")
    )
    breaches = store.all("SELECT * FROM effluent_breaches")
    by_parameter: dict[str, dict[str, int]] = {}
    for breach in breaches:
        bucket = by_parameter.setdefault(
            str(breach["parameter"]),
            {"breaches": 0, "major": 0, "open": 0},
        )
        bucket["breaches"] += 1
        if breach["severity"] == "major":
            bucket["major"] += 1
        if breach["status"] != "resolved":
            bucket["open"] += 1
    total_volume = int(
        store.scalar("SELECT COALESCE(SUM(volume_l), 0) FROM effluent_discharges")
    )
    return {
        "permits": len(permits),
        "permits_by_status": by_status,
        "samples": samples,
        "samples_in_breach": breaching,
        "compliance_percent": percent(samples - breaching, samples),
        "breaches": len(breaches),
        "open_breaches": sum(1 for b in breaches if b["status"] != "resolved"),
        "by_parameter": by_parameter,
        "total_discharged_l": total_volume,
        "suspended": [
            {
                "code": p["code"],
                "reason": p["suspension_reason"],
                "open_breaches": _open_breaches(store, int(p["id"])),
            }
            for p in permits
            if p["status"] == "suspended"
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    eff = sub.add_parser(
        "effluent", help="discharge permits, sampling and breaches"
    ).add_subparsers(dest="effluent_command", required=True)

    p = eff.add_parser("permit-add", help="draft a discharge permit")
    p.add_argument("code")
    p.add_argument("--authority", required=True)
    p.add_argument("--discharge-point", required=True)
    p.add_argument("--starts", required=True)
    p.add_argument("--ends", required=True)
    p.add_argument("--max-daily-volume-l", required=True, type=int)
    p.add_argument("--bod-limit", required=True, help="mg/L")
    p.add_argument("--tss-limit", required=True, help="mg/L")
    p.add_argument("--ph-min", required=True)
    p.add_argument("--ph-max", required=True)
    p.add_argument("--notes")
    p.set_defaults(handler=permit_add)

    p = eff.add_parser("activate", help="activate a draft permit")
    p.add_argument("code")
    p.set_defaults(handler=permit_activate)

    p = eff.add_parser("suspend", help="suspend an active permit")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=permit_suspend)

    p = eff.add_parser("reinstate", help="reinstate a suspended permit")
    p.add_argument("code")
    p.set_defaults(handler=permit_reinstate)

    p = eff.add_parser("expire-sweep", help="expire past-term permits")
    p.add_argument("--as-of")
    p.set_defaults(handler=permit_expire_sweep)

    p = eff.add_parser("show", help="show a permit and its compliance")
    p.add_argument("code")
    p.set_defaults(handler=permit_show)

    p = eff.add_parser("list", help="list permits")
    p.add_argument("--status")
    p.set_defaults(handler=permit_list)

    p = eff.add_parser("discharge", help="record a discharge volume")
    p.add_argument("--permit", required=True)
    p.add_argument("--volume-l", required=True, type=int)
    p.add_argument("--source")
    p.add_argument("--on")
    p.set_defaults(handler=discharge_record)

    p = eff.add_parser("discharges", help="daily discharge totals")
    p.add_argument("--permit", required=True)
    p.set_defaults(handler=discharge_list)

    p = eff.add_parser("sample", help="record a lab sample, raising breaches")
    p.add_argument("--permit", required=True)
    p.add_argument("--bod", help="mg/L")
    p.add_argument("--tss", help="mg/L")
    p.add_argument("--ph")
    p.add_argument("--lab")
    p.add_argument("--on")
    p.set_defaults(handler=sample_add)

    p = eff.add_parser("breaches", help="list limit breaches")
    p.add_argument("--permit")
    p.add_argument("--status")
    p.add_argument("--parameter")
    p.set_defaults(handler=breach_list)

    p = eff.add_parser("breach-ack", help="acknowledge an open breach")
    p.add_argument("id", type=int)
    p.set_defaults(handler=breach_ack)

    p = eff.add_parser("breach-resolve", help="resolve a breach")
    p.add_argument("id", type=int)
    p.add_argument("--corrective-action", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=breach_resolve)

    p = eff.add_parser("report", help="compliance and breach totals")
    p.set_defaults(handler=effluent_report)
