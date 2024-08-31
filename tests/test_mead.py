"""Mead: must arithmetic, yeast tolerance, nitrogen scheduling."""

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


def flags(**over: str) -> dict[str, str]:
    base = {
        "--vessel": "T1",
        "--vintage": "2023",
        "--style": "semi-sweet",
        "--kind": "traditional",
        "--honey": "orange-blossom",
        "--yeast": "d47",
        "--honey-kg": "240",
        "--water-l": "700",
        "--on": "2023-09-01",
    }
    base.update(over)
    return base


def start(cli: Cli, code: str = "ME1", **over: str) -> dict[str, Any]:
    argv = ["mead", "start", code]
    for key, value in flags(**over).items():
        argv += [key, value]
    return cli.ok(*argv)


def start_fails(cli: Cli, code: str, **over: str) -> None:
    argv = ["mead", "start", code]
    for key, value in flags(**over).items():
        argv += [key, value]
    cli.fails(2, *argv)


def feed(cli: Cli, code: str = "ME1") -> None:
    cli.ok(
        "mead",
        "feed",
        code,
        "--nutrient",
        "dap",
        "--grams",
        "500",
        "--brix",
        "21",
        "--on",
        "2023-09-02",
    )
    cli.ok(
        "mead",
        "feed",
        code,
        "--nutrient",
        "fermaid-k",
        "--grams",
        "1000",
        "--brix",
        "18",
        "--on",
        "2023-09-04",
    )


def finish(cli: Cli, code: str = "ME1", **over: str) -> dict[str, Any]:
    base = {
        "--alcohol-pct": "12.8",
        "--sugar-g-l": "18",
        "--va-g-l": "0.5",
        "--final-volume-l": "860",
        "--on": "2023-12-01",
    }
    base.update(over)
    argv = ["mead", "finish", code]
    for key, value in base.items():
        argv += [key, value]
    return cli.ok(*argv)


def finish_fails(cli: Cli, code: str = "ME1", **over: str) -> None:
    base = {
        "--alcohol-pct": "12.8",
        "--sugar-g-l": "18",
        "--va-g-l": "0.5",
        "--final-volume-l": "860",
        "--on": "2023-12-01",
    }
    base.update(over)
    argv = ["mead", "finish", code]
    for key, value in base.items():
        argv += [key, value]
    cli.fails(2, *argv)


def aged(cli: Cli, code: str = "ME1") -> None:
    feed(cli, code)
    cli.ok("mead", "age", code, "--brix", "0.5", "--on", "2023-09-25")


def test_happy_path_backsweetened(cli: Cli) -> None:
    lot = start(cli)["lot"]
    assert lot["status"] == "fermenting"
    # 240 kg honey in 700 L water: must about 869 L at 220.9 g/L.
    assert lot["must_volume_l"] == "869.014"
    assert lot["sugar_g_l"] == "220.9"
    assert lot["potential_alcohol_pct"] == "12.99"
    assert lot["required_yan_mg_l"] == 259
    assert lot["predicted_residual_g_l"] == "0"
    feed(cli)
    lot = cli.ok(
        "mead",
        "read",
        "ME1",
        "--brix",
        "12",
        "--temperature-c",
        "20",
        "--on",
        "2023-09-08",
    )["lot"]
    assert lot["yan_added_mg_l"] == 224
    assert lot["yan_pct_of_target"] == 86
    lot = cli.ok("mead", "age", "ME1", "--brix", "0.5", "--on", "2023-09-25")["lot"]
    assert lot["status"] == "ageing"
    lot = cli.ok(
        "mead",
        "backsweeten",
        "ME1",
        "--honey-kg",
        "20",
        "--current-volume-l",
        "869",
        "--stabiliser",
        "sorbate",
        "--on",
        "2023-11-01",
    )["lot"]
    assert lot["backsweetened_sugar_g_l"] == "18.1"
    lot = finish(cli)["lot"]
    assert lot["status"] == "finished"


def test_start_contracts(cli: Cli) -> None:
    start_fails(cli, "M1", **{"--vessel": "BIN1"})
    # Honey occupies volume: 300 kg plus 850 L water overflows.
    start_fails(cli, "M2", **{"--honey-kg": "300", "--water-l": "850"})
    # Too little honey is hydromel, not this cellar's mead.
    start_fails(cli, "M3", **{"--honey-kg": "80"})
    # d47 stops at 14%, leaving more sugar than semi-sweet allows.
    start_fails(cli, "M4", **{"--honey-kg": "340", "--water-l": "550"})
    start(cli, "M5")
    argv = ["mead", "start", "M5"]
    for key, value in flags().items():
        argv += [key, value]
    cli.fails(1, *argv)


def test_strong_yeast_takes_the_sweet_must(cli: Cli) -> None:
    lot = start(
        cli,
        "SW1",
        **{
            "--vessel": "T2",
            "--style": "sweet",
            "--yeast": "ec1118",
            "--honey-kg": "340",
            "--water-l": "550",
        },
    )["lot"]
    # Potential past tolerance leaves a planned sweet residue.
    assert lot["predicted_residual_g_l"] != "0"


