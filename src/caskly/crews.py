"""Harvest crews, shifts and piece-rate pay.

Picking is paid work and the books should say what it cost. A crew
has members (pickers, drivers, a supervisor); a shift puts one crew
in one block for a timed stretch, optionally tied to the harvest
pick it produced, on one of three pay bases: piece rate per kilogram
picked, an hourly rate, or mixed -- the greater of the two, so a
slow block still pays a floor. Each member's entry on the shift
records kilograms and bins picked, hours if they differ from the
shift's net hours, and any bonus or deduction.

Entries are only taken while the shift is open, only for active
members of that crew, and when the shift is tied to a pick the
kilograms claimed cannot exceed what the pick actually weighed
without an explicit override -- pay cannot be claimed for fruit that
never arrived. Closing freezes the pay calculation; paying records
when and how. The report totals kilograms, hours, gross pay,
productivity and cost per kilogram per crew, member and block, and
flags anyone whose effective hourly rate fell below a floor.
"""

from __future__ import annotations

import argparse
import sqlite3
from typing import Any

from caskly.common import get_block
from caskly.errors import (
    ConflictError,
    NotFoundError,
    TransitionError,
    ValidationError,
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
    require_code,
    require_int,
    require_text,
)

ROLES = ("picker", "driver", "supervisor")
PAY_BASES = ("piece", "hourly", "mixed")
SHIFT_STATUSES = ("open", "closed", "paid", "cancelled")
MAX_SHIFT_MINUTES = 16 * 60


def _get_crew(store: Store, ref: str) -> sqlite3.Row:
    row = store.one(
        "SELECT * FROM crews WHERE code = ? COLLATE NOCASE OR id = ?",
        (ref, int(ref) if ref.isdigit() else -1),
    )
    if row is None:
        raise NotFoundError(f"no crew {ref!r}")
    return row


def _get_shift(store: Store, shift_id: int) -> sqlite3.Row:
    row = store.one(
        "SELECT s.*, c.code AS crew_code, b.code AS block_code"
        " FROM crew_shifts s JOIN crews c ON c.id = s.crew_id"
        " JOIN blocks b ON b.id = s.block_id WHERE s.id = ?",
        (shift_id,),
    )
    if row is None:
        raise NotFoundError(f"no crew shift {shift_id}")
    return row


def _members(store: Store, crew_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM crew_members WHERE crew_id = ? ORDER BY name", (crew_id,)
    )


def _entries(store: Store, shift_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT e.*, m.name AS member_name, m.role AS member_role"
        " FROM shift_entries e JOIN crew_members m ON m.id = e.member_id"
        " WHERE e.shift_id = ? ORDER BY m.name",
        (shift_id,),
    )


def _round_div(numerator: int, denominator: int) -> int:
    """Integer division rounded half-up, for non-negative money maths."""
    return (numerator * 2 + denominator) // (2 * denominator)


def entry_pay(shift: sqlite3.Row, entry: sqlite3.Row) -> dict[str, Any]:
    """Pay breakdown for one entry under the shift's pay basis."""
    net_minutes = (
        int(entry["hours_minutes"])
        if entry["hours_minutes"] is not None
        else int(shift["end_minute"])
        - int(shift["start_minute"])
        - int(shift["break_minutes"])
    )
    piece = _round_div(
        int(entry["kg_grams"]) * int(shift["piece_rate_cents_per_kg"]), 1000
    )
    hourly = _round_div(net_minutes * int(shift["hourly_rate_cents"]), 60)
    basis = str(shift["pay_basis"])
    base = (
        piece
        if basis == "piece"
        else hourly
        if basis == "hourly"
        else max(piece, hourly)
    )
    gross = base + int(entry["bonus_cents"]) - int(entry["deduction_cents"])
    effective = _round_div(gross * 60, net_minutes) if net_minutes > 0 else 0
    return {
        "member_id": int(entry["member_id"]),
        "member_name": entry["member_name"],
        "member_role": entry["member_role"],
        "kg": format_scaled(int(entry["kg_grams"]), 1000),
        "kg_grams": int(entry["kg_grams"]),
        "bins": int(entry["bins"]),
        "net_minutes": net_minutes,
        "piece_cents": piece,
        "hourly_cents": hourly,
        "base_cents": base,
        "bonus_cents": int(entry["bonus_cents"]),
        "deduction_cents": int(entry["deduction_cents"]),
        "gross_cents": gross,
        "gross": format_money(gross),
        "effective_hourly_cents": effective,
        "effective_hourly": format_money(effective),
        "kg_per_hour": (
            round(int(entry["kg_grams"]) / 1000 / (net_minutes / 60), 1)
            if net_minutes > 0
            else None
        ),
    }


