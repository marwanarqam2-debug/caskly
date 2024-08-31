"""Saba: reduction arithmetic, simmer readings, target Brix."""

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
    c.ok("vessel", "add", "B1", "--kind", "barrel", "--capacity-l", "1000")
    return c


def flags(**over: str) -> dict[str, str]:
    base = {
        "--block": "NORTH",
        "--variety": "Chardonnay",
        "--vessel": "T1",
        "--vintage": "2023",
        "--colour": "white",
        "--must-volume-l": "700",
        "--start-brix": "21",
        "--target-brix": "70",
        "--on": "2023-09-20",
    }
    base.update(over)
    return base


def start(cli: Cli, code: str = "SB1", **over: str) -> dict[str, Any]:
    argv = ["saba", "start", code]
    for key, value in flags(**over).items():
        argv += [key, value]
    return cli.ok(*argv)


def start_fails(cli: Cli, code: str, **over: str) -> None:
    argv = ["saba", "start", code]
    for key, value in flags(**over).items():
        argv += [key, value]
    cli.fails(2, *argv)


def finish_flags(**over: str) -> dict[str, str]:
    base = {
        "--cook-hours": "9",
        "--final-brix": "69",
        "--va-g-l": "0.2",
        "--final-volume-l": "205",
        "--on": "2023-09-21",
    }
    base.update(over)
    return base


def finish(cli: Cli, code: str = "SB1", **over: str) -> dict[str, Any]:
    argv = ["saba", "finish", code]
    for key, value in finish_flags(**over).items():
        argv += [key, value]
    return cli.ok(*argv)


def finish_fails(cli: Cli, code: str = "SB1", **over: str) -> None:
    argv = ["saba", "finish", code]
    for key, value in finish_flags(**over).items():
        argv += [key, value]
    cli.fails(2, *argv)


def test_happy_path_white(cli: Cli) -> None:
    lot = start(cli)["lot"]
    assert lot["status"] == "cooking"
    # Sugar conserved: 700 L at 21 Brix to 70 Brix leaves 210 L.
    assert lot["predicted_final_volume_l"] == "210"
    assert lot["reduction_ratio"] == "3.3"
    cli.ok(
        "saba",
        "read",
        "SB1",
        "--brix",
        "40",
        "--temperature-c",
        "95",
        "--volume-l",
        "380",
        "--on",
        "2023-09-20",
    )
    lot = cli.ok(
        "saba",
        "read",
        "SB1",
        "--brix",
        "62",
        "--temperature-c",
        "98",
        "--volume-l",
        "235",
        "--on",
        "2023-09-21",
    )["lot"]
    assert lot["latest_brix"] == "62"
    assert lot["current_volume_l"] == "235"
    assert lot["scorch_readings"] == 0
    lot = finish(cli)["lot"]
    assert lot["status"] == "finished"
    assert lot["cook_hours"] == "9"
    assert lot["final_brix"] == "69"


def test_start_bands_and_ratio(cli: Cli) -> None:
    # Thin must cooks forever; rich must is somebody else's syrup.
    start_fails(cli, "X1", **{"--start-brix": "12"})
    start_fails(cli, "X2", **{"--start-brix": "35"})
    # Target under the keeping band, and into caramel.
    start_fails(cli, "X3", **{"--target-brix": "55"})
    start_fails(cli, "X4", **{"--target-brix": "82"})
    # Reduction too shallow, and too deep.
    start_fails(cli, "X5", **{"--start-brix": "32", "--target-brix": "62"})
    start_fails(cli, "X6", **{"--start-brix": "15", "--target-brix": "78"})
    # Colour follows the fruit; saba never cooks in wood.
    start_fails(cli, "X7", **{"--colour": "red"})
    start_fails(cli, "X8", **{"--vessel": "B1"})
    # Must past the kettle.
    start_fails(cli, "X9", **{"--must-volume-l": "1200"})
    kinds = cli.ok("saba", "kinds")
    assert kinds["target_brix"] == ["62", "78"]
    assert kinds["reduction_ratio"] == ["2.5", "5"]
    assert kinds["min_cook_hours"] == "6"
    assert kinds["simmer_c"] == ["85", "102"]


