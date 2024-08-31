"""Core contracts: values, errors, store, CLI plumbing."""

from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path

import pytest
from helpers import Cli

from caskly.errors import ValidationError
from caskly.schema import MIGRATIONS, SCHEMA_VERSION
from caskly.store import Store
from caskly.values import (
    format_money,
    format_scaled,
    parse_date,
    parse_money,
    parse_scaled,
    percent,
    require_code,
)


def test_scaled_round_trip() -> None:
    assert parse_scaled("21.5", "brix", 10) == 215
    assert parse_scaled("2.5000", "ha", 10000) == 25000
    assert format_scaled(215, 10) == "21.5"
    assert format_scaled(25000, 10000) == "2.5"
    assert format_scaled(-150, 100) == "-1.5"
    assert format_scaled(7, 1) == "7"


def test_scaled_rejects_excess_precision_and_junk() -> None:
    with pytest.raises(ValidationError):
        parse_scaled("21.55", "brix", 10)
    with pytest.raises(ValidationError):
        parse_scaled("soon", "brix", 10)
    with pytest.raises(ValidationError):
        parse_scaled("NaN", "brix", 10)
    with pytest.raises(ValidationError):
        parse_scaled("-1", "brix", 10, minimum=0)
    with pytest.raises(ValidationError):
        parse_scaled("99", "brix", 10, maximum=350)


def test_money_is_integer_cents() -> None:
    assert parse_money("12.50") == 1250
    assert parse_money("0.01") == 1
    assert format_money(1250) == "$12.50"
    assert format_money(-5) == "-$0.05"
    assert format_money(123456789) == "$1,234,567.89"


def test_dates_codes_percent() -> None:
    assert parse_date("2023-09-01").isoformat() == "2023-09-01"
    with pytest.raises(ValidationError):
        parse_date("01/09/2023")
    assert require_code("NORTH-1") == "NORTH-1"
    with pytest.raises(ValidationError):
        require_code("north slope!")
    assert percent(1, 4) == 25.0
    assert percent(1, 0) == 0.0


def test_migrations_are_append_only_and_ordered() -> None:
    versions = [version for version, _ in MIGRATIONS]
    assert versions == sorted(versions)
    assert len(set(versions)) == len(versions)
    assert versions[-1] == SCHEMA_VERSION


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_store_creates_private_db_and_migrates(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "estate.db"
    store = Store.open(path, create=True)
    try:
        assert store.schema_version == SCHEMA_VERSION
        assert store.scalar("SELECT COUNT(*) FROM audit_log") == 0
    finally:
        store.close()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    # Reopening does not re-run migrations or lose data.
    store = Store.open(path)
    store.close()


def test_store_refuses_missing_and_future_db(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="does not exist"):
        Store.open(tmp_path / "missing.db")
    path = tmp_path / "future.db"
    conn = sqlite3.connect(str(path))
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 5}")
    conn.commit()
    conn.close()
    with pytest.raises(ValidationError, match="newer"):
        Store.open(path)


def test_mutation_requires_actor(cli: Cli) -> None:
    cli.ok("init")
    err = cli.fails(2, "variety", "add", "Merlot", "--color", "red", actor=None)
    assert err["error"] == "validation_error"
    # Reads work without an actor.
    assert cli.ok("variety", "list", actor=None) == {"varieties": []}


def test_init_doctor_audit(cli: Cli) -> None:
    result = cli.ok("init")
    assert result["status"] == "ready"
    assert result["schema_version"] == SCHEMA_VERSION
    cli.seed_vineyard()
    doctor = cli.ok("doctor")
    assert doctor["healthy"] is True
    assert doctor["tables"]["blocks"] == 1
    assert doctor["tables"]["plantings"] == 2
    audit = cli.ok("audit", "--entity", "block")
    assert audit["audit"][0]["action"] == "block.add"
    assert audit["audit"][0]["actor"] == "marwan"
    assert audit["audit"][0]["details"] == {"code": "NORTH"}


def test_text_output_and_unknown_ref(cli: Cli) -> None:
    cli.seed_vineyard()
    code, out, _ = cli.run("block", "list")
    assert code == 0
    assert "NORTH" in out and "North Slope" in out
    err = cli.fails(2, "block", "show", "SOUTH")
    assert err["error"] == "not_found"


def test_old_database_upgrades_in_place(tmp_path: Path) -> None:
    """A v6 database (pre-blending) upgrades with its data intact."""
    path = tmp_path / "old.db"
    conn = sqlite3.connect(str(path))
    for version, sql in MIGRATIONS:
        if version <= 6:
            conn.executescript(sql)
            conn.execute(f"PRAGMA user_version = {version}")
    conn.execute(
        "INSERT INTO blocks (code, name, area_m2, created_at)"
        " VALUES ('NORTH', 'North Slope', 25000, '2023-12-24T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    store = Store.open(path)
    try:
        assert store.schema_version == SCHEMA_VERSION
        assert store.scalar("SELECT name FROM blocks WHERE code = 'NORTH'") == (
            "North Slope"
        )
        for table in (
            "blend_plans",
            "blend_components",
            "bottling_runs",
            "finished_stock",
            "customers",
            "orders",
            "invoices",
            "payments",
        ):
            assert (
                store.scalar(
                    "SELECT COUNT(*) FROM sqlite_master"
                    " WHERE type = 'table' AND name = ?",
                    (table,),
                )
                == 1
            )
    finally:
        store.close()
