"""Cold chain: temperature loggers riding with shipped wine.

A container of fine wine can cook on a dock in an afternoon, and
the damage is invisible at delivery -- so the logger, not the
driver's word, decides whether a shipment is accepted:

* Each wine class ships under a contract: a temperature band, a
  hard freeze floor and heat ceiling no reading may cross, and an
  excursion budget in degree-hours -- brief warmth is forgiven,
  sustained warmth is not, and the integral is what counts.
* Readings are integrated against the clock, not counted: a
  reading holds until the next one, gaps longer than four logger
  intervals are flagged and only credited up to that cap (a dead
  logger must not launder a hot week into one mild reading), and
  coverage is measured against the readings the transit time and
  interval promise.
* Mean kinetic temperature (the Arrhenius-weighted average the
  pharmaceutical cold chain uses) summarises the thermal history
  in one number that punishes spikes the arithmetic mean hides.
* Disposition is earned: acceptance needs the excursion inside
  budget, no hard-limit breach and enough coverage, or a recorded
  override; quarantine holds the wine for a sensory recheck whose
  verdict releases or rejects it; rejection and over-budget
  excursions open a carrier claim bounded by the declared value
  and a thirty-day window from arrival.
"""

from __future__ import annotations

import argparse
import math
import sqlite3
from datetime import date, datetime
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
    "in-transit",
    "arrived",
    "accepted",
    "quarantined",
    "rejected",
    "claimed",
    "closed",
)
# class -> (band low x10 C, band high x10 C, freeze floor x10,
#           heat ceiling x10, excursion budget degree-hours x10)
CLASSES: dict[str, tuple[int, int, int, int, int]] = {
    "fine-red": (120, 180, -20, 300, 240),
    "white-aromatic": (80, 140, -20, 250, 160),
    "sparkling": (60, 120, -20, 250, 120),
    "fortified": (120, 200, -50, 350, 480),
    "bulk": (100, 200, -50, 350, 720),
}
GAP_INTERVALS = 4  # a reading is credited at most this many intervals
MIN_COVERAGE_PCT = 80
CLAIM_WINDOW_DAYS = 30
ACTIVATION_J_MOL = 83_144  # conventional MKT activation energy
GAS_CONSTANT = 8.314

_audit = entity_auditor("coldchain")
_fmt = format_scaled


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def _status(row: sqlite3.Row, allowed: tuple[str, ...], what: str) -> None:
    if row["status"] not in allowed:
        raise TransitionError(f"shipment {row['code']} is {row['status']}; {what}")


def get_shipment(store: Store, ref: str) -> sqlite3.Row:
    return by_code(store, "coldchain_shipments", ref, "shipment")


def _readings(store: Store, shipment_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM coldchain_readings WHERE shipment_id = ?"
        " ORDER BY recorded_at, id",
        (shipment_id,),
    )


def parse_moment(value: str, field: str = "at") -> datetime:
    """Parse a local ISO datetime; anything else is unusable input.

    ``fromisoformat`` raising ``ValueError`` is the one failure
    mode here and it is not swallowed: it becomes the typed
    validation error (exit 2) every bad field gets, with the
    expected shape named. Offset-bearing values parse but are
    then refused below -- logger time is local, by convention.
    """
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        raise ValidationError(
            f"{field} must be an ISO datetime (YYYY-MM-DDTHH:MM)"
        ) from None
    _check(moment.tzinfo is None, f"{field} is recorded in local time, no offset")
    return moment.replace(second=0, microsecond=0)


def excursion_degree_hours_x10(
    readings: list[tuple[datetime, int]],
    low_x10: int,
    high_x10: int,
    interval_minutes: int,
) -> tuple[int, int, int]:
    """Integrate out-of-band exposure; returns (above, below, gaps).

    Each reading holds until the next, credited for at most
    ``GAP_INTERVALS`` intervals; the last reading holds for one
    interval. Degree-hours are returned in tenths, rounded.
    """
    cap_hours = GAP_INTERVALS * interval_minutes / 60
    above = below = 0.0
    gaps = 0
    for index, (moment, temp_x10) in enumerate(readings):
        if index + 1 < len(readings):
            hours = (readings[index + 1][0] - moment).total_seconds() / 3600
            if hours > cap_hours:
                gaps += 1
                hours = cap_hours
        else:
            hours = interval_minutes / 60
        if temp_x10 > high_x10:
            above += (temp_x10 - high_x10) / 10 * hours
        elif temp_x10 < low_x10:
            below += (low_x10 - temp_x10) / 10 * hours
    return round(above * 10), round(below * 10), gaps


