"""Pet-nat ancestral method: sugar is pressure, glass is law."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok("vessel", "add", "T1", "--kind", "tank", "--capacity-l", "5000")
    return c


def start(cli: Cli, code: str = "PN1", **over: str) -> dict[str, Any]:
    flags = {
        "--block": "NORTH",
        "--variety": "Chardonnay",
        "--vessel": "T1",
        "--vintage": "2026",
        "--style": "classic",
        "--target-pressure-bar": "2.5",
        "--bottle-ml": "750",
        "--bottle-rating-bar": "6",
        "--closure": "crown",
        "--starting-brix": "20",
        "--on": "2026-09-10",
    }
    flags.update(over)
    argv = ["petnat", "start", code]
    for key, value in flags.items():
        argv += [key, value]
    return cli.ok(*argv)


def bottle(cli: Cli, code: str = "PN1", **over: str) -> dict[str, Any]:
    flags = {
        "--residual-sugar-g-l": "10",
        "--abv-pct": "10.5",
        "--volume-l": "750",
        "--bottles": "990",
        "--on": "2026-09-18",
    }
    flags.update(over)
    argv = ["petnat", "bottle", code]
    for key, value in flags.items():
        argv += [key, value]
    return cli.ok(*argv)


def test_happy_path(cli: Cli) -> None:
    lot = start(cli)["lot"]
    assert lot["status"] == "fermenting"
    assert lot["style_pressure_band_bar"] == ["2", "3.5"]
    cli.ok(
        "petnat",
        "read",
        "PN1",
        "--temperature-c",
        "18",
        "--brix",
        "8",
        "--on",
        "2026-09-15",
    )
    read = cli.ok(
        "petnat",
        "read",
        "PN1",
        "--temperature-c",
        "25",
        "--brix",
        "3",
        "--on",
        "2026-09-17",
    )["lot"]
    assert read["latest_brix"] == "3"
    assert read["hot_readings"] == 1
    bottled = bottle(cli)["lot"]
    assert bottled["status"] == "bottled"
    assert bottled["predicted_pressure_bar"] == "2.5"
    assert bottled["predicted_in_band"] is True
    assert bottled["rating_headroom_bar"] == "3.5"
    assert bottled["fill_loss_pct"] == "1"
    checked = cli.ok(
        "petnat",
        "check",
        "PN1",
        "--pressure-bar",
        "2.4",
        "--temperature-c",
        "15",
        "--on",
        "2026-10-20",
    )["lot"]
    assert checked["peak_pressure_bar"] == "2.4"
    assert checked["leak_suspected"] is False
    finished = cli.ok(
        "petnat",
        "finish",
        "PN1",
        "--final-abv-pct",
        "11.1",
        "--residual-sugar-g-l",
        "1.5",
        "--pressure-bar",
        "2.4",
        "--sediment",
        "--on",
        "2026-11-01",
    )["lot"]
    assert finished["status"] == "finished"
    assert finished["sediment_declared"] is True
    assert finished["days_in_bottle"] == 44


def test_start_rules(cli: Cli) -> None:
    # Target outside the style band.
    cli.fails(
        2,
        "petnat",
        "start",
        "PNX",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "T1",
        "--vintage",
        "2026",
        "--style",
        "gentle",
        "--target-pressure-bar",
        "3",
        "--bottle-ml",
        "750",
        "--bottle-rating-bar",
        "6",
        "--closure",
        "crown",
        "--starting-brix",
        "20",
    )
    # Bottle rating under the target.
    cli.fails(
        2,
        "petnat",
        "start",
        "PNX",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "T1",
        "--vintage",
        "2026",
        "--style",
        "classic",
        "--target-pressure-bar",
        "3",
        "--bottle-ml",
        "750",
        "--bottle-rating-bar",
        "2.5",
        "--closure",
        "crown",
        "--starting-brix",
        "20",
    )
    start(cli)
    cli.fails(
        1,
        "petnat",
        "start",
        "PN1",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "T1",
        "--vintage",
        "2026",
        "--style",
        "classic",
        "--target-pressure-bar",
        "2.5",
        "--bottle-ml",
        "750",
        "--bottle-rating-bar",
        "6",
        "--closure",
        "crown",
        "--starting-brix",
        "20",
    )


def test_bottling_sugar_is_pressure(cli: Cli) -> None:
    start(cli)
    # Too little sugar to sparkle.
    cli.fails(
        2,
        "petnat",
        "bottle",
        "PN1",
        "--residual-sugar-g-l",
        "3",
        "--abv-pct",
        "11",
        "--volume-l",
        "750",
        "--bottles",
        "990",
        "--on",
        "2026-09-18",
    )
    # Ordnance sugar, refused whatever the glass claims.
    cli.fails(
        2,
        "petnat",
        "bottle",
        "PN1",
        "--residual-sugar-g-l",
        "30",
        "--abv-pct",
        "8",
        "--volume-l",
        "750",
        "--bottles",
        "990",
        "--on",
        "2026-09-18",
    )
    # Predicted pressure past the rating: no override exists.
    start(cli, "PN2", **{"--bottle-rating-bar": "3"})
    cli.fails(
        2,
        "petnat",
        "bottle",
        "PN2",
        "--residual-sugar-g-l",
        "14",
        "--abv-pct",
        "10",
        "--volume-l",
        "750",
        "--bottles",
        "990",
        "--override",
        "brave",
        "--on",
        "2026-09-18",
    )
    # Outside the style band needs an override.
    cli.fails(
        2,
        "petnat",
        "bottle",
        "PN1",
        "--residual-sugar-g-l",
        "6",
        "--abv-pct",
        "11",
        "--volume-l",
        "750",
        "--bottles",
        "990",
        "--on",
        "2026-09-18",
    )
    gentle = bottle(
        cli,
        **{
            "--residual-sugar-g-l": "6",
            "--abv-pct": "11",
            "--override": "gentle this year",
        },
    )["lot"]
    assert gentle["predicted_pressure_bar"] == "1.5"
    assert gentle["predicted_in_band"] is False


def test_bottling_volume_reconciles(cli: Cli) -> None:
    start(cli)
    # More bottle than wine.
    cli.fails(
        2,
        "petnat",
        "bottle",
        "PN1",
        "--residual-sugar-g-l",
        "10",
        "--abv-pct",
        "10.5",
        "--volume-l",
        "700",
        "--bottles",
        "990",
        "--on",
        "2026-09-18",
    )
    # Filling loss past 3% needs an override.
    cli.fails(
        2,
        "petnat",
        "bottle",
        "PN1",
        "--residual-sugar-g-l",
        "10",
        "--abv-pct",
        "10.5",
        "--volume-l",
        "800",
        "--bottles",
        "990",
        "--on",
        "2026-09-18",
    )


def test_pressure_checks_and_leaks(cli: Cli) -> None:
    start(cli)
    bottle(cli)
    cli.ok(
        "petnat",
        "check",
        "PN1",
        "--pressure-bar",
        "2.5",
        "--on",
        "2026-10-01",
    )
    leaked = cli.ok(
        "petnat",
        "check",
        "PN1",
        "--pressure-bar",
        "1.8",
        "--on",
        "2026-11-01",
    )["lot"]
    assert leaked["leak_suspected"] is True
    # Past the rating is an incident, refused as a data point.
    cli.fails(
        2,
        "petnat",
        "check",
        "PN1",
        "--pressure-bar",
        "6.5",
        "--on",
        "2026-11-02",
    )
    report = cli.ok("petnat", "report", "--as-of", "2026-11-02")
    assert report["bottled"] == 1
    assert len(report["leak_suspected"]) == 1
    assert report["bottles_in_cellar"] == 990


def test_disgorge_and_dosage(cli: Cli) -> None:
    start(cli)
    bottle(cli)
    # Dosage is the traditional method in ancestral clothes.
    cli.fails(
        2,
        "petnat",
        "disgorge",
        "PN1",
        "--loss-pct",
        "2",
        "--bottles-after",
        "980",
        "--dosage-g-l",
        "6",
        "--on",
        "2027-01-15",
    )
    # Gushing loss needs an override; bottles cannot multiply.
    cli.fails(
        2,
        "petnat",
        "disgorge",
        "PN1",
        "--loss-pct",
        "15",
        "--bottles-after",
        "900",
        "--on",
        "2027-01-15",
    )
    cli.fails(
        2,
        "petnat",
        "disgorge",
        "PN1",
        "--loss-pct",
        "2",
        "--bottles-after",
        "1000",
        "--on",
        "2027-01-15",
    )
    disgorged = cli.ok(
        "petnat",
        "disgorge",
        "PN1",
        "--loss-pct",
        "2",
        "--bottles-after",
        "980",
        "--on",
        "2027-01-15",
    )["lot"]
    assert disgorged["status"] == "disgorged"
    # Disgorged wine needs no sediment declaration.
    finished = cli.ok(
        "petnat",
        "finish",
        "PN1",
        "--final-abv-pct",
        "11.1",
        "--residual-sugar-g-l",
        "1",
        "--pressure-bar",
        "2.4",
        "--on",
        "2027-02-01",
    )["lot"]
    assert finished["status"] == "finished"


def test_finish_arithmetic(cli: Cli) -> None:
    start(cli)
    bottle(cli)
    # Undisgorged wine must declare its sediment.
    cli.fails(
        2,
        "petnat",
        "finish",
        "PN1",
        "--final-abv-pct",
        "11.1",
        "--residual-sugar-g-l",
        "1.5",
        "--pressure-bar",
        "2.4",
        "--on",
        "2026-11-01",
    )
    # Alcohol that the sugar cannot explain.
    cli.fails(
        2,
        "petnat",
        "finish",
        "PN1",
        "--final-abv-pct",
        "13",
        "--residual-sugar-g-l",
        "1.5",
        "--pressure-bar",
        "2.4",
        "--sediment",
        "--on",
        "2026-11-01",
    )
    # Stalled sweet.
    cli.fails(
        2,
        "petnat",
        "finish",
        "PN1",
        "--final-abv-pct",
        "11.1",
        "--residual-sugar-g-l",
        "9",
        "--pressure-bar",
        "2.4",
        "--sediment",
        "--on",
        "2026-11-01",
    )
    # Pressure outside the declared style.
    cli.fails(
        2,
        "petnat",
        "finish",
        "PN1",
        "--final-abv-pct",
        "11.1",
        "--residual-sugar-g-l",
        "1.5",
        "--pressure-bar",
        "1.2",
        "--sediment",
        "--on",
        "2026-11-01",
    )


def test_readings_list_kinds_discard(cli: Cli) -> None:
    start(cli)
    cli.ok(
        "petnat",
        "read",
        "PN1",
        "--brix",
        "10",
        "--on",
        "2026-09-12",
    )
    # Brix may not climb.
    cli.fails(
        2,
        "petnat",
        "read",
        "PN1",
        "--brix",
        "12",
        "--on",
        "2026-09-13",
    )
    cli.fails(2, "petnat", "read", "PN1", "--on", "2026-09-13")
    kinds = cli.ok("petnat", "kinds")
    assert kinds["sugar_per_bar_g_l"] == "4"
    assert kinds["styles"]["classic"]["bottling_sugar_g_l"] == ["8", "14"]
    listed = cli.ok("petnat", "list", "--status", "fermenting")
    assert len(listed["lots"]) == 1
    discarded = cli.ok("petnat", "discard", "PN1", "--reason", "stuck ferment")["lot"]
    assert discarded["status"] == "discarded"
    cli.fails(1, "petnat", "discard", "PN1", "--reason", "again")
