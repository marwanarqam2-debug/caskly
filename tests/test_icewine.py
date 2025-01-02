"""Icewine: the freeze gate, frozen press, fermentation arithmetic."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    return c


def register(cli: Cli, code: str = "ICE1", **over: str) -> dict[str, Any]:
    flags = {
        "--block": "NORTH",
        "--variety": "Chardonnay",
        "--vintage": "2026",
        "--expected-kg": "4000",
        "--target-brix": "38",
        "--on": "2026-10-15",
    }
    flags.update(over)
    argv = ["icewine", "register", code]
    for key, value in flags.items():
        argv += [key, value]
    argv.append("--netted")
    return cli.ok(*argv)


def test_happy_path(cli: Cli) -> None:
    lot = register(cli)["lot"]
    assert lot["status"] == "hanging"
    assert lot["netted"] is True
    cli.ok(
        "icewine",
        "read",
        "ICE1",
        "--temperature-c",
        "2",
        "--berry-brix",
        "30",
        "--on",
        "2026-11-01",
    )
    cli.ok(
        "icewine",
        "read",
        "ICE1",
        "--temperature-c",
        "-5",
        "--berry-brix",
        "34",
        "--on",
        "2026-12-01",
    )
    read = cli.ok(
        "icewine",
        "read",
        "ICE1",
        "--temperature-c",
        "-11",
        "--berry-brix",
        "38",
        "--on",
        "2027-01-05",
    )["lot"]
    assert read["freeze_thaw_cycles"] == 1
    assert read["hanging_days"] == 82
    picked = cli.ok(
        "icewine",
        "pick",
        "ICE1",
        "--temperature-c",
        "-10",
        "--picked-kg",
        "2600",
        "--on",
        "2027-01-06",
    )["lot"]
    assert picked["status"] == "picked"
    assert picked["hanging_loss_pct"] == 35.0
    pressed = cli.ok(
        "icewine",
        "press",
        "ICE1",
        "--temperature-c",
        "-9",
        "--press-volume-l",
        "520",
        "--must-brix",
        "38",
        "--must-ta-g-l",
        "11",
        "--on",
        "2027-01-06",
    )["lot"]
    assert pressed["press_yield_l_per_kg"] == "0.2"
    assert pressed["earns_icewine_name"] is True
    assert pressed["must_sugar_g_l"] == "395.2"
    assert pressed["sugar_acid_ratio"] == "35.92"
    finished = cli.ok(
        "icewine",
        "finish",
        "ICE1",
        "--final-abv-pct",
        "11",
        "--residual-sugar-g-l",
        "200",
        "--on",
        "2027-04-01",
    )["lot"]
    assert finished["status"] == "finished"


def test_registration_floor(cli: Cli) -> None:
    cli.fails(
        2,
        "icewine",
        "register",
        "ICEX",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vintage",
        "2026",
        "--expected-kg",
        "1000",
        "--target-brix",
        "30",
    )
    register(cli)
    cli.fails(
        1,
        "icewine",
        "register",
        "ICE1",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vintage",
        "2026",
        "--expected-kg",
        "1000",
        "--target-brix",
        "38",
    )


def test_reading_rules_and_bird_risk(cli: Cli) -> None:
    cli.ok(
        "icewine",
        "register",
        "ICE-OPEN",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vintage",
        "2026",
        "--expected-kg",
        "2000",
        "--target-brix",
        "36",
        "--on",
        "2026-10-15",
    )
    cli.ok(
        "icewine",
        "read",
        "ICE-OPEN",
        "--berry-brix",
        "32",
        "--on",
        "2026-11-01",
    )
    # Brix does not fall while hanging.
    cli.fails(
        2,
        "icewine",
        "read",
        "ICE-OPEN",
        "--berry-brix",
        "28",
        "--on",
        "2026-11-10",
    )
    cli.fails(2, "icewine", "read", "ICE-OPEN", "--on", "2026-11-10")
    cli.fails(
        1,
        "icewine",
        "read",
        "ICE-OPEN",
        "--temperature-c",
        "-2",
        "--on",
        "2026-11-01",
    )
    report = cli.ok("icewine", "report", "--as-of", "2026-12-01")
    assert [lot["code"] for lot in report["bird_loss_risk"]] == ["ICE-OPEN"]
    assert report["hanging"] == 1


def test_pick_and_press_physics(cli: Cli) -> None:
    register(cli)
    # Warmer than -8 C is not an icewine pick, no override exists.
    cli.fails(
        2,
        "icewine",
        "pick",
        "ICE1",
        "--temperature-c",
        "-5",
        "--picked-kg",
        "2600",
        "--on",
        "2027-01-06",
    )
    # Picked weight cannot exceed what was registered hanging.
    cli.fails(
        2,
        "icewine",
        "pick",
        "ICE1",
        "--temperature-c",
        "-10",
        "--picked-kg",
        "4500",
        "--on",
        "2027-01-06",
    )
    cli.ok(
        "icewine",
        "pick",
        "ICE1",
        "--temperature-c",
        "-10",
        "--picked-kg",
        "2600",
        "--on",
        "2027-01-06",
    )
    cli.fails(
        1,
        "icewine",
        "read",
        "ICE1",
        "--temperature-c",
        "-10",
        "--on",
        "2027-01-07",
    )
    # Pressing thawed, and yield past the frozen ceiling.
    cli.fails(
        2,
        "icewine",
        "press",
        "ICE1",
        "--temperature-c",
        "-2",
        "--press-volume-l",
        "520",
        "--must-brix",
        "38",
        "--on",
        "2027-01-06",
    )
    cli.fails(
        2,
        "icewine",
        "press",
        "ICE1",
        "--temperature-c",
        "-9",
        "--press-volume-l",
        "1200",
        "--must-brix",
        "38",
        "--on",
        "2027-01-06",
    )
    pressed = cli.ok(
        "icewine",
        "press",
        "ICE1",
        "--temperature-c",
        "-9",
        "--press-volume-l",
        "520",
        "--must-brix",
        "32",
        "--on",
        "2027-01-06",
    )["lot"]
    assert pressed["earns_icewine_name"] is False


def test_finish_gates(cli: Cli) -> None:
    register(cli)
    cli.ok(
        "icewine",
        "pick",
        "ICE1",
        "--temperature-c",
        "-10",
        "--picked-kg",
        "2600",
        "--on",
        "2027-01-06",
    )
    cli.fails(
        1,
        "icewine",
        "finish",
        "ICE1",
        "--final-abv-pct",
        "11",
        "--residual-sugar-g-l",
        "200",
    )
    cli.ok(
        "icewine",
        "press",
        "ICE1",
        "--temperature-c",
        "-9",
        "--press-volume-l",
        "520",
        "--must-brix",
        "38",
        "--on",
        "2027-01-06",
    )
    # Alcohol outside the band, dry finish, broken arithmetic.
    cli.fails(
        2,
        "icewine",
        "finish",
        "ICE1",
        "--final-abv-pct",
        "15",
        "--residual-sugar-g-l",
        "140",
    )
    cli.fails(
        2,
        "icewine",
        "finish",
        "ICE1",
        "--final-abv-pct",
        "12.5",
        "--residual-sugar-g-l",
        "40",
    )
    cli.fails(
        2,
        "icewine",
        "finish",
        "ICE1",
        "--final-abv-pct",
        "8",
        "--residual-sugar-g-l",
        "200",
    )
    # Residual sugar past what the must held.
    cli.fails(
        2,
        "icewine",
        "finish",
        "ICE1",
        "--final-abv-pct",
        "8",
        "--residual-sugar-g-l",
        "450",
        "--override",
        "analysis pending",
    )
    finished = cli.ok(
        "icewine",
        "finish",
        "ICE1",
        "--final-abv-pct",
        "11",
        "--residual-sugar-g-l",
        "200",
        "--on",
        "2027-04-01",
    )["lot"]
    assert finished["status"] == "finished"
    cli.fails(1, "icewine", "discard", "ICE1", "--reason", "too late")


def test_under_floor_must_needs_override(cli: Cli) -> None:
    register(cli)
    cli.ok(
        "icewine",
        "pick",
        "ICE1",
        "--temperature-c",
        "-9",
        "--picked-kg",
        "2000",
        "--on",
        "2027-01-06",
    )
    cli.ok(
        "icewine",
        "press",
        "ICE1",
        "--temperature-c",
        "-8",
        "--press-volume-l",
        "400",
        "--must-brix",
        "32",
        "--on",
        "2027-01-06",
    )
    cli.fails(
        2,
        "icewine",
        "finish",
        "ICE1",
        "--final-abv-pct",
        "10",
        "--residual-sugar-g-l",
        "160",
    )
    finished = cli.ok(
        "icewine",
        "finish",
        "ICE1",
        "--final-abv-pct",
        "10",
        "--residual-sugar-g-l",
        "160",
        "--override",
        "sold as late-harvest dessert wine",
        "--on",
        "2027-04-01",
    )["lot"]
    assert finished["status"] == "finished"


def test_listing_kinds_report(cli: Cli) -> None:
    register(cli)
    cli.ok(
        "icewine",
        "read",
        "ICE1",
        "--temperature-c",
        "-9",
        "--berry-brix",
        "37",
        "--on",
        "2027-01-05",
    )
    listed = cli.ok("icewine", "list", "--status", "hanging", "--as-of", "2027-01-05")[
        "lots"
    ]
    assert [lot["code"] for lot in listed] == ["ICE1"]
    kinds = cli.ok("icewine", "kinds")
    assert kinds["must_brix_floor"] == "35"
    assert kinds["pick_temperature_max_c"] == "-8"
    report = cli.ok("icewine", "report", "--as-of", "2027-01-05")
    assert [lot["code"] for lot in report["ready_by_brix"]] == ["ICE1"]
    discarded = cli.ok("icewine", "discard", "ICE1", "--reason", "rot took the block")[
        "lot"
    ]
    assert discarded["status"] == "discarded"
