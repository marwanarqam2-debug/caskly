"""Botrytis sweet wine: noble vs grey, passes, yield, sugar account."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok("vessel", "add", "T1", "--kind", "tank", "--capacity-l", "5000")
    c.ok("vessel", "add", "B1", "--kind", "barrel", "--capacity-l", "600")
    return c


def start(cli: Cli, code: str = "NR1", **over: str) -> dict[str, Any]:
    flags = {
        "--block": "NORTH",
        "--variety": "Chardonnay",
        "--vessel": "T1",
        "--vintage": "2026",
        "--style": "noble_rot",
        "--target-brix": "30",
        "--on": "2026-09-01",
    }
    flags.update(over)
    argv = ["botrytis", "start", code]
    for key, value in flags.items():
        argv += [key, value]
    return cli.ok(*argv)


def pick(cli: Cli, code: str, on: str, kg: str = "400", **over: str) -> Any:
    flags = {"--picked-kg": kg, "--brix": "30", "--noble-pct": "75", "--on": on}
    flags.update(over)
    argv = ["botrytis", "pass", code]
    for key, value in flags.items():
        argv += [key, value]
    return cli.ok(*argv)


def test_happy_path_noble_rot(cli: Cli) -> None:
    lot = start(cli)["lot"]
    assert lot["status"] == "hanging"
    assert lot["min_passes"] == 3
    cli.ok(
        "botrytis",
        "read",
        "NR1",
        "--noble-pct",
        "40",
        "--grey-pct",
        "5",
        "--brix",
        "26",
        "--humidity-pct",
        "85",
        "--on",
        "2026-09-20",
    )
    cli.ok(
        "botrytis",
        "read",
        "NR1",
        "--noble-pct",
        "70",
        "--grey-pct",
        "8",
        "--brix",
        "30",
        "--humidity-pct",
        "80",
        "--on",
        "2026-10-05",
    )
    pick(cli, "NR1", "2026-10-06")
    pick(cli, "NR1", "2026-10-13")
    lot = pick(cli, "NR1", "2026-10-20")["lot"]
    assert lot["passes"] == 3
    assert lot["picked_kg"] == "1200"
    assert lot["weighted_brix"] == "30"
    assert lot["passes_earned"] is True
    lot = cli.ok(
        "botrytis",
        "press",
        "NR1",
        "--press-brix",
        "30",
        "--volume-l",
        "420",
        "--on",
        "2026-10-21",
    )["lot"]
    assert lot["status"] == "pressed"
    assert lot["press_yield_l_per_kg"] == "0.35"
    lot = cli.ok(
        "botrytis",
        "finish",
        "NR1",
        "--residual-sugar-g-l",
        "90",
        "--final-abv-pct",
        "12.5",
        "--va-g-l",
        "0.9",
        "--final-volume-l",
        "400",
        "--on",
        "2027-03-01",
    )["lot"]
    assert lot["status"] == "finished"
    assert lot["final_rs_g_l"] == "90"


def test_start_rules(cli: Cli) -> None:
    cli.fails(
        2,
        "botrytis",
        "start",
        "X1",
        "--block",
        "NORTH",
        "--variety",
        "Cabernet Sauvignon",
        "--vessel",
        "T1",
        "--vintage",
        "2026",
        "--style",
        "noble_rot",
        "--target-brix",
        "30",
    )
    # target under the style floor
    cli.fails(
        2,
        "botrytis",
        "start",
        "X2",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "T1",
        "--vintage",
        "2026",
        "--style",
        "sgn",
        "--target-brix",
        "30",
    )
    start(cli)
    cli.fails(
        1,
        "botrytis",
        "start",
        "NR1",
        "--block",
        "NORTH",
        "--variety",
        "Chardonnay",
        "--vessel",
        "T1",
        "--vintage",
        "2026",
        "--style",
        "noble_rot",
        "--target-brix",
        "30",
    )


def test_reading_rules_and_grey_flags(cli: Cli) -> None:
    start(cli)
    cli.fails(
        2,
        "botrytis",
        "read",
        "NR1",
        "--noble-pct",
        "80",
        "--grey-pct",
        "30",
        "--on",
        "2026-09-10",
    )
    cli.fails(2, "botrytis", "read", "NR1", "--on", "2026-09-10")
    cli.fails(2, "botrytis", "read", "NR1", "--brix", "25", "--on", "2026-08-01")
    cli.ok(
        "botrytis",
        "read",
        "NR1",
        "--grey-pct",
        "20",
        "--brix",
        "28",
        "--on",
        "2026-09-15",
    )
    lot = cli.ok(
        "botrytis",
        "read",
        "NR1",
        "--grey-pct",
        "25",
        "--brix",
        "27",
        "--on",
        "2026-09-22",
    )["lot"]
    assert lot["grey_trouble_readings"] == 2
    assert lot["salvage_pick_advised"] is True
    assert lot["brix_fall_readings"] == 1
    report = cli.ok("botrytis", "report", "--as-of", "2026-09-23")
    assert len(report["salvage_pick_advised"]) == 1


def test_pass_noble_floor_and_late_harvest_mirror(cli: Cli) -> None:
    start(cli)
    cli.fails(
        2,
        "botrytis",
        "pass",
        "NR1",
        "--picked-kg",
        "100",
        "--brix",
        "28",
        "--noble-pct",
        "40",
        "--on",
        "2026-10-01",
    )
    lot = cli.ok(
        "botrytis",
        "pass",
        "NR1",
        "--picked-kg",
        "100",
        "--brix",
        "28",
        "--noble-pct",
        "40",
        "--override",
        "storm coming, salvage",
        "--on",
        "2026-10-01",
    )["lot"]
    assert lot["passes"] == 1
    start(cli, "LH1", **{"--style": "late_harvest", "--target-brix": "25"})
    cli.fails(
        2,
        "botrytis",
        "pass",
        "LH1",
        "--picked-kg",
        "500",
        "--brix",
        "25",
        "--noble-pct",
        "60",
        "--on",
        "2026-10-02",
    )
    lot = cli.ok(
        "botrytis",
        "pass",
        "LH1",
        "--picked-kg",
        "500",
        "--brix",
        "25",
        "--noble-pct",
        "10",
        "--on",
        "2026-10-02",
    )["lot"]
    assert lot["passes_earned"] is True


def test_press_gates(cli: Cli) -> None:
    start(cli)
    pick(cli, "NR1", "2026-10-06")
    # too few passes
    cli.fails(
        2,
        "botrytis",
        "press",
        "NR1",
        "--press-brix",
        "30",
        "--volume-l",
        "100",
        "--on",
        "2026-10-07",
    )
    pick(cli, "NR1", "2026-10-13")
    pick(cli, "NR1", "2026-10-20")
    # press Brix under floor
    cli.fails(
        2,
        "botrytis",
        "press",
        "NR1",
        "--press-brix",
        "26",
        "--volume-l",
        "400",
        "--on",
        "2026-10-21",
    )
    # yield past ceiling: 1200 kg picked, 600 L is 0.5 L/kg
    cli.fails(
        2,
        "botrytis",
        "press",
        "NR1",
        "--press-brix",
        "30",
        "--volume-l",
        "600",
        "--on",
        "2026-10-21",
    )
    lot = cli.ok(
        "botrytis",
        "press",
        "NR1",
        "--press-brix",
        "30",
        "--volume-l",
        "600",
        "--override",
        "part unrotted, declassified",
        "--on",
        "2026-10-21",
    )["lot"]
    assert lot["status"] == "pressed"
    cli.fails(1, "botrytis", "read", "NR1", "--brix", "30", "--on", "2026-10-22")


def test_finish_gates_and_sugar_account(cli: Cli) -> None:
    start(cli)
    for on in ("2026-10-06", "2026-10-13", "2026-10-20"):
        pick(cli, "NR1", on)
    cli.fails(
        1,
        "botrytis",
        "finish",
        "NR1",
        "--residual-sugar-g-l",
        "90",
        "--final-abv-pct",
        "12.5",
        "--va-g-l",
        "0.9",
        "--final-volume-l",
        "400",
    )
    cli.ok(
        "botrytis",
        "press",
        "NR1",
        "--press-brix",
        "30",
        "--volume-l",
        "420",
        "--on",
        "2026-10-21",
    )
    # residual sugar under noble band
    cli.fails(
        2,
        "botrytis",
        "finish",
        "NR1",
        "--residual-sugar-g-l",
        "40",
        "--final-abv-pct",
        "12.5",
        "--va-g-l",
        "0.9",
        "--final-volume-l",
        "400",
        "--on",
        "2027-03-01",
    )
    # VA past ceiling
    cli.fails(
        2,
        "botrytis",
        "finish",
        "NR1",
        "--residual-sugar-g-l",
        "90",
        "--final-abv-pct",
        "12.5",
        "--va-g-l",
        "1.5",
        "--final-volume-l",
        "400",
        "--on",
        "2027-03-01",
    )
    # sugar account: 14.5% + 200 g/L far exceeds 30 Brix potential
    cli.fails(
        2,
        "botrytis",
        "finish",
        "NR1",
        "--residual-sugar-g-l",
        "200",
        "--final-abv-pct",
        "14.5",
        "--va-g-l",
        "0.9",
        "--final-volume-l",
        "400",
        "--on",
        "2027-03-01",
    )
    # final volume past pressed
    cli.fails(
        2,
        "botrytis",
        "finish",
        "NR1",
        "--residual-sugar-g-l",
        "90",
        "--final-abv-pct",
        "12.5",
        "--va-g-l",
        "0.9",
        "--final-volume-l",
        "500",
        "--on",
        "2027-03-01",
    )
    lot = cli.ok(
        "botrytis",
        "finish",
        "NR1",
        "--residual-sugar-g-l",
        "90",
        "--final-abv-pct",
        "12.5",
        "--va-g-l",
        "0.9",
        "--final-volume-l",
        "400",
        "--on",
        "2027-03-01",
    )["lot"]
    assert lot["status"] == "finished"
    cli.fails(1, "botrytis", "discard", "NR1", "--reason", "too late")


def test_sgn_and_discard_and_kinds(cli: Cli) -> None:
    start(cli, "SG1", **{"--style": "sgn", "--target-brix": "34"})
    kinds = cli.ok("botrytis", "kinds")
    assert kinds["styles"]["sgn"]["min_passes"] == 5
    assert kinds["styles"]["noble_rot"]["brix_floor"] == "28"
    lot = cli.ok("botrytis", "discard", "SG1", "--reason", "grey rot won")["lot"]
    assert lot["status"] == "discarded"
    lots = cli.ok("botrytis", "list", "--style", "sgn")["lots"]
    assert len(lots) == 1
    report = cli.ok("botrytis", "report")
    assert report["lots"] == 1
    assert report["finished"] == 0
