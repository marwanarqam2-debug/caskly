"""Vinegar: theory ceiling, acidity climb, dilution floor."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok(
        "vessel",
        "add",
        "T1",
        "--kind",
        "tank",
        "--capacity-l",
        "5000",
        "--material",
        "stainless",
        "--location",
        "tank hall",
    )
    c.ok(
        "lot",
        "add",
        "L26-CHA",
        "--name",
        "North Chardonnay",
        "--vintage",
        "2026",
        "--style",
        "white",
        "--variety",
        "Chardonnay",
        "--status",
        "ready",
        "--volume-l",
        "2000",
        "--vessel",
        "T1",
        "--started-on",
        "2026-09-20",
    )
    return c


def setup(cli: Cli) -> None:
    cli.ok(
        "vinegar",
        "acetator",
        "add",
        "ORL1",
        "--name",
        "Orleans barrel 1",
        "--kind",
        "orleans_barrel",
        "--capacity-l",
        "225",
    )
    cli.ok(
        "vinegar",
        "culture",
        "add",
        "MOTHER1",
        "--name",
        "House mother",
        "--source",
        "2024 barrel",
        "--generation",
        "3",
        "--on",
        "2026-09-01",
    )


def start(cli: Cli, code: str = "VIN1", **over: str) -> dict[str, Any]:
    flags = {
        "--acetator": "ORL1",
        "--culture": "MOTHER1",
        "--lot": "L26-CHA",
        "--volume-l": "200",
        "--starting-abv-pct": "12",
        "--target-acidity": "6",
        "--on": "2026-10-01",
    }
    flags.update(over)
    argv = ["vinegar", "start", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)["batch"]


def test_submerged_without_aeration_refused(cli: Cli) -> None:
    err = cli.fails(
        2,
        "vinegar",
        "acetator",
        "add",
        "SUB1",
        "--name",
        "Submerged",
        "--kind",
        "submerged",
        "--capacity-l",
        "1000",
    )
    assert "need oxygen" in str(err)
    ok = cli.ok(
        "vinegar",
        "acetator",
        "add",
        "SUB1",
        "--name",
        "Submerged",
        "--kind",
        "submerged",
        "--capacity-l",
        "1000",
        "--aerated",
    )["acetator"]
    assert ok["aerated"] is True


def test_theory_ceiling_refuses_unreachable_target(cli: Cli) -> None:
    setup(cli)
    # 8% ABV makes at most 8.23 g/100mL in theory.
    err = cli.fails(
        2,
        "vinegar",
        "start",
        "VIN9",
        "--acetator",
        "ORL1",
        "--culture",
        "MOTHER1",
        "--lot",
        "L26-CHA",
        "--volume-l",
        "100",
        "--starting-abv-pct",
        "8",
        "--target-acidity",
        "9",
    )
    assert "unreachable" in str(err)


def test_target_below_vinegar_floor_refused(cli: Cli) -> None:
    setup(cli)
    err = cli.fails(
        2,
        "vinegar",
        "start",
        "VIN9",
        "--acetator",
        "ORL1",
        "--culture",
        "MOTHER1",
        "--lot",
        "L26-CHA",
        "--volume-l",
        "100",
        "--starting-abv-pct",
        "12",
        "--target-acidity",
        "3",
    )
    assert "below the 4 g/100mL vinegar floor" in str(err)


def test_start_derives_theory_and_advances_generation(cli: Cli) -> None:
    setup(cli)
    view = start(cli)
    # 12% ABV x 1.029 = 12.34 g/100mL theoretical max.
    assert view["theoretical_max_acidity_g_100ml"] == "12.34"
    assert view["target_reached"] is False
    cultures = cli.ok("vinegar", "culture", "list")["cultures"]
    assert cultures[0]["generation"] == 4
    assert cultures[0]["batches_inoculated"] == 1


def test_tired_culture_cannot_inoculate(cli: Cli) -> None:
    setup(cli)
    cli.ok(
        "vinegar",
        "culture",
        "status",
        "MOTHER1",
        "--status",
        "tired",
        "--reason",
        "ethyl acetate notes",
    )
    err = cli.fails(
        1,
        "vinegar",
        "start",
        "VIN9",
        "--acetator",
        "ORL1",
        "--culture",
        "MOTHER1",
        "--lot",
        "L26-CHA",
        "--volume-l",
        "100",
        "--starting-abv-pct",
        "12",
        "--target-acidity",
        "6",
    )
    assert "ethyl acetate" in str(err)


def test_acetator_capacity_enforced(cli: Cli) -> None:
    setup(cli)
    start(cli)
    err = cli.fails(
        1,
        "vinegar",
        "start",
        "VIN2",
        "--acetator",
        "ORL1",
        "--culture",
        "MOTHER1",
        "--lot",
        "L26-CHA",
        "--volume-l",
        "100",
        "--starting-abv-pct",
        "12",
        "--target-acidity",
        "6",
    )
    assert "headspace for air" in str(err)


def test_acidity_climb_and_efficiency(cli: Cli) -> None:
    setup(cli)
    start(cli)
    view = cli.ok(
        "vinegar",
        "read",
        "VIN1",
        "--acidity",
        "3",
        "--residual-alcohol-pct",
        "8",
        "--on",
        "2026-10-15",
    )["batch"]
    assert view["current_acidity_g_100ml"] == "3"
    # 3 of 12.34 theory = 24.3%.
    assert view["conversion_efficiency_pct"] == 24.3
    assert view["predicted_finish_on"] is not None
    view = cli.ok(
        "vinegar",
        "read",
        "VIN1",
        "--acidity",
        "6.2",
        "--residual-alcohol-pct",
        "1",
        "--on",
        "2026-11-15",
    )["batch"]
    assert view["target_reached"] is True
    assert view["over_oxidation_risk"] is False


def test_falling_acidity_refused(cli: Cli) -> None:
    setup(cli)
    start(cli)
    cli.ok("vinegar", "read", "VIN1", "--acidity", "5", "--on", "2026-10-15")
    err = cli.fails(
        2,
        "vinegar",
        "read",
        "VIN1",
        "--acidity",
        "4.5",
        "--on",
        "2026-10-20",
    )
    assert "do not un-make acid" in str(err)


def test_over_oxidation_risk_flag(cli: Cli) -> None:
    setup(cli)
    start(cli)
    view = cli.ok(
        "vinegar",
        "read",
        "VIN1",
        "--acidity",
        "5",
        "--residual-alcohol-pct",
        "0.3",
        "--on",
        "2026-11-01",
    )["batch"]
    assert view["over_oxidation_risk"] is True


def finished(cli: Cli) -> None:
    setup(cli)
    start(cli)
    cli.ok(
        "vinegar",
        "read",
        "VIN1",
        "--acidity",
        "7",
        "--residual-alcohol-pct",
        "0.8",
        "--on",
        "2026-11-15",
    )
    cli.ok("vinegar", "age", "VIN1", "--on", "2026-11-16")


def test_age_short_of_target_needs_override(cli: Cli) -> None:
    setup(cli)
    start(cli)
    cli.ok("vinegar", "read", "VIN1", "--acidity", "5", "--on", "2026-11-01")
    err = cli.fails(2, "vinegar", "age", "VIN1", "--on", "2026-11-02")
    assert "ageing short of target" in str(err)


def test_infuse_only_after_acetification(cli: Cli) -> None:
    setup(cli)
    start(cli)
    err = cli.fails(
        1,
        "vinegar",
        "infuse",
        "VIN1",
        "--kind",
        "herb",
        "--ingredient",
        "tarragon",
        "--steep-days",
        "14",
    )
    assert "never during" in str(err)
    cli.ok(
        "vinegar",
        "read",
        "VIN1",
        "--acidity",
        "6.5",
        "--residual-alcohol-pct",
        "0.8",
        "--on",
        "2026-11-15",
    )
    cli.ok("vinegar", "age", "VIN1", "--on", "2026-11-16")
    view = cli.ok(
        "vinegar",
        "infuse",
        "VIN1",
        "--kind",
        "herb",
        "--ingredient",
        "tarragon",
        "--steep-days",
        "14",
        "--on",
        "2026-11-20",
    )["batch"]
    assert view["infusions"][0]["ingredient"] == "tarragon"


def test_bottle_ageing_minimum_and_dilution(cli: Cli) -> None:
    finished(cli)
    err = cli.fails(2, "vinegar", "bottle", "VIN1", "--on", "2026-12-01")
    assert "ages at least 90 days" in str(err)
    # 200 L at 7 diluted to 6: diluent = 200*(7-6)/6 = 33.333 L.
    view = cli.ok(
        "vinegar",
        "bottle",
        "VIN1",
        "--bottled-acidity",
        "6",
        "--on",
        "2027-02-20",
    )["batch"]
    assert view["status"] == "bottled"
    assert view["bottled_acidity_g_100ml"] == "6"
    assert view["diluent_l"] == "33.333"


def test_dilution_below_floor_refused(cli: Cli) -> None:
    finished(cli)
    err = cli.fails(
        2,
        "vinegar",
        "bottle",
        "VIN1",
        "--bottled-acidity",
        "3.5",
        "--on",
        "2027-02-20",
    )
    assert "not vinegar" in str(err)


def test_report_and_kinds(cli: Cli) -> None:
    finished(cli)
    report = cli.ok("vinegar", "report", "--as-of", "2026-12-01")
    assert report["ageing"] == 1
    assert report["acetators"][0]["occupied_l"] == "200"
    kinds = cli.ok("vinegar", "kinds")
    assert kinds["vinegar_floor_g_100ml"] == "4"
    listed = cli.ok("vinegar", "list", "--status", "ageing")["batches"]
    assert [b["code"] for b in listed] == ["VIN1"]