def mean_kinetic_c_x10(temps_x10: list[int]) -> int | None:
    """Arrhenius mean kinetic temperature, in tenths of a degree."""
    if not temps_x10:
        return None
    exponent = -ACTIVATION_J_MOL / GAS_CONSTANT
    mean = sum(math.exp(exponent / (t / 10 + 273.15)) for t in temps_x10)
    mean /= len(temps_x10)
    kelvin = exponent / math.log(mean)
    return round((kelvin - 273.15) * 10)


def _stats(store: Store, row: sqlite3.Row) -> dict[str, Any]:
    rows = _readings(store, int(row["id"]))
    readings = [
        (datetime.fromisoformat(str(r["recorded_at"])), int(r["temp_c_x10"]))
        for r in rows
    ]
    low, high, floor, ceiling, budget = CLASSES[str(row["wine_class"])]
    above, below, gaps = excursion_degree_hours_x10(
        readings, low, high, int(row["interval_minutes"])
    )
    temps = [t for _moment, t in readings]
    departed = parse_date(str(row["departed_on"]))
    end = parse_date(str(row["arrived_on"])) if row["arrived_on"] else date.today()
    transit_minutes = max((end - departed).days, 0) * 24 * 60
    expected = max(transit_minutes // int(row["interval_minutes"]), 1)
    return {
        "readings": len(rows),
        "expected_readings": expected,
        "coverage_pct": min(percent(len(rows), expected), 100.0),
        "min_c": _fmt(min(temps), 10) if temps else None,
        "max_c": _fmt(max(temps), 10) if temps else None,
        "mean_kinetic_c": (
            _fmt(mkt, 10) if (mkt := mean_kinetic_c_x10(temps)) is not None else None
        ),
        "excursion_above_degree_hours": _fmt(above, 10),
        "excursion_below_degree_hours": _fmt(below, 10),
        "excursion_degree_hours": _fmt(above + below, 10),
        "excursion_budget_degree_hours": _fmt(budget, 10),
        "over_budget": above + below > budget,
        "freeze_breach": bool(temps) and min(temps) < floor,
        "heat_breach": bool(temps) and max(temps) > ceiling,
        "logger_gaps": gaps,
        "_above_x10": above,
        "_below_x10": below,
    }


def shipment_flags(row: sqlite3.Row, stats: dict[str, Any], today: date) -> list[str]:
    flags: list[str] = []
    if stats["over_budget"]:
        flags.append("excursion-over-budget")
    if stats["freeze_breach"]:
        flags.append("freeze-breach")
    if stats["heat_breach"]:
        flags.append("heat-breach")
    if stats["logger_gaps"]:
        flags.append("logger-gaps")
    if row["status"] == "in-transit" and today > parse_date(str(row["eta_on"])):
        flags.append("past-eta")
    if row["status"] == "quarantined" and row["recheck_on"]:
        if today > parse_date(str(row["recheck_on"])):
            flags.append("recheck-overdue")
    if row["status"] in ("arrived", "quarantined", "rejected") and row["arrived_on"]:
        age = (today - parse_date(str(row["arrived_on"]))).days
        if age > CLAIM_WINDOW_DAYS and not row["claim_cents"]:
            flags.append("claim-window-closed")
    return flags


def shipment_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    stats = _stats(store, row)
    data = row_dict(row) or {}
    for field in list(data):
        if field.endswith("_cents"):
            value = data.pop(field)
            data[field[: -len("_cents")]] = (
                None if value is None else format_money(int(value))
            )
    low, high, floor, ceiling, _budget = CLASSES[str(row["wine_class"])]
    data["band_c"] = [_fmt(low, 10), _fmt(high, 10)]
    data["freeze_floor_c"] = _fmt(floor, 10)
    data["heat_ceiling_c"] = _fmt(ceiling, 10)
    flags = shipment_flags(row, stats, today)
    data.update({k: v for k, v in stats.items() if not k.startswith("_")})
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
            f"UPDATE coldchain_shipments SET {assignments} WHERE id = ?",  # noqa: S608
            (*columns.values(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            action,
            "coldchain_shipments",
            int(row["id"]),
            code=row["code"],
            **(audit or {}),
        )
    return {
        "shipment": shipment_view(store, get_shipment(store, str(row["code"])), as_of)
    }


def register_shipment(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    wine_class = require_choice(args.wine_class, "wine-class", tuple(CLASSES))
    cases = int_field(args.cases, "cases", minimum=1, maximum=100_000)
    interval = int_field(
        args.interval_minutes, "interval-minutes", minimum=5, maximum=240
    )
    departed = on_date(args)
    eta = parse_date(args.eta, "eta")
    _check(eta >= departed, "the ETA precedes departure")
    declared = parse_money(args.declared_value, "declared-value")
    _check(declared > 0, "declared-value must be positive")
    with store.write(args.actor):
        try:
            shipment_id = insert_row(
                store,
                "coldchain_shipments",
                code=code,
                wine_class=wine_class,
                carrier=require_text(args.carrier, "carrier"),
                origin=require_text(args.origin, "origin"),
                destination=require_text(args.destination, "destination"),
                cases=cases,
                logger_id=require_code(args.logger, "logger"),
                interval_minutes=interval,
                declared_value_cents=declared,
                departed_on=departed.isoformat(),
                eta_on=eta.isoformat(),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"shipment {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "coldchain.register",
            "coldchain_shipments",
            shipment_id,
            code=code,
            wine_class=wine_class,
            cases=cases,
        )
    return {"shipment": shipment_view(store, get_shipment(store, code), departed)}


def reading(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_shipment(store, args.code)
    _status(row, ("in-transit", "arrived"), "readings land before disposition")
    moment = parse_moment(args.at)
    departed = parse_date(str(row["departed_on"]))
    _check(
        moment.date() >= departed,
        f"reading {moment} predates departure {departed}",
    )
    if row["arrived_on"]:
        _check(
            moment.date() <= parse_date(str(row["arrived_on"])),
            "reading postdates arrival; the logger stopped at the dock",
        )
    temp = parse_scaled(args.temp_c, "temp-c", 10, minimum=-300, maximum=600)
    humidity = (
        int_field(args.humidity_pct, "humidity-pct", minimum=0, maximum=100)
        if args.humidity_pct
        else None
    )
    with store.write(args.actor):
        try:
            insert_row(
                store,
                "coldchain_readings",
                shipment_id=int(row["id"]),
                recorded_at=moment.isoformat(timespec="minutes"),
                temp_c_x10=temp,
                humidity_pct=humidity,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"a reading already stands at {moment} on {row['code']}"
            ) from exc
        _audit(
            store,
            args.actor,
            "coldchain.reading",
            "coldchain_shipments",
            int(row["id"]),
            code=row["code"],
            at=moment.isoformat(timespec="minutes"),
            temp_c=_fmt(temp, 10),
        )
    return {"shipment": shipment_view(store, get_shipment(store, args.code))}


def arrive(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_shipment(store, args.code)
    _status(row, ("in-transit",), "only an in-transit shipment arrives")
    arrived = on_date(args)
    _check(
        arrived >= parse_date(str(row["departed_on"])),
        "arrival precedes departure",
    )
    stats = _stats(store, row)
    _check(
        stats["readings"] > 0 or bool(optional_text(args.override)),
        "no logger readings; arrival without evidence needs an --override",
    )
    return _save(
        store,
        args,
        row,
        "coldchain.arrive",
        arrived,
        audit={"readings": stats["readings"]},
        status="arrived",
        arrived_on=arrived.isoformat(),
        override_reason=optional_text(args.override) or row["override_reason"],
    )


def disposition(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_shipment(store, args.code)
    _status(row, ("arrived",), "disposition follows arrival")
    decided = on_date(args)
    _check(
        decided >= parse_date(str(row["arrived_on"])),
        "disposition precedes arrival",
    )
    stats = _stats(store, row)
    override = optional_text(args.override)
    if args.outcome == "accepted":
        problems = []
        if stats["over_budget"]:
            problems.append(
                f"excursion {stats['excursion_degree_hours']} degree-hours"
                f" is past the {stats['excursion_budget_degree_hours']} budget"
            )
        if stats["freeze_breach"]:
            problems.append("a reading crossed the freeze floor")
        if stats["heat_breach"]:
            problems.append("a reading crossed the heat ceiling")
        if stats["coverage_pct"] < MIN_COVERAGE_PCT:
            problems.append(
                f"logger coverage {stats['coverage_pct']}% is under"
                f" {MIN_COVERAGE_PCT}%"
            )
        _check(
            not problems or bool(override),
            "; ".join(problems) + " -- quarantine it or record an --override",
        )
        columns: dict[str, Any] = {"status": "accepted"}
    elif args.outcome == "quarantined":
        _check(args.recheck is not None, "quarantine declares --recheck")
        recheck = parse_date(args.recheck, "recheck")
        _check(recheck > decided, "the recheck follows the quarantine")
        _check(
            (recheck - decided).days <= 90,
            "a recheck more than 90 days out is storage, not quarantine",
        )
        columns = {"status": "quarantined", "recheck_on": recheck.isoformat()}
    else:
        columns = {
            "status": "rejected",
            "decision_reason": require_text(args.reason, "reason"),
        }
    columns["decided_on"] = decided.isoformat()
    if override:
        columns["override_reason"] = override
    return _save(
        store,
        args,
        row,
        f"coldchain.{args.outcome}",
        decided,
        audit={"excursion_degree_hours": stats["excursion_degree_hours"]},
        **columns,
    )


def release(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_shipment(store, args.code)
    _status(row, ("quarantined",), "only quarantined wine is released")
    decided = on_date(args)
    _check(
        decided >= parse_date(str(row["recheck_on"])),
        f"the recheck is {row['recheck_on']}; the wine rests until then",
    )
    note = require_text(args.sensory, "sensory")
    outcome = "accepted" if args.verdict == "pass" else "rejected"
    return _save(
        store,
        args,
        row,
        f"coldchain.{outcome}",
        decided,
        audit={"sensory": note},
        status=outcome,
        decided_on=decided.isoformat(),
        decision_reason=note,
    )


def claim(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_shipment(store, args.code)
    _status(
        row,
        ("arrived", "quarantined", "rejected", "accepted"),
        "a claim follows arrival",
    )
    _check(not row["claim_cents"], "a claim already stands on this shipment")
    stats = _stats(store, row)
    _check(
        stats["over_budget"]
        or stats["freeze_breach"]
        or stats["heat_breach"]
        or row["status"] == "rejected",
        "nothing to claim: the excursion stayed inside budget and"
        " no hard limit was crossed",
    )
    claimed = on_date(args)
    arrived = parse_date(str(row["arrived_on"]))
    _check(claimed >= arrived, "the claim precedes arrival")
    _check(
        (claimed - arrived).days <= CLAIM_WINDOW_DAYS,
        f"claimed {(claimed - arrived).days} days after arrival;"
        f" carriers allow {CLAIM_WINDOW_DAYS}",
    )
    amount = parse_money(args.amount, "amount")
    _check(amount > 0, "amount must be positive")
    _check(
        amount <= int(row["declared_value_cents"]),
        f"claim {format_money(amount)} is past the declared value"
        f" {format_money(int(row['declared_value_cents']))}",
    )
    return _save(
        store,
        args,
        row,
        "coldchain.claim",
        claimed,
        audit={"amount": format_money(amount)},
        status="claimed",
        claim_cents=amount,
        claimed_on=claimed.isoformat(),
        decision_reason=require_text(args.reason, "reason"),
    )


def settle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_shipment(store, args.code)
    _status(row, ("claimed",), "settlement follows a claim")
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
        "coldchain.settle",
        settled,
        audit={"amount": format_money(amount)},
        status="closed",
        settled_cents=amount,
        settled_on=settled.isoformat(),
    )


def list_shipments(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM coldchain_shipments WHERE 1 = 1"
    params: list[Any] = []
    for value, column, choices in (
        (args.status, "status", STATUSES),
        (args.wine_class, "wine_class", tuple(CLASSES)),
        (args.carrier, "carrier", ()),
    ):
        if value:
            sql += f" AND {column} = ?"
            params.append(require_choice(value, column, choices) if choices else value)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY departed_on, id", tuple(params))
    return {"shipments": [shipment_view(store, row, as_of) for row in rows]}


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "classes": {
            name: {
                "band_c": [_fmt(low, 10), _fmt(high, 10)],
                "freeze_floor_c": _fmt(floor, 10),
                "heat_ceiling_c": _fmt(ceiling, 10),
                "excursion_budget_degree_hours": _fmt(budget, 10),
            }
            for name, (low, high, floor, ceiling, budget) in CLASSES.items()
        },
        "min_coverage_pct": MIN_COVERAGE_PCT,
        "claim_window_days": CLAIM_WINDOW_DAYS,
        "gap_credit_intervals": GAP_INTERVALS,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all("SELECT * FROM coldchain_shipments ORDER BY departed_on, id")
    views = [shipment_view(store, row, as_of) for row in rows]
    return {
        "as_of": as_of.isoformat(),
        "shipments": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in STATUSES},
        "cases": sum(int(r["cases"]) for r in rows),
        "over_budget": sum(1 for v in views if v["over_budget"]),
        "declared_value": format_money(
            sum(int(r["declared_value_cents"]) for r in rows)
        ),
        "claimed": format_money(sum(int(r["claim_cents"] or 0) for r in rows)),
        "settled": format_money(sum(int(r["settled_cents"] or 0) for r in rows)),
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "coldchain", help="cold chain: logger excursions and disposition"
    ).add_subparsers(dest="coldchain_command", required=True)
    p = top.add_parser("register", help="register a shipment and its logger")
    p.add_argument("code")
    p.add_argument("--wine-class", required=True, choices=tuple(CLASSES))
    p.add_argument("--carrier", required=True)
    p.add_argument("--origin", required=True)
    p.add_argument("--destination", required=True)
    p.add_argument("--cases", required=True)
    p.add_argument("--logger", required=True)
    p.add_argument("--interval-minutes", required=True)
    p.add_argument("--declared-value", required=True)
    p.add_argument("--eta", required=True)
    p.add_argument("--on", help="departed YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=register_shipment)
    p = top.add_parser("reading", help="record one logger reading")
    p.add_argument("code")
    p.add_argument("--at", required=True, help="YYYY-MM-DDTHH:MM")
    p.add_argument("--temp-c", required=True)
    p.add_argument("--humidity-pct")
    p.add_argument("--notes")
    p.set_defaults(handler=reading)
    p = top.add_parser("arrive", help="record arrival at destination")
    p.add_argument("code")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="arrived YYYY-MM-DD")
    p.set_defaults(handler=arrive)
    p = top.add_parser("disposition", help="accept, quarantine or reject")
    p.add_argument("code")
    p.add_argument(
        "--outcome", required=True, choices=("accepted", "quarantined", "rejected")
    )
    p.add_argument("--recheck", help="sensory recheck date for quarantine")
    p.add_argument("--reason", help="rejection reason")
    p.add_argument("--override", help="recorded reason for crossing a rule")
    p.add_argument("--on", help="decided YYYY-MM-DD")
    p.set_defaults(handler=disposition)
    p = top.add_parser("release", help="sensory verdict on quarantined wine")
    p.add_argument("code")
    p.add_argument("--verdict", required=True, choices=("pass", "fail"))
    p.add_argument("--sensory", required=True, help="tasting note")
    p.add_argument("--on", help="decided YYYY-MM-DD")
    p.set_defaults(handler=release)
    p = top.add_parser("claim", help="claim against the carrier")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--on", help="claimed YYYY-MM-DD")
    p.set_defaults(handler=claim)
    p = top.add_parser("settle", help="record the carrier settlement")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--on", help="settled YYYY-MM-DD")
    p.set_defaults(handler=settle)
    p = top.add_parser("list", help="list shipments")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--wine-class", choices=tuple(CLASSES))
    p.add_argument("--carrier")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_shipments)
    p = top.add_parser("kinds", help="class bands and budgets")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="cold chain across shipments")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