def _shift_view(store: Store, shift: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(shift) or {}
    entries = [entry_pay(shift, e) for e in _entries(store, int(shift["id"]))]
    total_kg = sum(int(e["kg_grams"]) for e in entries)
    gross = sum(int(e["gross_cents"]) for e in entries)
    view["entries"] = entries
    view["entry_count"] = len(entries)
    view["total_kg"] = format_scaled(total_kg, 1000)
    view["gross_cents"] = gross
    view["gross"] = format_money(gross)
    view["cost_per_kg"] = (
        format_money(_round_div(gross * 1000, total_kg)) if total_kg else None
    )
    view["net_minutes"] = (
        int(shift["end_minute"])
        - int(shift["start_minute"])
        - int(shift["break_minutes"])
    )
    if shift["pick_id"] is not None:
        pick = store.one(
            "SELECT kg_grams FROM harvest_picks WHERE id = ?", (shift["pick_id"],)
        )
        if pick is not None:
            view["pick_kg"] = format_scaled(int(pick["kg_grams"]), 1000)
            view["claimed_share_pct"] = percent(total_kg, int(pick["kg_grams"]))
    return view


def _crew_view(store: Store, crew: sqlite3.Row) -> dict[str, Any]:
    view = row_dict(crew) or {}
    members = _members(store, int(crew["id"]))
    view["members"] = [row_dict(m) for m in members]
    view["active_members"] = sum(1 for m in members if m["status"] == "active")
    return view


def add_crew(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    name = require_text(args.name, "name", max_len=200)
    with store.write(args.actor):
        if (
            store.one("SELECT id FROM crews WHERE code = ? COLLATE NOCASE", (code,))
            is not None
        ):
            raise ConflictError(f"crew {code!r} already exists")
        cur = store.conn.execute(
            "INSERT INTO crews (code, name, leader, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                code,
                name,
                optional_text(args.leader, max_len=100),
                optional_text(args.notes),
                now_iso(),
            ),
        )
        crew_id = int(cur.lastrowid or 0)
        store.audit(args.actor, "crew.add", "crews", crew_id, {"code": code})
    return {"crew": _crew_view(store, _get_crew(store, code))}


def set_crew_status(
    store: Store, args: argparse.Namespace, status: str
) -> dict[str, Any]:
    crew = _get_crew(store, args.crew)
    if crew["status"] == status:
        raise TransitionError(f"crew {crew['code']} is already {status}")
    if status == "inactive":
        open_shifts = store.scalar(
            "SELECT COUNT(*) FROM crew_shifts WHERE crew_id = ?" " AND status = 'open'",
            (crew["id"],),
        )
        if open_shifts:
            raise ConflictError(
                f"crew {crew['code']} has {open_shifts} open shift(s);"
                " close them before deactivating"
            )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE crews SET status = ? WHERE id = ?", (status, crew["id"])
        )
        store.audit(args.actor, f"crew.{status}", "crews", int(crew["id"]))
    return {"crew": _crew_view(store, _get_crew(store, args.crew))}


