"""Research trials: design gates, measurements, analysis."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "trial",
        "add",
        "COVER26",
        "--name",
        "Cover crop 2026",
        "--question",
        "Does clover cover lift yield without delaying ripening?",
        "--location",
        "North Slope rows 1-12",
        "--primary-metric",
        "yield_kg_per_vine",
        "--min-replicates",
        "3",
        "--starts-on",
        "2026-03-01",
    )
    cli.ok(
        "trial",
        "treatment-add",
        "--trial",
        "COVER26",
        "BARE",
        "--name",
        "Bare earth",
        "--control",
    )
    cli.ok(
        "trial",
        "treatment-add",
        "--trial",
        "COVER26",
        "CLOVER",
        "--name",
        "Clover cover",
    )
    for i in (1, 2, 3):
        cli.ok(
            "trial",
            "plot-add",
            "--trial",
            "COVER26",
            "--treatment",
            "BARE",
            f"B{i}",
            "--vines",
            "20",
        )
        cli.ok(
            "trial",
            "plot-add",
            "--trial",
            "COVER26",
            "--treatment",
            "CLOVER",
            f"C{i}",
            "--vines",
            "20",
        )


def measure(
    cli: Cli, plot: str, metric: str, value: str, on: str = "2026-09-15"
) -> dict:
    return cli.ok(
        "trial",
        "measure",
        "--trial",
        "COVER26",
        "--plot",
        plot,
        "--metric",
        metric,
        "--value",
        value,
        "--on",
        on,
    )


def test_design_gates(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "trial",
        "add",
        "T1",
        "--name",
        "Leaf removal",
        "--question",
        "Earlier leaf removal, cleaner fruit?",
        "--primary-metric",
        "disease_incidence_pct",
        "--min-replicates",
        "2",
        "--starts-on",
        "2026-04-01",
    )
    # One treatment is not a comparison.
    cli.ok(
        "trial",
        "treatment-add",
        "--trial",
        "T1",
        "CTRL",
        "--name",
        "Control",
        "--control",
    )
    cli.fails(1, "trial", "start", "T1")
    # Exactly one control.
    cli.fails(
        1,
        "trial",
        "treatment-add",
        "--trial",
        "T1",
        "CTRL2",
        "--name",
        "Second control",
        "--control",
    )
    cli.ok(
        "trial",
        "treatment-add",
        "--trial",
        "T1",
        "EARLY",
        "--name",
        "Early leaf removal",
    )
    # Replicates short of the minimum block the start.
    cli.ok("trial", "plot-add", "--trial", "T1", "--treatment", "CTRL", "P1")
    cli.ok("trial", "plot-add", "--trial", "T1", "--treatment", "EARLY", "P2")
    cli.fails(1, "trial", "start", "T1")
    cli.ok("trial", "plot-add", "--trial", "T1", "--treatment", "CTRL", "P3")
    cli.ok("trial", "plot-add", "--trial", "T1", "--treatment", "EARLY", "P4")
    started = cli.ok("trial", "start", "T1")["trial"]
    assert started["status"] == "running"
    # Design is frozen once running.
    cli.fails(
        1, "trial", "treatment-add", "--trial", "T1", "LATE", "--name", "Late idea"
    )
    cli.fails(1, "trial", "plot-add", "--trial", "T1", "--treatment", "EARLY", "P5")
    # A trial with one replicate per treatment proves nothing.
    cli.fails(
        2,
        "trial",
        "add",
        "T2",
        "--name",
        "Thin design",
        "--question",
        "?",
        "--min-replicates",
        "1",
    )


def test_measurement_rules(cli: Cli) -> None:
    seed(cli)
    # No measurements before the trial starts running.
    cli.fails(
        1,
        "trial",
        "measure",
        "--trial",
        "COVER26",
        "--plot",
        "B1",
        "--metric",
        "brix",
        "--value",
        "22.5",
        "--on",
        "2026-09-15",
    )
    cli.ok("trial", "start", "COVER26")
    # Out-of-range and pre-start measurements are refused.
    cli.fails(
        2,
        "trial",
        "measure",
        "--trial",
        "COVER26",
        "--plot",
        "B1",
        "--metric",
        "brix",
        "--value",
        "55",
        "--on",
        "2026-09-15",
    )
    cli.fails(
        2,
        "trial",
        "measure",
        "--trial",
        "COVER26",
        "--plot",
        "B1",
        "--metric",
        "brix",
        "--value",
        "22.5",
        "--on",
        "2026-02-01",
    )
    cli.fails(
        2,
        "trial",
        "measure",
        "--trial",
        "COVER26",
        "--plot",
        "ZZ",
        "--metric",
        "brix",
        "--value",
        "22.5",
        "--on",
        "2026-09-15",
    )
    got = measure(cli, "B1", "brix", "22.5")
    assert got["measurement"]["value"] == "22.5"
    assert got["measurement"]["unit"] == "Bx"


def test_analysis_and_completion(cli: Cli) -> None:
    seed(cli)
    cli.ok("trial", "start", "COVER26")
    cli.ok(
        "trial",
        "cost",
        "--trial",
        "COVER26",
        "--item",
        "Clover seed",
        "--amount",
        "420",
        "--on",
        "2026-03-05",
    )
    for plot, value in (("B1", "2.0"), ("B2", "2.2"), ("B3", "2.1")):
        measure(cli, plot, "yield_kg_per_vine", value)
    for plot, value in (("C1", "2.6"), ("C2", "2.4")):
        measure(cli, plot, "yield_kg_per_vine", value)
    # Completion needs every treatment measured on the primary metric.
    cli.fails(
        1,
        "trial",
        "complete",
        "COVER26",
        "--conclusion",
        "Clover wins",
        "--on",
        "2026-10-01",
    )
    measure(cli, "C3", "yield_kg_per_vine", "2.5")
    for plot in ("B1", "B2", "B3"):
        measure(cli, plot, "brix", "23.0")
    for plot in ("C1", "C2", "C3"):
        measure(cli, plot, "brix", "22.8")
    result = cli.ok("trial", "analysis", "COVER26")
    yields = result["metrics"]["yield_kg_per_vine"]["treatments"]
    assert yields["BARE"]["mean"] == "2.1"
    assert yields["CLOVER"]["mean"] == "2.5"
    assert yields["CLOVER"]["delta_vs_control"] == "0.4"
    assert yields["CLOVER"]["delta_percent_vs_control"] == 19.0
    assert yields["CLOVER"]["spread"] == "0.2"
    brix = result["metrics"]["brix"]["treatments"]
    assert brix["CLOVER"]["delta_vs_control"] == "-0.2"
    done = cli.ok(
        "trial",
        "complete",
        "COVER26",
        "--conclusion",
        "Clover lifts yield 19% at equal ripeness; roll out",
        "--on",
        "2026-10-01",
    )["trial"]
    assert done["status"] == "completed"
    assert done["cost_total"] == "$420.00"
    # The cost book closes with the trial.
    cli.fails(
        1,
        "trial",
        "cost",
        "--trial",
        "COVER26",
        "--item",
        "Late",
        "--amount",
        "10",
        "--on",
        "2026-10-02",
    )
    shown = cli.ok("trial", "show", "COVER26")
    assert len(shown["plots"]) == 6
    assert shown["costs"][0]["item"] == "Clover seed"


def test_abandon_and_report(cli: Cli) -> None:
    seed(cli)
    cli.ok("trial", "start", "COVER26")
    measure(cli, "B1", "yield_kg_per_vine", "2.0")
    abandoned = cli.ok(
        "trial",
        "abandon",
        "COVER26",
        "--reason",
        "Hail stripped the trial rows in June",
        "--on",
        "2026-06-20",
    )["trial"]
    assert abandoned["status"] == "abandoned"
    assert "Hail" in abandoned["conclusion"]
    cli.fails(
        1, "trial", "abandon", "COVER26", "--reason", "Again", "--on", "2026-06-21"
    )
    report = cli.ok("trial", "report")
    assert report["trials"] == 1
    assert report["abandoned"] == 1
    assert report["plots"] == 6
    assert report["measurements"] == 1
    listing = cli.ok("trial", "list", "--status", "abandoned")
    assert listing["count"] == 1
