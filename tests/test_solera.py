"""Solera: contiguous scales, draw discipline, age-weighted mixing."""

from __future__ import annotations

from helpers import Cli


def _seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "solera",
        "system-add",
        "FINO1",
        "--name",
        "Fino solera",
        "--style",
        "fino",
        "--target-age-years",
        "5",
        "--max-draw-pct",
        "33.3",
        "--min-rest-days",
        "90",
        "--on",
        "2020-01-01",
    )
    # Level 0: 900 L at 6 years; criadera 1: 900 L at 4 years;
    # criadera 2: 600 L at 2 years, in 600 L butts.
    for level, volume, age in ((0, "900", "6"), (1, "900", "4"), (2, "600", "2")):
        cli.ok(
            "solera",
            "scale-add",
            "FINO1",
            "--level",
            str(level),
            "--butts",
            "2",
            "--capacity-l",
            "1200",
            "--volume-l",
            volume,
            "--age-years",
            age,
            "--on",
            "2020-01-01",
        )


def test_scales_are_contiguous_and_seeded(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "solera",
        "system-add",
        "OLO1",
        "--name",
        "Oloroso",
        "--style",
        "oloroso",
        "--on",
        "2020-01-01",
    )
    # Level 1 before level 0 leaves a gap in the stack.
    err = cli.fails(
        1,
        "solera",
        "scale-add",
        "OLO1",
        "--level",
        "1",
        "--butts",
        "2",
        "--capacity-l",
        "1200",
        "--on",
        "2020-01-01",
    )
    assert err["error"] == "illegal_transition"
    # Initial volume cannot exceed capacity; empty scales have no age.
    cli.fails(
        2,
        "solera",
        "scale-add",
        "OLO1",
        "--level",
        "0",
        "--butts",
        "2",
        "--capacity-l",
        "100",
        "--volume-l",
        "101",
        "--on",
        "2020-01-01",
    )
    cli.fails(
        2,
        "solera",
        "scale-add",
        "OLO1",
        "--level",
        "0",
        "--butts",
        "2",
        "--capacity-l",
        "1200",
        "--age-years",
        "3",
        "--on",
        "2020-01-01",
    )
    _seed(cli)
    system = cli.ok("solera", "system-list", "--on", "2020-01-01")["systems"][0]
    assert [s["name"] for s in system["scales"]] == [
        "solera",
        "criadera 1",
        "criadera 2",
    ]
    assert system["scales"][0]["avg_age_years"] == "6"
    assert system["scales"][0]["fill_pct"] == 75.0
    assert system["total_volume_l"] == "2400"
    # Overall: (900*6 + 900*4 + 600*2) / 2400 = 4.25 -> 4.2 years.
    assert system["overall_avg_age_years"] == "4.2"
    # Duplicate system code conflicts.
    err = cli.fails(
        1,
        "solera",
        "system-add",
        "fino1",
        "--name",
        "Again",
        "--style",
        "fino",
        "--on",
        "2020-01-02",
    )
    assert err["error"] == "conflict"


def test_saca_draw_and_rest_gates(cli: Cli) -> None:
    _seed(cli)
    # 400 L of 900 L is 44.4%, past the 33.3% maximum draw.
    err = cli.fails(
        1,
        "solera",
        "saca",
        "FINO1",
        "--volume-l",
        "400",
        "--on",
        "2020-06-01",
    )
    assert err["error"] == "illegal_transition"
    # More than the scale holds is insufficient, even with a reason.
    err = cli.fails(
        1,
        "solera",
        "saca",
        "FINO1",
        "--volume-l",
        "901",
        "--reason",
        "contract",
        "--on",
        "2020-06-01",
    )
    assert err["error"] == "insufficient_quantity"
    saca = cli.ok("solera", "saca", "FINO1", "--volume-l", "300", "--on", "2020-06-01")[
        "saca"
    ]
    assert saca["draw_pct"] == "33.3"
    assert saca["estimated_bottles_750ml"] == 400
    # Seeded at 6 years on 2020-01-01, drawn 152 days later: 6.4 years.
    assert saca["avg_age_years"] == "6.4"
    # A second saca inside the 90-day rest is refused without a reason.
    cli.fails(
        1,
        "solera",
        "saca",
        "FINO1",
        "--volume-l",
        "100",
        "--on",
        "2020-07-01",
    )
    override = cli.ok(
        "solera",
        "saca",
        "FINO1",
        "--volume-l",
        "100",
        "--reason",
        "export order",
        "--on",
        "2020-07-01",
    )["saca"]
    assert override["override_reason"] == "export order"
    # After the rest, a normal saca works again.
    cli.ok("solera", "saca", "FINO1", "--volume-l", "100", "--on", "2020-10-15")
    movements = cli.ok("solera", "movement-list", "FINO1")["movements"]
    assert [m["kind"] for m in movements] == ["saca", "saca", "saca"]
    assert movements[0]["from_level"] == 0
    assert movements[0]["to_level"] is None


