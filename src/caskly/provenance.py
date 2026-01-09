"""Provenance: chain of custody for individual fine bottles.

Library stock counts bottles; provenance vouches for one bottle.
When a single old bottle changes hands for serious money, the
buyer is really buying its history: who held it, where it slept,
and whether anyone who knows the estate's glass, capsule and
etching has actually looked at it. Counterfeits thrive exactly
where that history is a story instead of a record, so this module
keeps the record:

* A bottle is issued a serial at bottling or release -- wine,
  vintage, format, closure -- and starts life in the estate's
  custody. The serial is the identity; everything else hangs
  off it.
* Custody moves only by recorded transfer, and a transfer must
  name the current custodian as the sender. A bottle cannot be
  sold by someone the record says does not hold it, cannot be
  transferred to its current holder, and cannot travel backwards
  in time. Gaps longer than two years between custody events
  are flagged, because an undocumented decade is where a fake
  is born.
* Storage attestations record where the bottle slept and at what
  temperature; a custodian attesting to a warm garage has said
  something the next buyer deserves to know.
* Authenticity checks are per feature -- capsule, label, glass,
  fill level, cork branding, etching -- each pass, suspect or
  fail, by a named checker. A fail disputes the bottle at once
  and freezes transfers; a suspect flags it. Verification needs
  at least three distinct features passed with no outstanding
  suspect or fail, so one glance at a label never mints a
  certificate.
* A dispute is resolved on the record: genuine returns the
  bottle to circulation, counterfeit retires the serial forever
  so it can never be reissued to a real bottle.
* The report carries disputed and flagged bottles, custody
  gaps, warm storage, and old bottles nobody has verified.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import (
    deci_field,
    entity_auditor,
    insert_row,
    int_field,
    on_date,
    resolve_ref,
)
from caskly.errors import TransitionError, ValidationError, conflict_or_validation
from caskly.store import Store, row_dict
from caskly.values import (
    format_scaled,
    now_iso,
    optional_text,
    parse_date,
    percent,
    require_choice,
    require_code,
    require_text,
)

BOTTLE_STATUSES = (
    "cellared",
    "in_circulation",
    "verified",
    "flagged",
    "disputed",
    "retired",
)
EVENT_KINDS = ("issue", "transfer", "storage", "dispute", "resolution")
CHECK_KINDS = ("capsule", "label", "glass", "fill", "cork", "etching")
CHECK_RESULTS = ("pass", "suspect", "fail")
FORMATS_ML = (375, 750, 1500, 3000, 6000, 9000)
GAP_DAYS = 730
WARM_DECI = 180  # 18.0 C; above this a cellar is a cupboard
COLD_DECI = 50  # 5.0 C; below this corks and wine both suffer
VERIFY_FEATURES = 3

_audit = entity_auditor("provenance")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def authenticity_score(
    passed_features: int, suspect: int, failed: int, gap_days: int, warm: int
) -> int:
    """Score a bottle's paper trail 0-100. Pure and unit-testable.

    Feature coverage is worth half the score, an unbroken custody
    chain a quarter, and clean storage the rest; a single failed
    feature zeroes the bottle however pretty the paperwork is,
    because that is what a counterfeit with good documents is.
    """
    if failed > 0:
        return 0
    score = min(passed_features, len(CHECK_KINDS)) * 50 // len(CHECK_KINDS)
    score += (
        25 if gap_days <= GAP_DAYS else max(0, 25 - (gap_days - GAP_DAYS) // 365 * 5)
    )
    score += max(0, 25 - warm * 10)
    score -= suspect * 10
    return max(0, min(100, score))


def get_bottle(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, "SELECT * FROM provenance_bottles", ref, "bottle")


def _events(store: Store, bottle_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM provenance_events WHERE bottle_id = ?"
        " ORDER BY occurred_on, id",
        (bottle_id,),
    )


def _checks(store: Store, bottle_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM provenance_checks WHERE bottle_id = ?"
        " ORDER BY checked_on, id",
        (bottle_id,),
    )


def _custodian(events: list[sqlite3.Row]) -> str:
    holder = ""
    for event in events:
        if event["kind"] in ("issue", "transfer") and event["to_party"]:
            holder = str(event["to_party"])
    return holder


def _latest_checks(checks: list[sqlite3.Row]) -> dict[str, sqlite3.Row]:
    latest: dict[str, sqlite3.Row] = {}
    for check in checks:
        latest[str(check["kind"])] = check
    return latest


def _max_gap_days(events: list[sqlite3.Row], as_of: date) -> int:
    custody = [e for e in events if e["kind"] in ("issue", "transfer", "storage")]
    if not custody:
        return 0
    dates = [parse_date(str(e["occurred_on"])) for e in custody]
    gaps = [(b - a).days for a, b in zip(dates, dates[1:], strict=False)]
    gaps.append((as_of - dates[-1]).days)
    return max(gaps) if gaps else 0


def bottle_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    data = row_dict(row) or {}
    events = _events(store, int(row["id"]))
    checks = _checks(store, int(row["id"]))
    latest = _latest_checks(checks)
    passed = sum(1 for c in latest.values() if c["result"] == "pass")
    suspect = sum(1 for c in latest.values() if c["result"] == "suspect")
    failed = sum(1 for c in latest.values() if c["result"] == "fail")
    warm = sum(
        1
        for e in events
        if e["kind"] == "storage"
        and e["temp_deci"] is not None
        and (int(e["temp_deci"]) > WARM_DECI or int(e["temp_deci"]) < COLD_DECI)
    )
    gap = _max_gap_days(events, today)
    data["custodian"] = _custodian(events)
    data["events"] = len(events)
    data["transfers"] = sum(1 for e in events if e["kind"] == "transfer")
    data["features_passed"] = passed
    data["features_checked"] = len(latest)
    data["authenticity_score"] = authenticity_score(passed, suspect, failed, gap, warm)
    data["max_gap_days"] = gap
    flags: list[str] = []
    if gap > GAP_DAYS and row["status"] not in ("retired",):
        flags.append("custody-gap")
    if warm:
        flags.append("poor-storage")
    if suspect:
        flags.append("suspect-features")
    if failed:
        flags.append("failed-features")
    if (
        row["status"] in ("cellared", "in_circulation")
        and (today - parse_date(str(row["bottled_on"]))).days > 3650
        and passed < VERIFY_FEATURES
    ):
        flags.append("old-unverified")
    data["flags"] = flags
    return data


def _record_event(
    store: Store,
    bottle_id: int,
    kind: str,
    occurred_on: date,
    from_party: str = "",
    to_party: str = "",
    location: str = "",
    temp_deci: int | None = None,
    notes: str = "",
) -> int:
    return insert_row(
        store,
        "provenance_events",
        bottle_id=bottle_id,
        kind=kind,
        from_party=from_party,
        to_party=to_party,
        location=location,
        temp_deci=temp_deci,
        occurred_on=occurred_on.isoformat(),
        notes=notes,
        created_at=now_iso(),
    )


def issue_bottle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    vintage = int_field(args.vintage, "vintage", minimum=1900, maximum=2100)
    format_ml = int_field(args.format_ml, "format-ml", minimum=1, maximum=30000)
    _check(
        format_ml in FORMATS_ML,
        f"format-ml {format_ml} is not a provenance format {list(FORMATS_ML)}",
    )
    bottled_on = parse_date(args.bottled_on, "bottled-on")
    _check(
        bottled_on.year >= vintage,
        "bottled-on precedes the vintage; the wine did not exist yet",
    )
    custodian = require_text(args.custodian, "custodian")
    with store.write(args.actor):
        try:
            bottle_id = insert_row(
                store,
                "provenance_bottles",
                code=code,
                wine=require_text(args.wine, "wine"),
                vintage=vintage,
                format_ml=format_ml,
                closure=optional_text(args.closure),
                bottled_on=bottled_on.isoformat(),
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"bottle serial {code} already exists"
            ) from exc
        _record_event(
            store,
            bottle_id,
            "issue",
            bottled_on,
            to_party=custodian,
            location=optional_text(args.location),
        )
        _audit(
            store,
            args.actor,
            "issue",
            "provenance_bottles",
            bottle_id,
            code=code,
            wine=args.wine,
            vintage=vintage,
            custodian=custodian,
        )
    return {"bottle": bottle_view(store, get_bottle(store, code), bottled_on)}


def _live_bottle(store: Store, ref: str, verb: str) -> sqlite3.Row:
    row = get_bottle(store, ref)
    if row["status"] in ("disputed", "retired"):
        raise TransitionError(
            f"bottle {row['code']} is {row['status']}; it cannot {verb}"
            " until the record says otherwise"
        )
    return row


def transfer_bottle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _live_bottle(store, args.code, "change hands")
    events = _events(store, int(row["id"]))
    holder = _custodian(events)
    sender = require_text(args.from_party, "from")
    receiver = require_text(args.to_party, "to")
    _check(
        sender.casefold() == holder.casefold(),
        f"{sender} does not hold {row['code']}; the record says {holder} does",
    )
    _check(
        receiver.casefold() != holder.casefold(),
        "a transfer to the current custodian moves nothing",
    )
    occurred_on = on_date(args)
    last = max(parse_date(str(e["occurred_on"])) for e in events)
    _check(
        occurred_on >= last,
        f"transfer dated {occurred_on} precedes the last custody"
        f" event {last}; bottles do not travel backwards in time",
    )
    with store.write(args.actor):
        _record_event(
            store,
            int(row["id"]),
            "transfer",
            occurred_on,
            from_party=holder,
            to_party=receiver,
            location=optional_text(args.location),
            notes=optional_text(args.notes),
        )
        if row["status"] == "cellared":
            store.conn.execute(
                "UPDATE provenance_bottles SET status = 'in_circulation'"
                " WHERE id = ?",
                (int(row["id"]),),
            )
        _audit(
            store,
            args.actor,
            "transfer",
            "provenance_bottles",
            int(row["id"]),
            code=row["code"],
            from_party=holder,
            to_party=receiver,
        )
    return {"bottle": bottle_view(store, get_bottle(store, args.code), occurred_on)}


def attest_storage(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = _live_bottle(store, args.code, "attest storage")
    events = _events(store, int(row["id"]))
    holder = _custodian(events)
    attester = require_text(args.custodian, "custodian")
    _check(
        attester.casefold() == holder.casefold(),
        f"only the custodian {holder} attests where {row['code']} sleeps",
    )
    temp = deci_field(args.temp_c, "temp-c", 500, minimum=-100)
    occurred_on = on_date(args)
    with store.write(args.actor):
        _record_event(
            store,
            int(row["id"]),
            "storage",
            occurred_on,
            from_party=holder,
            to_party=holder,
            location=require_text(args.location, "location"),
            temp_deci=temp,
            notes=optional_text(args.notes),
        )
        _audit(
            store,
            args.actor,
            "storage",
            "provenance_bottles",
            int(row["id"]),
            code=row["code"],
            location=args.location,
            temp_c=format_scaled(temp, 10) if temp is not None else None,
        )
    return {"bottle": bottle_view(store, get_bottle(store, args.code), occurred_on)}


def record_check(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_bottle(store, args.code)
    if row["status"] == "retired":
        raise TransitionError(f"bottle {row['code']} is retired; its serial is dead")
    kind = require_choice(args.kind, "kind", CHECK_KINDS)
    result = require_choice(args.result, "result", CHECK_RESULTS)
    checked_on = on_date(args)
    _check(
        checked_on >= parse_date(str(row["bottled_on"])),
        "checked-on precedes bottling",
    )
    with store.write(args.actor):
        insert_row(
            store,
            "provenance_checks",
            bottle_id=int(row["id"]),
            kind=kind,
            result=result,
            checker=require_text(args.checker, "checker"),
            checked_on=checked_on.isoformat(),
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        latest = _latest_checks(_checks(store, int(row["id"])))
        results = [str(c["result"]) for c in latest.values()]
        passed = results.count("pass")
        if "fail" in results:
            status = "disputed"
        elif "suspect" in results:
            status = "flagged"
        elif passed >= VERIFY_FEATURES:
            status = "verified"
        elif row["status"] in ("disputed", "flagged", "verified"):
            status = "in_circulation"
        else:
            status = str(row["status"])
        store.conn.execute(
            "UPDATE provenance_bottles SET status = ? WHERE id = ?",
            (status, int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            "check",
            "provenance_bottles",
            int(row["id"]),
            code=row["code"],
            kind=kind,
            result=result,
            status=status,
        )
    return {"bottle": bottle_view(store, get_bottle(store, args.code), checked_on)}


def resolve_dispute(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_bottle(store, args.code)
    if row["status"] not in ("disputed", "flagged"):
        raise TransitionError(
            f"bottle {row['code']} is {row['status']};"
            " only a disputed or flagged bottle resolves"
        )
    outcome = require_choice(args.outcome, "outcome", ("genuine", "counterfeit"))
    reason = require_text(args.reason, "reason")
    occurred_on = on_date(args)
    with store.write(args.actor):
        _record_event(
            store,
            int(row["id"]),
            "resolution",
            occurred_on,
            notes=f"{outcome}: {reason}",
        )
        if outcome == "counterfeit":
            # The failed checks stay on the record and the serial
            # dies with the fake, so it can never dress a real
            # bottle -- or another fake -- later.
            store.conn.execute(
                "UPDATE provenance_bottles SET status = 'retired' WHERE id = ?",
                (int(row["id"]),),
            )
        else:
            # A genuine verdict clears the suspect/fail findings:
            # they are superseded by pass checks from the resolver,
            # keeping the original findings visible in history.
            latest = _latest_checks(_checks(store, int(row["id"])))
            for kind, check in latest.items():
                if check["result"] in ("suspect", "fail"):
                    insert_row(
                        store,
                        "provenance_checks",
                        bottle_id=int(row["id"]),
                        kind=kind,
                        result="pass",
                        checker=require_text(args.checker, "checker"),
                        checked_on=occurred_on.isoformat(),
                        notes=f"cleared on resolution: {reason}",
                        created_at=now_iso(),
                    )
            latest = _latest_checks(_checks(store, int(row["id"])))
            passed = sum(1 for c in latest.values() if c["result"] == "pass")
            status = "verified" if passed >= VERIFY_FEATURES else "in_circulation"
            store.conn.execute(
                "UPDATE provenance_bottles SET status = ? WHERE id = ?",
                (status, int(row["id"])),
            )
        _audit(
            store,
            args.actor,
            "resolve",
            "provenance_bottles",
            int(row["id"]),
            code=row["code"],
            outcome=outcome,
            reason=reason,
        )
    return {"bottle": bottle_view(store, get_bottle(store, args.code), occurred_on)}


def list_bottles(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM provenance_bottles WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", BOTTLE_STATUSES))
    if args.wine:
        sql += " AND wine = ? COLLATE NOCASE"
        params.append(args.wine)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY vintage, code", tuple(params))
    return {"bottles": [bottle_view(store, row, as_of) for row in rows]}


def show_bottle(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_bottle(store, args.code)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    events = []
    for event in _events(store, int(row["id"])):
        data = row_dict(event) or {}
        temp = data.pop("temp_deci")
        data["temp_c"] = format_scaled(int(temp), 10) if temp is not None else None
        events.append(data)
    return {
        "bottle": bottle_view(store, row, as_of),
        "chain": events,
        "checks": [row_dict(c) for c in _checks(store, int(row["id"]))],
    }


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "statuses": list(BOTTLE_STATUSES),
        "event_kinds": list(EVENT_KINDS),
        "check_kinds": list(CHECK_KINDS),
        "check_results": list(CHECK_RESULTS),
        "formats_ml": list(FORMATS_ML),
        "verify_features": VERIFY_FEATURES,
        "gap_days": GAP_DAYS,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all("SELECT * FROM provenance_bottles ORDER BY vintage, code")
    views = [bottle_view(store, row, as_of) for row in rows]
    live = [v for v in views if v["status"] != "retired"]
    return {
        "as_of": as_of.isoformat(),
        "bottles": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in BOTTLE_STATUSES},
        "verified_pct": percent(
            sum(1 for v in live if v["status"] == "verified"), len(live)
        ),
        "mean_score": (
            round(sum(v["authenticity_score"] for v in live) / len(live), 1)
            if live
            else 0.0
        ),
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "provenance", help="bottle provenance: serials, custody, authenticity"
    ).add_subparsers(dest="provenance_command", required=True)
    p = top.add_parser("issue", help="issue a serial to one bottle")
    p.add_argument("code")
    p.add_argument("--wine", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--format-ml", default="750")
    p.add_argument("--closure")
    p.add_argument("--bottled-on", required=True)
    p.add_argument("--custodian", required=True)
    p.add_argument("--location")
    p.add_argument("--notes")
    p.set_defaults(handler=issue_bottle)
    p = top.add_parser("transfer", help="record a change of custody")
    p.add_argument("code")
    p.add_argument("--from", dest="from_party", required=True)
    p.add_argument("--to", dest="to_party", required=True)
    p.add_argument("--location")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=transfer_bottle)
    p = top.add_parser("storage", help="custodian attests storage conditions")
    p.add_argument("code")
    p.add_argument("--custodian", required=True)
    p.add_argument("--location", required=True)
    p.add_argument("--temp-c")
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=attest_storage)
    p = top.add_parser("check", help="record one authenticity feature check")
    p.add_argument("code")
    p.add_argument("--kind", required=True, choices=CHECK_KINDS)
    p.add_argument("--result", required=True, choices=CHECK_RESULTS)
    p.add_argument("--checker", required=True)
    p.add_argument("--on")
    p.add_argument("--notes")
    p.set_defaults(handler=record_check)
    p = top.add_parser("resolve", help="resolve a disputed or flagged bottle")
    p.add_argument("code")
    p.add_argument("--outcome", required=True, choices=("genuine", "counterfeit"))
    p.add_argument("--checker", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=resolve_dispute)
    p = top.add_parser("list", help="list provenance bottles")
    p.add_argument("--status", choices=BOTTLE_STATUSES)
    p.add_argument("--wine")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_bottles)
    p = top.add_parser("show", help="one bottle with chain and checks")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_bottle)
    p = top.add_parser("kinds", help="statuses, check kinds, thresholds")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="disputes, gaps and verification cover")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
