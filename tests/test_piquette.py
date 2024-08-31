"""Piquette: pomace colour, rehydration arithmetic, maceration."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok("vessel", "add", "T1", "--kind", "tank", "--capacity-l", "1000")
    c.ok("vessel", "add", "T2", "--kind", "tank", "--capacity-l", "1000")
    c.ok("vessel", "add", "BIN1", "--kind", "bin", "--capacity-l", "1000")
    return c


def start(cli: Cli, code: str = "PQ1", **over: str) -> dict[str, Any]:
    flags = {
        "--block": "NORTH",
        "--variety": "Cabernet Sauvignon",
        "--vessel": "T1",
        "--vintage": "2023",
        "--colour": "red",
        "--pomace-mass-kg": "400",
        "--water-volume-l": "520",
        "--must-brix": "11",
        "--on": "2023-10-01",
    }
    flags.update(over)
    argv = ["piquette", "start", code]
    for key, value in flags.items():
        argv += [key, value]
    return cli.ok(*argv)


def start_fails(cli: Cli, code: str, **over: str) -> None:
    flags = {
        "--block": "NORTH",
        "--variety": "Cabernet Sauvignon",
        "--vessel": "T1",
        "--vintage": "2023",
        "--colour": "red",
        "--pomace-mass-kg": "400",
        "--water-volume-l": "520",
        "--must-brix": "11",
        "--on": "2023-10-01",
    }
    flags.update(over)
    argv = ["piquette", "start", code]
    for key, value in flags.items():
        argv += [key, value]
    cli.fails(2, *argv)


def finish(cli: Cli, code: str = "PQ1", **over: str) -> dict[str, Any]:
    flags = {
        "--final-abv-pct": "6.2",
        "--residual-sugar-g-l": "3",
        "--va-g-l": "0.5",
        "--final-volume-l": "540",
        "--on": "2023-10-12",
    }
    flags.update(over)
    argv = ["piquette", "finish", code]
    for key, value in flags.items():
        argv += [key, value]
    return cli.ok(*argv)


def finish_fails(cli: Cli, code: str = "PQ1", **over: str) -> None:
    flags = {
        "--final-abv-pct": "6.2",
        "--residual-sugar-g-l": "3",
        "--va-g-l": "0.5",
        "--final-volume-l": "540",
        "--on": "2023-10-12",
    }
    flags.update(over)
    argv = ["piquette", "finish", code]
    for key, value in flags.items():
        argv += [key, value]
    cli.fails(2, *argv)


def test_happy_path_red(cli: Cli) -> None:
    lot = start(cli)["lot"]
    assert lot["status"] == "macerating"
    assert lot["water_ratio_l_per_kg"] == "1.3"
    # 11 Brix is about 110 g/L sugar; 110/17 = 6.47% predicted.
    assert lot["predicted_abv_pct"] == "6.47"
    # 520 L water plus 0.35 L/kg from 400 kg of pomace.
    assert lot["liquid_estimate_l"] == "660"
    assert lot["min_days"] == 7
    assert lot["max_days"] == 45
    cli.ok(
        "piquette",
        "read",
        "PQ1",
        "--brix",
        "7",
        "--temperature-c",
        "21",
        "--on",
        "2023-10-04",
    )
    lot = cli.ok(
        "piquette",
        "read",
        "PQ1",
        "--brix",
        "1.5",
        "--va-g-l",
        "0.4",
        "--volume-l",
        "560",
        "--on",
        "2023-10-10",
    )["lot"]
    assert lot["latest_brix"] == "1.5"
    assert lot["current_volume_l"] == "560"
    assert lot["brix_rises"] == 0
    lot = finish(cli)["lot"]
    assert lot["status"] == "finished"
    assert lot["days_macerating"] == 11
    assert lot["final_abv_pct"] == "6.2"
    assert lot["calendar_earned"] is True


def test_colour_follows_the_fruit(cli: Cli) -> None:
    # Red pomace never came off a white grape.
    start_fails(cli, "X1", **{"--variety": "Chardonnay", "--colour": "red"})
    # White pomace never came off a red grape either.
    start_fails(cli, "X2", **{"--colour": "white"})
    # Rose comes off either.
    lot = start(
        cli, "PQ2", **{"--variety": "Chardonnay", "--colour": "rose", "--vessel": "T2"}
    )["lot"]
    assert lot["colour"] == "rose"
    kinds = cli.ok("piquette", "kinds")
    assert kinds["colours"]["rose"] == ["red", "white", "rose"]
    assert kinds["colours"]["red"] == ["red"]
    assert kinds["abv_pct"] == ["3.5", "9.5"]
    assert kinds["maceration_days"] == [7, 45]


def test_rehydration_arithmetic_gates(cli: Cli) -> None:
    # Too little water: sugar stays locked in the skins.
    start_fails(cli, "X1", **{"--water-volume-l": "200"})
    # Too much water drowns what the pomace had left.
    start_fails(cli, "X2", **{"--pomace-mass-kg": "200", "--water-volume-l": "600"})
    # Rich rehydration must predicts wine, not piquette.
    start_fails(cli, "X3", **{"--must-brix": "18"})
    # Thin must predicts flavoured water.
    start_fails(cli, "X4", **{"--must-brix": "5"})
    # Water and pomace bulk past the vessel.
    start_fails(cli, "X5", **{"--pomace-mass-kg": "800", "--water-volume-l": "800"})
    # A bin is not a maceration vessel.
    start_fails(cli, "X6", **{"--vessel": "BIN1"})
    start(cli)
    cli.fails(
        1,
        "piquette",
        "start",
        "PQ1",
        "--block",
        "NORTH",
        "--variety",
        "Cabernet Sauvignon",
        "--vessel",
        "T1",
        "--vintage",
        "2023",
        "--colour",
        "red",
        "--pomace-mass-kg",
        "400",
        "--water-volume-l",
        "520",
        "--must-brix",
        "11",
    )


def test_finish_gates(cli: Cli) -> None:
    start(cli)
    # Calendar: under a week, and past the vinegar ceiling.
    finish_fails(cli, **{"--on": "2023-10-04"})
    finish_fails(cli, **{"--on": "2023-11-30"})
    # Alcohol outside the low band.
    finish_fails(cli, **{"--final-abv-pct": "10"})
    finish_fails(cli, **{"--final-abv-pct": "3"})
    # In band but drifted from the 6.47 prediction.
    finish_fails(cli, **{"--final-abv-pct": "4.5"})
    # Sweet, acetic, and more volume than water plus pomace.
    finish_fails(cli, **{"--residual-sugar-g-l": "15"})
    finish_fails(cli, **{"--va-g-l": "1.2"})
    finish_fails(cli, **{"--final-volume-l": "700"})
    lot = finish(
        cli,
        **{
            "--final-abv-pct": "4.5",
            "--override": "pomace was second-press, recorded",
        },
    )["lot"]
    assert lot["status"] == "finished"
    assert lot["override_reason"] == "pomace was second-press, recorded"
    cli.fails(1, "piquette", "discard", "PQ1", "--reason", "too late")
    cli.fails(1, "piquette", "read", "PQ1", "--brix", "1", "--on", "2023-10-20")
    cli.fails(
        1,
        "piquette",
        "finish",
        "PQ1",
        "--final-abv-pct",
        "6",
        "--residual-sugar-g-l",
        "3",
        "--va-g-l",
        "0.5",
        "--final-volume-l",
        "500",
        "--on",
        "2023-10-20",
    )


def test_reading_flags_and_duplicates(cli: Cli) -> None:
    start(cli)
    cli.fails(2, "piquette", "read", "PQ1", "--on", "2023-10-03")
    cli.fails(2, "piquette", "read", "PQ1", "--brix", "9", "--on", "2023-09-30")
    cli.ok("piquette", "read", "PQ1", "--brix", "8", "--on", "2023-10-03")
    cli.fails(1, "piquette", "read", "PQ1", "--brix", "7.5", "--on", "2023-10-03")
    lot = cli.ok(
        "piquette",
        "read",
        "PQ1",
        "--brix",
        "8.5",
        "--va-g-l",
        "1.1",
        "--temperature-c",
        "30",
        "--on",
        "2023-10-06",
    )["lot"]
    # Brix rising mid-ferment, acetic and hot readings all flag.
    assert lot["brix_rises"] == 1
    assert lot["acetic_readings"] == 1
    assert lot["hot_readings"] == 1


def test_list_report_and_discard(cli: Cli) -> None:
    start(cli)
    start(
        cli, "PQ2", **{"--variety": "Chardonnay", "--colour": "white", "--vessel": "T2"}
    )
    finish(cli)
    lots = cli.ok("piquette", "list", "--status", "macerating")["lots"]
    assert [lot["code"] for lot in lots] == ["PQ2"]
    lots = cli.ok("piquette", "list", "--colour", "red")["lots"]
    assert [lot["code"] for lot in lots] == ["PQ1"]
    report = cli.ok("piquette", "report", "--as-of", "2023-10-20")
    assert report["lots"] == 2
    assert report["finished"] == 1
    assert report["finished_by_colour"]["red"] == 1
    assert report["finished_volume_l"] == "540"
    assert [lot["code"] for lot in report["ready_to_press"]] == ["PQ2"]
    report = cli.ok("piquette", "report", "--as-of", "2023-12-01")
    assert [lot["code"] for lot in report["overdue"]] == ["PQ2"]
    lot = cli.ok("piquette", "discard", "PQ2", "--reason", "turned")["lot"]
    assert lot["status"] == "discarded"
    cli.fails(1, "piquette", "discard", "PQ2", "--reason", "again")
