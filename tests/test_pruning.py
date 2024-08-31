"""Winter pruning: completion arithmetic, balance bands, gates."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.seed_vineyard()


def add_programme(cli: Cli, code: str = "PR1", **extra: str) -> dict:
    argv = [
        "pruning",
        "programme",
        "add",
        code,
        "--planting",
        "1",
        "--system",
        "cane",
        "--target-buds",
        "24",
        "--target-vines",
        "1000",
        "--season",
        "2024",
        "--budget",
        "9000",
    ]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["programme"]


def add_pass(cli: Cli, code: str = "PP1", **extra: str) -> dict:
    argv = [
        "pruning",
        "pass",
        "add",
        code,
        "--programme",
        "PR1",
        "--kind",
        "final_prune",
        "--vines-done",
        "400",
        "--crew-size",
        "5",
        "--hours",
        "8",
        "--actual-cost",
        "1200",
        "--on",
        "2023-12-10",
    ]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["pass"]


def add_sample(cli: Cli, code: str = "PS1", **extra: str) -> dict:
    argv = [
        "pruning",
        "sample",
        "add",
        code,
        "--programme",
        "PR1",
        "--vines-sampled",
        "20",
        "--pruning-weight-kg-vine",
        "0.50",
        "--buds-retained",
        "27",
        "--cane-count",
        "2",
        "--yield-kg-vine",
        "3",
        "--on",
        "2023-12-12",
    ]
    for flag, value in extra.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return cli.ok(*argv)["sample"]


def test_programme_defaults_and_uniqueness(cli: Cli) -> None:
    seed(cli)
    view = add_programme(cli)
    assert view["status"] == "planned"
    assert view["block_code"] == "NORTH"
    assert view["variety_name"] == "Cabernet Sauvignon"
    assert view["budget"] == "$9,000.00"
    assert view["completion_pct"] == 0.0
    assert view["vines_remaining"] == 1000
    assert view["window_start"] == "2023-09-01"
    assert view["window_end"] == "2024-05-31"
    assert view["latest_sample"] is None
    # One programme per planting per season, whatever the code.
    cli.fails(
        1,
        "pruning",
        "programme",
        "add",
        "PR2",
        "--planting",
        "1",
        "--system",
        "spur",
        "--target-buds",
        "20",
        "--season",
        "2024",
    )
    # The code itself is unique too (case-insensitively).
    cli.fails(
        1,
        "pruning",
        "programme",
        "add",
        "pr1",
        "--planting",
        "2",
        "--system",
        "spur",
        "--target-buds",
        "20",
        "--season",
        "2024",
    )
    # Target vines default to the whole planting (2000 Chardonnay).
    other = cli.ok(
        "pruning",
        "programme",
        "add",
        "PR3",
        "--planting",
        "2",
        "--system",
        "spur",
        "--target-buds",
        "18",
        "--on",
        "2023-11-20",
    )["programme"]
    assert other["target_vines"] == 2000
    # Season defaults to the year of --on.
    assert other["season_year"] == 2023
    listed = cli.ok("pruning", "programme", "list", "--season", "2024")["programmes"]
    assert [p["code"] for p in listed] == ["PR1"]


def test_programme_validation(cli: Cli) -> None:
    seed(cli)
    # Planting 1 holds 4000 vines.
    cli.fails(
        2,
        "pruning",
        "programme",
        "add",
        "PR1",
        "--planting",
        "1",
        "--system",
        "cane",
        "--target-buds",
        "24",
        "--target-vines",
        "4001",
        "--season",
        "2024",
    )
    for buds in ("0", "201"):
        cli.fails(
            2,
            "pruning",
            "programme",
            "add",
            "PR1",
            "--planting",
            "1",
            "--system",
            "cane",
            "--target-buds",
            buds,
            "--season",
            "2024",
        )
    cli.fails(
        2,
        "pruning",
        "programme",
        "add",
        "PR1",
        "--planting",
        "99",
        "--system",
        "cane",
        "--target-buds",
        "24",
        "--season",
        "2024",
    )
    cli.fails(
        2,
        "pruning",
        "programme",
        "add",
        "PR1",
        "--planting",
        "1",
        "--system",
        "cane",
        "--target-buds",
        "24",
        "--season",
        "1800",
    )
    cli.fails(
        2,
        "pruning",
        "programme",
        "add",
        "PR1",
        "--planting",
        "1",
        "--system",
        "cane",
        "--target-buds",
        "24",
        "--season",
        "2024",
        "--budget",
        "-5",
    )
    # A removed planting cannot be pruned.
    cli.ok("planting", "status", "2", "removed", "--on", "2023-10-01")
    cli.fails(
        1,
        "pruning",
        "programme",
        "add",
        "PR2",
        "--planting",
        "2",
        "--system",
        "spur",
        "--target-buds",
        "18",
        "--season",
        "2024",
    )
    cli.fails(2, "pruning", "programme", "show", "NOPE")


def test_pass_arithmetic_and_auto_start(cli: Cli) -> None:
    seed(cli)
    add_programme(cli)
    first = add_pass(cli)
    # 400 vines / (5 crew x 8 h) = 10.0 vines per crew-hour.
    assert first["vines_per_crew_hour"] == 10.0
    assert first["cost_per_vine"] == "$3.00"
    shown = cli.ok("pruning", "programme", "show", "PR1")["programme"]
    # The first recorded pass started the programme by itself.
    assert shown["status"] == "in_progress"
    assert shown["final_prune_vines"] == 400
    assert shown["completion_pct"] == 40.0
    assert shown["vines_remaining"] == 600
    assert shown["spend"] == "$1,200.00"
    assert shown["budget_remaining"] == "$7,800.00"
    assert shown["budget_used_pct"] == 13.3
    assert shown["cost_per_pruned_vine"] == "$3.00"
    assert shown["passes_by_kind"] == {"final_prune": {"passes": 1, "vines_done": 400}}
    second = add_pass(
        cli,
        "PP2",
        vines_done="600",
        crew_size="4",
        hours="7.5",
        actual_cost="1500",
        on="2024-01-15",
    )
    # 600 / (4 x 7.5) = 20.0; $1,500 / 600 = $2.50 a vine.
    assert second["vines_per_crew_hour"] == 20.0
    assert second["cost_per_vine"] == "$2.50"
    shown = cli.ok("pruning", "programme", "show", "PR1")["programme"]
    assert shown["completion_pct"] == 100.0
    assert shown["spend"] == "$2,700.00"
    # $2,700 over the 1000 pruned vines.
    assert shown["cost_per_pruned_vine"] == "$2.70"
    done = cli.ok("pruning", "programme", "status", "PR1", "--status", "complete")[
        "programme"
    ]
    assert done["status"] == "complete"
    # Complete is terminal for passes and status alike.
    cli.fails(
        1,
        "pruning",
        "pass",
        "add",
        "PP3",
        "--programme",
        "PR1",
        "--kind",
        "sucker_removal",
        "--on",
        "2024-02-01",
    )
    cli.fails(
        1,
        "pruning",
        "programme",
        "status",
        "PR1",
        "--status",
        "abandoned",
        "--override-reason",
        "too late",
    )
    live = cli.ok("pruning", "programme", "list")["programmes"]
    assert live == []
    finished = cli.ok("pruning", "programme", "list", "--include-finished")[
        "programmes"
    ]
    assert [p["code"] for p in finished] == ["PR1"]


def test_pass_refusals(cli: Cli) -> None:
    seed(cli)
    add_programme(cli)
    # Outside the dormant window for season 2024 either side.
    for on in ("2023-08-31", "2024-06-01"):
        cli.fails(
            2,
            "pruning",
            "pass",
            "add",
            "PPX",
            "--programme",
            "PR1",
            "--kind",
            "pre_prune",
            "--vines-done",
            "100",
            "--on",
            on,
        )
    # The window edges themselves are inside.
    add_pass(cli, "PP0", kind="pre_prune", vines_done="100", on="2023-09-01")
    # Cutting passes need a vine count.
    cli.fails(
        2,
        "pruning",
        "pass",
        "add",
        "PPX",
        "--programme",
        "PR1",
        "--kind",
        "final_prune",
        "--on",
        "2023-12-01",
    )
    # Wound protection is fine after the pre-prune above...
    add_pass(cli, "PPW", kind="wound_protection", vines_done="0", on="2023-09-02")
    # ...but final-prune vines may not pass the 1000 target.
    add_pass(cli, "PP1", vines_done="700", on="2023-12-10")
    cli.fails(
        1,
        "pruning",
        "pass",
        "add",
        "PP2",
        "--programme",
        "PR1",
        "--kind",
        "final_prune",
        "--vines-done",
        "301",
        "--on",
        "2024-01-10",
    )
    add_pass(cli, "PP2", vines_done="300", on="2024-05-31")
    cli.fails(
        2,
        "pruning",
        "pass",
        "add",
        "PP3",
        "--programme",
        "NOPE",
        "--kind",
        "other",
        "--on",
        "2024-01-10",
    )
    cli.fails(
        1,
        "pruning",
        "pass",
        "add",
        "PP1",
        "--programme",
        "PR1",
        "--kind",
        "other",
        "--on",
        "2024-01-10",
    )


def test_system_rules_and_wound_order(cli: Cli) -> None:
    seed(cli)
    add_programme(cli, "PR1", system="spur", planting="1")
    # Spur vines are not tied down.
    cli.fails(
        1,
        "pruning",
        "pass",
        "add",
        "PP1",
        "--programme",
        "PR1",
        "--kind",
        "tying_down",
        "--vines-done",
        "500",
        "--on",
        "2024-01-20",
    )
    # Wound protection before any cut protects nothing.
    cli.fails(
        1,
        "pruning",
        "pass",
        "add",
        "PP2",
        "--programme",
        "PR1",
        "--kind",
        "wound_protection",
        "--on",
        "2024-01-20",
    )
    # Cane programmes tie down happily.
    add_programme(cli, "PR2", planting="2", system="cane")
    tied = cli.ok(
        "pruning",
        "pass",
        "add",
        "PP3",
        "--programme",
        "PR2",
        "--kind",
        "tying_down",
        "--vines-done",
        "800",
        "--on",
        "2024-02-01",
    )["pass"]
    assert tied["kind"] == "tying_down"
    # Tying down does not count toward final-prune completion.
    shown = cli.ok("pruning", "programme", "show", "PR2")["programme"]
    assert shown["completion_pct"] == 0.0
    assert shown["status"] == "in_progress"


def test_completion_gate_and_abandon(cli: Cli) -> None:
    seed(cli)
    add_programme(cli)
    add_pass(cli, vines_done="400")
    # 400 of 1000 final-pruned: completing is refused with counts.
    error = cli.fails(
        1, "pruning", "programme", "status", "PR1", "--status", "complete"
    )
    assert error["error"] == "illegal_transition"
    assert "400 of 1000" in error["message"]
    # An override is recorded, not silent.
    shown = cli.ok(
        "pruning",
        "programme",
        "status",
        "PR1",
        "--status",
        "complete",
        "--override-reason",
        "remaining rows grubbed up",
    )["programme"]
    assert shown["status"] == "complete"
    assert shown["status_reason"] == "remaining rows grubbed up"
    # Abandoning needs a reason; abandoned is terminal.
    add_programme(cli, "PR2", planting="2", system="spur")
    cli.fails(2, "pruning", "programme", "status", "PR2", "--status", "abandoned")
    cli.fails(1, "pruning", "programme", "status", "PR2", "--status", "planned")
    cli.ok(
        "pruning",
        "programme",
        "status",
        "PR2",
        "--status",
        "abandoned",
        "--override-reason",
        "block leased out",
    )
    cli.fails(
        1,
        "pruning",
        "pass",
        "add",
        "PP9",
        "--programme",
        "PR2",
        "--kind",
        "pre_prune",
        "--vines-done",
        "10",
        "--on",
        "2023-12-01",
    )
    cli.fails(
        1,
        "pruning",
        "sample",
        "add",
        "PS9",
        "--programme",
        "PR2",
        "--vines-sampled",
        "20",
        "--pruning-weight-kg-vine",
        "0.5",
        "--buds-retained",
        "20",
        "--on",
        "2023-12-05",
    )
    cli.fails(1, "pruning", "programme", "status", "PR2", "--status", "in_progress")


def test_sample_balance_arithmetic(cli: Cli) -> None:
    seed(cli)
    add_programme(cli)
    view = add_sample(cli)
    # 27 buds left against a 24-bud target: +12.5%.
    assert view["buds_delta_pct"] == 12.5
    # 27 buds over 500 g of wood.
    assert view["buds_per_gram"] == 0.054
    # Ravaz: 3.0 kg yield / 0.50 kg pruning weight = 6.0.
    assert view["ravaz_index"] == 6.0
    assert view["ravaz_rating"] == "balanced"
    assert view["pruning_weight_rating"] == "balanced"
    assert view["sample_adequacy"] == "adequate"
    assert view["undersized"] is False
    shown = cli.ok("pruning", "programme", "show", "PR1")["programme"]
    assert shown["latest_sample"]["code"] == "PS1"
    # No yield recorded: no Ravaz, and a small sample is flagged.
    small = cli.ok(
        "pruning",
        "sample",
        "add",
        "PS2",
        "--programme",
        "PR1",
        "--vines-sampled",
        "9",
        "--pruning-weight-kg-vine",
        "0.5",
        "--buds-retained",
        "24",
        "--on",
        "2023-12-20",
    )["sample"]
    assert small["ravaz_index"] is None
    assert small["ravaz_rating"] is None
    assert small["buds_delta_pct"] == 0.0
    assert small["undersized"] is True
    assert small["sample_adequacy"] == "undersized"
    # Exactly ten vines is adequate.
    ten = add_sample(cli, "PS3", vines_sampled="10", on="2023-12-21")
    assert ten["undersized"] is False


def test_balance_band_edges(cli: Cli) -> None:
    seed(cli)
    add_programme(cli)
    cases = [
        # (weight, yield, ravaz, ravaz rating, weight rating)
        ("0.29", "1.45", 5.0, "balanced", "weak"),
        ("0.30", "1.20", 4.0, "balanced", "balanced"),
        ("0.50", "1.95", 3.9, "over_vigorous", "balanced"),
        ("0.50", "5.00", 10.0, "balanced", "balanced"),
        ("0.50", "5.05", 10.1, "over_cropped", "balanced"),
        ("0.80", "4.00", 5.0, "balanced", "balanced"),
        ("0.81", "4.05", 5.0, "balanced", "vigorous"),
    ]
    for index, (weight, yield_kg, ravaz, rating, weight_rating) in enumerate(cases):
        view = add_sample(
            cli,
            f"PS{index}",
            pruning_weight_kg_vine=weight,
            yield_kg_vine=yield_kg,
            on=f"2023-12-{10 + index:02d}",
        )
        assert view["ravaz_index"] == ravaz, (weight, yield_kg)
        assert view["ravaz_rating"] == rating, (weight, yield_kg)
        assert view["pruning_weight_rating"] == weight_rating, weight
    # Out-of-range measurements are unusable input.
    cli.fails(
        2,
        "pruning",
        "sample",
        "add",
        "PSX",
        "--programme",
        "PR1",
        "--vines-sampled",
        "20",
        "--pruning-weight-kg-vine",
        "0.09",
        "--buds-retained",
        "24",
    )
    cli.fails(
        2,
        "pruning",
        "sample",
        "add",
        "PSX",
        "--programme",
        "PR1",
        "--vines-sampled",
        "20",
        "--pruning-weight-kg-vine",
        "0.5",
        "--buds-retained",
        "0.5",
    )
    cli.fails(
        1,
        "pruning",
        "sample",
        "add",
        "PS0",
        "--programme",
        "PR1",
        "--vines-sampled",
        "20",
        "--pruning-weight-kg-vine",
        "0.5",
        "--buds-retained",
        "24",
    )


def test_void_flows(cli: Cli) -> None:
    seed(cli)
    add_programme(cli)
    add_pass(cli, vines_done="400")
    add_sample(cli)
    cli.ok("pruning", "pass", "void", "PP1", "--reason", "wrong block")
    shown = cli.ok("pruning", "programme", "show", "PR1")["programme"]
    # The voided pass leaves completion and spend; status stays.
    assert shown["completion_pct"] == 0.0
    assert shown["spend"] == "$0.00"
    assert shown["status"] == "in_progress"
    assert shown["passes_by_kind"] == {}
    cli.fails(1, "pruning", "pass", "void", "PP1", "--reason", "again")
    passes = cli.ok("pruning", "pass", "list", "--programme", "PR1")["passes"]
    assert passes == []
    with_void = cli.ok(
        "pruning", "pass", "list", "--programme", "PR1", "--include-void"
    )["passes"]
    assert with_void[0]["status"] == "void"
    assert with_void[0]["void_reason"] == "wrong block"
    cli.ok("pruning", "sample", "void", "PS1", "--reason", "scale uncalibrated")
    shown = cli.ok("pruning", "programme", "show", "PR1")["programme"]
    assert shown["latest_sample"] is None
    cli.fails(1, "pruning", "sample", "void", "PS1", "--reason", "again")
    samples = cli.ok(
        "pruning", "sample", "list", "--programme", "PR1", "--include-void"
    )["samples"]
    assert samples[0]["status"] == "void"
    cli.fails(2, "pruning", "pass", "void", "NOPE", "--reason", "x")
    cli.fails(2, "pruning", "sample", "void", "NOPE", "--reason", "x")


def test_report_behind_and_totals(cli: Cli) -> None:
    seed(cli)
    add_programme(cli)
    add_pass(cli, vines_done="400")
    add_sample(cli)
    add_programme(cli, "PR2", planting="2", system="spur", target_vines="500")
    cli.ok(
        "pruning",
        "pass",
        "add",
        "PP9",
        "--programme",
        "PR2",
        "--kind",
        "final_prune",
        "--vines-done",
        "250",
        "--actual-cost",
        "500",
        "--on",
        "2024-01-05",
    )
    # Before 1 February nobody is behind yet.
    early = cli.ok("pruning", "report", "--season", "2024", "--as-of", "2024-01-15")
    assert early["behind"] == []
    report = cli.ok("pruning", "report", "--season", "2024", "--as-of", "2024-02-15")
    assert report["programmes"] == 2
    assert report["programmes_by_status"] == {"in_progress": 2}
    assert report["target_vines"] == 1500
    assert report["final_prune_vines"] == 650
    # 650 / 1500 = 43.3%.
    assert report["completion_pct"] == 43.3
    assert report["vines_remaining"] == 850
    assert report["spend"] == "$1,700.00"
    # $1,700 over 650 pruned vines.
    assert report["cost_per_pruned_vine"] == "$2.61"
    assert report["ravaz_ratings"] == {"balanced": 1}
    assert report["pruning_weight_ratings"] == {"balanced": 1}
    # PR1 is 40% done after 1 February: behind. PR2 at exactly
    # 50% is not.
    assert [p["code"] for p in report["behind"]] == ["PR1"]
    assert [p["code"] for p in report["programmes_without_sample"]] == ["PR2"]
    other = cli.ok("pruning", "report", "--season", "2023", "--as-of", "2024-02-15")
    assert other["programmes"] == 0
    assert other["completion_pct"] is None