def test_rocio_and_sobretabla_mixing(cli: Cli) -> None:
    _seed(cli)
    # Rocio into a full-ish scale is bounded by headroom (300 L free).
    err = cli.fails(
        1,
        "solera",
        "rocio",
        "FINO1",
        "--from-level",
        "1",
        "--volume-l",
        "301",
        "--on",
        "2020-01-01",
    )
    assert err["error"] == "insufficient_quantity"
    # Draw 300 L, then replenish from criadera 1 (4 years).
    cli.ok("solera", "saca", "FINO1", "--volume-l", "300", "--on", "2020-01-01")
    result = cli.ok(
        "solera",
        "rocio",
        "FINO1",
        "--from-level",
        "1",
        "--volume-l",
        "300",
        "--on",
        "2020-01-01",
    )
    scales = result["system"]["scales"]
    # Solera: 600 L at 6y + 300 L at 4y -> 5.3 years average.
    assert scales[0]["volume_l"] == "900"
    assert scales[0]["avg_age_years"] == "5.3"
    assert scales[1]["volume_l"] == "600"
    assert scales[1]["avg_age_years"] == "4"
    # Rocio from a level that does not exist, and from level 0.
    cli.fails(
        2,
        "solera",
        "rocio",
        "FINO1",
        "--from-level",
        "5",
        "--volume-l",
        "10",
        "--on",
        "2020-01-02",
    )
    cli.fails(
        2,
        "solera",
        "rocio",
        "FINO1",
        "--from-level",
        "0",
        "--volume-l",
        "10",
        "--on",
        "2020-01-02",
    )
    # Sobretabla enters the top scale only and dilutes its age.
    result = cli.ok(
        "solera",
        "sobretabla",
        "FINO1",
        "--volume-l",
        "300",
        "--age-years",
        "1",
        "--on",
        "2020-01-01",
    )
    assert result["sobretabla"]["to_level"] == 2
    top = result["system"]["scales"][2]
    # 600 L at 2y + 300 L at 1y -> 1.6 years.
    assert top["volume_l"] == "900"
    assert top["avg_age_years"] == "1.6"
    # Backdating before a scale was last touched is refused.
    cli.ok(
        "solera",
        "rocio",
        "FINO1",
        "--from-level",
        "2",
        "--volume-l",
        "100",
        "--on",
        "2020-06-01",
    )
    err = cli.fails(
        2,
        "solera",
        "rocio",
        "FINO1",
        "--from-level",
        "2",
        "--volume-l",
        "100",
        "--on",
        "2020-05-01",
    )
    assert err["error"] == "validation_error"


def test_merma_checks_and_status(cli: Cli) -> None:
    _seed(cli)
    merma = cli.ok(
        "solera",
        "merma",
        "FINO1",
        "--level",
        "0",
        "--volume-l",
        "18",
        "--reason",
        "evaporation",
        "--on",
        "2020-12-31",
    )["merma"]
    assert merma["loss_pct_of_scale"] == 2.0
    cli.fails(
        1,
        "solera",
        "merma",
        "FINO1",
        "--level",
        "0",
        "--volume-l",
        "9999",
        "--reason",
        "leak",
        "--on",
        "2020-12-31",
    )
    # Sound fino check: VA 0.4, flor 85%.
    check = cli.ok(
        "solera",
        "check-add",
        "FINO1",
        "--alcohol-pct",
        "15.2",
        "--va",
        "0.4",
        "--flor-pct",
        "85",
        "--on",
        "2020-12-31",
    )["check"]
    assert check["verdict"] == "sound"
    assert check["flags"] == []
    # VA past the alert line and thin flor both flag.
    check = cli.ok(
        "solera",
        "check-add",
        "FINO1",
        "--alcohol-pct",
        "15",
        "--va",
        "1.35",
        "--flor-pct",
        "30",
        "--on",
        "2021-01-31",
    )["check"]
    assert check["flags"] == ["volatile_acidity_alert", "flor_thin"]
    assert check["verdict"] == "attention"
    # Resting pauses sacas but not checks; retiring needs empty scales.
    cli.ok("solera", "system-rest", "FINO1", "--on", "2021-02-01")
    cli.fails(
        1,
        "solera",
        "saca",
        "FINO1",
        "--volume-l",
        "10",
        "--reason",
        "x",
        "--on",
        "2021-02-02",
    )
    cli.fails(1, "solera", "system-retire", "FINO1", "--on", "2021-02-02")
    cli.ok("solera", "system-resume", "FINO1", "--on", "2021-02-03")
    cli.fails(1, "solera", "system-resume", "FINO1", "--on", "2021-02-04")


def test_report_turnover_and_target(cli: Cli) -> None:
    _seed(cli)
    cli.ok("solera", "saca", "FINO1", "--volume-l", "300", "--on", "2020-06-01")
    cli.ok(
        "solera",
        "merma",
        "FINO1",
        "--level",
        "1",
        "--volume-l",
        "9",
        "--reason",
        "evaporation",
        "--on",
        "2020-12-01",
    )
    report = cli.ok("solera", "report", "--on", "2020-12-31")
    system = report["systems"][0]
    assert system["drawn_last_365d_l"] == "300"
    assert system["merma_last_365d_l"] == "9"
    # Turnover against the pre-draw solera scale: 300 / 900.
    assert system["turnover_pct_of_solera_scale"] == 33.3
    # Total held 2091 L, drawn 300 L/yr -> steady state 6.9 years.
    assert system["steady_state_avg_age_years"] == "6.9"
    assert system["target_met"] is True
    assert system["last_saca_on"] == "2020-06-01"
    assert system["flags"] == []
    # A young system that has never been drawn flags both ways.
    cli.ok(
        "solera",
        "system-add",
        "PX1",
        "--name",
        "PX",
        "--style",
        "pedro_ximenez",
        "--target-age-years",
        "10",
        "--on",
        "2020-01-01",
    )
    cli.ok(
        "solera",
        "scale-add",
        "PX1",
        "--level",
        "0",
        "--butts",
        "1",
        "--capacity-l",
        "600",
        "--volume-l",
        "500",
        "--age-years",
        "3",
        "--on",
        "2020-01-01",
    )
    report = cli.ok("solera", "report", "--on", "2020-12-31")
    px = [s for s in report["systems"] if s["code"] == "PX1"][0]
    assert px["target_met"] is False
    assert "below_target_age" in px["flags"]
    assert "never_drawn" in px["flags"]
    assert px["steady_state_avg_age_years"] is None
