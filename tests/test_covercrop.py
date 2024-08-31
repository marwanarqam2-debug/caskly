"""Cover crops: area ceiling, nitrogen credit, evidence gates."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.seed_vineyard()


def add_stand(cli: Cli, code: str = "CC1", **extra: str) -> dict:
    argv = [
        "covercrop",
        "stand",
        "add",
        code,
        "--block",
        "NORTH",
        "--species-mix",
        "crimson clover + ryecorn",
        "--purpose",
        "nitrogen",
        "--area-ha",
        "1.5",
        "--seed-rate-kg-ha",
        "40",
        "--seed-cost",
        "450",
        "--on",
        "2023-03-01",
    ]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["stand"]


def assess(cli: Cli, code: str = "CA1", **extra: str) -> dict:
    argv = [
        "covercrop",
        "assess",
        "add",
        code,
        "--stand",
        "CC1",
        "--ground-cover-pct",
        "85",
        "--biomass-t-ha",
        "4",
        "--legume-pct",
        "60",
        "--weed-pct",
        "10",
        "--on",
        "2023-06-01",
    ]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["assessment"]


def test_stand_derived_seed_and_area_ceiling(cli: Cli) -> None:
    seed(cli)
    view = add_stand(cli)
    # 40 kg/ha over 1.5 ha is 60 kg; $450 over 1.5 ha is $300/ha.
    assert view["total_seed_kg"] == "60"
    assert view["seed_cost_per_ha"] == "$300.00"
    assert view["status"] == "sown"
    assert view["latest_assessment"] is None
    # NORTH is 2.5 ha: a second 1.5 ha live stand would double-book.
    cli.fails(
        1,
        "covercrop",
        "stand",
        "add",
        "CC2",
        "--block",
        "NORTH",
        "--species-mix",
        "oats",
        "--purpose",
        "erosion_control",
        "--area-ha",
        "1.5",
        "--seed-rate-kg-ha",
        "80",
    )
    # One stand bigger than the whole block is unusable input.
    cli.fails(
        2,
        "covercrop",
        "stand",
        "add",
        "CC3",
        "--block",
        "NORTH",
        "--species-mix",
        "oats",
        "--purpose",
        "erosion_control",
        "--area-ha",
        "3",
        "--seed-rate-kg-ha",
        "80",
    )
    # Duplicates conflict, case-insensitively.
    cli.fails(
        1,
        "covercrop",
        "stand",
        "add",
        "cc1",
        "--block",
        "NORTH",
        "--species-mix",
        "oats",
        "--purpose",
        "pollinator",
        "--area-ha",
        "0.5",
        "--seed-rate-kg-ha",
        "20",
    )
    smaller = add_stand(cli, "CC2", area_ha="1", purpose="pollinator")
    assert smaller["area_ha"] == "1"


def test_nitrogen_credit_and_establishment_gate(cli: Cli) -> None:
    seed(cli)
    add_stand(cli)
    # No assessment yet: establishment is refused.
    cli.fails(1, "covercrop", "stand", "status", "CC1", "--status", "established")
    view = assess(cli)
    # 4 t/ha dry matter, 60% legume: 2400 kg legume at 3.5% N is
    # 84 kg N, half available = 42 kg/ha; over 1.5 ha = 63 kg.
    assert view["nitrogen_credit_kg_ha"] == 42
    assert view["nitrogen_credit_kg"] == 63
    assert view["total_biomass_t"] == "6"
    assert view["cover_rating"] == "dense"
    shown = cli.ok("covercrop", "stand", "status", "CC1", "--status", "established")[
        "stand"
    ]
    assert shown["status"] == "established"
    # Shares of one biomass cannot sum past 100.
    cli.fails(
        2,
        "covercrop",
        "assess",
        "add",
        "CA2",
        "--stand",
        "CC1",
        "--ground-cover-pct",
        "70",
        "--biomass-t-ha",
        "3",
        "--legume-pct",
        "80",
        "--weed-pct",
        "30",
    )
    # A thin later sample drops the rating and the credit.
    thin = assess(
        cli,
        "CA3",
        ground_cover_pct="30",
        biomass_t_ha="1",
        legume_pct="20",
        weed_pct="45",
        on="2023-07-01",
    )
    assert thin["cover_rating"] == "thin"
    # 1000 kg x 20% x 3.5% x 50% = 3.5 -> 4 kg/ha rounded.
    assert thin["nitrogen_credit_kg_ha"] == 4


def test_termination_and_failure_rules(cli: Cli) -> None:
    seed(cli)
    add_stand(cli)
    # Termination needs a method, then an assessment or an override.
    cli.fails(2, "covercrop", "stand", "status", "CC1", "--status", "terminated")
    cli.fails(
        1,
        "covercrop",
        "stand",
        "status",
        "CC1",
        "--status",
        "terminated",
        "--method",
        "incorporation",
    )
    # Failure needs a recorded reason.
    cli.fails(2, "covercrop", "stand", "status", "CC1", "--status", "failed")
    failed = cli.ok(
        "covercrop",
        "stand",
        "status",
        "CC1",
        "--status",
        "failed",
        "--override-reason",
        "drought, never germinated",
    )["stand"]
    assert failed["status"] == "failed"
    # A failed stand cannot be assessed, only reseeded.
    cli.fails(
        1,
        "covercrop",
        "assess",
        "add",
        "CA9",
        "--stand",
        "CC1",
        "--ground-cover-pct",
        "10",
        "--biomass-t-ha",
        "0.2",
        "--legume-pct",
        "0",
    )
    cli.fails(
        1,
        "covercrop",
        "op",
        "plan",
        "CO9",
        "--stand",
        "CC1",
        "--kind",
        "mow",
    )
    cli.ok(
        "covercrop",
        "op",
        "plan",
        "CO1",
        "--stand",
        "CC1",
        "--kind",
        "reseed",
        "--budget",
        "200",
        "--on",
        "2023-09-01",
    )
    done = cli.ok(
        "covercrop",
        "op",
        "done",
        "CO1",
        "--actual-cost",
        "180",
        "--on",
        "2023-09-05",
    )["operation"]
    assert done["variance"] == "-$20.00"
    shown = cli.ok("covercrop", "stand", "show", "CC1")["stand"]
    assert shown["status"] == "sown"
    assert shown["sown_on"] == "2023-09-05"


def test_operations_move_the_stand(cli: Cli) -> None:
    seed(cli)
    add_stand(cli)
    assess(cli)
    cli.ok(
        "covercrop",
        "op",
        "plan",
        "CO1",
        "--stand",
        "CC1",
        "--kind",
        "mow",
        "--budget",
        "120",
        "--due",
        "2023-06-10",
        "--on",
        "2023-06-02",
    )
    cli.ok("covercrop", "op", "done", "CO1", "--on", "2023-06-08")
    shown = cli.ok("covercrop", "stand", "show", "CC1")["stand"]
    assert shown["status"] == "mown"
    assert shown["operations_done"] == 1
    # Incorporation terminates the stand with method and date.
    cli.ok(
        "covercrop",
        "op",
        "plan",
        "CO2",
        "--stand",
        "CC1",
        "--kind",
        "incorporate",
        "--on",
        "2023-08-01",
    )
    cli.ok("covercrop", "op", "done", "CO2", "--on", "2023-08-03")
    shown = cli.ok("covercrop", "stand", "show", "CC1")["stand"]
    assert shown["status"] == "terminated"
    assert shown["termination_method"] == "incorporation"
    assert shown["terminated_on"] == "2023-08-03"
    # Terminated is terminal.
    cli.fails(1, "covercrop", "stand", "status", "CC1", "--status", "sown")
    cli.fails(1, "covercrop", "op", "plan", "CO3", "--stand", "CC1", "--kind", "mow")
    listed = cli.ok("covercrop", "op", "list", "--stand", "CC1")["operations"]
    assert len(listed) == 2
    # Cancelling a planned operation needs a reason.
    add_stand(cli, "CC9", area_ha="1")
    cli.ok(
        "covercrop",
        "op",
        "plan",
        "CO4",
        "--stand",
        "CC9",
        "--kind",
        "mow",
        "--on",
        "2023-08-05",
    )
    cancelled = cli.ok(
        "covercrop", "op", "cancel", "CO4", "--reason", "contractor booked out"
    )["operation"]
    assert cancelled["status"] == "cancelled"


def test_report_flags_poor_weedy_and_overdue(cli: Cli) -> None:
    seed(cli)
    add_stand(cli)
    add_stand(cli, "CC2", area_ha="1", purpose="weed_suppression")
    assess(cli)
    assess(
        cli,
        "CA2",
        stand="CC2",
        ground_cover_pct="30",
        biomass_t_ha="1.2",
        legume_pct="0",
        weed_pct="55",
    )
    cli.ok(
        "covercrop",
        "op",
        "plan",
        "CO1",
        "--stand",
        "CC1",
        "--kind",
        "mow",
        "--budget",
        "100",
        "--due",
        "2023-06-10",
        "--on",
        "2023-06-01",
    )
    report = cli.ok("covercrop", "report", "--as-of", "2023-06-20")
    assert report["live_stands"] == 2
    assert report["live_area_ha"] == "2.5"
    assert report["area_ha_by_purpose"]["nitrogen"] == "1.5"
    assert report["total_nitrogen_credit_kg"] == 63
    assert report["average_ground_cover_pct"] == 57.5
    assert [s["code"] for s in report["poor_cover_stands"]] == ["CC2"]
    assert [s["code"] for s in report["weedy_stands"]] == ["CC2"]
    assert [o["code"] for o in report["overdue_operations"]] == ["CO1"]
    assert report["seed_spend"] == "$900.00"
    # Voiding the good assessment removes its credit from the report.
    cli.ok("covercrop", "assess", "void", "CA1", "--reason", "wrong block walked")
    report = cli.ok("covercrop", "report", "--as-of", "2023-06-20")
    assert report["total_nitrogen_credit_kg"] == 0
    assert [s["code"] for s in report["unassessed_stands"]] == ["CC1"]
    cli.fails(1, "covercrop", "assess", "void", "CA1", "--reason", "again")
    listed = cli.ok("covercrop", "assess", "list", "--include-void")["assessments"]
    assert len(listed) == 2
    stands = cli.ok("covercrop", "stand", "list", "--purpose", "nitrogen")
    assert [s["code"] for s in stands["stands"]] == ["CC1"]
