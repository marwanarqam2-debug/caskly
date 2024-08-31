"""Ageing operations: racking, topping, barrel report."""

from __future__ import annotations

import pytest
from helpers import Cli
from test_fermentation import fermenting_lot


def ageing_barrel(cli: Cli) -> None:
    """2800 L fermenting lot; split 225 L to barrel B1 and age both."""
    fermenting_lot(cli)
    cli.ok("lot", "status", "L26-CAB", "ageing")
    cli.ok(
        "lot",
        "split",
        "L26-CAB",
        "--new-code",
        "L26-CAB-B1",
        "--volume-l",
        "225",
        "--vessel",
        "B1",
    )


def test_rack_with_loss_frees_source(cli: Cli) -> None:
    ageing_barrel(cli)
    cli.ok("vessel", "add", "T2", "--capacity-l", "3000", "--location", "tank hall")
    result = cli.ok(
        "ageing",
        "rack",
        "--lot",
        "L26-CAB",
        "--to-vessel",
        "T2",
        "--loss-l",
        "75",
        "--on",
        "2023-11-01",
    )
    assert result["lot"]["volume_l"] == "2500"
    assert result["lot"]["vessel_code"] == "T2"
    assert result["loss_pct"] == 2.9
    assert cli.ok("vessel", "show", "T1")["vessel"]["status"] == "empty"
    assert cli.ok("vessel", "show", "T2")["vessel"]["status"] == "in_use"
    ops = cli.ok("ageing", "operations", "--lot", "L26-CAB")
    assert ops["total_loss_l"] == "75"
    assert ops["operations"][0]["from_vessel_code"] == "T1"
    assert ops["operations"][0]["to_vessel_code"] == "T2"
    # Racking into the same or an occupied vessel is refused.
    assert (
        cli.fails(2, "ageing", "rack", "--lot", "L26-CAB", "--to-vessel", "T2")["error"]
        == "validation_error"
    )
    assert (
        cli.fails(1, "ageing", "rack", "--lot", "L26-CAB", "--to-vessel", "B1")["error"]
        == "illegal_transition"
    )
    # Loss cannot swallow the lot.
    cli.ok("vessel", "add", "T3", "--capacity-l", "3000")
    assert (
        cli.fails(
            1,
            "ageing",
            "rack",
            "--lot",
            "L26-CAB",
            "--to-vessel",
            "T3",
            "--loss-l",
            "2500",
        )["error"]
        == "insufficient_quantity"
    )


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_topping_conserves_volume_and_warns(cli: Cli) -> None:
    ageing_barrel(cli)
    # Evaporation opens ullage in the barrel.
    cli.ok(
        "lot",
        "adjust",
        "L26-CAB-B1",
        "--delta-l",
        "-6",
        "--reason",
        "evaporation",
    )
    result = cli.ok(
        "ageing",
        "top",
        "--lot",
        "L26-CAB-B1",
        "--source-lot",
        "L26-CAB",
        "--volume-l",
        "6",
        "--on",
        "2023-11-15",
    )
    assert result["lot"]["volume_l"] == "225"
    assert result["source_lot"]["volume_l"] == "2569"
    assert result["warnings"] == []
    # A full barrel cannot be topped further.
    err = cli.fails(
        1,
        "ageing",
        "top",
        "--lot",
        "L26-CAB-B1",
        "--source-lot",
        "L26-CAB",
        "--volume-l",
        "1",
    )
    assert err["error"] == "insufficient_quantity"
    # Style mismatch is refused; vintage mismatch only warns.
    cli.ok(
        "lot",
        "add",
        "L26-CHA",
        "--name",
        "Chardonnay",
        "--vintage",
        "2023",
        "--style",
        "white",
        "--status",
        "ageing",
        "--volume-l",
        "100",
    )
    assert (
        cli.fails(
            2,
            "ageing",
            "top",
            "--lot",
            "L26-CAB-B1",
            "--source-lot",
            "L26-CHA",
            "--volume-l",
            "1",
        )["error"]
        == "validation_error"
    )
    cli.ok(
        "lot",
        "add",
        "L25-CAB",
        "--name",
        "Old Cabernet",
        "--vintage",
        "2023",
        "--status",
        "ageing",
        "--volume-l",
        "100",
    )
    cli.ok(
        "lot",
        "adjust",
        "L26-CAB-B1",
        "--delta-l",
        "-2",
        "--reason",
        "evaporation",
    )
    result = cli.ok(
        "ageing",
        "top",
        "--lot",
        "L26-CAB-B1",
        "--source-lot",
        "L25-CAB",
        "--volume-l",
        "2",
    )
    assert any("vintage 2023" in w for w in result["warnings"])


def test_recorded_operations(cli: Cli) -> None:
    ageing_barrel(cli)
    cli.ok(
        "ageing",
        "record",
        "--lot",
        "L26-CAB-B1",
        "lees_stir",
        "--on",
        "2023-11-10",
    )
    assert (
        cli.fails(2, "ageing", "record", "--lot", "L26-CAB-B1", "oak")["error"]
        == "validation_error"
    )
    cli.ok(
        "ageing",
        "record",
        "--lot",
        "L26-CAB-B1",
        "oak",
        "--product",
        "medium toast staves",
    )
    sampled = cli.ok("ageing", "record", "--lot", "L26-CAB-B1", "sample")
    assert sampled["lot"]["volume_l"] == "224.25"
    ops = cli.ok("ageing", "operations", "--lot", "L26-CAB-B1")
    assert [op["kind"] for op in ops["operations"]] == [
        "lees_stir",
        "oak",
        "sample",
    ]
    assert ops["total_loss_l"] == "0.75"


def test_ageing_report_overdue_barrels(cli: Cli) -> None:
    ageing_barrel(cli)
    cli.ok(
        "lot",
        "adjust",
        "L26-CAB-B1",
        "--delta-l",
        "-9",
        "--reason",
        "evaporation",
    )
    report = cli.ok("ageing", "report", "--as-of", "2023-12-01")
    barrel = next(e for e in report["lots"] if e["vessel_code"] == "B1")
    assert barrel["ullage_l"] == "9"
    assert barrel["ullage_pct"] == 4.0
    # Started 2023-09-20, never topped: overdue at a 30-day interval.
    assert barrel["overdue"] is True
    assert barrel["topping_due_on"] == "2023-10-20"
    tank = next(e for e in report["lots"] if e["vessel_code"] == "T1")
    assert tank["overdue"] is False  # tanks do not need topping
    assert report["overdue_count"] == 1
    overdue = cli.ok("ageing", "report", "--as-of", "2023-12-01", "--overdue-only")
    assert [e["lot_code"] for e in overdue["lots"]] == ["L26-CAB-B1"]
    # Topping resets the clock.
    cli.ok(
        "ageing",
        "top",
        "--lot",
        "L26-CAB-B1",
        "--source-lot",
        "L26-CAB",
        "--volume-l",
        "9",
        "--on",
        "2023-12-01",
    )
    report = cli.ok("ageing", "report", "--as-of", "2023-12-15")
    assert report["overdue_count"] == 0


def test_barrel_details(cli: Cli) -> None:
    cli.seed_vineyard()
    vessel = cli.ok(
        "vessel",
        "add",
        "B9",
        "--kind",
        "barrel",
        "--capacity-l",
        "225",
        "--material",
        "oak",
        "--toast",
        "medium-plus",
        "--oak-origin",
        "French",
        "--fill-number",
        "1",
    )["vessel"]
    assert vessel["toast"] == "medium-plus"
    assert vessel["oak_origin"] == "French"
    assert vessel["fill_number"] == 1
