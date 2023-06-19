"""Distillery: charges, cuts, proofing arithmetic, bottling minima."""

from __future__ import annotations

from helpers import Cli


def _seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "distillery",
        "still-add",
        "POT1",
        "--name",
        "Old copper pot",
        "--kind",
        "pot",
        "--capacity-l",
        "500",
    )
    cli.ok(
        "distillery",
        "marc-add",
        "MARC25",
        "--source",
        "pomace",
        "--variety",
        "Nebbiolo",
        "--vintage-year",
        "2025",
        "--kg",
        "2000",
        "--on",
        "2025-10-20",
    )


def _completed_run(cli: Cli) -> None:
    cli.ok(
        "distillery",
        "run-start",
        "RUN1",
        "--still",
        "POT1",
        "--marc",
        "MARC25",
        "--charge-kg",
        "1000",
        "--on",
        "2025-11-02",
    )
    cli.ok(
        "distillery",
        "run-complete",
        "RUN1",
        "--heads-l",
        "6",
        "--hearts-l",
        "100",
        "--tails-l",
        "18",
        "--hearts-abv",
        "65",
        "--on",
        "2025-11-03",
    )


def test_charge_draws_down_marc_and_spends_it(cli: Cli) -> None:
    _seed(cli)
    run = cli.ok(
        "distillery",
        "run-start",
        "RUN1",
        "--still",
        "POT1",
        "--marc",
        "MARC25",
        "--charge-kg",
        "1200",
        "--on",
        "2025-11-02",
    )["run"]
    assert run["status"] == "running"
    marc = cli.ok("distillery", "marc-list")["marc_lots"][0]
    assert marc["kg_remaining"] == "800"
    assert marc["status"] == "stored"
    # A second run on the same still is refused while one runs.
    err = cli.fails(
        1,
        "distillery",
        "run-start",
        "RUN2",
        "--still",
        "POT1",
        "--marc",
        "MARC25",
        "--charge-kg",
        "100",
    )
    assert err["error"] == "illegal_transition"
    # Overcharging the lot is an insufficient-quantity answer.
    cli.ok(
        "distillery",
        "still-add",
        "COL1",
        "--name",
        "Column",
        "--kind",
        "column",
        "--capacity-l",
        "1000",
    )
    err = cli.fails(
        1,
        "distillery",
        "run-start",
        "RUN2",
        "--still",
        "COL1",
        "--marc",
        "MARC25",
        "--charge-kg",
        "900",
    )
    assert err["error"] == "insufficient_quantity"
    cli.ok(
        "distillery",
        "run-start",
        "RUN2",
        "--still",
        "COL1",
        "--marc",
        "MARC25",
        "--charge-kg",
        "800",
    )
    marc = cli.ok("distillery", "marc-list")["marc_lots"][0]
    assert marc["kg_remaining"] == "0"
    assert marc["status"] == "spent"


def test_abort_returns_charge(cli: Cli) -> None:
    _seed(cli)
    cli.ok(
        "distillery",
        "run-start",
        "RUN1",
        "--still",
        "POT1",
        "--marc",
        "MARC25",
        "--charge-kg",
        "2000",
    )
    assert cli.ok("distillery", "marc-list")["marc_lots"][0]["status"] == "spent"
    run = cli.ok("distillery", "run-abort", "RUN1", "--reason", "condenser leak")["run"]
    assert run["status"] == "aborted"
    marc = cli.ok("distillery", "marc-list")["marc_lots"][0]
    assert marc["kg_remaining"] == "2000"
    assert marc["status"] == "ready"
    # Aborting twice is a transition error.
    cli.fails(1, "distillery", "run-abort", "RUN1", "--reason", "again")


def test_cuts_yield_and_strength_gates(cli: Cli) -> None:
    _seed(cli)
    cli.ok(
        "distillery",
        "run-start",
        "RUN1",
        "--still",
        "POT1",
        "--marc",
        "MARC25",
        "--charge-kg",
        "1000",
        "--on",
        "2025-11-02",
    )
    # 300 L of hearts from 1000 kg is beyond any still.
    err = cli.fails(
        2,
        "distillery",
        "run-complete",
        "RUN1",
        "--heads-l",
        "6",
        "--hearts-l",
        "300",
        "--tails-l",
        "18",
        "--hearts-abv",
        "65",
    )
    assert err["error"] == "validation_error"
    # Hearts at 30% ABV is not hearts.
    cli.fails(
        2,
        "distillery",
        "run-complete",
        "RUN1",
        "--heads-l",
        "6",
        "--hearts-l",
        "100",
        "--tails-l",
        "18",
        "--hearts-abv",
        "30",
    )
    run = cli.ok(
        "distillery",
        "run-complete",
        "RUN1",
        "--heads-l",
        "6",
        "--hearts-l",
        "100",
        "--tails-l",
        "18",
        "--hearts-abv",
        "65",
        "--on",
        "2025-11-03",
    )["run"]
    assert run["hearts_l_per_100kg"] == "10"
    assert run["hearts_abv"] == "65"


