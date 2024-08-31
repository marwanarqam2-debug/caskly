"""Bottling runs, QC gates, case stock and cost per bottle."""

from __future__ import annotations

from helpers import Cli


def ready_lot(cli: Cli, volume_l: str = "1000") -> None:
    cli.ok("init")
    cli.ok("vessel", "add", "T1", "--capacity-l", "2000")
    cli.ok(
        "lot",
        "add",
        "EST26",
        "--name",
        "Estate Red",
        "--vintage",
        "2023",
        "--status",
        "ready",
        "--volume-l",
        volume_l,
        "--vessel",
        "T1",
    )


def planned_run(cli: Cli, planned: str = "1200") -> None:
    cli.ok(
        "bottling",
        "add",
        "BOT1",
        "--lot",
        "EST26",
        "--bottle-ml",
        "750",
        "--closure",
        "cork",
        "--label-lot",
        "LBL-9",
        "--planned-bottles",
        planned,
        "--per-case",
        "12",
        "--cost",
        "2400.00",
        "--planned-on",
        "2023-12-20",
    )


def test_complete_run_packs_cases_and_costs(cli: Cli) -> None:
    ready_lot(cli)
    planned_run(cli)  # 1200 x 750 ml = 900 L of the 1000 L lot
    run = cli.ok("bottling", "show", "BOT1")["run"]
    assert run["planned_volume_l"] == "900"
    assert run["status"] == "planned"

    cli.ok("bottling", "start", "BOT1", "--on", "2023-12-20")
    qc = cli.ok(
        "bottling",
        "qc",
        "BOT1",
        "--sample",
        "12",
        "--fill-ml",
        "748",
        "--do-mg-l",
        "0.60",
    )
    assert qc["qc"]["passed"] is True
    assert qc["reasons"] == []

    result = cli.ok(
        "bottling",
        "complete",
        "BOT1",
        "--actual-bottles",
        "1180",
        "--loss-l",
        "10",
        "--on",
        "2023-12-20",
    )
    run = result["run"]
    assert run["status"] == "completed"
    assert run["drawn_l"] == "895"  # 1180 x 0.75 + 10 loss
    assert run["fill_loss_pct"] == 1.12
    assert run["variance_pct"] == -1.67
    assert run["full_cases"] == 98
    assert run["loose_bottles"] == 4
    assert run["cost_per_bottle"] == "$2.03"  # $2400 / 1180
    assert run["cost_per_case"] == "$24.36"
    stock = result["stock"]
    assert stock["code"] == "BOT1"
    assert stock["lot_code"] == "EST26"
    assert stock["label_lot"] == "LBL-9"
    assert stock["cases_on_hand"] == 98
    assert stock["cases_available"] == 98
    assert stock["loose_bottles"] == 4

    lots = {lot["code"]: lot for lot in cli.ok("lot", "list")["lots"]}
    assert lots["EST26"]["volume_l"] == "105"
    assert lots["EST26"]["status"] == "ready"
    listed = cli.ok("stock", "list")
    assert listed["total_cases_on_hand"] == 98
    assert cli.ok("stock", "show", "BOT1")["stock"]["run_code"] == "BOT1"
    # Completed runs are immutable.
    err = cli.fails(1, "bottling", "cancel", "BOT1")
    assert err["error"] == "illegal_transition"
    err = cli.fails(1, "bottling", "qc", "BOT1", "--fill-ml", "750")
    assert err["error"] == "illegal_transition"


def test_cannot_bottle_more_than_lot_holds(cli: Cli) -> None:
    ready_lot(cli, volume_l="500")
    # Planned 800 x 750 ml = 600 L > 500 L.
    err = cli.fails(
        1,
        "bottling",
        "add",
        "BOT1",
        "--lot",
        "EST26",
        "--planned-bottles",
        "800",
    )
    assert err["error"] == "insufficient_quantity"
    planned_run(cli, planned="600")  # 450 L planned
    cli.ok("bottling", "start", "BOT1")
    cli.ok("bottling", "qc", "BOT1", "--fill-ml", "750", "--do-mg-l", "0.5")
    # Actual + loss exceeds the lot: 660 x 0.75 + 10 = 505 L.
    err = cli.fails(
        1,
        "bottling",
        "complete",
        "BOT1",
        "--actual-bottles",
        "660",
        "--loss-l",
        "10",
    )
    assert err["error"] == "insufficient_quantity"
    # Nothing was drawn or stocked.
    lots = {lot["code"]: lot for lot in cli.ok("lot", "list")["lots"]}
    assert lots["EST26"]["volume_l"] == "500"
    assert cli.ok("stock", "list")["stock"] == []


