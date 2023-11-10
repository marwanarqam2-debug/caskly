"""Wildlife: transect incidence, deterrent cover, permit-gated actions."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok("block", "add", "SOUTH", "--name", "South Field", "--area-ha", "1.8")


def observe(
    cli: Cli,
    code: str = "OBS1",
    block: str = "NORTH",
    species: str = "starling",
    count: str = "300",
    sampled: str = "200",
    damaged: str = "14",
    on: str = "2026-09-01",
    **extra: str,
) -> dict:
    argv = [
        "wildlife",
        "observe",
        "add",
        code,
        "--block",
        block,
        "--species",
        species,
        "--count",
        count,
        "--sampled",
        sampled,
        "--damaged",
        damaged,
        "--on",
        on,
    ]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["observation"]


def test_observation_incidence_severity_and_loss(cli: Cli) -> None:
    seed(cli)
    view = observe(cli, expected_yield_kg="8000", grape_price_per_kg="1.20")
    assert view["incidence_pct"] == 7.0
    assert view["severity"] == "high"
    assert view["estimated_loss_kg"] == "560"
    assert view["estimated_loss_value"] == "$672.00"
    assert view["covered"] is False
    calm = observe(cli, "OBS2", count="0", damaged="0", on="2026-09-02")
    assert calm["severity"] == "none"
    assert calm["estimated_loss_kg"] is None
    low = observe(cli, "OBS3", count="5", damaged="2", on="2026-09-03")
    assert low["severity"] == "low"
    severe = observe(cli, "OBS4", damaged="30", on="2026-09-04")
    assert severe["severity"] == "severe"
    highs = cli.ok("wildlife", "observe", "list", "--min-severity", "high")
    assert [o["code"] for o in highs["observations"]] == ["OBS4", "OBS1"]


def test_observation_validation(cli: Cli) -> None:
    seed(cli)
    # Damaged cannot exceed sampled.
    cli.fails(
        2,
        "wildlife",
        "observe",
        "add",
        "BAD1",
        "--block",
        "NORTH",
        "--species",
        "deer",
        "--count",
        "3",
        "--sampled",
        "50",
        "--damaged",
        "51",
        "--on",
        "2026-09-01",
    )
    # Damage with no animals seen needs an explanation.
    cli.fails(
        2,
        "wildlife",
        "observe",
        "add",
        "BAD2",
        "--block",
        "NORTH",
        "--species",
        "deer",
        "--count",
        "0",
        "--sampled",
        "50",
        "--damaged",
        "4",
        "--on",
        "2026-09-01",
    )
    night = observe(
        cli,
        "OBS9",
        species="deer",
        count="0",
        sampled="50",
        damaged="4",
        notes="night feeding, fresh tracks",
    )
    assert night["severity"] == "high"
    cli.fails(
        2,
        "wildlife",
        "observe",
        "add",
        "BAD3",
        "--block",
        "NOPE",
        "--species",
        "deer",
        "--count",
        "1",
        "--sampled",
        "10",
        "--damaged",
        "0",
        "--on",
        "2026-09-01",
    )
    voided = cli.ok("wildlife", "observe", "void", "OBS9", "--reason", "wrong block")[
        "observation"
    ]
    assert voided["status"] == "void"
    cli.fails(1, "wildlife", "observe", "void", "OBS9", "--reason", "again")
    assert cli.ok("wildlife", "observe", "list")["observations"] == []
    assert (
        len(cli.ok("wildlife", "observe", "list", "--include-void")["observations"])
        == 1
    )


def test_deterrent_deployment_overlap_and_service(cli: Cli) -> None:
    seed(cli)
    view = cli.ok(
        "wildlife",
        "deterrent",
        "add",
        "CANNON1",
        "--kind",
        "gas_cannon",
        "--cost",
        "450",
        "--service-interval-days",
        "30",
        "--on",
        "2026-08-01",
    )["deterrent"]
    assert view["service_due_on"] == "2026-08-31"
    assert view["cost"] == "$450.00"
    deployed = cli.ok(
        "wildlife",
        "deploy",
        "CANNON1",
        "--block",
        "NORTH",
        "--on",
        "2026-08-15",
    )["deterrent"]
    assert deployed["deployed_on_block"] == "NORTH"
    # Same unit cannot cover two blocks at once.
    overlap = cli.fails(
        1,
        "wildlife",
        "deploy",
        "CANNON1",
        "--block",
        "SOUTH",
        "--on",
        "2026-08-20",
    )
    assert overlap["error"] == "conflict"
    # Retiring while deployed is refused.
    cli.fails(1, "wildlife", "deterrent", "retire", "CANNON1", "--reason", "broken")
    # Cover is visible on observations inside the deployment window.
    covered = observe(cli, damaged="4", on="2026-09-01")
    assert covered["covered"] is True
    assert covered["deterrent_cover"][0]["code"] == "CANNON1"
    before = observe(cli, "OBS0", damaged="20", on="2026-08-01")
    assert before["covered"] is False
    ended = cli.ok("wildlife", "undeploy", "CANNON1", "--on", "2026-09-10")
    assert ended["deterrent"]["deployed_on_block"] is None
    cli.fails(1, "wildlife", "undeploy", "CANNON1", "--on", "2026-09-11")
    # Now it can move south, and service resets the due date.
    cli.ok("wildlife", "deploy", "CANNON1", "--block", "SOUTH", "--on", "2026-09-12")
    serviced = cli.ok(
        "wildlife", "deterrent", "service", "CANNON1", "--on", "2026-09-12"
    )["deterrent"]
    assert serviced["service_due_on"] == "2026-10-12"
    overdue = cli.ok(
        "wildlife", "deterrent", "show", "CANNON1", "--as-of", "2026-11-01"
    )["deterrent"]
    assert overdue["service_overdue"] is True


def test_lethal_actions_need_permit(cli: Cli) -> None:
    seed(cli)
    refused = cli.fails(
        2,
        "wildlife",
        "action",
        "add",
        "ACT1",
        "--block",
        "NORTH",
        "--kind",
        "trapping",
        "--species",
        "rabbit",
        "--removed",
        "12",
        "--on",
        "2026-09-05",
    )
    assert "permit" in refused["message"]
    action = cli.ok(
        "wildlife",
        "action",
        "add",
        "ACT1",
        "--block",
        "NORTH",
        "--kind",
        "trapping",
        "--species",
        "rabbit",
        "--permit-ref",
        "PERMIT-2026-118",
        "--removed",
        "12",
        "--cost",
        "180",
        "--on",
        "2026-09-05",
    )["action"]
    assert action["animals_removed"] == 12
    assert action["cost"] == "$180.00"
    fence = cli.ok(
        "wildlife",
        "action",
        "add",
        "ACT2",
        "--block",
        "NORTH",
        "--kind",
        "fence_repair",
        "--on",
        "2026-09-06",
    )["action"]
    assert fence["permit_ref"] == ""
    cli.fails(
        2,
        "wildlife",
        "action",
        "add",
        "ACT3",
        "--block",
        "NORTH",
        "--kind",
        "fence_repair",
        "--removed",
        "3",
        "--on",
        "2026-09-06",
    )
    listed = cli.ok("wildlife", "action", "list", "--kind", "trapping")
    assert [a["code"] for a in listed["actions"]] == ["ACT1"]


def test_report_alerts_cover_and_unprotected(cli: Cli) -> None:
    seed(cli)
    cli.ok(
        "wildlife",
        "deterrent",
        "add",
        "CANNON1",
        "--kind",
        "gas_cannon",
        "--service-interval-days",
        "30",
        "--on",
        "2026-08-01",
    )
    cli.ok("wildlife", "deploy", "CANNON1", "--block", "NORTH", "--on", "2026-08-15")
    observe(
        cli, "OBS1", damaged="20", on="2026-08-01", expected_yield_kg="8000"
    )  # uncovered, 10%
    observe(
        cli, "OBS2", damaged="4", on="2026-09-01", expected_yield_kg="8000"
    )  # covered, 2%
    observe(
        cli,
        "OBS3",
        block="SOUTH",
        species="deer",
        count="6",
        sampled="100",
        damaged="8",
        on="2026-09-02",
    )  # 8%, no cover
    report = cli.ok("wildlife", "report", "--as-of", "2026-09-15")
    assert report["observations"] == 3
    assert [a["code"] for a in report["alerts"]] == ["OBS3", "OBS1"]
    species = {s["species"]: s for s in report["species"]}
    starling = species["starling"]
    assert starling["covered_average_incidence_pct"] == 2.0
    assert starling["uncovered_average_incidence_pct"] == 10.0
    assert starling["estimated_loss_kg"] == 960.0
    unprotected = report["unprotected_high_damage_blocks"]
    assert [b["block"] for b in unprotected] == ["SOUTH"]
    assert report["deterrents_deployed"] == 1
    overdue = report["deterrents_overdue_for_service"]
    assert [d["code"] for d in overdue] == ["CANNON1"]
