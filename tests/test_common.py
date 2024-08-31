"""Shared-helper and operational-logging contracts."""

from __future__ import annotations

import logging

import pytest
from helpers import Cli

from caskly.cli import configure_logging, main
from caskly.common import (
    by_code,
    check,
    deci_pct,
    entity_auditor,
    insert_row,
    int_field,
    int_scalar,
    ledger_sum,
    row_auditor,
)
from caskly.errors import ValidationError
from caskly.store import Store


def test_auditors_write_prefixed_rows(cli: Cli) -> None:
    cli.ok("init")
    store = Store.open(cli.db)
    try:
        with store.write("marwan"):
            entity_auditor("compost")(store, "marwan", "activate", "compost_batches", 7)
            entity_auditor("")(store, "marwan", "lease.sign", "leases", 3)
            row = store.one("SELECT 1 AS id, 'NORTH' AS code")
            assert row is not None
            row_auditor("barrel", "barrels", include_code=True)(
                store, "marwan", "fill", row, litres="225"
            )
        actions = [
            str(r["action"])
            for r in store.all("SELECT action FROM audit_log ORDER BY id")
        ]
    finally:
        store.close()
    assert actions == ["compost.activate", "lease.sign", "barrel.fill"]


def test_ledger_sum_rejects_unsafe_identifiers(cli: Cli) -> None:
    cli.ok("init")
    store = Store.open(cli.db)
    try:
        with pytest.raises(ValueError, match="unsafe ledger"):
            ledger_sum(store, "stay_payments; DROP TABLE stays", "stay_id", 1, "paid")
        assert ledger_sum(store, "stay_payments", "stay_id", 999, "paid") == 0
    finally:
        store.close()


def test_log_level_flag_and_env(cli: Cli, capsys: pytest.CaptureFixture[str]) -> None:
    cli.ok("init")
    code, out, err = cli.run("--log-level", "INFO", "--json", "doctor")
    assert code == 0
    assert "caskly.cli" in err and "command=doctor" in err
    assert '"healthy": true' in out
    # A failing command logs a warning even at the default level.
    code, _out, err = cli.run("--json", "block", "show", "NOPE")
    assert code == 2
    assert "failed code=not_found" in err
    configure_logging("WARNING")
    assert logging.getLogger("caskly.cli").getEffectiveLevel() == logging.WARNING