def test_qc_gate_blocks_completion(cli: Cli) -> None:
    ready_lot(cli)
    planned_run(cli)
    # QC only while in progress.
    err = cli.fails(1, "bottling", "qc", "BOT1", "--fill-ml", "750")
    assert err["error"] == "illegal_transition"
    cli.ok("bottling", "start", "BOT1")
    # No QC yet: cannot complete.
    err = cli.fails(
        1,
        "bottling",
        "complete",
        "BOT1",
        "--actual-bottles",
        "1200",
    )
    assert "no QC check" in err["message"]
    # Under-filled and oxygenated sample fails with both reasons.
    qc = cli.ok(
        "bottling",
        "qc",
        "BOT1",
        "--fill-ml",
        "720",
        "--do-mg-l",
        "1.40",
        "--defects",
        "1",
    )
    assert qc["qc"]["passed"] is False
    assert len(qc["reasons"]) == 3
    err = cli.fails(
        1,
        "bottling",
        "complete",
        "BOT1",
        "--actual-bottles",
        "1200",
    )
    assert "latest QC check failed" in err["message"]
    # Fix the line, record a passing check, completion opens.
    cli.ok("bottling", "qc", "BOT1", "--fill-ml", "751", "--do-mg-l", "0.80")
    result = cli.ok(
        "bottling",
        "complete",
        "BOT1",
        "--actual-bottles",
        "1200",
    )
    assert result["run"]["status"] == "completed"
    checks = cli.ok("bottling", "show", "BOT1")["run"]["qc_checks"]
    assert [check["passed"] for check in checks] == [False, True]


def test_emptying_lot_marks_bottled_and_frees_vessel(cli: Cli) -> None:
    ready_lot(cli, volume_l="90")
    cli.ok(
        "bottling",
        "add",
        "BOT1",
        "--lot",
        "EST26",
        "--planned-bottles",
        "120",
        "--per-case",
        "6",
    )
    cli.ok("bottling", "start", "BOT1")
    cli.ok("bottling", "qc", "BOT1", "--fill-ml", "750")
    result = cli.ok(
        "bottling",
        "complete",
        "BOT1",
        "--actual-bottles",
        "120",
        "--cost",
        "300.00",
    )
    assert result["stock"]["cases_on_hand"] == 20
    assert result["run"]["cost_per_bottle"] == "$2.50"
    lots = {lot["code"]: lot for lot in cli.ok("lot", "list")["lots"]}
    assert lots["EST26"]["volume_l"] == "0"
    assert lots["EST26"]["status"] == "bottled"
    vessel = cli.ok("vessel", "show", "T1")["vessel"]
    assert vessel["status"] == "empty"


def test_run_validation_and_states(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "lot",
        "add",
        "AGE1",
        "--name",
        "Ageing",
        "--vintage",
        "2023",
        "--status",
        "ageing",
        "--volume-l",
        "500",
    )
    # Only ready lots bottle.
    err = cli.fails(
        1,
        "bottling",
        "add",
        "BOT1",
        "--lot",
        "AGE1",
        "--planned-bottles",
        "100",
    )
    assert err["error"] == "illegal_transition"
    assert "ready" in err["message"]
    cli.ok("lot", "status", "AGE1", "ready")
    cli.ok(
        "bottling",
        "add",
        "BOT1",
        "--lot",
        "AGE1",
        "--planned-bottles",
        "100",
    )
    err = cli.fails(
        1,
        "bottling",
        "add",
        "BOT1",
        "--lot",
        "AGE1",
        "--planned-bottles",
        "100",
    )
    assert err["error"] == "conflict"
    # Cannot complete a planned run; cancel is terminal.
    err = cli.fails(
        1,
        "bottling",
        "complete",
        "BOT1",
        "--actual-bottles",
        "100",
    )
    assert err["error"] == "illegal_transition"
    cli.ok("bottling", "cancel", "BOT1")
    err = cli.fails(1, "bottling", "start", "BOT1")
    assert err["error"] == "illegal_transition"
    listed = cli.ok("bottling", "list", "--status", "cancelled")["runs"]
    assert [run["code"] for run in listed] == ["BOT1"]
    # Bad bottle size is unusable input.
    err = cli.fails(
        2,
        "bottling",
        "add",
        "BOT2",
        "--lot",
        "AGE1",
        "--planned-bottles",
        "10",
        "--bottle-ml",
        "20",
    )
    assert err["error"] == "validation_error"
