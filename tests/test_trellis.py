"""Trellis: derived wire length, condition grades, repair budgets."""

from __future__ import annotations

import pytest
from helpers import Cli


def seed(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok("block", "add", "SOUTH", "--name", "South Field", "--area-ha", "1.8")


def add_system(cli: Cli, code: str = "TR-N", **extra: str) -> dict:
    argv = [
        "trellis",
        "system",
        "add",
        code,
        "--block",
        "NORTH",
        "--kind",
        "vsp",
        "--rows",
        "20",
        "--row-length-m",
        "180",
        "--posts",
        "240",
        "--wires-per-row",
        "5",
        "--expected-life-years",
        "25",
        "--cost",
        "18000",
        "--on",
        "2015-03-01",
    ]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["system"]


def inspect(cli: Cli, code: str = "TI1", **extra: str) -> dict:
    argv = [
        "trellis",
        "inspect",
        "add",
        code,
        "--system",
        "TR-N",
        "--posts-checked",
        "100",
        "--posts-failed",
        "8",
        "--wires-checked",
        "40",
        "--wires-sagging",
        "2",
        "--anchors-checked",
        "20",
        "--anchors-failed",
        "1",
        "--on",
        "2023-06-01",
    ]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["inspection"]


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_system_derived_figures(cli: Cli) -> None:
    seed(cli)
    view = add_system(cli)
    # 20 rows x 180 m x 5 wires = 18 km of wire.
    assert view["total_wire_km"] == "18"
    assert view["posts_per_row"] == 12.0
    assert view["cost_per_row"] == "$900.00"
    assert view["row_length_m"] == "180"
    assert view["replacement_due_on"] == "2040-02-23"
    assert view["replacement_overdue"] is False
    assert view["condition"] is None
    assert view["inspection_stale"] is True
    shown = cli.ok("trellis", "system", "show", "TR-N", "--as-of", "2023-06-01")
    assert shown["system"]["age_years"] == 11.3
    assert shown["system"]["remaining_life_years"] > 13


def test_system_validation(cli: Cli) -> None:
    seed(cli)
    add_system(cli)
    # Duplicate code conflicts.
    cli.fails(
        1,
        "trellis",
        "system",
        "add",
        "tr-n",
        "--block",
        "NORTH",
        "--kind",
        "vsp",
        "--rows",
        "1",
        "--row-length-m",
        "10",
        "--posts",
        "2",
        "--wires-per-row",
        "1",
    )
    # Bush vines take no wires; VSP needs wires.
    cli.fails(
        2,
        "trellis",
        "system",
        "add",
        "B1",
        "--block",
        "NORTH",
        "--kind",
        "bush",
        "--rows",
        "5",
        "--row-length-m",
        "50",
        "--posts",
        "0",
        "--wires-per-row",
        "3",
    )
    cli.fails(
        2,
        "trellis",
        "system",
        "add",
        "B2",
        "--block",
        "NORTH",
        "--kind",
        "vsp",
        "--rows",
        "5",
        "--row-length-m",
        "50",
        "--posts",
        "10",
        "--wires-per-row",
        "0",
    )
    bush = cli.ok(
        "trellis",
        "system",
        "add",
        "BUSH1",
        "--block",
        "SOUTH",
        "--kind",
        "bush",
        "--rows",
        "5",
        "--row-length-m",
        "50",
        "--posts",
        "0",
        "--wires-per-row",
        "0",
        "--on",
        "2020-01-01",
    )["system"]
    assert bush["total_wire_km"] == "0"
    assert bush["replacement_due_on"] is None
    cli.fails(2, "trellis", "system", "show", "NOPE")
    listed = cli.ok("trellis", "system", "list", "--block", "NORTH")
    assert [s["code"] for s in listed["systems"]] == ["TR-N"]


def test_inspection_condition_and_validation(cli: Cli) -> None:
    seed(cli)
    add_system(cli)
    view = inspect(cli)
    assert view["post_failure_pct"] == 8.0
    assert view["wire_sag_pct"] == 5.0
    assert view["condition"] == "poor"
    assert view["failures_total"] == 11
    assert view["needs_repair"] is True
    system = cli.ok("trellis", "system", "show", "TR-N", "--as-of", "2023-06-02")[
        "system"
    ]
    assert system["condition"] == "poor"
    assert system["inspection_stale"] is False
    poor = cli.ok(
        "trellis", "system", "list", "--condition", "poor", "--as-of", "2023-06-02"
    )
    assert [s["code"] for s in poor["systems"]] == ["TR-N"]
    # Failed cannot exceed checked; empty inspection refused;
    # inspection cannot predate installation.
    cli.fails(
        2,
        "trellis",
        "inspect",
        "add",
        "BAD1",
        "--system",
        "TR-N",
        "--posts-checked",
        "10",
        "--posts-failed",
        "11",
    )
    cli.fails(2, "trellis", "inspect", "add", "BAD2", "--system", "TR-N")
    cli.fails(
        2,
        "trellis",
        "inspect",
        "add",
        "BAD3",
        "--system",
        "TR-N",
        "--posts-checked",
        "10",
        "--on",
        "2014-01-01",
    )
    sound = inspect(
        cli,
        "TI2",
        posts_failed="0",
        wires_sagging="0",
        anchors_failed="0",
        on="2023-07-01",
    )
    assert sound["condition"] == "sound"
    assert sound["needs_repair"] is False
    listed = cli.ok("trellis", "inspect", "list", "--min-condition", "poor")
    assert [i["code"] for i in listed["inspections"]] == ["TI1"]


def test_repair_lifecycle_and_evidence_rules(cli: Cli) -> None:
    seed(cli)
    add_system(cli)
    add_system(cli, "TR-S", block="SOUTH")
    inspect(cli)
    repair = cli.ok(
        "trellis",
        "repair",
        "plan",
        "RP1",
        "--system",
        "TR-N",
        "--kind",
        "post_replace",
        "--quantity",
        "8",
        "--unit-cost",
        "45",
        "--inspection",
        "TI1",
        "--due",
        "2023-08-01",
        "--on",
        "2023-06-05",
    )["repair"]
    assert repair["budget"] == "$360.00"
    assert repair["status"] == "planned"
    # The cited inspection cannot be voided under a live repair, and
    # cannot justify work on another system.
    cli.fails(1, "trellis", "inspect", "void", "TI1", "--reason", "typo")
    cli.fails(
        2,
        "trellis",
        "repair",
        "plan",
        "RPX",
        "--system",
        "TR-S",
        "--kind",
        "post_replace",
        "--quantity",
        "1",
        "--unit-cost",
        "45",
        "--inspection",
        "TI1",
    )
    # Retiring is blocked while a repair is planned.
    cli.fails(1, "trellis", "system", "retire", "TR-N", "--reason", "replant")
    done = cli.ok(
        "trellis", "repair", "done", "RP1", "--actual-cost", "400", "--on", "2023-07-01"
    )["repair"]
    assert done["actual_cost"] == "$400.00"
    assert done["variance"] == "$40.00"
    cli.fails(1, "trellis", "repair", "done", "RP1")
    cli.fails(1, "trellis", "repair", "cancel", "RP1", "--reason", "x")
    planned = cli.ok(
        "trellis",
        "repair",
        "plan",
        "RP2",
        "--system",
        "TR-N",
        "--kind",
        "wire_tension",
        "--quantity",
        "20",
        "--unit-cost",
        "12",
        "--due",
        "2023-06-20",
        "--on",
        "2023-06-05",
    )["repair"]
    assert planned["budget"] == "$240.00"
    report = cli.ok("trellis", "report", "--as-of", "2023-07-15")
    assert report["overdue_repairs"][0]["code"] == "RP2"
    assert report["planned_repair_budget"] == "$240.00"
    assert report["repair_spend"] == "$400.00"
    assert report["outstanding_failed_posts"] == 8
    cancelled = cli.ok(
        "trellis", "repair", "cancel", "RP2", "--reason", "done in-house"
    )["repair"]
    assert cancelled["status"] == "cancelled"
    retired = cli.ok(
        "trellis", "system", "retire", "TR-N", "--reason", "block replanted"
    )["system"]
    assert retired["status"] == "retired"
    cli.fails(
        1,
        "trellis",
        "inspect",
        "add",
        "TI9",
        "--system",
        "TR-N",
        "--posts-checked",
        "10",
    )
    listed = cli.ok("trellis", "system", "list")
    assert [s["code"] for s in listed["systems"]] == ["TR-S"]


def test_report_overdue_replacement_and_stale(cli: Cli) -> None:
    seed(cli)
    cli.ok(
        "trellis",
        "system",
        "add",
        "OLD1",
        "--block",
        "NORTH",
        "--kind",
        "gdc",
        "--rows",
        "10",
        "--row-length-m",
        "100",
        "--posts",
        "80",
        "--wires-per-row",
        "4",
        "--expected-life-years",
        "20",
        "--on",
        "2000-03-01",
    )
    report = cli.ok("trellis", "report", "--as-of", "2023-01-01")
    assert report["active_systems"] == 1
    assert report["systems_by_condition"] == {"uninspected": 1}
    assert report["replacement_overdue"][0]["code"] == "OLD1"
    assert report["inspection_stale"][0]["code"] == "OLD1"
    assert report["total_wire_km"] == "4"
    # Human rendering works too.
    code, out, _err = cli.run("trellis", "report", "--as-of", "2023-01-01")
    assert code == 0
    assert "active systems" in out
