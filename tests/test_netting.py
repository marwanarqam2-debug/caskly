"""Netting: deployment coverage, wear, repairs and book value."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok(
        "netting",
        "add",
        "BIRD-1",
        "--kind",
        "bird",
        "--mesh-mm",
        "15",
        "--length-m",
        "200",
        "--width-m",
        "100",
        "--purchased",
        "2023-01-10",
        "--cost",
        "4000",
        "--expected-seasons",
        "8",
    )


def test_deploy_remove_wear_and_value(cli: Cli) -> None:
    seed(cli)
    net = cli.ok("netting", "show", "BIRD-1", "--on", "2023-01-15")["net"]
    assert net["area_m2"] == 20000
    assert net["book_value"] == "$4,000.00"
    # Cannot cover more than the net or the block (NORTH is 2.5 ha).
    cli.fails(
        1,
        "netting",
        "deploy",
        "BIRD-1",
        "--block",
        "NORTH",
        "--area-ha",
        "2.5",
        "--rows",
        "30",
        "--on",
        "2023-02-01",
    )
    net = cli.ok(
        "netting",
        "deploy",
        "BIRD-1",
        "--block",
        "NORTH",
        "--area-ha",
        "2",
        "--rows",
        "24",
        "--on",
        "2023-02-01",
    )["net"]
    assert net["status"] == "deployed"
    assert net["deployed_block"] == "NORTH"
    assert net["seasons_used"] == 1
    # One season of eight used: 4000 * 7/8 at full condition.
    assert net["book_value"] == "$3,500.00"
    cli.fails(
        1,
        "netting",
        "deploy",
        "BIRD-1",
        "--block",
        "NORTH",
        "--area-ha",
        "1",
        "--rows",
        "10",
        "--on",
        "2023-02-02",
    )
    cli.fails(1, "netting", "retire", "BIRD-1", "--reason", "old", "--on", "2023-02-02")
    cli.fails(
        1, "netting", "repair", "BIRD-1", "--severity", "major", "--on", "2023-02-02"
    )
    net = cli.ok(
        "netting",
        "remove",
        "BIRD-1",
        "--damage-percent",
        "25",
        "--crew-hours",
        "6.5",
        "--on",
        "2023-04-01",
    )["net"]
    assert net["status"] == "stored"
    assert net["condition_percent"] == 75
    assert net["days_out"] == 59
    assert net["book_value"] == "$2,625.00"  # 3500 * 75%
    cli.fails(1, "netting", "remove", "BIRD-1", "--on", "2023-04-02")


def test_major_repair_holds_net_and_restores(cli: Cli) -> None:
    seed(cli)
    net = cli.ok(
        "netting",
        "repair",
        "BIRD-1",
        "--kind",
        "tear",
        "--severity",
        "major",
        "--on",
        "2023-05-01",
    )["net"]
    assert net["status"] == "repair"
    repair_id = str(net["repair_id"])
    cli.fails(
        1,
        "netting",
        "deploy",
        "BIRD-1",
        "--block",
        "NORTH",
        "--area-ha",
        "1",
        "--rows",
        "10",
        "--on",
        "2023-05-02",
    )
    net = cli.ok(
        "netting",
        "repair-done",
        "BIRD-1",
        "--repair",
        repair_id,
        "--cost",
        "180",
        "--on",
        "2023-05-10",
    )["net"]
    assert net["status"] == "stored"
    assert net["condition_percent"] == 100  # capped, was already new
    assert net["repair_spend"] == "$180.00"
    cli.fails(
        1,
        "netting",
        "repair-done",
        "BIRD-1",
        "--repair",
        repair_id,
        "--on",
        "2023-05-11",
    )
    cli.fails(
        2, "netting", "repair-done", "BIRD-1", "--repair", "999", "--on", "2023-05-11"
    )


def test_worn_out_retire_and_report(cli: Cli) -> None:
    seed(cli)
    cli.ok(
        "netting",
        "add",
        "HAIL-1",
        "--kind",
        "hail",
        "--mesh-mm",
        "8",
        "--length-m",
        "100",
        "--width-m",
        "50",
        "--purchased",
        "2020-01-01",
        "--cost",
        "9000",
        "--expected-seasons",
        "10",
    )
    cli.ok(
        "netting",
        "deploy",
        "BIRD-1",
        "--block",
        "NORTH",
        "--area-ha",
        "2",
        "--rows",
        "24",
        "--on",
        "2023-01-20",
    )
    report = cli.ok("netting", "report", "--on", "2023-12-01")
    assert report["coverage_percent"] == 80.0
    assert report["deployed_over_240_days"][0]["net"] == "BIRD-1"
    cli.ok(
        "netting", "remove", "BIRD-1", "--damage-percent", "100", "--on", "2023-12-02"
    )
    cli.fails(
        1,
        "netting",
        "deploy",
        "BIRD-1",
        "--block",
        "NORTH",
        "--area-ha",
        "1",
        "--rows",
        "10",
        "--on",
        "2023-12-03",
    )
    net = cli.ok(
        "netting",
        "retire",
        "BIRD-1",
        "--reason",
        "shredded",
        "--salvage",
        "50",
        "--on",
        "2023-12-04",
    )["net"]
    assert net["book_value"] == "$50.00"
    cli.fails(
        1, "netting", "retire", "BIRD-1", "--reason", "again", "--on", "2023-12-05"
    )
    listed = cli.ok("netting", "list", "--kind", "hail", "--on", "2023-12-05")
    assert listed["count"] == 1
    shown = cli.ok("netting", "show", "BIRD-1", "--on", "2023-12-05")
    assert shown["deployments"][0]["damage_percent"] == 100


def test_validation(cli: Cli) -> None:
    seed(cli)
    cli.fails(
        1,
        "netting",
        "add",
        "BIRD-1",
        "--mesh-mm",
        "15",
        "--length-m",
        "10",
        "--width-m",
        "10",
        "--purchased",
        "2023-01-01",
        "--cost",
        "100",
    )
    cli.fails(
        2,
        "netting",
        "add",
        "X-1",
        "--kind",
        "laser",
        "--mesh-mm",
        "15",
        "--length-m",
        "10",
        "--width-m",
        "10",
        "--purchased",
        "2023-01-01",
        "--cost",
        "100",
    )
    cli.fails(
        2,
        "netting",
        "add",
        "X-2",
        "--mesh-mm",
        "15",
        "--length-m",
        "10",
        "--width-m",
        "10",
        "--purchased",
        "2023-01-01",
        "--cost",
        "0",
    )
    cli.fails(2, "netting", "show", "NOPE")
    cli.fails(
        2,
        "netting",
        "deploy",
        "BIRD-1",
        "--block",
        "NOPE",
        "--area-ha",
        "1",
        "--rows",
        "5",
        "--on",
        "2023-02-01",
    )
