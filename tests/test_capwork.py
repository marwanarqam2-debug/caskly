"""Cap management: technique gates, slots, adherence, hot caps."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from helpers import Cli

from caskly.capwork import expected_rounds, temp_verdict


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok(
        "lot",
        "add",
        "L26-CAB",
        "--name",
        "North Cabernet",
        "--vintage",
        "2023",
        "--style",
        "red",
        "--variety",
        "Cabernet Sauvignon",
        "--status",
        "fermenting",
        "--volume-l",
        "4000",
        "--started-on",
        "2023-09-20",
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
        "fermenting",
        "--volume-l",
        "2000",
        "--started-on",
        "2023-09-20",
    )
    return c


def plan(cli: Cli, code: str = "CAP1", expect: int = 0, **over: str) -> dict[str, Any]:
    args = {
        "--lot": "L26-CAB",
        "--technique": "punchdown",
        "--goal": "firm",
        "--rounds-per-day": "3",
        "--target-days": "10",
        "--max-cap-temp-c": "30",
        "--on": "2023-09-21",
    }
    args.update({("--" + k.replace("_", "-")): v for k, v in over.items()})
    argv = ["cap", "plan", code]
    for key, value in args.items():
        if value:
            argv += [key, value]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def round_(
    cli: Cli, slot: str, on: str, temp: str = "28", expect: int = 0
) -> dict[str, Any]:
    argv = [
        "cap",
        "round",
        "CAP1",
        "--slot",
        slot,
        "--cap-temp-c",
        temp,
        "--juice-temp-c",
        "26",
        "--minutes",
        "20",
        "--on",
        on,
    ]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def test_expected_rounds_and_temp_bands() -> None:
    start = date(2023, 9, 21)
    assert expected_rounds(start, 10, 3, date(2023, 9, 20)) == 0
    assert expected_rounds(start, 10, 3, start) == 3
    assert expected_rounds(start, 10, 3, date(2023, 9, 25)) == 15
    assert expected_rounds(start, 10, 3, date(2023, 12, 1)) == 30  # capped
    assert temp_verdict(300, 300) == "within-ceiling"
    assert temp_verdict(301, 300) == "over-ceiling"
    assert temp_verdict(330, 300) == "over-ceiling"
    assert temp_verdict(331, 300) == "hot-cap"


def test_plan_gates_white_lot_and_second_active(cli: Cli) -> None:
    err = plan(cli, lot="L26-CHA", expect=2)
    assert "no cap" in err["message"] or "skin cap" in err["message"]
    view = plan(cli)["plan"]
    assert view["status"] == "active"
    assert view["target_end_on"] == "2023-09-30"
    err = plan(cli, "CAP2", expect=2)
    assert "already has active" in err["message"]
    # Pumpover is allowed on the white lot.
    white = plan(cli, "CAPW", lot="L26-CHA", technique="pumpover", rounds_per_day="2")[
        "plan"
    ]
    assert white["lot_code"] == "L26-CHA"


def test_rounds_slots_and_hot_cap(cli: Cli) -> None:
    plan(cli)
    result = round_(cli, "1", "2023-09-21", temp="29")
    assert result["round_verdict"] == "within-ceiling"
    err = round_(cli, "1", "2023-09-21", expect=1)
    assert "already recorded" in err["message"]
    err = round_(cli, "4", "2023-09-21", expect=2)
    assert "passes the cadence" in err["message"]
    result = round_(cli, "2", "2023-09-21", temp="31")
    assert result["round_verdict"] == "over-ceiling"
    result = round_(cli, "3", "2023-09-21", temp="34")
    assert result["round_verdict"] == "hot-cap"
    assert result["plan"]["hot_cap_rounds"] == 1
    assert "hot-cap-seen" in result["plan"]["flags"]
    shown = cli.ok("cap", "show", "CAP1", "--as-of", "2023-09-21")
    assert [r["verdict"] for r in shown["rounds"]] == [
        "within-ceiling",
        "over-ceiling",
        "hot-cap",
    ]
    assert shown["plan"]["minutes_worked"] == 60


def test_adherence_steer_and_completion_gates(cli: Cli) -> None:
    plan(cli)
    for slot in ("1", "2", "3"):
        round_(cli, slot, "2023-09-21")
    listed = cli.ok("cap", "list", "--as-of", "2023-09-24")["plans"][0]
    assert listed["rounds_expected"] == 12
    assert listed["adherence_pct"] == 25.0
    assert "adherence-low" in listed["flags"]
    err = cli.fails(2, "cap", "complete", "CAP1", "--on", "2023-09-24")
    assert "needs a --reason" in err["message"]
    view = cli.ok(
        "cap",
        "steer",
        "CAP1",
        "--rounds-per-day",
        "2",
        "--reason",
        "tannins biting, ease off",
        "--on",
        "2023-09-24",
    )["plan"]
    assert view["rounds_per_day"] == 2
    err = cli.fails(
        2,
        "cap",
        "steer",
        "CAP1",
        "--rounds-per-day",
        "2",
        "--reason",
        "same",
        "--on",
        "2023-09-24",
    )
    assert "already reads" in err["message"]
    view = cli.ok(
        "cap",
        "complete",
        "CAP1",
        "--reason",
        "pressed early for freshness",
        "--on",
        "2023-09-25",
    )["plan"]
    assert view["status"] == "completed"
    cli.fails(
        1,
        "cap",
        "round",
        "CAP1",
        "--slot",
        "1",
        "--cap-temp-c",
        "28",
        "--minutes",
        "10",
        "--on",
        "2023-09-26",
    )


def test_full_adherence_completion_and_report(cli: Cli) -> None:
    plan(cli, target_days="2", rounds_per_day="2")
    for on in ("2023-09-21", "2023-09-22"):
        for slot in ("1", "2"):
            round_(cli, slot, on)
    view = cli.ok("cap", "complete", "CAP1", "--on", "2023-09-22")["plan"]
    assert view["adherence_pct"] == 100.0
    report = cli.ok("cap", "report", "--as-of", "2023-09-23")
    assert report["plans"] == 1
    assert report["completed"] == 1
    assert report["rounds_done"] == 4
    kinds = cli.ok("cap", "kinds")
    assert kinds["completion_floor_pct"] == 50
    assert "punchdown" in kinds["skin_techniques"]


def test_abandon_and_past_target_flag(cli: Cli) -> None:
    plan(cli, target_days="3")
    listed = cli.ok("cap", "list", "--as-of", "2023-09-28")["plans"][0]
    assert "past-target-days" in listed["flags"]
    view = cli.ok(
        "cap",
        "abandon",
        "CAP1",
        "--reason",
        "lot blended away",
        "--on",
        "2023-09-28",
    )["plan"]
    assert view["status"] == "abandoned"
    cli.fails(1, "cap", "abandon", "CAP1", "--reason", "again", "--on", "2023-09-29")