def test_feed_window(cli: Cli) -> None:
    start(cli)
    # Past the first third of sugar depletion.
    cli.fails(
        2,
        "mead",
        "feed",
        "ME1",
        "--nutrient",
        "dap",
        "--grams",
        "500",
        "--brix",
        "10",
        "--on",
        "2023-09-10",
    )
    lot = cli.ok(
        "mead",
        "feed",
        "ME1",
        "--nutrient",
        "dap",
        "--grams",
        "500",
        "--brix",
        "10",
        "--override",
        "restarting a stall",
        "--on",
        "2023-09-10",
    )["lot"]
    assert lot["yan_added_mg_l"] > 0
    cli.fails(
        1,
        "mead",
        "feed",
        "ME1",
        "--nutrient",
        "dap",
        "--grams",
        "100",
        "--brix",
        "20",
        "--on",
        "2023-09-10",
    )


def test_age_gates(cli: Cli) -> None:
    start(cli)
    # Underfed and too young.
    cli.fails(2, "mead", "age", "ME1", "--brix", "0.5", "--on", "2023-09-25")
    feed(cli)
    cli.fails(2, "mead", "age", "ME1", "--brix", "0.5", "--on", "2023-09-10")
    # Ferment not finished.
    cli.fails(2, "mead", "age", "ME1", "--brix", "6", "--on", "2023-09-25")
    lot = cli.ok("mead", "age", "ME1", "--brix", "0.5", "--on", "2023-09-25")["lot"]
    assert lot["status"] == "ageing"
    cli.fails(
        1,
        "mead",
        "feed",
        "ME1",
        "--nutrient",
        "dap",
        "--grams",
        "100",
        "--brix",
        "20",
        "--on",
        "2023-09-26",
    )


def test_backsweeten_gates(cli: Cli) -> None:
    start(cli)
    cli.fails(
        1,
        "mead",
        "backsweeten",
        "ME1",
        "--honey-kg",
        "20",
        "--current-volume-l",
        "869",
        "--stabiliser",
        "sorbate",
    )
    aged(cli)
    # Far too much honey for semi-sweet.
    cli.fails(
        2,
        "mead",
        "backsweeten",
        "ME1",
        "--honey-kg",
        "80",
        "--current-volume-l",
        "800",
        "--stabiliser",
        "sorbate",
        "--on",
        "2023-11-01",
    )
    cli.ok(
        "mead",
        "backsweeten",
        "ME1",
        "--honey-kg",
        "20",
        "--current-volume-l",
        "869",
        "--stabiliser",
        "sterile-filter",
        "--on",
        "2023-11-01",
    )
    cli.fails(
        1,
        "mead",
        "backsweeten",
        "ME1",
        "--honey-kg",
        "5",
        "--current-volume-l",
        "880",
        "--stabiliser",
        "sorbate",
        "--on",
        "2023-11-02",
    )


def test_finish_gates(cli: Cli) -> None:
    start(cli)
    aged(cli)
    cli.ok(
        "mead",
        "backsweeten",
        "ME1",
        "--honey-kg",
        "20",
        "--current-volume-l",
        "869",
        "--stabiliser",
        "sorbate",
        "--on",
        "2023-11-01",
    )
    # Young mead.
    finish_fails(cli, **{"--on": "2023-10-15"})
    finish_fails(cli, **{"--alcohol-pct": "15"})
    finish_fails(cli, **{"--sugar-g-l": "40"})
    finish_fails(cli, **{"--va-g-l": "1.4"})
    finish_fails(cli, **{"--final-volume-l": "950"})
    finish_fails(cli, **{"--final-volume-l": "750"})
    lot = finish(cli, **{"--va-g-l": "1.4", "--override": "house character"})["lot"]
    assert lot["status"] == "finished"
    cli.fails(1, "mead", "discard", "ME1", "--reason", "late")


def test_readings_and_discard(cli: Cli) -> None:
    start(cli)
    cli.fails(2, "mead", "read", "ME1", "--on", "2023-09-05")
    lot = cli.ok(
        "mead",
        "read",
        "ME1",
        "--brix",
        "20",
        "--temperature-c",
        "29",
        "--on",
        "2023-09-05",
    )["lot"]
    assert lot["hot_readings"] == 1
    cli.fails(1, "mead", "read", "ME1", "--brix", "19", "--on", "2023-09-05")
    lot = cli.ok("mead", "discard", "ME1", "--reason", "infected")["lot"]
    assert lot["status"] == "discarded"


def test_list_kinds_report(cli: Cli) -> None:
    start(cli)
    start(cli, "ME2", **{"--vessel": "T2", "--style": "dry"})
    aged(cli)
    cli.ok(
        "mead",
        "backsweeten",
        "ME1",
        "--honey-kg",
        "20",
        "--current-volume-l",
        "869",
        "--stabiliser",
        "sorbate",
        "--on",
        "2023-11-01",
    )
    finish(cli)
    lots = cli.ok("mead", "list", "--style", "dry")["lots"]
    assert [entry["code"] for entry in lots] == ["ME2"]
    kinds = cli.ok("mead", "kinds")
    assert kinds["yeast_tolerance_pct"]["d47"] == "14"
    assert kinds["nutrient_nitrogen_per_mille"]["dap"] == 210
    report = cli.ok("mead", "report", "--as-of", "2023-12-05")
    assert report["finished"] == 1
    assert report["finished_by_style"]["semi-sweet"] == 1
    assert report["finished_volume_l"] == "860"
    assert [entry["code"] for entry in report["underfed"]] == ["ME2"]
