"""Library wine: the estate's own aged bottles, held back on purpose.

Every serious estate keeps some of each good vintage back -- the
library or museum stock that proves, a decade later, what the wine
became. That stock is easy to lose track of and easier to sell too
cheap, so this module keeps the bargain exact:

* A holding is one wine, one vintage, one bottle format, laid down
  on a date with a release-not-before date and an estimated value
  per bottle. The vintage cannot postdate the laying down, and the
  release date cannot precede it.
* Holdings are inspected on a calendar the findings set: a sound
  inspection (low ullage, no seepage) earns twelve months, a watch
  verdict six, and a re-cork verdict none -- the bottles are due
  work now, and releases from a re-cork-due holding are refused
  until a later inspection clears them, because selling a seeping
  bottle under the estate's name costs more than the bottle.
* Condemned bottles found at inspection leave the count at once;
  they are never quietly sold.
* A release draws bottles at a price. Releasing before the
  release-not-before date, or more than a fifth under the current
  estimate, needs a recorded override reason -- the two moments a
  library quietly stops being an asset.
* Revaluation moves the estimate with a reason attached, so the
  appreciation from laying down to today is arithmetic, not memory.
* Withdrawal (estate use, donation, breakage) empties what remains
  under a reason; an exhausted or withdrawn holding is closed.
* The report carries bottles and estimated value on hand, release
  revenue, overdue inspections, re-cork-due holdings and the
  oldest vintage still sleeping.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date
from typing import Any

from caskly.common import entity_auditor, insert_row, int_field, on_date, resolve_ref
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

STATUSES = ("holding", "releasing", "exhausted", "withdrawn")
OPEN_STATUSES = ("holding", "releasing")
FORMATS_ML = (375, 750, 1500, 3000, 6000)
CHANNELS = ("cellar_door", "club", "trade", "auction", "restaurant")
VERDICTS = ("sound", "watch", "recork_due")
# Ullage (mm from cork to wine) bands: sound up to here, watch to
# the second, re-cork beyond it. Seepage share bands likewise.
ULLAGE_SOUND_MM_X10 = 150
ULLAGE_WATCH_MM_X10 = 300
SEEPAGE_WATCH_PCT = 2
SEEPAGE_RECORK_PCT = 10
# Months until the next inspection each verdict earns.
INSPECTION_MONTHS = {"sound": 12, "watch": 6, "recork_due": 0}
# A release may undercut the estimate by at most this percent
# without a recorded override.
RELEASE_DISCOUNT_PCT = 20
MAX_BOTTLES = 100_000

_audit = entity_auditor("library")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def _add_months(day: date, months: int) -> date:
    year = day.year + (day.month - 1 + months) // 12
    month = (day.month - 1 + months) % 12 + 1
    try:
        return date(year, month, day.day)
    except ValueError:  # 31st into a shorter month
        return date(year, month, 28)


def get_holding(store: Store, ref: str) -> sqlite3.Row:
    return resolve_ref(store, "SELECT * FROM library_holdings", ref, "library holding")


def _on_hand(row: sqlite3.Row) -> int:
    return (
        int(row["bottles_laid"])
        - int(row["bottles_released"])
        - int(row["bottles_condemned"])
        - int(row["bottles_withdrawn"])
    )


def _inspections(store: Store, holding_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM library_inspections WHERE holding_id = ?"
        " ORDER BY inspected_on, id",
        (holding_id,),
    )


def _releases(store: Store, holding_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM library_releases WHERE holding_id = ?"
        " ORDER BY released_on, id",
        (holding_id,),
    )


def verdict_for(ullage_mm_x10: int, sampled: int, seeping: int) -> str:
    """The verdict findings earn, worst signal wins.

    Pure arithmetic over scaled integers so the bands can be unit
    tested without a database: ullage past the watch band, or more
    than a tenth of the sample seeping, is re-cork work; anything
    past sound is a watch.
    """
    seepage_pct_x100 = seeping * 10000 // sampled if sampled else 0
    if (
        ullage_mm_x10 > ULLAGE_WATCH_MM_X10
        or seepage_pct_x100 > SEEPAGE_RECORK_PCT * 100
    ):
        return "recork_due"
    if (
        ullage_mm_x10 > ULLAGE_SOUND_MM_X10
        or seepage_pct_x100 > SEEPAGE_WATCH_PCT * 100
    ):
        return "watch"
    return "sound"


def holding_view(
    store: Store, row: sqlite3.Row, as_of: date | None = None
) -> dict[str, Any]:
    today = as_of or date.today()
    data = row_dict(row) or {}
    for field in list(data):
        if field.endswith("_cents"):
            value = data.pop(field)
            data[field[: -len("_cents")]] = (
                None if value is None else format_money(int(value))
            )
    on_hand = _on_hand(row)
    estimate = int(row["estimate_cents"])
    original = int(row["original_estimate_cents"])
    data["bottles_on_hand"] = on_hand
    data["value_on_hand"] = format_money(on_hand * estimate)
    data["appreciation_pct"] = percent(estimate - original, original)
    data["age_years"] = today.year - int(row["vintage"])
    inspections = _inspections(store, int(row["id"]))
    releases = _releases(store, int(row["id"]))
    data["inspections"] = len(inspections)
    data["releases"] = len(releases)
    data["release_revenue"] = format_money(
        sum(int(r["bottles"]) * int(r["price_cents"]) for r in releases)
    )
    flags: list[str] = []
    if inspections:
        last = inspections[-1]
        data["last_verdict"] = last["verdict"]
        data["last_inspected_on"] = last["inspected_on"]
        due = _add_months(
            parse_date(str(last["inspected_on"])),
            INSPECTION_MONTHS[str(last["verdict"])],
        )
        data["next_inspection_due"] = due.isoformat()
        if row["status"] in OPEN_STATUSES and today > due:
            flags.append("inspection-overdue")
        if last["verdict"] == "recork_due" and row["status"] in OPEN_STATUSES:
            flags.append("recork-due")
    elif row["status"] in OPEN_STATUSES:
        data["last_verdict"] = None
        due = _add_months(parse_date(str(row["laid_down_on"])), 12)
        data["next_inspection_due"] = due.isoformat()
        if today > due:
            flags.append("inspection-overdue")
    if (
        row["status"] in OPEN_STATUSES
        and today >= parse_date(str(row["release_not_before"]))
        and on_hand
    ):
        flags.append("release-window-open")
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
            f"UPDATE library_holdings SET {assignments} WHERE id = ?",  # noqa: S608
            (*columns.values(), int(row["id"])),
        )
        _audit(
            store,
            args.actor,
            action,
            "library_holdings",
            int(row["id"]),
            code=row["code"],
            **(audit or {}),
        )
    return {"holding": holding_view(store, get_holding(store, str(row["code"])), as_of)}


def _open(row: sqlite3.Row, what: str) -> None:
    if row["status"] not in OPEN_STATUSES:
        raise TransitionError(f"holding {row['code']} is {row['status']}; {what}")


def add_holding(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    vintage = int_field(args.vintage, "vintage", minimum=1900, maximum=2100)
    format_ml = int_field(args.format_ml, "format-ml", minimum=1, maximum=30000)
    _check(
        format_ml in FORMATS_ML,
        f"format-ml {format_ml} is not a library format {list(FORMATS_ML)}",
    )
    bottles = int_field(args.bottles, "bottles", minimum=1, maximum=MAX_BOTTLES)
    estimate = parse_money(args.estimate, "estimate")
    _check(estimate > 0, "estimate must be positive")
    laid = on_date(args)
    _check(
        vintage <= laid.year,
        f"vintage {vintage} postdates laying down in {laid.year}",
    )
    release_from = parse_date(args.release_not_before, "release-not-before")
    _check(
        release_from >= laid,
        "release-not-before precedes the laying down",
    )
    with store.write(args.actor):
        try:
            holding_id = insert_row(
                store,
                "library_holdings",
                code=code,
                wine=require_text(args.wine, "wine"),
                vintage=vintage,
                format_ml=format_ml,
                bottles_laid=bottles,
                location=require_text(args.location, "location"),
                laid_down_on=laid.isoformat(),
                release_not_before=release_from.isoformat(),
                estimate_cents=estimate,
                original_estimate_cents=estimate,
                notes=optional_text(args.notes),
                created_at=now_iso(),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"library holding {code} already exists"
            ) from exc
        _audit(
            store,
            args.actor,
            "add",
            "library_holdings",
            holding_id,
            code=code,
            wine=args.wine,
            vintage=vintage,
            bottles=bottles,
        )
    return {"holding": holding_view(store, get_holding(store, code), laid)}


def inspect(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_holding(store, args.code)
    _open(row, "only an open holding is inspected")
    sampled = int_field(args.sampled, "sampled", minimum=1, maximum=MAX_BOTTLES)
    seeping = int_field(args.seeping, "seeping", minimum=0, maximum=MAX_BOTTLES)
    condemned = int_field(args.condemned, "condemned", minimum=0, maximum=MAX_BOTTLES)
    on_hand = _on_hand(row)
    _check(
        sampled <= on_hand,
        f"sampled {sampled} passes the {on_hand} bottles on hand",
    )
    _check(seeping <= sampled, "seeping cannot pass the sample")
    _check(condemned <= sampled, "condemned cannot pass the sample")
    ullage = parse_scaled(args.ullage_mm, "ullage-mm", 10, minimum=0, maximum=2000)
    inspected_on = on_date(args)
    _check(
        inspected_on >= parse_date(str(row["laid_down_on"])),
        "inspection precedes the laying down",
    )
    verdict = verdict_for(ullage, sampled, seeping)
    with store.write(args.actor):
        insert_row(
            store,
            "library_inspections",
            holding_id=int(row["id"]),
            inspected_on=inspected_on.isoformat(),
            sampled=sampled,
            seeping=seeping,
            condemned=condemned,
            ullage_mm_x10=ullage,
            verdict=verdict,
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        if condemned:
            remaining = on_hand - condemned
            store.conn.execute(
                "UPDATE library_holdings SET bottles_condemned ="
                " bottles_condemned + ?, status = ? WHERE id = ?",
                (
                    condemned,
                    "exhausted" if remaining == 0 else row["status"],
                    int(row["id"]),
                ),
            )
        _audit(
            store,
            args.actor,
            "inspect",
            "library_holdings",
            int(row["id"]),
            code=row["code"],
            verdict=verdict,
            sampled=sampled,
            seeping=seeping,
            condemned=condemned,
            ullage_mm=format_scaled(ullage, 10),
        )
    view = holding_view(store, get_holding(store, args.code), inspected_on)
    return {"holding": view, "verdict": verdict}


def release(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_holding(store, args.code)
    _open(row, "only an open holding releases")
    bottles = int_field(args.bottles, "bottles", minimum=1, maximum=MAX_BOTTLES)
    on_hand = _on_hand(row)
    _check(
        bottles <= on_hand,
        f"releasing {bottles} passes the {on_hand} bottles on hand",
    )
    price = parse_money(args.price, "price")
    _check(price > 0, "price must be positive")
    channel = require_choice(args.channel, "channel", CHANNELS)
    released_on = on_date(args)
    override = optional_text(args.override)
    inspections = _inspections(store, int(row["id"]))
    _check(
        not inspections or inspections[-1]["verdict"] != "recork_due",
        f"holding {row['code']} is re-cork due; clear it with a fresh"
        " inspection before selling under the estate's name",
    )
    _check(
        released_on >= parse_date(str(row["release_not_before"])) or bool(override),
        f"release precedes {row['release_not_before']}; record an"
        " --override saying why the library opens early",
    )
    floor = int(row["estimate_cents"]) * (100 - RELEASE_DISCOUNT_PCT) // 100
    _check(
        price >= floor or bool(override),
        f"price {format_money(price)} undercuts the estimate"
        f" {format_money(int(row['estimate_cents']))} by more than"
        f" {RELEASE_DISCOUNT_PCT}%; record an --override",
    )
    remaining = on_hand - bottles
    with store.write(args.actor):
        insert_row(
            store,
            "library_releases",
            holding_id=int(row["id"]),
            released_on=released_on.isoformat(),
            bottles=bottles,
            price_cents=price,
            channel=channel,
            buyer=optional_text(args.buyer),
            override_reason=override,
            notes=optional_text(args.notes),
            created_at=now_iso(),
        )
        store.conn.execute(
            "UPDATE library_holdings SET bottles_released ="
            " bottles_released + ?, status = ? WHERE id = ?",
            (
                bottles,
                "exhausted" if remaining == 0 else "releasing",
                int(row["id"]),
            ),
        )
        _audit(
            store,
            args.actor,
            "release",
            "library_holdings",
            int(row["id"]),
            code=row["code"],
            bottles=bottles,
            price=format_money(price),
            channel=channel,
        )
    return {"holding": holding_view(store, get_holding(store, args.code), released_on)}


def revalue(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_holding(store, args.code)
    _open(row, "only an open holding revalues")
    estimate = parse_money(args.estimate, "estimate")
    _check(estimate > 0, "estimate must be positive")
    _check(
        estimate != int(row["estimate_cents"]),
        "the estimate already reads that; a revaluation moves it",
    )
    return _save(
        store,
        args,
        row,
        "revalue",
        on_date(args),
        audit={
            "from": format_money(int(row["estimate_cents"])),
            "to": format_money(estimate),
            "reason": require_text(args.reason, "reason"),
        },
        estimate_cents=estimate,
    )


def withdraw(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_holding(store, args.code)
    _open(row, "only an open holding withdraws")
    on_hand = _on_hand(row)
    _check(on_hand > 0, "nothing remains to withdraw")
    return _save(
        store,
        args,
        row,
        "withdraw",
        on_date(args),
        audit={
            "bottles": on_hand,
            "reason": require_text(args.reason, "reason"),
        },
        bottles_withdrawn=int(row["bottles_withdrawn"]) + on_hand,
        status="withdrawn",
        decision_reason=require_text(args.reason, "reason"),
    )


def list_holdings(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM library_holdings WHERE 1 = 1"
    params: list[Any] = []
    if args.status:
        sql += " AND status = ?"
        params.append(require_choice(args.status, "status", STATUSES))
    if args.wine:
        sql += " AND wine = ? COLLATE NOCASE"
        params.append(args.wine)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all(sql + " ORDER BY vintage, code", tuple(params))
    return {"holdings": [holding_view(store, row, as_of) for row in rows]}


def show_holding(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    row = get_holding(store, args.code)
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    inspections = []
    for item in _inspections(store, int(row["id"])):
        entry = row_dict(item) or {}
        entry["ullage_mm"] = format_scaled(int(entry.pop("ullage_mm_x10")), 10)
        inspections.append(entry)
    releases = []
    for item in _releases(store, int(row["id"])):
        entry = row_dict(item) or {}
        entry["price"] = format_money(int(entry.pop("price_cents")))
        entry["revenue"] = format_money(int(item["bottles"]) * int(item["price_cents"]))
        releases.append(entry)
    return {
        "holding": holding_view(store, row, as_of),
        "inspections": inspections,
        "releases": releases,
    }


def kinds(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "formats_ml": list(FORMATS_ML),
        "channels": list(CHANNELS),
        "verdicts": list(VERDICTS),
        "ullage_sound_mm": format_scaled(ULLAGE_SOUND_MM_X10, 10),
        "ullage_watch_mm": format_scaled(ULLAGE_WATCH_MM_X10, 10),
        "seepage_watch_pct": SEEPAGE_WATCH_PCT,
        "seepage_recork_pct": SEEPAGE_RECORK_PCT,
        "inspection_months": dict(INSPECTION_MONTHS),
        "release_discount_pct": RELEASE_DISCOUNT_PCT,
    }


def report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all("SELECT * FROM library_holdings ORDER BY vintage, code")
    views = [holding_view(store, row, as_of) for row in rows]
    open_rows = [row for row in rows if row["status"] in OPEN_STATUSES]
    revenue = sum(
        int(r["bottles"]) * int(r["price_cents"])
        for row in rows
        for r in _releases(store, int(row["id"]))
    )
    return {
        "as_of": as_of.isoformat(),
        "holdings": len(views),
        **{s: sum(1 for v in views if v["status"] == s) for s in STATUSES},
        "bottles_on_hand": sum(_on_hand(row) for row in open_rows),
        "value_on_hand": format_money(
            sum(_on_hand(row) * int(row["estimate_cents"]) for row in open_rows)
        ),
        "release_revenue": format_money(revenue),
        "oldest_vintage": min((int(r["vintage"]) for r in open_rows), default=None),
        "flagged": [v for v in views if v["flags"]],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    top = sub.add_parser(
        "library", help="library wine: lay down, inspect, release aged stock"
    ).add_subparsers(dest="library_command", required=True)
    p = top.add_parser("add", help="lay down a library holding")
    p.add_argument("code")
    p.add_argument("--wine", required=True)
    p.add_argument("--vintage", required=True)
    p.add_argument("--format-ml", default="750")
    p.add_argument("--bottles", required=True)
    p.add_argument("--location", required=True)
    p.add_argument("--estimate", required=True, help="estimated value per bottle")
    p.add_argument("--release-not-before", required=True)
    p.add_argument("--on", help="laid down YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=add_holding)
    p = top.add_parser("inspect", help="record a condition inspection")
    p.add_argument("code")
    p.add_argument("--sampled", required=True)
    p.add_argument("--seeping", default="0")
    p.add_argument("--condemned", default="0")
    p.add_argument("--ullage-mm", required=True)
    p.add_argument("--on", help="inspected YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=inspect)
    p = top.add_parser("release", help="release bottles for sale")
    p.add_argument("code")
    p.add_argument("--bottles", required=True)
    p.add_argument("--price", required=True, help="price per bottle")
    p.add_argument("--channel", required=True, choices=CHANNELS)
    p.add_argument("--buyer")
    p.add_argument("--override", help="recorded reason for early or cheap release")
    p.add_argument("--on", help="released YYYY-MM-DD")
    p.add_argument("--notes")
    p.set_defaults(handler=release)
    p = top.add_parser("revalue", help="move the per-bottle estimate")
    p.add_argument("code")
    p.add_argument("--estimate", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=revalue)
    p = top.add_parser("withdraw", help="withdraw what remains, with a reason")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=withdraw)
    p = top.add_parser("list", help="list library holdings")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--wine")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_holdings)
    p = top.add_parser("show", help="one holding with inspections and releases")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_holding)
    p = top.add_parser("kinds", help="formats, verdict bands and ceilings")
    p.set_defaults(handler=kinds)
    p = top.add_parser("report", help="library stock across vintages")
    p.add_argument("--as-of")
    p.set_defaults(handler=report)
