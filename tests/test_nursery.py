"""Nursery propagation: stage order, shrinking counts and dispatch."""

from __future__ import annotations

from helpers import Cli


def seed_batch(cli: Cli, code: str = "NB-26-CAB", quantity: str = "1000") -> None:
    cli.seed_vineyard()
    cli.ok(
        "nursery",
        "add",
        code,
        "--variety",
        "Cabernet Sauvignon",
        "--clone",
        "337",
        "--method",
        "grafted",
        "--rootstock",
        "101-14",
        "--quantity",
        quantity,
        "--source-block",
        "NORTH",
        "--on",
        "2023-07-01",
    )


def test_grafted_batch_full_lifecycle(cli: Cli) -> None:
    seed_batch(cli)
    shown = cli.ok("nursery", "show", "NB-26-CAB")["batch"]
    assert shown["status"] == "collected"
    assert shown["source_block_code"] == "NORTH"
    # grafted batches must calluse before planting out
    cli.fails(1, "nursery", "plant", "NB-26-CAB", "--struck", "800")
    cli.ok("nursery", "calluse", "NB-26-CAB", "--on", "2023-07-20")
    # struck cannot exceed started
    cli.fails(2, "nursery", "plant", "NB-26-CAB", "--struck", "1001")
    planted = cli.ok(
        "nursery", "plant", "NB-26-CAB", "--struck", "820", "--on", "2023-08-15"
    )["batch"]
    assert planted["take_pct"] == 82.0
    cli.ok("nursery", "grow", "NB-26-CAB")
    # grading cannot invent vines
    cli.fails(
        1,
        "nursery",
        "grade",
        "NB-26-CAB",
        "--first",
        "700",
        "--second",
        "100",
        "--culled",
        "30",
    )
    graded = cli.ok(
        "nursery",
        "grade",
        "NB-26-CAB",
        "--first",
        "640",
        "--second",
        "120",
        "--culled",
        "60",
        "--on",
        "2024-06-01",
    )["batch"]
    assert graded["graded_total"] == 760
    assert graded["remaining_total"] == 760
    # partial dispatch keeps the batch graded; over-dispatch is refused
    cli.fails(
        1,
        "nursery",
        "dispatch",
        "NB-26-CAB",
        "--quantity",
        "641",
        "--block",
        "NORTH",
    )
    part = cli.ok(
        "nursery",
        "dispatch",
        "NB-26-CAB",
        "--quantity",
        "400",
        "--block",
        "NORTH",
        "--on",
        "2024-06-10",
    )["batch"]
    assert part["status"] == "graded"
    assert part["remaining_first"] == 240
    assert part["dispatches"][0]["block_code"] == "NORTH"
    cli.ok(
        "nursery",
        "dispatch",
        "NB-26-CAB",
        "--quantity",
        "240",
        "--destination",
        "Neighbour estate",
        "--on",
        "2024-06-12",
    )
    done = cli.ok(
        "nursery",
        "dispatch",
        "NB-26-CAB",
        "--grade",
        "second",
        "--quantity",
        "120",
        "--block",
        "NORTH",
        "--on",
        "2024-06-12",
    )["batch"]
    assert done["status"] == "dispatched"
    assert done["remaining_total"] == 0


def test_own_rooted_skips_callusing_and_rootstock_rules(cli: Cli) -> None:
    cli.seed_vineyard()
    # grafted without rootstock, own-rooted with one: both unusable input
    cli.fails(
        2,
        "nursery",
        "add",
        "NB-X",
        "--variety",
        "Chardonnay",
        "--quantity",
        "100",
    )
    cli.fails(
        2,
        "nursery",
        "add",
        "NB-X",
        "--variety",
        "Chardonnay",
        "--method",
        "own_rooted",
        "--rootstock",
        "101-14",
        "--quantity",
        "100",
    )
    cli.ok(
        "nursery",
        "add",
        "NB-CHA",
        "--variety",
        "Chardonnay",
        "--method",
        "own_rooted",
        "--quantity",
        "500",
        "--on",
        "2023-07-01",
    )
    cli.fails(1, "nursery", "calluse", "NB-CHA")
    planted = cli.ok("nursery", "plant", "NB-CHA", "--struck", "200")["batch"]
    assert planted["take_pct"] == 40.0
    assert any("take is 40" in w for w in planted["warnings"])


def test_dispatch_and_grading_guards(cli: Cli) -> None:
    seed_batch(cli)
    # cannot grade or dispatch before planting out
    cli.fails(1, "nursery", "grade", "NB-26-CAB", "--first", "10")
    cli.fails(
        1, "nursery", "dispatch", "NB-26-CAB", "--quantity", "10", "--block", "NORTH"
    )
    cli.ok("nursery", "calluse", "NB-26-CAB")
    cli.ok("nursery", "plant", "NB-26-CAB", "--struck", "900")
    cli.ok("nursery", "grade", "NB-26-CAB", "--first", "800", "--on", "2024-06-01")
    # dispatch needs somewhere to go, and not before grading
    cli.fails(2, "nursery", "dispatch", "NB-26-CAB", "--quantity", "10")
    cli.fails(
        2,
        "nursery",
        "dispatch",
        "NB-26-CAB",
        "--quantity",
        "10",
        "--block",
        "NORTH",
        "--on",
        "2024-05-01",
    )
    cli.fails(2, "nursery", "show", "NOPE")
    cli.fails(
        1,
        "nursery",
        "add",
        "NB-26-CAB",
        "--variety",
        "Chardonnay",
        "--method",
        "own_rooted",
        "--quantity",
        "10",
    )


def test_fail_close_and_report(cli: Cli) -> None:
    seed_batch(cli)
    cli.ok(
        "nursery",
        "add",
        "NB-CHA",
        "--variety",
        "Chardonnay",
        "--method",
        "own_rooted",
        "--quantity",
        "500",
        "--on",
        "2023-07-02",
    )
    cli.ok("nursery", "plant", "NB-CHA", "--struck", "450")
    cli.ok(
        "nursery",
        "grade",
        "NB-CHA",
        "--first",
        "300",
        "--second",
        "50",
        "--culled",
        "100",
    )
    failed = cli.ok(
        "nursery", "fail", "NB-26-CAB", "--reason", "callusing room overheated"
    )["batch"]
    assert failed["status"] == "failed"
    assert "overheated" in failed["notes"]
    cli.fails(1, "nursery", "calluse", "NB-26-CAB")
    report = cli.ok("nursery", "report")
    assert report["pipeline"]["failed"] == 1
    assert report["pipeline"]["graded"] == 1
    assert report["vines_ready_to_dispatch"] == 350
    by_variety = {b["variety"]: b for b in report["by_variety"]}
    assert by_variety["Chardonnay"]["take_pct"] == 90.0
    assert "Cabernet Sauvignon" not in by_variety  # failed batches excluded
    listed = cli.ok("nursery", "list", "--status", "graded")["batches"]
    assert [b["code"] for b in listed] == ["NB-CHA"]
    closed = cli.ok(
        "nursery", "close", "NB-CHA", "--reason", "remainder held for replants"
    )["batch"]
    assert closed["status"] == "closed"