def test_spirit_lot_proofing_and_bottling_minimum(cli: Cli) -> None:
    _seed(cli)
    _completed_run(cli)
    spirit = cli.ok(
        "distillery",
        "spirit-create",
        "GRAPPA25",
        "--run",
        "RUN1",
        "--kind",
        "grappa",
        "--on",
        "2025-11-04",
    )["spirit_lot"]
    assert spirit["volume_l"] == "100"
    assert spirit["abv"] == "65"
    assert spirit["lpa_l"] == "65"
    assert spirit["bottlable"] is True
    # One run, one spirit lot.
    cli.fails(
        1,
        "distillery",
        "spirit-create",
        "SECOND",
        "--run",
        "RUN1",
        "--kind",
        "grappa",
    )
    # Proofing: 100 L at 65% + 62.5 L water = 162.5 L at 40%.
    spirit = cli.ok("distillery", "spirit-dilute", "GRAPPA25", "--water-l", "62.5")[
        "spirit_lot"
    ]
    assert spirit["volume_l"] == "162.5"
    assert spirit["abv"] == "40"
    assert spirit["lpa_l"] == "65"
    # Over-diluting below the grappa minimum blocks bottling.
    spirit = cli.ok("distillery", "spirit-dilute", "GRAPPA25", "--water-l", "37.5")[
        "spirit_lot"
    ]
    assert spirit["abv"] == "32.5"
    assert spirit["bottlable"] is False
    err = cli.fails(1, "distillery", "spirit-bottle", "GRAPPA25", "--bottles", "10")
    assert err["error"] == "illegal_transition"
    report = cli.ok("distillery", "report")
    assert report["below_minimum_lots"] == ["GRAPPA25"]
    assert report["total_lpa_l"] == "65"


def test_bottling_draws_and_movements(cli: Cli) -> None:
    _seed(cli)
    _completed_run(cli)
    cli.ok(
        "distillery",
        "spirit-create",
        "GRAPPA25",
        "--run",
        "RUN1",
        "--kind",
        "grappa",
    )
    cli.ok("distillery", "spirit-dilute", "GRAPPA25", "--water-l", "62.5")
    # Sample draw, then bottling more than remains fails.
    cli.ok(
        "distillery",
        "spirit-draw",
        "GRAPPA25",
        "--kind",
        "sample",
        "--volume-l",
        "0.5",
    )
    err = cli.fails(
        1,
        "distillery",
        "spirit-bottle",
        "GRAPPA25",
        "--bottles",
        "300",
        "--bottle-ml",
        "700",
    )
    assert err["error"] == "insufficient_quantity"
    result = cli.ok(
        "distillery",
        "spirit-bottle",
        "GRAPPA25",
        "--bottles",
        "200",
        "--bottle-ml",
        "700",
    )
    assert result["bottles"] == 200
    assert result["spirit_lot"]["volume_l"] == "22"
    shown = cli.ok("distillery", "spirit-show", "GRAPPA25")
    kinds = [m["kind"] for m in shown["movements"]]
    assert kinds == ["dilution", "sample", "bottling"]
    # Drawing the rest as bulk sale closes the lot.
    spirit = cli.ok(
        "distillery",
        "spirit-draw",
        "GRAPPA25",
        "--kind",
        "bulk_sale",
        "--volume-l",
        "22",
    )["spirit_lot"]
    assert spirit["status"] == "sold_bulk"
    cli.fails(
        1,
        "distillery",
        "spirit-draw",
        "GRAPPA25",
        "--kind",
        "sample",
        "--volume-l",
        "0.1",
    )


def test_still_lifecycle_and_report(cli: Cli) -> None:
    _seed(cli)
    _completed_run(cli)
    cli.ok(
        "distillery",
        "spirit-create",
        "GRAPPA25",
        "--run",
        "RUN1",
        "--kind",
        "grappa",
    )
    cli.ok("distillery", "spirit-age", "GRAPPA25", "--vessel", "Barrel B-14")
    # Ageing twice is refused.
    cli.fails(1, "distillery", "spirit-age", "GRAPPA25", "--vessel", "Barrel B-15")
    cli.ok("distillery", "still-status", "POT1", "--status", "maintenance")
    err = cli.fails(
        1,
        "distillery",
        "run-start",
        "RUN9",
        "--still",
        "POT1",
        "--marc",
        "MARC25",
        "--charge-kg",
        "100",
    )
    assert err["error"] == "illegal_transition"
    cli.ok("distillery", "still-status", "POT1", "--status", "retired")
    cli.fails(1, "distillery", "still-status", "POT1", "--status", "active")
    report = cli.ok("distillery", "report")
    assert report["hearts_l_per_100kg"] == "10"
    assert report["spirit_on_hand_by_kind"]["grappa"]["lpa_l"] == "65"
    assert report["bottlable_lots"] == ["GRAPPA25"]
    assert report["marc_by_status"]["stored"]["kg_remaining"] == "1000"
    assert report["marc_waiting_percent"] == 50.0


def test_duplicates_and_unknowns(cli: Cli) -> None:
    _seed(cli)
    err = cli.fails(
        1,
        "distillery",
        "still-add",
        "pot1",
        "--name",
        "Copy",
        "--kind",
        "pot",
        "--capacity-l",
        "100",
    )
    assert err["error"] == "conflict"
    cli.fails(2, "distillery", "spirit-show", "NOPE")
    cli.fails(
        2,
        "distillery",
        "run-start",
        "RUN1",
        "--still",
        "POT1",
        "--marc",
        "NOPE",
        "--charge-kg",
        "10",
    )
    # Discarded marc cannot be distilled or moved again.
    cli.ok("distillery", "marc-status", "MARC25", "--status", "discarded")
    cli.fails(
        1,
        "distillery",
        "run-start",
        "RUN1",
        "--still",
        "POT1",
        "--marc",
        "MARC25",
        "--charge-kg",
        "10",
    )
    cli.fails(1, "distillery", "marc-status", "MARC25", "--status", "ready")