def test_env_defaults_resolve_per_call(
    cli: Cli, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The parser is cached process-wide; env defaults must still be
    # read on every main() call, not frozen at first build.
    monkeypatch.setenv("CASKLY_DB", str(cli.db))
    monkeypatch.setenv("CASKLY_ACTOR", "env-actor")
    assert main(["--json", "init"]) == 0
    assert main(["--json", "variety", "add", "Merlot", "--color", "red"]) == 0
    capsys.readouterr()  # drain the direct main() JSON payloads
    audit = cli.ok("audit", "--actor-filter", "env-actor")
    assert audit["audit"], "mutation should carry the env actor"
    monkeypatch.delenv("CASKLY_ACTOR")
    # No actor anywhere: mutation refused.
    assert main(["--json", "variety", "add", "Syrah", "--color", "red"]) == 2


def test_shared_scalar_field_and_insert_helpers(cli: Cli) -> None:
    cli.ok("init")
    store = Store.open(cli.db)
    try:
        # Empty SUM is NULL in SQLite; the helper reads it as zero.
        assert int_scalar(store, "SELECT SUM(id) FROM vessels") == 0
        assert int_scalar(store, "SELECT ? + ?", (2, 3)) == 5
        with store.write("marwan"):
            vessel_id = insert_row(
                store,
                "vessels",
                code="T9",
                kind="tank",
                capacity_ml=1000,
                created_at="2023-01-01T00:00:00",
            )
        assert by_code(store, "vessels", "t9", "vessel")["id"] == vessel_id
        assert by_code(store, "vessels", str(vessel_id), "vessel")["code"] == "T9"
        with pytest.raises(ValueError, match="unsafe table"):
            by_code(store, "vessels; DROP TABLE vessels", "T9", "vessel")
        with pytest.raises(ValueError, match="unsafe insert"):
            insert_row(store, "vessels", **{"code; DROP": "x"})
    finally:
        store.close()
    assert int_field("7", "days", minimum=1, maximum=30) == 7
    with pytest.raises(ValidationError):
        int_field("31", "days", minimum=1, maximum=30)
    with pytest.raises(ValidationError):
        int_field("2.5", "days", minimum=1, maximum=30)
    assert deci_pct("12.5", "share") == 125
    assert deci_pct("100", "share") == 1000
    with pytest.raises(ValidationError):
        deci_pct("100.1", "share")


def test_batched_vessel_and_invoice_lists_match_single_views(cli: Cli) -> None:
    """The N+1 batching must return exactly the per-row views."""
    cli.ok("init")
    store = Store.open(cli.db)
    try:
        with store.write("marwan"):
            for code, capacity in (("T1", 5000), ("T2", 2000), ("T3", 1000)):
                insert_row(
                    store,
                    "vessels",
                    code=code,
                    kind="tank",
                    capacity_ml=capacity * 1000,
                    created_at="2023-01-01T00:00:00",
                )
            t1 = int(by_code(store, "vessels", "T1", "vessel")["id"])
            t2 = int(by_code(store, "vessels", "T2", "vessel")["id"])
            # Two live lots share T1 (lowest id is the occupant the
            # old per-vessel query picked); T2 holds only a bottled
            # lot, which never occupies; T3 is empty.
            for code, vessel_id, volume, status in (
                ("LOT-A", t1, 1500, "ageing"),
                ("LOT-B", t1, 900, "ageing"),
                ("LOT-C", t2, 700, "bottled"),
            ):
                insert_row(
                    store,
                    "wine_lots",
                    code=code,
                    name=code,
                    vintage=2023,
                    status=status,
                    volume_ml=volume * 1000,
                    vessel_id=vessel_id,
                    created_at="2023-01-01T00:00:00",
                )
            customer_id = insert_row(
                store,
                "customers",
                code="C1",
                name="Customer One",
                created_at="2023-01-01T00:00:00",
            )
            for n, (total, payments) in enumerate(
                ((10000, (4000, 2500)), (5000, ()), (7500, (7500,))), start=1
            ):
                order_id = insert_row(
                    store,
                    "orders",
                    code=f"ORD{n}",
                    customer_id=customer_id,
                    status="shipped",
                    created_at="2023-01-01T00:00:00",
                )
                invoice_id = insert_row(
                    store,
                    "invoices",
                    code=f"INV{n}",
                    order_id=order_id,
                    issued_on="2023-01-01",
                    due_on="2023-01-31",
                    subtotal_cents=total,
                    total_cents=total,
                    created_at="2023-01-01T00:00:00",
                )
                for amount in payments:
                    insert_row(
                        store,
                        "payments",
                        invoice_id=invoice_id,
                        paid_on="2023-01-15",
                        amount_cents=amount,
                        created_at="2023-01-15T00:00:00",
                    )
    finally:
        store.close()
    listed = {v["code"]: v for v in cli.ok("vessel", "list")["vessels"]}
    for code in ("T1", "T2", "T3"):
        assert listed[code] == cli.ok("vessel", "show", code)["vessel"]
    assert listed["T1"]["lot_code"] == "LOT-A"
    assert listed["T1"]["used_l"] == "1500"
    assert listed["T2"]["lot_code"] is None
    invoices = {
        inv["code"]: inv
        for inv in cli.ok("invoice", "list", "--as-of", "2023-02-15")["invoices"]
    }
    for code in ("INV1", "INV2", "INV3"):
        shown = cli.ok("invoice", "show", code, "--as-of", "2023-02-15")["invoice"]
        assert invoices[code] == shown
    assert invoices["INV1"]["paid"] == "$65.00"
    assert invoices["INV1"]["balance"] == "$35.00"
    assert invoices["INV1"]["effective_status"] == "overdue"
    assert len(invoices["INV1"]["payments"]) == 2
    assert invoices["INV2"]["payments"] == []


def test_check_guard_raises_validation_with_message() -> None:
    check(True, "never raised")
    with pytest.raises(ValidationError, match="rule named"):
        check(False, "rule named")
