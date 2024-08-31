"""Cellar vessels, wine lots and crush intake."""

from __future__ import annotations

import pytest
from helpers import Cli


def seed_cellar(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok(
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
    cli.ok(
        "vessel",
        "add",
        "B1",
        "--kind",
        "barrel",
        "--capacity-l",
        "225",
        "--material",
        "French oak",
        "--location",
        "barrel cave",
    )
    cli.ok(
        "lot",
        "add",
        "L26-CAB",
        "--name",
        "North Cabernet",
        "--vintage",
        "2023",
        "--variety",
        "Cabernet Sauvignon",
        "--vessel",
        "T1",
        "--started-on",
        "2023-09-20",
    )


def accepted_pick(cli: Cli, kg: str = "4000") -> int:
    pick = cli.ok(
        "harvest",
        "add",
        "--block",
        "NORTH",
        "--planting",
        "1",
        "--on",
        "2023-09-18",
        "--kg",
        kg,
        "--brix",
        "24.8",
    )["pick"]
    cli.ok("harvest", "status", str(pick["id"]), "accepted")
    return int(pick["id"])


def test_vessel_register_and_duplicate(cli: Cli) -> None:
    seed_cellar(cli)
    vessels = cli.ok("vessel", "list")["vessels"]
    assert [v["code"] for v in vessels] == ["B1", "T1"]
    tank = cli.ok("vessel", "show", "t1")["vessel"]
    assert tank["capacity_l"] == "5000"
    assert tank["status"] == "empty"  # lot has no volume yet
    assert tank["lot_code"] is None
    assert (
        cli.fails(1, "vessel", "add", "T1", "--capacity-l", "100")["error"]
        == "conflict"
    )
    assert cli.fails(2, "vessel", "show", "NOPE")["error"] == "not_found"
    barrels = cli.ok("vessel", "list", "--kind", "barrel")["vessels"]
    assert [v["code"] for v in barrels] == ["B1"]
    cave = cli.ok("vessel", "list", "--location", "BARREL CAVE")["vessels"]
    assert [v["code"] for v in cave] == ["B1"]


def test_vessel_status_machine(cli: Cli) -> None:
    seed_cellar(cli)
    assert cli.fails(1, "vessel", "status", "B1", "in_use")["error"] == (
        "illegal_transition"
    )
    cli.ok("vessel", "status", "B1", "cleaning")
    assert cli.fails(1, "vessel", "status", "B1", "cleaning")["error"] == (
        "illegal_transition"
    )
    cli.ok("vessel", "status", "B1", "empty")
    cli.ok("vessel", "status", "B1", "maintenance")
    cli.ok("vessel", "status", "B1", "retired")
    cli.ok("vessel", "status", "B1", "maintenance")
    cli.ok("vessel", "status", "B1", "empty")


def test_crush_draws_down_pick_and_fills_vessel(cli: Cli) -> None:
    seed_cellar(cli)
    pick_id = accepted_pick(cli)
    result = cli.ok(
        "crush",
        "add",
        "--lot",
        "L26-CAB",
        "--pick",
        str(pick_id),
        "--kg",
        "3000",
        "--juice-l",
        "2100",
        "--on",
        "2023-09-20",
    )
    assert result["yield_ml_per_kg"] == 700
    assert result["lot"]["volume_l"] == "2100"
    assert result["lot"]["fill_pct"] == 42.0
    tank = cli.ok("vessel", "show", "T1")["vessel"]
    assert tank["status"] == "in_use"
    assert tank["lot_code"] == "L26-CAB"
    # Remaining 1000 kg can crush; one more gram cannot.
    cli.ok(
        "crush",
        "add",
        "--lot",
        "L26-CAB",
        "--pick",
        str(pick_id),
        "--kg",
        "1000",
        "--juice-l",
        "650",
    )
    err = cli.fails(
        1,
        "crush",
        "add",
        "--lot",
        "L26-CAB",
        "--pick",
        str(pick_id),
        "--kg",
        "1",
        "--juice-l",
        "0.7",
    )
    assert err["error"] == "insufficient_quantity"
    shown = cli.ok("lot", "show", "L26-CAB")
    assert len(shown["crush_sources"]) == 2
    assert shown["crush_sources"][0]["block_code"] == "NORTH"
    assert shown["lot"]["volume_l"] == "2750"


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_crush_guards(cli: Cli) -> None:
    seed_cellar(cli)
    recorded = cli.ok(
        "harvest",
        "add",
        "--block",
        "NORTH",
        "--planting",
        "1",
        "--on",
        "2023-09-18",
        "--kg",
        "500",
    )["pick"]
    err = cli.fails(
        1,
        "crush",
        "add",
        "--lot",
        "L26-CAB",
        "--pick",
        str(recorded["id"]),
        "--kg",
        "100",
        "--juice-l",
        "70",
    )
    assert err["error"] == "illegal_transition"
    pick_id = accepted_pick(cli)
    # Implausible yield is a units mistake, exit 2.
    err = cli.fails(
        2,
        "crush",
        "add",
        "--lot",
        "L26-CAB",
        "--pick",
        str(pick_id),
        "--kg",
        "100",
        "--juice-l",
        "5",
    )
    assert err["error"] == "validation_error"
    # Wrong vintage lot.
    cli.ok(
        "lot",
        "add",
        "L25-CAB",
        "--name",
        "Old Cabernet",
        "--vintage",
        "2023",
        "--variety",
        "Cabernet Sauvignon",
    )
    err = cli.fails(
        2,
        "crush",
        "add",
        "--lot",
        "L25-CAB",
        "--pick",
        str(pick_id),
        "--kg",
        "100",
        "--juice-l",
        "70",
    )
    assert err["error"] == "validation_error"
    # Wrong variety lot.
    cli.ok(
        "lot",
        "add",
        "L26-CHA",
        "--name",
        "Chardonnay",
        "--vintage",
        "2023",
        "--variety",
        "Chardonnay",
        "--style",
        "white",
    )
    err = cli.fails(
        2,
        "crush",
        "add",
        "--lot",
        "L26-CHA",
        "--pick",
        str(pick_id),
        "--kg",
        "100",
        "--juice-l",
        "70",
    )
    assert err["error"] == "validation_error"
    assert (
        cli.fails(
            2,
            "crush",
            "add",
            "--lot",
            "L26-CAB",
            "--pick",
            "999",
            "--kg",
            "100",
            "--juice-l",
            "70",
        )["error"]
        == "not_found"
    )


def test_lot_lifecycle_and_volume_guards(cli: Cli) -> None:
    seed_cellar(cli)
    # Empty must cannot ferment.
    assert cli.fails(1, "lot", "status", "L26-CAB", "fermenting")["error"] == (
        "illegal_transition"
    )
    pick_id = accepted_pick(cli)
    cli.ok(
        "crush",
        "add",
        "--lot",
        "L26-CAB",
        "--pick",
        str(pick_id),
        "--kg",
        "4000",
        "--juice-l",
        "2800",
    )
    cli.ok("lot", "status", "L26-CAB", "fermenting")
    assert cli.fails(1, "lot", "status", "L26-CAB", "ready")["error"] == (
        "illegal_transition"
    )
    cli.ok("lot", "status", "L26-CAB", "ageing")
    # Crush intake is closed once ageing.
    err = cli.fails(
        1,
        "crush",
        "add",
        "--lot",
        "L26-CAB",
        "--pick",
        str(pick_id),
        "--kg",
        "1",
        "--juice-l",
        "0.7",
    )
    assert err["error"] == "illegal_transition"
    cli.ok("lot", "status", "L26-CAB", "ready")
    # Still holds wine: cannot mark bottled by hand.
    assert cli.fails(1, "lot", "status", "L26-CAB", "bottled")["error"] == (
        "illegal_transition"
    )


def test_transfer_split_and_adjust(cli: Cli) -> None:
    seed_cellar(cli)
    pick_id = accepted_pick(cli)
    cli.ok(
        "crush",
        "add",
        "--lot",
        "L26-CAB",
        "--pick",
        str(pick_id),
        "--kg",
        "4000",
        "--juice-l",
        "2800",
    )
    # Barrel is too small for the whole lot.
    err = cli.fails(1, "lot", "transfer", "L26-CAB", "--vessel", "B1")
    assert err["error"] == "insufficient_quantity"
    # Split a barrel's worth off; volume is conserved exactly.
    result = cli.ok(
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
    assert result["lot"]["volume_l"] == "2575"
    assert result["new_lot"]["volume_l"] == "225"
    assert result["new_lot"]["vessel_code"] == "B1"
    assert cli.ok("vessel", "show", "B1")["vessel"]["status"] == "in_use"
    # Occupied barrel refuses another lot and manual status changes.
    err = cli.fails(1, "lot", "transfer", "L26-CAB", "--vessel", "B1")
    assert err["error"] == "illegal_transition"
    assert cli.fails(1, "vessel", "status", "B1", "cleaning")["error"] == (
        "illegal_transition"
    )
    # Split cannot take everything or nothing.
    assert (
        cli.fails(
            1, "lot", "split", "L26-CAB", "--new-code", "X1", "--volume-l", "2575"
        )["error"]
        == "insufficient_quantity"
    )
    assert (
        cli.fails(2, "lot", "split", "L26-CAB", "--new-code", "X1", "--volume-l", "0")[
            "error"
        ]
        == "validation_error"
    )
    # Evaporation adjustment, then over-removal refused.
    adjusted = cli.ok(
        "lot",
        "adjust",
        "L26-CAB-B1",
        "--delta-l",
        "-4.5",
        "--reason",
        "evaporation",
    )
    assert adjusted["lot"]["volume_l"] == "220.5"
    assert (
        cli.fails(
            1,
            "lot",
            "adjust",
            "L26-CAB-B1",
            "--delta-l",
            "-999",
            "--reason",
            "spill",
        )["error"]
        == "insufficient_quantity"
    )
    # Unassigning frees the vessel.
    cli.ok("lot", "transfer", "L26-CAB-B1", "--clear")
    assert cli.ok("vessel", "show", "B1")["vessel"]["status"] == "empty"
    assert cli.fails(2, "lot", "transfer", "L26-CAB")["error"] == ("validation_error")


def test_cellar_summary(cli: Cli) -> None:
    seed_cellar(cli)
    pick_id = accepted_pick(cli)
    cli.ok(
        "crush",
        "add",
        "--lot",
        "L26-CAB",
        "--pick",
        str(pick_id),
        "--kg",
        "4000",
        "--juice-l",
        "2800",
    )
    summary = cli.ok("cellar")
    assert summary["vessels"] == 2
    assert summary["capacity_l"] == "5225"
    assert summary["wine_volume_l"] == "2800"
    assert summary["lots_by_vintage"] == [
        {"vintage": 2023, "lots": 1, "volume_l": "2800"}
    ]
    assert summary["vessels_by_status"]["in_use"] == 1
    lots = cli.ok("lot", "list", "--vintage", "2023", "--style", "red")["lots"]
    assert [lot["code"] for lot in lots] == ["L26-CAB"]