def test_duplicate_code(cli: Cli) -> None:
    start(cli)
    argv = ["saba", "start", "SB1"]
    for key, value in flags().items():
        argv += [key, value]
    cli.fails(1, *argv)


def test_finish_gates(cli: Cli) -> None:
    start(cli)
    # Rushed cook, Brix under the band, Brix off the declared target.
    finish_fails(cli, **{"--cook-hours": "3"})
    finish_fails(cli, **{"--final-brix": "60"})
    finish_fails(cli, **{"--final-brix": "75"})
    # Fermented syrup, volume drift, volume that grew.
    finish_fails(cli, **{"--va-g-l": "0.9"})
    finish_fails(cli, **{"--final-volume-l": "160"})
    finish_fails(cli, **{"--final-volume-l": "750"})
    lot = finish(
        cli,
        **{
            "--final-volume-l": "160",
            "--override": "kettle skimmed for the kitchen, recorded",
        },
    )["lot"]
    assert lot["status"] == "finished"
    assert lot["override_reason"] == ("kettle skimmed for the kitchen, recorded")
    cli.fails(1, "saba", "discard", "SB1", "--reason", "too late")
    cli.fails(1, "saba", "read", "SB1", "--brix", "70", "--on", "2023-09-22")


def test_reading_flags_and_duplicates(cli: Cli) -> None:
    start(cli)
    cli.fails(2, "saba", "read", "SB1", "--on", "2023-09-20")
    cli.fails(2, "saba", "read", "SB1", "--brix", "30", "--on", "2023-09-19")
    # Volume past the must that went in.
    cli.fails(2, "saba", "read", "SB1", "--volume-l", "800", "--on", "2023-09-20")
    cli.ok(
        "saba",
        "read",
        "SB1",
        "--brix",
        "40",
        "--volume-l",
        "380",
        "--on",
        "2023-09-20",
    )
    cli.fails(1, "saba", "read", "SB1", "--brix", "41", "--on", "2023-09-20")
    lot = cli.ok(
        "saba",
        "read",
        "SB1",
        "--brix",
        "38",
        "--temperature-c",
        "105",
        "--volume-l",
        "400",
        "--on",
        "2023-09-21",
    )["lot"]
    # Scorched, Brix falling and volume rising all flag.
    assert lot["scorch_readings"] == 1
    assert lot["brix_regressions"] == 1
    assert lot["volume_rises"] == 1


def test_list_report_and_discard(cli: Cli) -> None:
    start(cli)
    start(
        cli,
        "SB2",
        **{"--variety": "Cabernet Sauvignon", "--colour": "red", "--vessel": "T2"},
    )
    cli.ok("saba", "read", "SB2", "--temperature-c", "108", "--on", "2023-09-20")
    finish(cli)
    lots = cli.ok("saba", "list", "--status", "cooking")["lots"]
    assert [lot["code"] for lot in lots] == ["SB2"]
    lots = cli.ok("saba", "list", "--colour", "white")["lots"]
    assert [lot["code"] for lot in lots] == ["SB1"]
    report = cli.ok("saba", "report", "--as-of", "2023-09-22")
    assert report["lots"] == 2
    assert report["finished"] == 1
    assert report["finished_by_colour"]["white"] == 1
    assert report["finished_volume_l"] == "205"
    assert report["must_cooked_l"] == "700"
    assert [lot["code"] for lot in report["scorched"]] == ["SB2"]
    lot = cli.ok("saba", "discard", "SB2", "--reason", "burnt")["lot"]
    assert lot["status"] == "discarded"
    cli.fails(1, "saba", "discard", "SB2", "--reason", "again")
