"""Blanketing: dilution gas math, protection spans, verdicts, stock."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli

from caskly.blanketing import (
    exchanges_x10,
    gas_required_ml,
    pickup_centi,
    protection_days,
    risk_tier,
)


def add_gas(cli: Cli, code: str, kind: str, stock: str, flags: str = "") -> Any:
    argv = ["blanketing", "gas", "add", code, "--kind", kind, "--stock-l", stock]
    return cli.ok(*argv, *flags.split())["gas"]


def add_lot(cli: Cli, code: str, vessel: str, style: str, volume: str, *x: str) -> None:
    argv = ["lot", "add", code, "--name", code, "--vintage", "2026"]
    argv += ["--style", style, "--status", "ageing", "--volume-l", volume]
    cli.ok(*argv, "--vessel", vessel, *x)


def fails(cli: Cli, code: int, *x: str) -> dict[str, Any]:
    return cli.fails(code, "blanketing", *x)


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.ok("init")
    # 1,000 L tank, 900 L of white: a 100 L headspace to blanket.
    c.ok("vessel", "add", "T1", "--capacity-l", "1000", "--location", "tank hall")
    add_lot(c, "L26-CHA", "T1", "white", "900", "--started-on", "2026-09-01")
    add_gas(
        c,
        "N2",
        "nitrogen",
        "2000",
        "--cylinder-l 5000 --pressure-bar 200 --price-per-l 0.05" " --low-stock-l 1750",
    )
    return c


def blanket(cli: Cli, *x: str) -> dict[str, Any]:
    argv = ["blanketing", "blanket", "--vessel", "T1", "--gas", "N2"]
    return cli.ok(*argv, "--on", "2026-10-01", *x)["blanket"]


def status(cli: Cli, code: str, as_of: str) -> dict[str, Any]:
    return cli.ok("blanketing", "status", code, "--as-of", as_of)["status"]


def verify(cli: Cli, o2: str, on: str) -> dict[str, Any]:
    argv = ["blanketing", "verify", "--vessel", "T1", "--o2-pct", o2]
    return cli.ok(*argv, "--on", on)["verification"]


def test_dilution_and_protection_math_pure() -> None:
    # Argon stratifies: 1.9 exchanges to a white's 1.0% where
    # nitrogen's mixing needs 3.1. CO2 and blends sit between.
    assert exchanges_x10("nitrogen", 10) == 31
    assert exchanges_x10("argon", 10) == 19
    assert exchanges_x10("co2", 20) == 18
    assert exchanges_x10("blend", 15) == 22
    assert gas_required_ml(100_000, "argon", 10) == 190_000
    assert gas_required_ml(100_000, "nitrogen", 30) == 200_000
    # Seal quality scales the gas's base span, half-up.
    assert protection_days("nitrogen", "standard") == 10
    assert protection_days("argon", "tight") == 30
    assert protection_days("nitrogen", "poor") == 6
    assert protection_days("co2", "standard") == 15
    # Grace is by style: a white escalates fast, fortified slowly.
    assert risk_tier("white", 3) == "watch"
    assert risk_tier("white", 4) == "elevated"
    assert risk_tier("white", 7) == "critical"
    assert risk_tier("fortified", 14) == "watch"
    assert risk_tier("fortified", 29) == "critical"
    # Pickup scales with ullage and never passes saturation.
    assert pickup_centi("white", 4, 100_000, 1_000_000) == 2
    assert pickup_centi("white", 10_000, 1_000_000, 1_000_000) == 800
    assert pickup_centi("red", 0, 100_000, 1_000_000) == 0


def test_blanket_arithmetic_drawdown_and_states(cli: Cli) -> None:
    view = blanket(cli)
    # 100 L headspace x 3.1 exchanges = 310 L at 5c/L = $15.50;
    # nitrogen under a standard seal holds 10 days.
    assert (view["headspace_l"], view["wine_l"]) == ("100", "900")
    assert (view["exchanges"], view["gas_l"]) == ("3.1", "310")
    assert (view["target_o2_pct"], view["cost"]) == ("1", "$15.50")
    assert (view["cost_cents"], view["protection_days"]) == (1_550, 10)
    assert view["due_on"] == "2026-10-11"
    # Stock and pressure draw down together: 2000 -> 1690 L,
    # 200 bar -> 169 bar, and 1690 L is under the low threshold.
    assert (view["gas_stock_l"], view["gas_pressure_bar"]) == ("1690", "169")
    assert view["low_stock"] is True
    gas = cli.ok("blanketing", "gas", "show", "N2")["gas"]
    assert (gas["stock_l"], gas["drawn_l"]) == ("1690", "310")
    assert (gas["spent_cents"], gas["blankets"]) == (1_550, 1)
    # The same rows answer protected, due and overdue by date.
    early = status(cli, "T1", "2026-10-05")
    assert (early["protection_status"], early["days_until_due"]) == ("protected", 6)
    assert (early["ullage_pct"], early["estimated_do_pickup_centi_mg_l"]) == (10.0, 0)
    assert status(cli, "T1", "2026-10-09")["protection_status"] == "due"
    late = status(cli, "T1", "2026-10-15")
    assert (late["protection_status"], late["days_overdue"]) == ("overdue", 4)
    assert (late["risk_tier"], late["estimated_do_pickup_mg_l"]) == ("elevated", "0.02")
    worse = status(cli, "T1", "2026-10-20")
    assert (worse["days_overdue"], worse["risk_tier"]) == (9, "critical")
    assert worse["estimated_do_pickup_centi_mg_l"] == 5


def test_argon_needs_less_gas_and_holds_longer(cli: Cli) -> None:
    add_gas(
        cli,
        "AR",
        "argon",
        "1000",
        "--cylinder-l 2000 --pressure-bar 150 --price-per-l 0.20" " --low-stock-l 100",
    )
    view = cli.ok(
        "blanketing",
        "blanket",
        "--vessel",
        "T1",
        "--gas",
        "AR",
        "--seal",
        "tight",
        "--on",
        "2026-10-01",
    )["blanket"]
    # 1.9 exchanges of 100 L = 190 L at 20c/L; a tight argon
    # blanket holds the full 30 days.
    assert (view["exchanges"], view["gas_l"]) == ("1.9", "190")
    assert (view["cost_cents"], view["due_on"]) == (3_800, "2026-10-31")
    assert (view["gas_stock_l"], view["gas_pressure_bar"]) == ("810", "121.5")
    assert view["low_stock"] is False


def test_verification_fail_shortens_pass_restores(cli: Cli) -> None:
    blanket(cli)
    passed = verify(cli, "0.8", "2026-10-03")
    assert (passed["verdict"], passed["target_o2_pct"]) == ("pass", "1")
    assert (passed["effective_due_on"], passed["shortened"]) == ("2026-10-11", False)
    # A reading over target proves the blanket is not holding:
    # protection pulls in to two days past the reading.
    failed = verify(cli, "2.5", "2026-10-05")
    assert (failed["verdict"], failed["effective_due_on"]) == ("fail", "2026-10-07")
    assert failed["shortened"] is True
    state = status(cli, "T1", "2026-10-08")
    assert (state["protection_status"], state["days_overdue"]) == ("overdue", 1)
    assert state["risk_tier"] == "watch"
    assert "verification-failed" in state["flags"]
    assert state["latest_verification"]["o2_pct"] == "2.5"
    # A later passing reading restores the original due date.
    restored = verify(cli, "0.9", "2026-10-08")
    assert (restored["verdict"], restored["effective_due_on"]) == ("pass", "2026-10-11")
    assert status(cli, "T1", "2026-10-08")["protection_status"] == "due"


def test_stock_refusal_low_stock_and_restock(cli: Cli) -> None:
    add_gas(cli, "SMALL", "nitrogen", "100", "--cylinder-l 500 --price-per-l 0.05")
    # 310 L needed, 100 L in stock: refused whole, nothing drawn.
    err = fails(
        cli, 1, "blanket", "--vessel", "T1", "--gas", "SMALL", "--on", "2026-10-01"
    )
    assert err["error"] == "insufficient_quantity"
    assert cli.ok("blanketing", "gas", "show", "SMALL")["gas"]["stock_l"] == "100"
    # Restock with a gauge reading; overfilling the bank refuses.
    gas = cli.ok(
        "blanketing",
        "gas",
        "restock",
        "SMALL",
        "--volume-l",
        "400",
        "--pressure-bar",
        "200",
    )["gas"]
    assert (gas["stock_l"], gas["pressure_bar"]) == ("500", "200")
    fails(cli, 2, "gas", "restock", "SMALL", "--volume-l", "1")
    # Without a reading, pressure follows the fill: blanketing
    # took N2 to 1690 L at 169 bar; 310 L back restores 200 bar.
    blanket(cli)
    gas = cli.ok("blanketing", "gas", "restock", "N2", "--volume-l", "310")["gas"]
    assert (gas["stock_l"], gas["pressure_bar"]) == ("2000", "200")
    assert gas["low_stock"] is False


def test_never_blanketed_and_report(cli: Cli) -> None:
    cli.ok("vessel", "add", "T2", "--capacity-l", "500")
    add_lot(cli, "L26-CAB", "T2", "red", "400", "--started-on", "2026-09-01")
    never = status(cli, "T2", "2026-10-15")
    assert (never["protection_status"], never["risk_tier"]) == ("never", "watch")
    # 44 days unblanketed at the red rate over 20% ullage.
    assert never["estimated_do_pickup_centi_mg_l"] == 26
    assert never["estimated_do_pickup_mg_l"] == "0.26"
    blanket(cli)
    report = cli.ok("blanketing", "report", "--as-of", "2026-10-15")
    assert (report["vessels"], report["overdue"]) == (2, 1)
    assert (report["never"], report["protected"]) == (1, 0)
    assert report["overdue_vessels"][0]["vessel_code"] == "T1"
    assert report["overdue_vessels"][0]["risk_tier"] == "elevated"
    assert report["never_blanketed"][0]["vessel_code"] == "T2"
    assert [g["code"] for g in report["low_stock_gases"]] == ["N2"]
    assert (report["blankets"], report["gas_used_l"]) == (1, "310")
    assert report["cost_cents"] == 1_550


def test_gas_defaults_list_and_kinds(cli: Cli) -> None:
    gas = add_gas(cli, "BL", "blend", "1000")
    # Capacity defaults to stock, low-stock to a fifth of it.
    assert (gas["capacity_l"], gas["low_stock_l"]) == ("1000", "200")
    assert gas["low_stock"] is False
    assert gas["price_cents_per_litre"] == 0
    listed = cli.ok("blanketing", "gas", "list")["gases"]
    assert [g["code"] for g in listed] == ["BL", "N2"]
    kinds = cli.ok("blanketing", "kinds")
    assert kinds["air_o2_pct"] == "20.9"
    assert kinds["target_o2_pct_by_style"]["white"] == "1"
    assert kinds["target_o2_pct_by_style"]["fortified"] == "3"
    assert kinds["base_protection_days"]["argon"] == 30
    assert kinds["grace_days_by_style"]["white"] == 3


def test_reblanket_explicit_target_and_events(cli: Cli) -> None:
    blanket(cli)
    # A looser explicit target needs fewer exchanges; a poor
    # seal holds nitrogen for only 6 days.
    view = cli.ok(
        "blanketing",
        "blanket",
        "--vessel",
        "T1",
        "--gas",
        "N2",
        "--seal",
        "poor",
        "--target-o2-pct",
        "3",
        "--on",
        "2026-10-12",
    )["blanket"]
    assert (view["exchanges"], view["gas_l"]) == ("2", "200")
    assert (view["cost_cents"], view["protection_days"]) == (1_000, 6)
    assert view["due_on"] == "2026-10-18"
    events = cli.ok("blanketing", "events", "--vessel", "T1")
    assert (len(events["events"]), events["gas_used_l"]) == (2, "510")
    assert (events["cost_cents"], events["cost"]) == (2_550, "$25.50")
    assert cli.ok("blanketing", "events", "--gas", "N2")["gas_used_l"] == "510"
    state = status(cli, "T1", "2026-10-13")
    assert (state["protection_status"], state["last_blanket_on"]) == (
        "protected",
        "2026-10-12",
    )


def test_illegal_inputs(cli: Cli) -> None:
    # Duplicate gas (case-insensitive) and stock over capacity.
    fails(cli, 1, "gas", "add", "n2", "--kind", "argon", "--stock-l", "10")
    fails(
        cli,
        2,
        "gas",
        "add",
        "X",
        "--kind",
        "argon",
        "--stock-l",
        "600",
        "--cylinder-l",
        "500",
    )
    # Verifying a vessel that was never blanketed.
    err = fails(
        cli, 1, "verify", "--vessel", "T1", "--o2-pct", "0.5", "--on", "2026-10-01"
    )
    assert err["error"] == "illegal_transition"
    # Targets outside the plausible band; unknown vessel and gas.
    for target in ("0.2", "6"):
        fails(
            cli,
            2,
            "blanket",
            "--vessel",
            "T1",
            "--gas",
            "N2",
            "--target-o2-pct",
            target,
            "--on",
            "2026-10-01",
        )
    fails(cli, 2, "blanket", "--vessel", "NOPE", "--gas", "N2", "--on", "2026-10-01")
    fails(cli, 2, "blanket", "--vessel", "T1", "--gas", "NOPE", "--on", "2026-10-01")
    blanket(cli)
    # No backdating a blanket or a verification over the latest;
    # headspace oxygen cannot exceed air itself.
    fails(cli, 2, "blanket", "--vessel", "T1", "--gas", "N2", "--on", "2026-09-30")
    fails(cli, 2, "verify", "--vessel", "T1", "--o2-pct", "0.5", "--on", "2026-09-30")
    fails(cli, 2, "verify", "--vessel", "T1", "--o2-pct", "25", "--on", "2026-10-02")
    # Full and empty vessels have nothing to blanket.
    cli.ok("vessel", "add", "TFULL", "--capacity-l", "500")
    add_lot(cli, "L26-FULL", "TFULL", "red", "500")
    fails(cli, 2, "blanket", "--vessel", "TFULL", "--gas", "N2", "--on", "2026-10-01")
    cli.ok("vessel", "add", "TEMPTY", "--capacity-l", "500")
    fails(cli, 1, "blanket", "--vessel", "TEMPTY", "--gas", "N2", "--on", "2026-10-01")
    empty = status(cli, "TEMPTY", "2026-10-01")
    assert empty["protection_status"] == "never"
    assert "empty" in empty["flags"]
    assert empty["risk_tier"] is None
