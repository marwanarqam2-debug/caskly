"""Vermouth: Artemisia rule, sugar bands, fortification arithmetic."""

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
        "2023",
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
        "2023-09-20",
    )
    return c


def botanicals(cli: Cli) -> None:
    cli.ok(
        "vermouth",
        "botanical",
        "add",
        "WORMWOOD",
        "--name",
        "Artemisia absinthium",
        "--role",
        "bitter",
        "--artemisia",
        "--max-dose-g-l",
        "2",
        "--thujone-mg-per-g",
        "5",
    )
    cli.ok(
        "vermouth",
        "botanical",
        "add",
        "ORANGE",
        "--name",
        "Bitter orange peel",
        "--role",
        "citrus",
        "--max-dose-g-l",
        "5",
    )
    cli.ok(
        "vermouth",
        "botanical",
        "add",
        "CORIANDER",
        "--name",
        "Coriander seed",
        "--role",
        "spice",
        "--max-dose-g-l",
        "3",
    )


def recipe(cli: Cli, code: str = "ROSSO1", **over: str) -> dict[str, Any]:
    flags = {
        "--name": "House rosso",
        "--style": "sweet",
        "--target-abv-pct": "16",
        "--target-sugar-g-l": "150",
    }
    flags.update(over)
    argv = ["vermouth", "recipe", "add", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    argv += [
        "--botanical",
        "WORMWOOD=0.5",
        "--botanical",
        "ORANGE=2",
        "--botanical",
        "CORIANDER=1",
    ]
    return cli.ok(*argv)["recipe"]


def start(cli: Cli, code: str = "VB1", **over: str) -> dict[str, Any]:
    flags = {
        "--recipe": "ROSSO1",
        "--lot": "L26-CHA",
        "--maceration-method": "cold",
        "--base-l": "1000",
        "--base-abv-pct": "12",
        "--base-sugar-g-l": "2",
        "--on": "2023-10-01",
    }
    flags.update(over)
    argv = ["vermouth", "start", code]
    for flag, value in flags.items():
        if value:
            argv += [flag, value]
    return cli.ok(*argv)["batch"]


def test_recipe_view_derives_load_and_thujone(cli: Cli) -> None:
    botanicals(cli)
    view = recipe(cli)
    assert view["has_artemisia"] is True
    assert view["botanical_load_g_l"] == "3.5"
    # 0.5 g/L wormwood at 5 mg/g thujone = 2.5 mg/L.
    assert view["thujone_estimate_mg_l"] == "2.5"
    assert view["thujone_over_cap"] is False
    assert view["style_sugar_band_g_l"] == ["130", None]


def test_no_artemisia_no_vermouth(cli: Cli) -> None:
    botanicals(cli)
    err = cli.fails(
        2,
        "vermouth",
        "recipe",
        "add",
        "FAKE1",
        "--name",
        "Fake",
        "--style",
        "dry",
        "--target-abv-pct",
        "18",
        "--target-sugar-g-l",
        "30",
        "--botanical",
        "ORANGE=2",
    )
    assert "no Artemisia, no vermouth" in str(err)


def test_artemisia_must_be_bitter(cli: Cli) -> None:
    err = cli.fails(
        2,
        "vermouth",
        "botanical",
        "add",
        "ART1",
        "--name",
        "Artemisia",
        "--role",
        "aromatic",
        "--artemisia",
        "--max-dose-g-l",
        "2",
    )
    assert "bitter role" in str(err)


def test_botanical_dose_cap(cli: Cli) -> None:
    botanicals(cli)
    err = cli.fails(
        2,
        "vermouth",
        "recipe",
        "add",
        "HOT1",
        "--name",
        "Hot",
        "--style",
        "sweet",
        "--target-abv-pct",
        "16",
        "--target-sugar-g-l",
        "150",
        "--botanical",
        "WORMWOOD=3",
    )
    assert "capped at 2 g/L" in str(err)


def test_style_is_the_sugar_band(cli: Cli) -> None:
    botanicals(cli)
    err = cli.fails(
        2,
        "vermouth",
        "recipe",
        "add",
        "DRY9",
        "--name",
        "Not dry",
        "--style",
        "dry",
        "--target-abv-pct",
        "18",
        "--target-sugar-g-l",
        "150",
        "--botanical",
        "WORMWOOD=0.5",
    )
    assert "the style is the band" in str(err)


def test_target_abv_window(cli: Cli) -> None:
    botanicals(cli)
    err = cli.fails(
        2,
        "vermouth",
        "recipe",
        "add",
        "LOW1",
        "--name",
        "Low",
        "--style",
        "dry",
        "--target-abv-pct",
        "12",
        "--target-sugar-g-l",
        "30",
        "--botanical",
        "WORMWOOD=0.5",
    )
    assert "14.5-22% ABV" in str(err)


def test_base_cannot_exceed_lot(cli: Cli) -> None:
    botanicals(cli)
    recipe(cli)
    err = cli.fails(
        2,
        "vermouth",
        "start",
        "VB9",
        "--recipe",
        "ROSSO1",
        "--lot",
        "L26-CHA",
        "--maceration-method",
        "cold",
        "--base-l",
        "3000",
        "--base-abv-pct",
        "12",
    )
    assert "cannot come out of it" in str(err)


def test_fortify_derives_spirit_volume(cli: Cli) -> None:
    botanicals(cli)
    recipe(cli)
    view = start(cli)
    assert view["derived_abv_pct"] == "12"
    assert view["earns_vermouth_name"] is False
    # 1000 L at 12% to 16% with 96% spirit: 1000*4/80 = 50 L.
    view = cli.ok("vermouth", "fortify", "VB1", "--spirit-abv-pct", "96")["batch"]
    assert view["spirit_l"] == "50"
    assert view["derived_abv_pct"] == "16"
    assert view["base_wine_share_pct"] > 75


def test_fortify_past_base_wine_share_refused(cli: Cli) -> None:
    botanicals(cli)
    recipe(cli)
    start(cli)
    err = cli.fails(
        1,
        "vermouth",
        "fortify",
        "VB1",
        "--spirit-abv-pct",
        "40",
        "--spirit-l",
        "400",
    )
    assert "at least 75% base wine" in str(err)


def test_sweeten_derives_sugar(cli: Cli) -> None:
    botanicals(cli)
    recipe(cli)
    start(cli)
    cli.ok("vermouth", "fortify", "VB1", "--spirit-abv-pct", "96")
    # 200 L mistelle at 900 g/L into 1050 L: (2000 + 180000)/1250
    # base sugar 2 g/L * 1000 = 2000; total 182000/1250 = 145.6.
    view = cli.ok(
        "vermouth",
        "sweeten",
        "VB1",
        "--kind",
        "mistelle",
        "--sweetener-l",
        "200",
        "--sugar-g-l",
        "900",
        "--sweetener-abv-pct",
        "5",
    )["batch"]
    assert view["derived_sugar_g_l"] == "145.6"
    assert view["sugar_in_style_band"] is True
    assert view["base_wine_share_pct"] == 80.0


def full_batch(cli: Cli) -> None:
    botanicals(cli)
    recipe(cli)
    start(cli)
    cli.ok(
        "vermouth",
        "sweeten",
        "VB1",
        "--kind",
        "mistelle",
        "--sweetener-l",
        "200",
        "--sugar-g-l",
        "900",
        "--sweetener-abv-pct",
        "5",
    )
    # Fortify last: sweetening after fortifying would dilute
    # the batch back under the 14.5% floor.
    cli.ok("vermouth", "fortify", "VB1", "--spirit-abv-pct", "96")


def test_maceration_minimum_and_strain(cli: Cli) -> None:
    full_batch(cli)
    err = cli.fails(2, "vermouth", "strain", "VB1", "--on", "2023-10-10")
    assert "at least 21 days" in str(err)
    view = cli.ok("vermouth", "strain", "VB1", "--on", "2023-10-25")["batch"]
    assert view["status"] == "strained"
    assert view["maceration_days"] == 24


def test_rest_and_bottle_happy_path(cli: Cli) -> None:
    full_batch(cli)
    cli.ok("vermouth", "strain", "VB1", "--on", "2023-10-25")
    cli.ok("vermouth", "rest", "VB1", "--on", "2023-10-26")
    err = cli.fails(2, "vermouth", "bottle", "VB1", "--on", "2023-11-10")
    assert "rests at least 45 days" in str(err)
    view = cli.ok("vermouth", "bottle", "VB1", "--on", "2023-12-15")["batch"]
    assert view["status"] == "bottled"
    assert view["earns_vermouth_name"] is True
    err = cli.fails(1, "vermouth", "discard", "VB1", "--reason", "oops")
    assert "bottled" in str(err)


def test_bottle_sugar_out_of_band_blocked(cli: Cli) -> None:
    botanicals(cli)
    recipe(cli)
    start(cli)
    cli.ok("vermouth", "fortify", "VB1", "--spirit-abv-pct", "96")
    cli.ok("vermouth", "strain", "VB1", "--on", "2023-10-25")
    cli.ok("vermouth", "rest", "VB1", "--on", "2023-10-26")
    err = cli.fails(2, "vermouth", "bottle", "VB1", "--on", "2023-12-15")
    assert "outside the sweet band" in str(err)
    view = cli.ok(
        "vermouth",
        "bottle",
        "VB1",
        "--on",
        "2023-12-15",
        "--override",
        "sold as aromatised wine, not sweet vermouth",
    )["batch"]
    assert view["status"] == "bottled"


def test_report_and_kinds(cli: Cli) -> None:
    full_batch(cli)
    report = cli.ok("vermouth", "report", "--as-of", "2024-01-15")
    assert report["macerating"] == 1
    assert len(report["maceration_overdue"]) == 1  # cold max 90 days
    kinds = cli.ok("vermouth", "kinds")
    assert kinds["base_wine_min_pct"] == 75
    assert kinds["sugar_bands_g_l"]["dry"] == ["0", "50"]
