"""Cold chain: logger excursions, disposition and carrier claims."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from helpers import Cli

from caskly.coldchain import excursion_degree_hours_x10, mean_kinetic_c_x10


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    return c


def register(
    cli: Cli, code: str = "CC1", expect: int = 0, **over: str
) -> dict[str, Any]:
    args = {
        "--wine-class": "fine-red",
        "--carrier": "TransWine",
        "--origin": "Estate",
        "--destination": "London",
        "--cases": "200",
        "--logger": "LOG-1",
        "--interval-minutes": "60",
        "--declared-value": "50000",
        "--eta": "2026-03-10",
        "--on": "2026-03-01",
    }
    args.update({"--" + k.replace("_", "-"): v for k, v in over.items()})
    argv = ["coldchain", "register", code]
    for key, value in args.items():
        if value:
            argv += [key, value]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def reading(
    cli: Cli, at: str, temp: str, code: str = "CC1", expect: int = 0
) -> dict[str, Any]:
    argv = ["coldchain", "reading", code, "--at", at, "--temp-c", temp]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def fill(cli: Cli, code: str, days: int, temp: str, start_day: int = 1) -> None:
    """Hourly readings for whole days from 2026-03-<start_day>."""
    for day in range(start_day, start_day + days):
        for hour in range(24):
            reading(cli, f"2026-03-{day:02d}T{hour:02d}:00", temp, code)


def test_register_view_and_kinds(cli: Cli) -> None:
    view = register(cli)["shipment"]
    assert view["status"] == "in-transit"
    assert view["band_c"] == ["12", "18"]
    assert view["excursion_budget_degree_hours"] == "24"
    assert view["declared_value"] == "$50,000.00"
    assert view["readings"] == 0
    kinds = cli.ok("coldchain", "kinds")
    assert kinds["classes"]["sparkling"]["band_c"] == ["6", "12"]
    assert kinds["claim_window_days"] == 30


def test_register_refusals(cli: Cli) -> None:
    register(cli)
    register(cli, expect=1)  # duplicate code
    register(cli, "CC2", expect=2, eta="2026-02-01")  # ETA before departure
    register(cli, "CC3", expect=2, cases="0")
    register(cli, "CC4", expect=2, interval_minutes="2")
    register(cli, "CC5", expect=2, declared_value="0")


def test_excursion_integration_and_gap_cap() -> None:
    base = datetime(2026, 3, 1)
    readings = [
        (base.replace(hour=0), 200),  # 2 C over an 18 C ceiling
        (base.replace(hour=3), 200),  # holds 3 h -> 6 degree-hours
        (base.replace(hour=4), 150),  # 1 h -> 2 more
    ]
    above, below, gaps = excursion_degree_hours_x10(readings, 120, 180, 60)
    assert (above, below, gaps) == (80, 0, 0)
    # A 100-hour silence is credited only four intervals.
    readings = [(base, 280), (base.replace(day=5, hour=4), 150)]
    above, _below, gaps = excursion_degree_hours_x10(readings, 120, 180, 60)
    assert above == 400  # 10 C over x 4 h cap
    assert gaps == 1
    # Below-band exposure integrates the same way.
    readings = [(base, 50), (base.replace(hour=2), 150)]
    _above, below, _gaps = excursion_degree_hours_x10(readings, 120, 180, 60)
    assert below == 140  # 7 C under x 2 h


def test_mean_kinetic_punishes_spikes() -> None:
    steady = mean_kinetic_c_x10([150] * 10)
    spiky = mean_kinetic_c_x10([100] * 9 + [400])
    assert steady == 150
    assert spiky is not None and spiky > 150  # arithmetic mean is 13
    assert mean_kinetic_c_x10([]) is None


def test_clean_shipment_accepted(cli: Cli) -> None:
    register(cli)
    fill(cli, "CC1", 2, "15")
    view = cli.ok("coldchain", "arrive", "CC1", "--on", "2026-03-03")["shipment"]
    assert view["coverage_pct"] == 100.0
    assert view["excursion_degree_hours"] == "0"
    assert view["mean_kinetic_c"] == "15"
    view = cli.ok(
        "coldchain",
        "disposition",
        "CC1",
        "--outcome",
        "accepted",
        "--on",
        "2026-03-04",
    )["shipment"]
    assert view["status"] == "accepted"
    # Nothing went wrong, so there is nothing to claim.
    cli.fails(
        2,
        "coldchain",
        "claim",
        "CC1",
        "--amount",
        "100",
        "--reason",
        "warm",
        "--on",
        "2026-03-05",
    )


def test_hot_shipment_quarantine_release_and_claim(cli: Cli) -> None:
    register(cli)
    fill(cli, "CC1", 2, "24")  # 6 C over x 48 h = 288 degree-hours
    view = cli.ok("coldchain", "arrive", "CC1", "--on", "2026-03-03")["shipment"]
    assert view["over_budget"] is True
    assert "excursion-over-budget" in view["flags"]
    cli.fails(
        2,
        "coldchain",
        "disposition",
        "CC1",
        "--outcome",
        "accepted",
        "--on",
        "2026-03-04",
    )
    view = cli.ok(
        "coldchain",
        "disposition",
        "CC1",
        "--outcome",
        "quarantined",
        "--recheck",
        "2026-03-20",
        "--on",
        "2026-03-04",
    )["shipment"]
    assert view["status"] == "quarantined"
    cli.fails(
        2,
        "coldchain",
        "release",
        "CC1",
        "--verdict",
        "pass",
        "--sensory",
        "fine",
        "--on",
        "2026-03-10",
    )
    view = cli.ok(
        "coldchain",
        "release",
        "CC1",
        "--verdict",
        "fail",
        "--sensory",
        "cooked fruit, flat",
        "--on",
        "2026-03-20",
    )["shipment"]
    assert view["status"] == "rejected"
    cli.fails(
        2,
        "coldchain",
        "claim",
        "CC1",
        "--amount",
        "60000",
        "--reason",
        "heat damage",
        "--on",
        "2026-03-25",
    )
    view = cli.ok(
        "coldchain",
        "claim",
        "CC1",
        "--amount",
        "40000",
        "--reason",
        "heat damage",
        "--on",
        "2026-03-25",
    )["shipment"]
    assert view["status"] == "claimed"
    cli.fails(
        2,
        "coldchain",
        "settle",
        "CC1",
        "--amount",
        "41000",
        "--on",
        "2026-04-01",
    )
    view = cli.ok(
        "coldchain", "settle", "CC1", "--amount", "32000", "--on", "2026-04-01"
    )["shipment"]
    assert view["status"] == "closed"
    assert view["settled"] == "$32,000.00"


def test_freeze_breach_and_claim_window(cli: Cli) -> None:
    register(cli, wine_class="white-aromatic")
    reading(cli, "2026-03-01T00:00", "-4")  # past the -2 floor
    fill(cli, "CC1", 1, "10", start_day=2)
    view = cli.ok("coldchain", "arrive", "CC1", "--on", "2026-03-03")["shipment"]
    assert view["freeze_breach"] is True
    assert "freeze-breach" in view["flags"]
    cli.fails(
        2,
        "coldchain",
        "claim",
        "CC1",
        "--amount",
        "100",
        "--reason",
        "frozen",
        "--on",
        "2026-04-15",  # 43 days out
    )
    view = cli.ok(
        "coldchain",
        "claim",
        "CC1",
        "--amount",
        "100",
        "--reason",
        "frozen",
        "--on",
        "2026-03-20",
    )["shipment"]
    assert view["claim"] == "$100.00"


def test_reading_and_arrival_rules(cli: Cli) -> None:
    register(cli)
    reading(cli, "2026-02-28T00:00", "15", expect=2)  # before departure
    reading(cli, "2026-03-01T00:00", "15")
    reading(cli, "2026-03-01T00:00", "16", expect=1)  # duplicate moment
    reading(cli, "not-a-date", "15", expect=2)
    cli.fails(2, "coldchain", "arrive", "CC1", "--on", "2026-02-01")
    cli.ok("coldchain", "arrive", "CC1", "--on", "2026-03-02")
    reading(cli, "2026-03-05T00:00", "15", expect=2)  # after arrival
    cli.fails(1, "coldchain", "arrive", "CC1", "--on", "2026-03-03")


def test_arrival_without_readings_needs_override(cli: Cli) -> None:
    register(cli)
    cli.fails(2, "coldchain", "arrive", "CC1", "--on", "2026-03-05")
    view = cli.ok(
        "coldchain",
        "arrive",
        "CC1",
        "--on",
        "2026-03-05",
        "--override",
        "logger lost overboard",
    )["shipment"]
    assert view["status"] == "arrived"
    assert view["coverage_pct"] == 0.0
    # Sparse coverage blocks acceptance without an override.
    cli.fails(
        2,
        "coldchain",
        "disposition",
        "CC1",
        "--outcome",
        "accepted",
        "--on",
        "2026-03-06",
    )
    view = cli.ok(
        "coldchain",
        "disposition",
        "CC1",
        "--outcome",
        "accepted",
        "--on",
        "2026-03-06",
        "--override",
        "reefer printout on file",
    )["shipment"]
    assert view["status"] == "accepted"


def test_reject_needs_reason_and_report(cli: Cli) -> None:
    register(cli)
    register(cli, "CC2", carrier="SlowBoat", eta="2026-03-20")
    fill(cli, "CC1", 1, "15")
    cli.ok("coldchain", "arrive", "CC1", "--on", "2026-03-02")
    cli.fails(
        2,
        "coldchain",
        "disposition",
        "CC1",
        "--outcome",
        "rejected",
        "--on",
        "2026-03-03",
    )
    cli.ok(
        "coldchain",
        "disposition",
        "CC1",
        "--outcome",
        "rejected",
        "--reason",
        "broken cases, corks pushed",
        "--on",
        "2026-03-03",
    )
    listed = cli.ok("coldchain", "list", "--carrier", "SlowBoat")["shipments"]
    assert [s["code"] for s in listed] == ["CC2"]
    report = cli.ok("coldchain", "report", "--as-of", "2026-03-25")
    assert report["shipments"] == 2
    assert report["rejected"] == 1
    assert report["in-transit"] == 1
    assert any("past-eta" in v["flags"] for v in report["flagged"])


def test_parse_moment_rejects_garbage_and_offsets() -> None:
    import pytest as _pytest

    from caskly.coldchain import parse_moment
    from caskly.errors import ValidationError

    # A well-formed local moment parses, seconds truncated.
    assert parse_moment("2026-03-01T08:30:45") == datetime(2026, 3, 1, 8, 30)
    # Garbage is a typed validation error, never a bare ValueError
    # escaping or a silently defaulted time.
    with _pytest.raises(ValidationError):
        parse_moment("next tuesday")
    with _pytest.raises(ValidationError):
        parse_moment("2026-13-01T08:00")
    # Offset-bearing values are refused: logger time is local.
    with _pytest.raises(ValidationError):
        parse_moment("2026-03-01T08:30+02:00")
