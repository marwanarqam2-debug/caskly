"""Gift cards and vouchers: a stored-value liability ledger.

A card is issued for a face value, optionally to a named recipient
and bought by a known customer, and carries an expiry date (two
years from issue by default). Every movement of value is a ledger
row -- issue, redeem, top up, refund, write-off -- with the balance
after it, so the outstanding liability is always reconcilable and
the card's stored balance is only a cache of the ledger.

Rules that keep the liability honest:

* Redemption is partial-friendly but never exceeds the balance,
  never happens on a frozen, voided or expired card, and never
  after the expiry date.
* A refund back onto a card can restore spent value but can never
  push the balance above everything ever put on the card.
* A lost card is frozen first; replacement then moves the exact
  remaining balance to a new code and voids the old one, so the
  liability neither doubles nor vanishes.
* Voiding and expiry write the remaining balance off as breakage
  in the ledger instead of silently dropping it, and the report
  totals that breakage separately from redemptions.
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import date, timedelta
from typing import Any

from caskly.customers import get_customer
from caskly.errors import (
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

KINDS = ("gift_card", "voucher")
STORED_STATUSES = ("active", "frozen", "voided", "expired")
DEFAULT_VALID_DAYS = 730
EXPIRY_WARN_DAYS = 30


def get_card(store: Store, ref: str) -> sqlite3.Row:
    row = store.one("SELECT * FROM gift_cards WHERE code = ? COLLATE NOCASE", (ref,))
    if row is None:
        raise NotFoundError(f"gift card {ref!r} not found")
    return row


def _txns(store: Store, card_id: int) -> list[sqlite3.Row]:
    return store.all(
        "SELECT * FROM gift_card_txns WHERE card_id = ? ORDER BY id",
        (card_id,),
    )


def _derived_status(row: sqlite3.Row) -> str:
    if row["status"] == "active" and int(row["balance_cents"]) == 0:
        return "redeemed"
    return str(row["status"])


def card_view(
    store: Store, row: sqlite3.Row, *, as_of: date | None = None
) -> dict[str, Any]:
    as_of = as_of or date.today()
    expires = date.fromisoformat(row["expires_on"])
    status = _derived_status(row)
    warnings: list[str] = []
    if status in ("active", "frozen"):
        if expires < as_of:
            warnings.append(f"past expiry {row['expires_on']}; run expire-sweep")
        elif (expires - as_of).days <= EXPIRY_WARN_DAYS:
            warnings.append(
                f"expires {row['expires_on']} " f"({(expires - as_of).days} days)"
            )
    if status == "frozen":
        warnings.append(f"frozen: {row['frozen_reason']}")
    purchaser = None
    if row["purchaser_id"] is not None:
        found = store.one(
            "SELECT code, name FROM customers WHERE id = ?",
            (row["purchaser_id"],),
        )
        if found is not None:
            purchaser = {"code": found["code"], "name": found["name"]}
    replaced_by = None
    if row["replaced_by_id"] is not None:
        found = store.one(
            "SELECT code FROM gift_cards WHERE id = ?",
            (row["replaced_by_id"],),
        )
        replaced_by = found["code"] if found is not None else None
    return {
        "code": row["code"],
        "kind": row["kind"],
        "status": status,
        "initial": format_money(int(row["initial_cents"])),
        "initial_cents": int(row["initial_cents"]),
        "balance": format_money(int(row["balance_cents"])),
        "balance_cents": int(row["balance_cents"]),
        "issued_on": row["issued_on"],
        "expires_on": row["expires_on"],
        "purchaser": purchaser,
        "recipient": row["recipient"],
        "void_reason": row["void_reason"],
        "replaced_by": replaced_by,
        "notes": row["notes"],
        "warnings": warnings,
        "transactions": [
            {
                "kind": txn["kind"],
                "amount": format_money(int(txn["amount_cents"])),
                "amount_cents": int(txn["amount_cents"]),
                "balance_after": format_money(int(txn["balance_after_cents"])),
                "on": txn["created_on"],
                "reference": txn["reference"],
                "actor": txn["actor"],
                "note": txn["note"],
            }
            for txn in _txns(store, int(row["id"]))
        ],
    }


def _summary(view: dict[str, Any]) -> dict[str, Any]:
    return {
        key: view[key]
        for key in (
            "code",
            "kind",
            "status",
            "balance",
            "balance_cents",
            "issued_on",
            "expires_on",
            "recipient",
            "warnings",
        )
    }


def _audit(
    store: Store, actor: str, action: str, row: sqlite3.Row, **details: Any
) -> None:
    store.audit(
        actor,
        f"giftcard.{action}",
        "gift_cards",
        int(row["id"]),
        {"code": row["code"], **details},
    )


def _record(
    store: Store,
    card: sqlite3.Row,
    kind: str,
    delta_cents: int,
    on: date,
    actor: str,
    reference: str = "",
    note: str = "",
) -> int:
    """Apply a ledger movement and return the new balance."""
    balance = int(card["balance_cents"]) + delta_cents
    if balance < 0:
        raise InsufficientError(
            f"gift card {card['code']} balance "
            f"{format_money(int(card['balance_cents']))} cannot cover "
            f"{format_money(-delta_cents)}"
        )
    store.conn.execute(
        "UPDATE gift_cards SET balance_cents = ? WHERE id = ?",
        (balance, card["id"]),
    )
    store.conn.execute(
        "INSERT INTO gift_card_txns (card_id, kind, amount_cents,"
        " balance_after_cents, reference, actor, note, created_on,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            card["id"],
            kind,
            delta_cents,
            balance,
            reference,
            actor,
            note,
            on.isoformat(),
            now_iso(),
        ),
    )
    return balance


def _on(args: argparse.Namespace) -> date:
    return parse_date(args.on, "on") if getattr(args, "on", None) else date.today()


def _require_spendable(row: sqlite3.Row, on: date, what: str) -> None:
    status = _derived_status(row)
    if status == "frozen":
        raise TransitionError(
            f"gift card {row['code']} is frozen ({row['frozen_reason']});"
            f" {what} is not allowed until it is unfrozen or replaced"
        )
    if status in ("voided", "expired"):
        raise TransitionError(
            f"gift card {row['code']} is {status}; {what} is not allowed"
        )
    if on > date.fromisoformat(row["expires_on"]):
        raise TransitionError(
            f"gift card {row['code']} expired on {row['expires_on']};"
            f" {what} on {on.isoformat()} is too late"
        )
    if on < date.fromisoformat(row["issued_on"]):
        raise ValidationError(
            f"{what} date {on.isoformat()} is before the card was"
            f" issued ({row['issued_on']})"
        )


def issue_card(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    code = require_code(args.code)
    kind = require_choice(args.kind, "kind", KINDS)
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    issued = _on(args)
    expires = (
        parse_date(args.expires, "expires")
        if args.expires
        else issued + timedelta(days=DEFAULT_VALID_DAYS)
    )
    if expires <= issued:
        raise ValidationError("--expires must be after the issue date")
    purchaser_id = None
    if args.purchaser:
        purchaser_id = int(get_customer(store, args.purchaser)["id"])
    with store.write(args.actor):
        try:
            cursor = store.conn.execute(
                "INSERT INTO gift_cards (code, kind, initial_cents,"
                " balance_cents, issued_on, expires_on, purchaser_id,"
                " recipient, notes, created_at)"
                " VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    kind,
                    amount,
                    issued.isoformat(),
                    expires.isoformat(),
                    purchaser_id,
                    optional_text(args.recipient, max_len=200),
                    optional_text(args.notes),
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"gift card {code!r} already exists"
            ) from exc
        card = get_card(store, code)
        _record(store, card, "issue", amount, issued, args.actor)
        _audit(
            store,
            args.actor,
            "issue",
            card,
            kind=kind,
            amount_cents=amount,
            card_id=int(cursor.lastrowid or 0),
        )
    return {"gift_card": card_view(store, get_card(store, code), as_of=issued)}


def show_card(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else None
    return {"gift_card": card_view(store, get_card(store, args.code), as_of=as_of)}


def list_cards(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    sql = "SELECT * FROM gift_cards WHERE 1 = 1"
    params: list[Any] = []
    if args.kind:
        sql += " AND kind = ?"
        params.append(require_choice(args.kind, "kind", KINDS))
    rows = store.all(sql + " ORDER BY issued_on, code", tuple(params))
    views = [_summary(card_view(store, row, as_of=as_of)) for row in rows]
    if args.status:
        wanted = require_choice(args.status, "status", (*STORED_STATUSES, "redeemed"))
        views = [view for view in views if view["status"] == wanted]
    return {"gift_cards": views, "count": len(views)}


def redeem_amount(
    store: Store,
    card: sqlite3.Row,
    amount: int,
    on: date,
    actor: str,
    reference: str = "",
    note: str = "",
) -> int:
    """Redeem ``amount`` cents inside the caller's transaction.

    Shared by the giftcard commands and the till, so a gift-card
    tender at the cellar door obeys exactly the same spendability
    and balance rules as a direct redemption.
    """
    _require_spendable(card, on, "redemption")
    balance = _record(
        store,
        card,
        "redeem",
        -amount,
        on,
        actor,
        reference=reference,
        note=note,
    )
    _audit(store, actor, "redeem", card, amount_cents=amount, balance_cents=balance)
    return balance


def refund_amount(
    store: Store,
    card: sqlite3.Row,
    amount: int,
    on: date,
    actor: str,
    reference: str = "",
    note: str = "",
) -> int:
    """Credit ``amount`` cents back inside the caller's transaction.

    A refund may never take the card above everything ever put on
    it (issues, top-ups, replacement-in), so value cannot be
    minted by refunding.
    """
    _require_spendable(card, on, "refund")
    put_in = int(
        store.scalar(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM gift_card_txns"
            " WHERE card_id = ? AND kind IN ('issue', 'top_up',"
            " 'replace_in')",
            (card["id"],),
        )
    )
    if int(card["balance_cents"]) + amount > put_in:
        raise ValidationError(
            f"refund of {format_money(amount)} would take gift card"
            f" {card['code']} above the {format_money(put_in)} ever"
            " put on it"
        )
    balance = _record(
        store,
        card,
        "refund",
        amount,
        on,
        actor,
        reference=reference,
        note=note,
    )
    _audit(store, actor, "refund", card, amount_cents=amount, balance_cents=balance)
    return balance


def redeem_card(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    on = _on(args)
    with store.write(args.actor):
        card = get_card(store, args.code)
        redeem_amount(
            store,
            card,
            amount,
            on,
            args.actor,
            reference=optional_text(args.ref, max_len=200),
            note=optional_text(args.note),
        )
    return {"gift_card": card_view(store, get_card(store, args.code), as_of=on)}


def topup_card(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    on = _on(args)
    with store.write(args.actor):
        card = get_card(store, args.code)
        _require_spendable(card, on, "top-up")
        balance = _record(
            store,
            card,
            "top_up",
            amount,
            on,
            args.actor,
            note=optional_text(args.note),
        )
        _audit(
            store,
            args.actor,
            "topup",
            card,
            amount_cents=amount,
            balance_cents=balance,
        )
    return {"gift_card": card_view(store, get_card(store, args.code), as_of=on)}


def refund_card(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    amount = parse_money(args.amount, "amount")
    if amount <= 0:
        raise ValidationError("amount must be positive")
    on = _on(args)
    with store.write(args.actor):
        card = get_card(store, args.code)
        refund_amount(
            store,
            card,
            amount,
            on,
            args.actor,
            reference=optional_text(args.ref, max_len=200),
            note=optional_text(args.note),
        )
    return {"gift_card": card_view(store, get_card(store, args.code), as_of=on)}


def freeze_card(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reason = require_text(args.reason, "reason")
    with store.write(args.actor):
        card = get_card(store, args.code)
        if card["status"] != "active":
            raise TransitionError(
                f"gift card {card['code']} is {_derived_status(card)};"
                " only an active card can be frozen"
            )
        store.conn.execute(
            "UPDATE gift_cards SET status = 'frozen', frozen_reason = ?"
            " WHERE id = ?",
            (reason, card["id"]),
        )
        _audit(store, args.actor, "freeze", card, reason=reason)
    return {"gift_card": card_view(store, get_card(store, args.code))}


def unfreeze_card(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    with store.write(args.actor):
        card = get_card(store, args.code)
        if card["status"] != "frozen":
            raise TransitionError(
                f"gift card {card['code']} is {_derived_status(card)};"
                " only a frozen card can be unfrozen"
            )
        store.conn.execute(
            "UPDATE gift_cards SET status = 'active', frozen_reason = ''"
            " WHERE id = ?",
            (card["id"],),
        )
        _audit(store, args.actor, "unfreeze", card)
    return {"gift_card": card_view(store, get_card(store, args.code))}


def void_card(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    reason = require_text(args.reason, "reason")
    on = _on(args)
    with store.write(args.actor):
        card = get_card(store, args.code)
        if card["status"] in ("voided", "expired"):
            raise TransitionError(
                f"gift card {card['code']} is already {card['status']}"
            )
        written_off = int(card["balance_cents"])
        if written_off:
            _record(
                store,
                card,
                "void_writeoff",
                -written_off,
                on,
                args.actor,
                note=reason,
            )
        store.conn.execute(
            "UPDATE gift_cards SET status = 'voided', void_reason = ?" " WHERE id = ?",
            (reason, card["id"]),
        )
        _audit(
            store,
            args.actor,
            "void",
            card,
            reason=reason,
            written_off_cents=written_off,
        )
    return {"gift_card": card_view(store, get_card(store, args.code), as_of=on)}


def replace_card(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    new_code = require_code(args.new_code, "new-code")
    on = _on(args)
    with store.write(args.actor):
        card = get_card(store, args.code)
        if card["status"] != "frozen":
            raise TransitionError(
                f"gift card {card['code']} is {_derived_status(card)};"
                " freeze a lost or stolen card before replacing it"
            )
        if on > date.fromisoformat(card["expires_on"]):
            raise TransitionError(
                f"gift card {card['code']} expired on"
                f" {card['expires_on']}; there is nothing to replace"
            )
        balance = int(card["balance_cents"])
        try:
            cursor = store.conn.execute(
                "INSERT INTO gift_cards (code, kind, initial_cents,"
                " balance_cents, issued_on, expires_on, purchaser_id,"
                " recipient, replaces_id, notes, created_at)"
                " VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)",
                (
                    new_code,
                    card["kind"],
                    balance,
                    on.isoformat(),
                    card["expires_on"],
                    card["purchaser_id"],
                    card["recipient"],
                    card["id"],
                    f"replacement for {card['code']}",
                    now_iso(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise conflict_or_validation(
                exc, f"gift card {new_code!r} already exists"
            ) from exc
        new_id = int(cursor.lastrowid or 0)
        if balance:
            _record(
                store,
                card,
                "replace_out",
                -balance,
                on,
                args.actor,
                reference=new_code,
            )
        store.conn.execute(
            "UPDATE gift_cards SET status = 'voided',"
            " void_reason = ?, replaced_by_id = ? WHERE id = ?",
            (f"replaced by {new_code}", new_id, card["id"]),
        )
        new_card = get_card(store, new_code)
        if balance:
            _record(
                store,
                new_card,
                "replace_in",
                balance,
                on,
                args.actor,
                reference=str(card["code"]),
            )
        _audit(
            store,
            args.actor,
            "replace",
            card,
            new_code=new_code,
            balance_cents=balance,
        )
    return {
        "gift_card": card_view(store, get_card(store, new_code), as_of=on),
        "replaced": args.code,
    }


def extend_card(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    to = parse_date(args.to, "to")
    with store.write(args.actor):
        card = get_card(store, args.code)
        if card["status"] in ("voided", "expired"):
            raise TransitionError(
                f"gift card {card['code']} is {card['status']};"
                " its expiry cannot be extended"
            )
        if to <= date.fromisoformat(card["expires_on"]):
            raise ValidationError(
                f"--to must be after the current expiry" f" {card['expires_on']}"
            )
        store.conn.execute(
            "UPDATE gift_cards SET expires_on = ? WHERE id = ?",
            (to.isoformat(), card["id"]),
        )
        _audit(
            store,
            args.actor,
            "extend",
            card,
            from_expiry=card["expires_on"],
            to_expiry=to.isoformat(),
        )
    return {"gift_card": card_view(store, get_card(store, args.code))}


def expire_sweep(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    swept: list[dict[str, Any]] = []
    total_breakage = 0
    with store.write(args.actor):
        rows = store.all(
            "SELECT * FROM gift_cards WHERE status IN ('active', 'frozen')"
            " AND expires_on < ? ORDER BY expires_on, code",
            (as_of.isoformat(),),
        )
        for card in rows:
            written_off = int(card["balance_cents"])
            if written_off:
                _record(
                    store,
                    card,
                    "expire_writeoff",
                    -written_off,
                    as_of,
                    args.actor,
                    note="expired unspent",
                )
            store.conn.execute(
                "UPDATE gift_cards SET status = 'expired' WHERE id = ?",
                (card["id"],),
            )
            _audit(
                store,
                args.actor,
                "expire",
                card,
                written_off_cents=written_off,
            )
            total_breakage += written_off
            swept.append(
                {
                    "code": card["code"],
                    "expired_on": card["expires_on"],
                    "written_off": format_money(written_off),
                    "written_off_cents": written_off,
                }
            )
    return {
        "as_of": as_of.isoformat(),
        "expired": swept,
        "count": len(swept),
        "breakage": format_money(total_breakage),
        "breakage_cents": total_breakage,
    }


def giftcard_report(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    as_of = parse_date(args.as_of, "as-of") if args.as_of else date.today()
    rows = store.all("SELECT * FROM gift_cards ORDER BY issued_on, code")
    by_status: dict[str, dict[str, Any]] = {}
    for row in rows:
        status = _derived_status(row)
        bucket = by_status.setdefault(status, {"cards": 0, "liability_cents": 0})
        bucket["cards"] += 1
        bucket["liability_cents"] += int(row["balance_cents"])
    for bucket in by_status.values():
        bucket["liability"] = format_money(bucket["liability_cents"])
    totals: dict[str, int] = {}
    for kind in (
        "issue",
        "redeem",
        "top_up",
        "refund",
        "void_writeoff",
        "expire_writeoff",
    ):
        totals[kind] = int(
            store.scalar(
                "SELECT COALESCE(SUM(amount_cents), 0)"
                " FROM gift_card_txns WHERE kind = ?",
                (kind,),
            )
        )
    put_in = totals["issue"] + totals["top_up"]
    redeemed = -totals["redeem"]
    breakage = -(totals["void_writeoff"] + totals["expire_writeoff"])
    outstanding = sum(
        int(row["balance_cents"])
        for row in rows
        if row["status"] in ("active", "frozen")
    )
    expiring: dict[str, dict[str, Any]] = {}
    for days in (30, 60, 90):
        horizon = as_of + timedelta(days=days)
        due = [
            row
            for row in rows
            if row["status"] in ("active", "frozen")
            and as_of <= date.fromisoformat(row["expires_on"]) <= horizon
            and int(row["balance_cents"]) > 0
        ]
        cents = sum(int(row["balance_cents"]) for row in due)
        expiring[f"within_{days}_days"] = {
            "cards": len(due),
            "liability": format_money(cents),
            "liability_cents": cents,
        }
    largest = sorted(
        (
            row
            for row in rows
            if row["status"] in ("active", "frozen") and int(row["balance_cents"]) > 0
        ),
        key=lambda row: -int(row["balance_cents"]),
    )[:5]
    return {
        "as_of": as_of.isoformat(),
        "cards": len(rows),
        "by_status": by_status,
        "outstanding_liability": format_money(outstanding),
        "outstanding_liability_cents": outstanding,
        "issued": format_money(totals["issue"]),
        "topped_up": format_money(totals["top_up"]),
        "redeemed": format_money(redeemed),
        "refunded": format_money(totals["refund"]),
        "breakage": format_money(breakage),
        "breakage_cents": breakage,
        "redemption_rate_percent": percent(redeemed, put_in),
        "expiring": expiring,
        "largest_outstanding": [
            {
                "code": row["code"],
                "balance": format_money(int(row["balance_cents"])),
                "expires_on": row["expires_on"],
            }
            for row in largest
        ],
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    gift = sub.add_parser("giftcard", help="gift cards and vouchers").add_subparsers(
        dest="giftcard_command", required=True
    )

    p = gift.add_parser("issue", help="issue a card for a face value")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--kind", default="gift_card", choices=KINDS)
    p.add_argument("--on", help="issue date (default today)")
    p.add_argument("--expires", help="expiry date (default issue + 730 days)")
    p.add_argument("--purchaser", help="customer code who bought it")
    p.add_argument("--recipient")
    p.add_argument("--notes")
    p.set_defaults(handler=issue_card)

    p = gift.add_parser("show", help="show a card and its ledger")
    p.add_argument("code")
    p.add_argument("--as-of")
    p.set_defaults(handler=show_card)

    p = gift.add_parser("list", help="list cards")
    p.add_argument("--kind", choices=KINDS)
    p.add_argument("--status")
    p.add_argument("--as-of")
    p.set_defaults(handler=list_cards)

    p = gift.add_parser("redeem", help="spend part or all of a balance")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--on")
    p.add_argument("--ref", help="order or receipt reference")
    p.add_argument("--note")
    p.set_defaults(handler=redeem_card)

    p = gift.add_parser("topup", help="add value to a card")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--on")
    p.add_argument("--note")
    p.set_defaults(handler=topup_card)

    p = gift.add_parser("refund", help="put spent value back on a card")
    p.add_argument("code")
    p.add_argument("--amount", required=True)
    p.add_argument("--on")
    p.add_argument("--ref")
    p.add_argument("--note")
    p.set_defaults(handler=refund_card)

    p = gift.add_parser("freeze", help="freeze a lost or stolen card")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.set_defaults(handler=freeze_card)

    p = gift.add_parser("unfreeze", help="unfreeze a card")
    p.add_argument("code")
    p.set_defaults(handler=unfreeze_card)

    p = gift.add_parser("void", help="void a card, writing off its balance")
    p.add_argument("code")
    p.add_argument("--reason", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=void_card)

    p = gift.add_parser("replace", help="move a frozen card's balance to a new code")
    p.add_argument("code")
    p.add_argument("--new-code", required=True)
    p.add_argument("--on")
    p.set_defaults(handler=replace_card)

    p = gift.add_parser("extend", help="extend a card's expiry")
    p.add_argument("code")
    p.add_argument("--to", required=True)
    p.set_defaults(handler=extend_card)

    p = gift.add_parser(
        "expire-sweep", help="expire past-date cards, writing off balances"
    )
    p.add_argument("--as-of")
    p.set_defaults(handler=expire_sweep)

    p = gift.add_parser("report", help="liability, breakage and expiry")
    p.add_argument("--as-of")
    p.set_defaults(handler=giftcard_report)
