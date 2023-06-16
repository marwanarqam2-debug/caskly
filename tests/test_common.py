"""Shared-helper and operational-logging contracts."""

from __future__ import annotations

import logging

import pytest
from helpers import Cli

from caskly.cli import configure_logging, main
from caskly.common import entity_auditor, ledger_sum, row_auditor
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