def add_member(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    crew = _get_crew(store, args.crew)
    if crew["status"] != "active":
        raise TransitionError(f"crew {crew['code']} is inactive")
    name = require_text(args.name, "name", max_len=100)
    if args.role not in ROLES:
        raise ValidationError(f"role must be one of {ROLES}")
    joined = parse_date(args.joined_on, "joined-on") if args.joined_on else None
    with store.write(args.actor):
        clash = store.one(
            "SELECT id FROM crew_members WHERE crew_id = ?"
            " AND name = ? COLLATE NOCASE AND status = 'active'",
            (crew["id"], name),
        )
        if clash is not None:
            raise ConflictError(f"{name} is already an active member of {crew['code']}")
        cur = store.conn.execute(
            "INSERT INTO crew_members (crew_id, name, role, joined_on, notes,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                crew["id"],
                name,
                args.role,
                joined.isoformat() if joined else None,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        member_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "crew.member.add",
            "crew_members",
            member_id,
            {"crew": crew["code"], "name": name},
        )
    member = store.one("SELECT * FROM crew_members WHERE id = ?", (member_id,))
    return {"member": row_dict(member), "crew_code": crew["code"]}


def leave_member(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    member = store.one("SELECT * FROM crew_members WHERE id = ?", (args.member_id,))
    if member is None:
        raise NotFoundError(f"no crew member {args.member_id}")
    if member["status"] != "active":
        raise TransitionError(f"{member['name']} has already left")
    open_entry = store.one(
        "SELECT s.id FROM shift_entries e JOIN crew_shifts s ON s.id = e.shift_id"
        " WHERE e.member_id = ? AND s.status = 'open' LIMIT 1",
        (member["id"],),
    )
    if open_entry is not None:
        raise ConflictError(
            f"{member['name']} is on open shift {open_entry['id']};"
            " close it before they leave"
        )
    left = parse_date(args.on, "on") if args.on else None
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE crew_members SET status = 'left', left_on = ? WHERE id = ?",
            (left.isoformat() if left else None, member["id"]),
        )
        store.audit(args.actor, "crew.member.leave", "crew_members", int(member["id"]))
    updated = store.one("SELECT * FROM crew_members WHERE id = ?", (member["id"],))
    return {"member": row_dict(updated)}


def _parse_time(value: str, field: str) -> int:
    parts = value.strip().split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        raise ValidationError(f"{field} must be HH:MM")
    hour, minute = int(parts[0]), int(parts[1])
    if hour > 23 or minute > 59:
        raise ValidationError(f"{field} must be HH:MM within a day")
    return hour * 60 + minute


def add_shift(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    crew = _get_crew(store, args.crew)
    if crew["status"] != "active":
        raise TransitionError(f"crew {crew['code']} is inactive")
    block = get_block(store, args.block)
    worked_on = parse_date(args.on, "on")
    start = _parse_time(args.start, "start")
    end = _parse_time(args.end, "end")
    if end <= start:
        raise ValidationError("end must be after start on the same day")
    if end - start > MAX_SHIFT_MINUTES:
        raise ValidationError("a shift may not exceed 16 hours")
    break_minutes = require_int(args.break_minutes, "break-minutes", minimum=0)
    if break_minutes >= end - start:
        raise ValidationError("break must be shorter than the shift")
    if args.pay_basis not in PAY_BASES:
        raise ValidationError(f"pay-basis must be one of {PAY_BASES}")
    piece_rate = parse_money(args.piece_rate, "piece-rate") if args.piece_rate else 0
    hourly_rate = (
        parse_money(args.hourly_rate, "hourly-rate") if args.hourly_rate else 0
    )
    if args.pay_basis in ("piece", "mixed") and piece_rate <= 0:
        raise ValidationError(f"{args.pay_basis} pay needs a positive --piece-rate")
    if args.pay_basis in ("hourly", "mixed") and hourly_rate <= 0:
        raise ValidationError(f"{args.pay_basis} pay needs a positive --hourly-rate")
    pick = None
    if args.pick:
        pick = store.one("SELECT * FROM harvest_picks WHERE id = ?", (args.pick,))
        if pick is None:
            raise NotFoundError(f"no harvest pick {args.pick}")
        if int(pick["block_id"]) != int(block["id"]):
            raise ValidationError(f"pick {args.pick} is not from block {block['code']}")
        if str(pick["picked_on"]) != worked_on.isoformat():
            raise ValidationError(
                f"pick {args.pick} was picked on {pick['picked_on']},"
                f" not {worked_on}"
            )
    with store.write(args.actor):
        clash = store.one(
            "SELECT id FROM crew_shifts WHERE crew_id = ? AND worked_on = ?"
            " AND status != 'cancelled' AND start_minute < ? AND end_minute > ?",
            (crew["id"], worked_on.isoformat(), end, start),
        )
        if clash is not None:
            raise ConflictError(
                f"crew {crew['code']} already works shift {clash['id']}"
                f" overlapping {args.start}-{args.end} on {worked_on}"
            )
        cur = store.conn.execute(
            "INSERT INTO crew_shifts (crew_id, block_id, pick_id, worked_on,"
            " start_minute, end_minute, break_minutes, pay_basis,"
            " piece_rate_cents_per_kg, hourly_rate_cents, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                crew["id"],
                block["id"],
                int(pick["id"]) if pick is not None else None,
                worked_on.isoformat(),
                start,
                end,
                break_minutes,
                args.pay_basis,
                piece_rate,
                hourly_rate,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        shift_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "crew.shift.add",
            "crew_shifts",
            shift_id,
            {"crew": crew["code"], "block": block["code"]},
        )
    return {"shift": _shift_view(store, _get_shift(store, shift_id))}


def add_entry(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    shift = _get_shift(store, args.shift_id)
    if shift["status"] != "open":
        raise TransitionError(
            f"shift {shift['id']} is {shift['status']};"
            " entries are taken while it is open"
        )
    member = store.one(
        "SELECT * FROM crew_members WHERE id = ? OR (crew_id = ?"
        " AND name = ? COLLATE NOCASE)",
        (
            int(args.member) if str(args.member).isdigit() else -1,
            shift["crew_id"],
            args.member,
        ),
    )
    if member is None or int(member["crew_id"]) != int(shift["crew_id"]):
        raise NotFoundError(f"no member {args.member!r} in crew {shift['crew_code']}")
    if member["status"] != "active":
        raise TransitionError(f"{member['name']} has left the crew")
    kg_grams = parse_scaled(args.kg, "kg", 1000, minimum=0) if args.kg else 0
    if (
        shift["pay_basis"] in ("piece", "mixed")
        and member["role"] == "picker"
        and kg_grams == 0
    ):
        raise ValidationError("a picker on piece pay needs --kg picked")
    bins = require_int(args.bins, "bins", minimum=0)
    hours_minutes = None
    if args.hours:
        hours_minutes = parse_scaled(args.hours, "hours", 60, minimum=1)
        if hours_minutes > int(shift["end_minute"]) - int(shift["start_minute"]):
            raise ValidationError("entry hours exceed the shift length")
    bonus = parse_money(args.bonus, "bonus") if args.bonus else 0
    deduction = parse_money(args.deduction, "deduction") if args.deduction else 0
    if bonus < 0 or deduction < 0:
        raise ValidationError("bonus and deduction cannot be negative")
    with store.write(args.actor):
        if (
            store.one(
                "SELECT id FROM shift_entries WHERE shift_id = ? AND member_id = ?",
                (shift["id"], member["id"]),
            )
            is not None
        ):
            raise ConflictError(
                f"{member['name']} already has an entry on shift {shift['id']}"
            )
        if shift["pick_id"] is not None and kg_grams and not args.allow_over:
            pick = store.one(
                "SELECT kg_grams FROM harvest_picks WHERE id = ?",
                (shift["pick_id"],),
            )
            claimed = int(
                store.scalar(
                    "SELECT COALESCE(SUM(kg_grams), 0) FROM shift_entries"
                    " WHERE shift_id = ?",
                    (shift["id"],),
                )
                or 0
            )
            if pick is not None and claimed + kg_grams > int(pick["kg_grams"]):
                raise ConflictError(
                    f"entries would claim {format_scaled(claimed + kg_grams, 1000)} kg"
                    f" but pick {shift['pick_id']} weighed"
                    f" {format_scaled(int(pick['kg_grams']), 1000)} kg"
                    " (pass --allow-over if the pick weight is wrong)"
                )
        cur = store.conn.execute(
            "INSERT INTO shift_entries (shift_id, member_id, kg_grams, bins,"
            " hours_minutes, bonus_cents, deduction_cents, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                shift["id"],
                member["id"],
                kg_grams,
                bins,
                hours_minutes,
                bonus,
                deduction,
                optional_text(args.notes),
                now_iso(),
            ),
        )
        entry_id = int(cur.lastrowid or 0)
        store.audit(
            args.actor,
            "crew.shift.entry",
            "shift_entries",
            entry_id,
            {"shift": int(shift["id"]), "member": member["name"]},
        )
    view = _shift_view(store, _get_shift(store, args.shift_id))
    entry = next(e for e in view["entries"] if e["member_id"] == int(member["id"]))
    return {"entry": entry, "shift_gross": view["gross"], "total_kg": view["total_kg"]}


def close_shift(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    shift = _get_shift(store, args.shift_id)
    if shift["status"] != "open":
        raise TransitionError(f"shift {shift['id']} is {shift['status']}")
    entries = _entries(store, int(shift["id"]))
    if not entries:
        raise ConflictError(f"shift {shift['id']} has no entries to close")
    floor = parse_money(args.min_hourly, "min-hourly") if args.min_hourly else 0
    pays = [entry_pay(shift, e) for e in entries]
    below = [
        {"member_name": p["member_name"], "effective_hourly": p["effective_hourly"]}
        for p in pays
        if floor and int(p["effective_hourly_cents"]) < floor
    ]
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE crew_shifts SET status = 'closed' WHERE id = ?", (shift["id"],)
        )
        store.audit(
            args.actor,
            "crew.shift.close",
            "crew_shifts",
            int(shift["id"]),
            {"gross_cents": sum(int(p["gross_cents"]) for p in pays)},
        )
    view = _shift_view(store, _get_shift(store, args.shift_id))
    view["below_floor"] = below
    return {"shift": view}


def pay_shift(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    shift = _get_shift(store, args.shift_id)
    if shift["status"] != "closed":
        raise TransitionError(
            f"shift {shift['id']} is {shift['status']}; only a closed shift is paid"
        )
    paid_on = parse_date(args.on, "on")
    if paid_on < parse_date(str(shift["worked_on"])):
        raise ValidationError("paid-on is before the shift was worked")
    reference = require_text(args.reference, "reference", max_len=100)
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE crew_shifts SET status = 'paid', paid_on = ?,"
            " pay_reference = ? WHERE id = ?",
            (paid_on.isoformat(), reference, shift["id"]),
        )
        store.audit(
            args.actor,
            "crew.shift.pay",
            "crew_shifts",
            int(shift["id"]),
            {"reference": reference},
        )
    return {"shift": _shift_view(store, _get_shift(store, args.shift_id))}


def cancel_shift(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    shift = _get_shift(store, args.shift_id)
    if shift["status"] != "open":
        raise TransitionError(f"shift {shift['id']} is {shift['status']}")
    if _entries(store, int(shift["id"])):
        raise ConflictError(
            f"shift {shift['id']} has entries; close and pay it,"
            " or it is real work that happened"
        )
    with store.write(args.actor):
        store.conn.execute(
            "UPDATE crew_shifts SET status = 'cancelled' WHERE id = ?",
            (shift["id"],),
        )
        store.audit(args.actor, "crew.shift.cancel", "crew_shifts", int(shift["id"]))
    return {"shift": _shift_view(store, _get_shift(store, args.shift_id))}


def list_crews(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    rows = store.all("SELECT * FROM crews ORDER BY code")
    return {"crews": [_crew_view(store, row) for row in rows]}


def show_crew(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"crew": _crew_view(store, _get_crew(store, args.crew))}


def list_shifts(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT s.*, c.code AS crew_code, b.code AS block_code"
        " FROM crew_shifts s JOIN crews c ON c.id = s.crew_id"
        " JOIN blocks b ON b.id = s.block_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if args.crew:
        sql += " AND s.crew_id = ?"
        params.append(_get_crew(store, args.crew)["id"])
    if args.status:
        if args.status not in SHIFT_STATUSES:
            raise ValidationError(f"status must be one of {SHIFT_STATUSES}")
        sql += " AND s.status = ?"
        params.append(args.status)
    rows = store.all(sql + " ORDER BY s.worked_on DESC, s.id DESC", tuple(params))
    return {"shifts": [_shift_view(store, row) for row in rows]}


def show_shift(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {"shift": _shift_view(store, _get_shift(store, args.shift_id))}


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = (
        "SELECT s.*, c.code AS crew_code, b.code AS block_code"
        " FROM crew_shifts s JOIN crews c ON c.id = s.crew_id"
        " JOIN blocks b ON b.id = s.block_id"
        " WHERE s.status IN ('closed', 'paid')"
    )
    params: list[Any] = []
    if args.season:
        sql += " AND substr(s.worked_on, 1, 4) = ?"
        params.append(
            str(require_int(args.season, "season", minimum=1900, maximum=2100))
        )
    shifts = store.all(sql + " ORDER BY s.worked_on, s.id", tuple(params))
    floor = parse_money(args.min_hourly, "min-hourly") if args.min_hourly else 0
    by_crew: dict[str, dict[str, Any]] = {}
    by_member: dict[str, dict[str, Any]] = {}
    by_block: dict[str, dict[str, Any]] = {}
    below_floor: list[dict[str, Any]] = []
    total_gross = 0
    total_kg = 0
    unpaid = 0
    for shift in shifts:
        for entry in _entries(store, int(shift["id"])):
            pay = entry_pay(shift, entry)
            gross = int(pay["gross_cents"])
            kg = int(pay["kg_grams"])
            total_gross += gross
            total_kg += kg
            if shift["status"] == "closed":
                unpaid += gross
            for bucket, key in (
                (by_crew, str(shift["crew_code"])),
                (by_member, str(pay["member_name"])),
                (by_block, str(shift["block_code"])),
            ):
                agg = bucket.setdefault(
                    key,
                    {"kg_grams": 0, "gross_cents": 0, "net_minutes": 0, "entries": 0},
                )
                agg["kg_grams"] += kg
                agg["gross_cents"] += gross
                agg["net_minutes"] += int(pay["net_minutes"])
                agg["entries"] += 1
            if floor and int(pay["effective_hourly_cents"]) < floor:
                below_floor.append(
                    {
                        "shift_id": int(shift["id"]),
                        "worked_on": shift["worked_on"],
                        "member_name": pay["member_name"],
                        "effective_hourly": pay["effective_hourly"],
                    }
                )

    def finish(bucket: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for key in sorted(bucket):
            agg = bucket[key]
            out.append(
                {
                    "name": key,
                    "entries": agg["entries"],
                    "kg": format_scaled(int(agg["kg_grams"]), 1000),
                    "hours": round(int(agg["net_minutes"]) / 60, 1),
                    "gross": format_money(int(agg["gross_cents"])),
                    "gross_cents": int(agg["gross_cents"]),
                    "cost_per_kg": (
                        format_money(
                            _round_div(
                                int(agg["gross_cents"]) * 1000, int(agg["kg_grams"])
                            )
                        )
                        if agg["kg_grams"]
                        else None
                    ),
                    "kg_per_hour": (
                        round(
                            int(agg["kg_grams"])
                            / 1000
                            / (int(agg["net_minutes"]) / 60),
                            1,
                        )
                        if agg["net_minutes"]
                        else None
                    ),
                }
            )
        return out

    return {
        "season": args.season,
        "shifts": len(shifts),
        "total_kg": format_scaled(total_kg, 1000),
        "total_gross": format_money(total_gross),
        "total_gross_cents": total_gross,
        "unpaid_gross": format_money(unpaid),
        "overall_cost_per_kg": (
            format_money(_round_div(total_gross * 1000, total_kg)) if total_kg else None
        ),
        "by_crew": finish(by_crew),
        "by_member": finish(by_member),
        "by_block": finish(by_block),
        "below_floor": below_floor,
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    crew = sub.add_parser("crew", help="harvest crews and pay").add_subparsers(
        dest="crew_command", required=True
    )
    p = crew.add_parser("add", help="register a crew")
    p.add_argument("code")
    p.add_argument("--name", required=True)
    p.add_argument("--leader")
    p.add_argument("--notes")
    p.set_defaults(handler=add_crew)
    p = crew.add_parser("list", help="list crews and members")
    p.set_defaults(handler=list_crews)
    p = crew.add_parser("show", help="show one crew")
    p.add_argument("crew")
    p.set_defaults(handler=show_crew)
    for name, status in (("deactivate", "inactive"), ("activate", "active")):
        p = crew.add_parser(name, help=f"mark a crew {status}")
        p.add_argument("crew")
        p.set_defaults(handler=lambda s, a, st=status: set_crew_status(s, a, st))
    p = crew.add_parser("member", help="add a crew member")
    p.add_argument("crew")
    p.add_argument("--name", required=True)
    p.add_argument("--role", default="picker", choices=ROLES)
    p.add_argument("--joined-on")
    p.add_argument("--notes")
    p.set_defaults(handler=add_member)
    p = crew.add_parser("leave", help="mark a member as left")
    p.add_argument("member_id", type=int)
    p.add_argument("--on")
    p.set_defaults(handler=leave_member)
    p = crew.add_parser("shift", help="open a crew shift in a block")
    p.add_argument("crew")
    p.add_argument("--block", required=True)
    p.add_argument("--on", required=True, help="YYYY-MM-DD")
    p.add_argument("--start", required=True, help="HH:MM")
    p.add_argument("--end", required=True, help="HH:MM")
    p.add_argument("--break-minutes", type=int, default=0)
    p.add_argument("--pay-basis", default="piece", choices=PAY_BASES)
    p.add_argument("--piece-rate", help="USD per kg")
    p.add_argument("--hourly-rate", help="USD per hour")
    p.add_argument("--pick", type=int, help="harvest pick this shift produced")
    p.add_argument("--notes")
    p.set_defaults(handler=add_shift)
    p = crew.add_parser("entry", help="record a member's work on a shift")
    p.add_argument("shift_id", type=int)
    p.add_argument("--member", required=True, help="member id or name")
    p.add_argument("--kg", help="kilograms picked")
    p.add_argument("--bins", type=int, default=0)
    p.add_argument("--hours", help="hours worked if not the full shift")
    p.add_argument("--bonus", help="USD")
    p.add_argument("--deduction", help="USD")
    p.add_argument("--allow-over", action="store_true")
    p.add_argument("--notes")
    p.set_defaults(handler=add_entry)
    p = crew.add_parser("close", help="close a shift, freezing pay")
    p.add_argument("shift_id", type=int)
    p.add_argument("--min-hourly", help="flag effective rates below this USD/hour")
    p.set_defaults(handler=close_shift)
    p = crew.add_parser("pay", help="mark a closed shift paid")
    p.add_argument("shift_id", type=int)
    p.add_argument("--on", required=True)
    p.add_argument("--reference", required=True)
    p.set_defaults(handler=pay_shift)
    p = crew.add_parser("cancel", help="cancel an empty open shift")
    p.add_argument("shift_id", type=int)
    p.set_defaults(handler=cancel_shift)
    p = crew.add_parser("shifts", help="list shifts")
    p.add_argument("--crew")
    p.add_argument("--status", choices=SHIFT_STATUSES)
    p.set_defaults(handler=list_shifts)
    p = crew.add_parser("show-shift", help="show one shift with pay")
    p.add_argument("shift_id", type=int)
    p.set_defaults(handler=show_shift)
    p = crew.add_parser("report", help="season pay and productivity report")
    p.add_argument("--season", type=int)
    p.add_argument("--min-hourly", help="flag effective rates below this USD/hour")
    p.set_defaults(handler=report)
