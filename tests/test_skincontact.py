"""Skin-contact orange wine: white-only, style bands, cap work."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok("vessel", "add", "QV1", "--kind", "amphora", "--capacity-l", "5000")
    c.ok("vessel", "add", "SMALL", "--kind", "tank", "--capacity-l", "1000")
    return c


def start(cli: Cli, code: str = "ORG1", **over: str) -> dict[str, Any]:
    flags = {
        "--block": "NORTH",
        "--variety": "Chardonnay",
        "--vessel": "QV1",
        "--vintage": "2026",
        "--style": "amber",
        "--target-days": "21",
        "--fruit-kg": "3000",
        "--starting-brix": "22.5",
        "--on": "2026-09-20",
    }
    flags.update(over)
    argv = ["skin-contact", "start", code]
    for key, value in flags.items():
        argv += [key, value]
    argv.append("--natural")
    return cli.ok(*argv)


def test_happy_path(cli: Cli) -> None:
    lot = start(cli)["lot"]
    assert lot["status"] == "macerating"
    assert lot["natural_claim"] is True
    assert lot["variety_color"] == "white"
    cli.ok(
        "skin-contact",
        "work",
        "ORG1",
        "--kind",
        "punch_down",
        "--times",
        "2",
        "--on",
        "2026-09-21",
    )
    cli.ok(
        "skin-contact",
        "work",
        "ORG1",
        "--kind",
        "pump_over",
        "--on",
        "2026-09-22",
    )
    read = cli.ok(
        "skin-contact",
        "read",
        "ORG1",
        "--temperature-c",
        "24",
        "--brix",
        "18",
        "--on",
        "2026-09-22",
    )["lot"]
    assert read["punch_downs"] == 2
    assert read["pump_overs"] == 1
    assert read["contact_days"] == 2
    cli.ok(
        "skin-contact",
        "read",
        "ORG1",
        "--temperature-c",
        "20",
        "--brix",
        "2",
        "--on",
        "2026-10-05",
    )
    pressed = cli.ok(
        "skin-contact",
        "press",
        "ORG1",
        "--press-volume-l",
        "1950",
        "--on",
        "2026-10-11",
    )["lot"]
    assert pressed["status"] == "pressed"
    assert pressed["contact_days"] == 21
    assert pressed["contact_in_band"] is True
    assert pressed["press_yield_l_per_kg"] == "0.65"
    finished = cli.ok(
        "skin-contact",
        "finish",
        "ORG1",
        "--colour-a420",
        "0.55",
        "--tannin-mg-l",
        "600",
        "--final-abv-pct",
        "12.4",
        "--residual-sugar-g-l",
        "1.5",
        "--on",
        "2026-12-01",
    )["lot"]
    assert finished["status"] == "finished"
    assert finished["colour_in_band"] is True
    assert finished["tannin_in_band"] is True


def test_start_rules(cli: Cli) -> None:
    # Red grapes on skins are red wine, not orange.
    err = cli.fails(
        2,
        "skin-contact",
        "start",
        "RED1",
        "--block",
        "NORTH",
        "--variety",
        "Cabernet Sauvignon",
        "--vessel",
        "QV1",
        "--vintage",
        "2026",
        "--style",
        "amber",
        "--target-days",
        "21",
        "--fruit-kg",
        "1000",
        "--starting-brix",
        "24",
    )
    assert "red wine, not orange" in err["message"]
    # Target days must sit inside the declared style band.
    cli.fails(
        2,
        "skin-contact",
        "start",
        "ORGX",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "QV1",
        "--vintage",
        "2026",
        "--style",
        "amber",
        "--target-days",
        "60",
        "--fruit-kg",
        "1000",
        "--starting-brix",
        "22",
    )
    # Crushed fruit on skins must fit the vessel at 1.1 L/kg.
    cli.fails(
        2,
        "skin-contact",
        "start",
        "ORGY",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "SMALL",
        "--vintage",
        "2026",
        "--style",
        "textured",
        "--target-days",
        "5",
        "--fruit-kg",
        "1000",
        "--starting-brix",
        "22",
    )
    start(cli)
    cli.fails(
        1,
        "skin-contact",
        "start",
        "ORG1",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "QV1",
        "--vintage",
        "2026",
        "--style",
        "amber",
        "--target-days",
        "21",
        "--fruit-kg",
        "1000",
        "--starting-brix",
        "22",
    )


def test_cap_work_and_dry_cap_risk(cli: Cli) -> None:
    start(cli)
    report = cli.ok("skin-contact", "report", "--as-of", "2026-09-25")
    assert [lot["code"] for lot in report["dry_cap_risk"]] == ["ORG1"]
    cli.ok(
        "skin-contact",
        "work",
        "ORG1",
        "--kind",
        "punch_down",
        "--times",
        "3",
        "--on",
        "2026-09-25",
    )
    # Same work kind twice in a day is one record with a count.
    cli.fails(
        1,
        "skin-contact",
        "work",
        "ORG1",
        "--kind",
        "punch_down",
        "--on",
        "2026-09-25",
    )
    report = cli.ok("skin-contact", "report", "--as-of", "2026-09-26")
    assert report["dry_cap_risk"] == []
    # Brix does not climb while fermenting on skins.
    cli.ok(
        "skin-contact",
        "read",
        "ORG1",
        "--temperature-c",
        "30",
        "--brix",
        "15",
        "--on",
        "2026-09-26",
    )
    cli.fails(
        2,
        "skin-contact",
        "read",
        "ORG1",
        "--brix",
        "17",
        "--on",
        "2026-09-27",
    )
    read = cli.ok(
        "skin-contact",
        "read",
        "ORG1",
        "--temperature-c",
        "10",
        "--brix",
        "12",
        "--on",
        "2026-09-27",
    )["lot"]
    assert read["hot_readings"] == 1
    assert read["cold_readings"] == 1
    cli.fails(2, "skin-contact", "read", "ORG1", "--on", "2026-09-28")


def test_press_and_finish_gates(cli: Cli) -> None:
    start(cli)
    # Pressing before the amber band minimum needs an override.
    cli.fails(
        2,
        "skin-contact",
        "press",
        "ORG1",
        "--press-volume-l",
        "1950",
        "--on",
        "2026-09-25",
    )
    # Yield past the white-press ceiling.
    cli.fails(
        2,
        "skin-contact",
        "press",
        "ORG1",
        "--press-volume-l",
        "2600",
        "--on",
        "2026-10-11",
    )
    cli.ok(
        "skin-contact",
        "press",
        "ORG1",
        "--press-volume-l",
        "1950",
        "--on",
        "2026-10-11",
    )
    cli.fails(
        1,
        "skin-contact",
        "work",
        "ORG1",
        "--kind",
        "punch_down",
        "--on",
        "2026-10-12",
    )
    base = [
        "skin-contact",
        "finish",
        "ORG1",
        "--colour-a420",
        "0.55",
        "--tannin-mg-l",
        "600",
        "--final-abv-pct",
        "12.4",
        "--residual-sugar-g-l",
        "1.5",
    ]
    # Colour outside the amber band, tannin outside, sweet finish,
    # broken alcohol arithmetic, SO2 under a natural claim.
    cli.fails(2, *base[:4], "0.2", *base[5:])
    cli.fails(2, *base[:6], "150", *base[7:])
    cli.fails(2, *base[:10], "12", *base[11:])
    cli.fails(2, *base[:8], "9", *base[9:])
    cli.fails(2, *base, "--so2-added-mg-l", "30")
    finished = cli.ok(
        *base,
        "--so2-added-mg-l",
        "30",
        "--override",
        "natural claim dropped at bottling",
        "--on",
        "2026-12-01",
    )["lot"]
    assert finished["status"] == "finished"
    assert finished["so2_added_mg_l"] == 30
    cli.fails(1, "skin-contact", "discard", "ORG1", "--reason", "too late")


def test_listing_kinds_report(cli: Cli) -> None:
    start(cli)
    start(
        cli,
        "TXT1",
        **{"--style": "textured", "--target-days": "5", "--fruit-kg": "1000"},
    )
    listed = cli.ok("skin-contact", "list", "--style", "amber")["lots"]
    assert [lot["code"] for lot in listed] == ["ORG1"]
    kinds = cli.ok("skin-contact", "kinds")
    assert kinds["styles"]["orange"]["contact_days"] == [41, 120]
    assert kinds["max_press_l_per_kg"] == "0.78"
    report = cli.ok("skin-contact", "report", "--as-of", "2026-11-15")
    assert report["macerating"] == 2
    assert {lot["code"] for lot in report["past_style_band"]} == {
        "ORG1",
        "TXT1",
    }
    discarded = cli.ok(
        "skin-contact", "discard", "TXT1", "--reason", "volatile acidity"
    )["lot"]
    assert discarded["status"] == "discarded"
