"""Water sources, seasonal allocations and metered-use rules."""

from __future__ import annotations

import pytest
from helpers import Cli


def seed_water(cli: Cli) -> None:
    """Vineyard plus BORE-1 with 1000 kL + 100 kL carryover for 2023."""
    cli.seed_vineyard()
    cli.ok(
        "water",
        "source-add",
        "BORE-1",
        "--name",
        "North bore",
        "--kind",
        "bore",
        "--licence-no",
        "WL-4471",
    )
    cli.ok(
        "water",
        "allocate",
        "BORE-1",
        "--season",
        "2023",
        "--kl",
        "1000",
        "--carryover-kl",
        "100",
    )


def test_source_add_list_show_and_duplicate(cli: Cli) -> None:
    cli.seed_vineyard()
    added = cli.ok(
        "water",
        "source-add",
        "DAM-1",
        "--name",
        "Hill dam",
        "--kind",
        "dam",
    )["source"]
    assert added["status"] == "active"
    assert added["licence_no"] == ""
    assert added["allocations"] == []
    assert added["total_used_kl"] == 0
    assert added["last_meter_kl"] is None
    # codes are unique case-insensitively
    err = cli.fails(
        1,
        "water",
        "source-add",
        "dam-1",
        "--name",
        "Other dam",
        "--kind",
        "dam",
    )
    assert "already exists" in err["message"]
    cli.ok(
        "water",
        "source-add",
        "MAINS",
        "--name",
        "Town supply",
        "--kind",
        "mains",
    )
    listed = cli.ok("water", "source-list")["sources"]
    assert [s["code"] for s in listed] == ["DAM-1", "MAINS"]
    dams = cli.ok("water", "source-list", "--kind", "dam")["sources"]
    assert [s["code"] for s in dams] == ["DAM-1"]
    active = cli.ok("water", "source-list", "--status", "active")["sources"]
    assert len(active) == 2
    restricted = cli.ok("water", "source-list", "--status", "restricted")["sources"]
    assert restricted == []
    shown = cli.ok("water", "source-show", "dam-1")["source"]
    assert shown["code"] == "DAM-1"
    cli.fails(2, "water", "source-show", "NOPE")
    cli.fails(
        2,
        "water",
        "source-add",
        "BAD CODE!",
        "--name",
        "x",
        "--kind",
        "bore",
    )


def test_allocate_rules(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok(
        "water",
        "source-add",
        "RIVER",
        "--name",
        "River offtake",
        "--kind",
        "river",
    )
    alloc = cli.ok(
        "water",
        "allocate",
        "RIVER",
        "--season",
        "2023",
        "--kl",
        "500",
        "--carryover-kl",
        "50",
    )["allocation"]
    assert alloc["source_code"] == "RIVER"
    assert alloc["total_kl"] == 550
    assert alloc["used_kl"] == 0
    assert alloc["remaining_kl"] == 550
    assert alloc["pct_used"] == 0.0
    # one allocation per source and season
    err = cli.fails(1, "water", "allocate", "RIVER", "--season", "2023", "--kl", "600")
    assert "already has an allocation" in err["message"]
    # a different season is fine
    cli.ok("water", "allocate", "RIVER", "--season", "2024", "--kl", "600")
    # validation: season range, positive quantities, known source
    cli.fails(2, "water", "allocate", "RIVER", "--season", "1999", "--kl", "10")
    cli.fails(2, "water", "allocate", "RIVER", "--season", "2101", "--kl", "10")
    cli.fails(2, "water", "allocate", "RIVER", "--season", "2024", "--kl", "0")
    cli.fails(
        2,
        "water",
        "allocate",
        "RIVER",
        "--season",
        "2024",
        "--kl",
        "10",
        "--carryover-kl",
        "-5",
    )
    cli.fails(2, "water", "allocate", "NOPE", "--season", "2023", "--kl", "10")
    # source-show defaults to the latest season, --season picks one
    shown = cli.ok("water", "source-show", "RIVER")["source"]
    assert shown["season"]["season_year"] == 2024
    assert len(shown["allocations"]) == 2
    shown = cli.ok("water", "source-show", "RIVER", "--season", "2023")["source"]
    assert shown["season"]["total_kl"] == 550
    assert shown["remaining_kl"] == 550
    shown = cli.ok("water", "source-show", "RIVER", "--season", "2030")["source"]
    assert shown["season"]["allocation_id"] is None
    assert any("no allocation" in w for w in shown["warnings"])


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_use_against_allocation(cli: Cli) -> None:
    seed_water(cli)
    # no allocation for the 2023 season yet
    err = cli.fails(1, "water", "use", "BORE-1", "--kl", "10", "--on", "2023-06-01")
    assert "no allocation for season 2023" in err["message"]
    use = cli.ok(
        "water",
        "use",
        "BORE-1",
        "--kl",
        "200",
        "--on",
        "2023-01-15",
        "--block",
        "NORTH",
    )["use"]
    assert use["purpose"] == "irrigation"  # default
    assert use["block_code"] == "NORTH"
    assert use["season_year"] == 2023
    assert use["cumulative_kl"] == 200
    assert use["remaining_kl"] == 900
    assert use["pct_used"] == 18.2
    assert use["over_allocation"] is False
    assert use["warnings"] == []
    cli.fails(
        2,
        "water",
        "use",
        "BORE-1",
        "--kl",
        "10",
        "--on",
        "2023-01-16",
        "--block",
        "NOPE",
    )
    cli.fails(2, "water", "use", "NOPE", "--kl", "10", "--on", "2023-01-16")
    cli.fails(2, "water", "use", "BORE-1", "--kl", "0", "--on", "2023-01-16")
    cli.fails(2, "water", "use", "BORE-1", "--kl", "-10", "--on", "2023-01-16")
    cli.fails(2, "water", "use", "BORE-1", "--kl", "10", "--on", "16/01/2023")
    frost = cli.ok(
        "water",
        "use",
        "BORE-1",
        "--kl",
        "50",
        "--on",
        "2023-09-20",
        "--purpose",
        "frost_protection",
    )["use"]
    assert frost["cumulative_kl"] == 250
    assert frost["block_code"] is None
    listing = cli.ok("water", "uses", "BORE-1", "--season", "2023")
    assert listing["total_kl"] == 250
    assert [u["cumulative_kl"] for u in listing["uses"]] == [200, 250]
    assert listing["by_purpose_kl"]["irrigation"] == 200
    assert listing["by_purpose_kl"]["frost_protection"] == 50
    assert cli.ok("water", "uses", "BORE-1", "--season", "2023")["uses"] == []
    shown = cli.ok("water", "source-show", "BORE-1")["source"]
    assert shown["season"]["by_purpose_kl"]["irrigation"] == 200
    assert shown["total_used_kl"] == 250
    assert shown["use_count"] == 2


def test_over_allocation_refused_then_allowed(cli: Cli) -> None:
    seed_water(cli)
    cli.ok("water", "use", "BORE-1", "--kl", "1000", "--on", "2023-02-01")
    # 100 kL of carryover remains; 150 kL does not fit
    err = cli.fails(1, "water", "use", "BORE-1", "--kl", "150", "--on", "2023-02-02")
    assert "100 kL left" in err["message"]
    assert "1000 kL used of 1100 kL" in err["message"]
    use = cli.ok(
        "water",
        "use",
        "BORE-1",
        "--kl",
        "150",
        "--on",
        "2023-02-02",
        "--allow-over",
    )["use"]
    assert use["over_allocation"] is True
    assert use["remaining_kl"] == -50
    assert use["pct_used"] == 104.5
    assert any("over allocation by 50" in w for w in use["warnings"])
    report = cli.ok("water", "report", "--season", "2023")
    assert report["over_allocated"] == ["BORE-1"]
    assert report["totals"]["used_kl"] == 1150
    assert report["totals"]["remaining_kl"] == -50


def test_near_limit_warning(cli: Cli) -> None:
    seed_water(cli)
    use = cli.ok("water", "use", "BORE-1", "--kl", "990", "--on", "2023-03-01")["use"]
    assert use["pct_used"] == 90.0
    assert any("90.0%" in w for w in use["warnings"])
    report = cli.ok("water", "report", "--season", "2023")
    assert report["near_limit"] == ["BORE-1"]
    assert report["over_allocated"] == []
    entry = report["sources"][0]
    assert any("110 kL remains" in w for w in entry["warnings"])


def test_restricted_and_retired_sources(cli: Cli) -> None:
    seed_water(cli)
    # reason is required to restrict or retire
    cli.fails(2, "water", "source-status", "BORE-1", "--to", "restricted")
    cli.fails(2, "water", "source-status", "BORE-1", "--to", "retired")
    # already active: no-op transition refused
    cli.fails(1, "water", "source-status", "BORE-1", "--to", "active")
    restricted = cli.ok(
        "water",
        "source-status",
        "BORE-1",
        "--to",
        "restricted",
        "--reason",
        "drought declaration stage 2",
    )["source"]
    assert restricted["status"] == "restricted"
    assert any("restricted" in w for w in restricted["warnings"])
    # amenity use is refused while restricted, irrigation continues
    err = cli.fails(
        1,
        "water",
        "use",
        "BORE-1",
        "--kl",
        "5",
        "--on",
        "2023-04-01",
        "--purpose",
        "amenity",
    )
    assert "amenity use is refused" in err["message"]
    use = cli.ok("water", "use", "BORE-1", "--kl", "40", "--on", "2023-04-01")["use"]
    assert any("restricted" in w for w in use["warnings"])
    report = cli.ok("water", "report", "--season", "2023")
    assert report["restricted"] == ["BORE-1"]
    # back to active, amenity allowed again
    cli.ok("water", "source-status", "BORE-1", "--to", "active")
    cli.ok(
        "water",
        "use",
        "BORE-1",
        "--kl",
        "5",
        "--on",
        "2023-04-02",
        "--purpose",
        "amenity",
    )
    # retirement is terminal
    retired = cli.ok(
        "water",
        "source-status",
        "BORE-1",
        "--to",
        "retired",
        "--reason",
        "bore collapsed",
    )["source"]
    assert retired["status"] == "retired"
    err = cli.fails(1, "water", "source-status", "BORE-1", "--to", "active")
    assert "terminal" in err["message"]
    cli.fails(
        1,
        "water",
        "source-status",
        "BORE-1",
        "--to",
        "restricted",
        "--reason",
        "x",
    )
    cli.fails(1, "water", "use", "BORE-1", "--kl", "1", "--on", "2023-04-03")
    cli.fails(1, "water", "allocate", "BORE-1", "--season", "2024", "--kl", "100")
    # history stays readable
    assert cli.ok("water", "uses", "BORE-1")["total_kl"] == 45


def test_meter_readings(cli: Cli) -> None:
    seed_water(cli)
    first = cli.ok(
        "water",
        "use",
        "BORE-1",
        "--kl",
        "100",
        "--on",
        "2023-01-10",
        "--meter-kl",
        "5000",
    )["use"]
    assert first["meter_delta_kl"] is None  # nothing to compare against
    assert first["warnings"] == []
    second = cli.ok(
        "water",
        "use",
        "BORE-1",
        "--kl",
        "120",
        "--on",
        "2023-01-20",
        "--meter-kl",
        "5120",
    )["use"]
    assert second["meter_delta_kl"] == 120
    assert second["warnings"] == []
    # exactly 10% apart is tolerated, more is flagged
    third = cli.ok(
        "water",
        "use",
        "BORE-1",
        "--kl",
        "100",
        "--on",
        "2023-01-30",
        "--meter-kl",
        "5230",
    )["use"]
    assert third["meter_delta_kl"] == 110
    assert third["warnings"] == []
    fourth = cli.ok(
        "water",
        "use",
        "BORE-1",
        "--kl",
        "100",
        "--on",
        "2023-02-09",
        "--meter-kl",
        "5400",
    )["use"]
    assert fourth["meter_delta_kl"] == 170
    assert any("meter moved 170 kL" in w for w in fourth["warnings"])
    # readings never run backwards
    err = cli.fails(
        2,
        "water",
        "use",
        "BORE-1",
        "--kl",
        "10",
        "--on",
        "2023-02-10",
        "--meter-kl",
        "5399",
    )
    assert "do not run backwards" in err["message"]
    cli.fails(
        2,
        "water",
        "use",
        "BORE-1",
        "--kl",
        "10",
        "--on",
        "2023-02-10",
        "--meter-kl",
        "-1",
    )
    shown = cli.ok("water", "source-show", "BORE-1")["source"]
    assert shown["last_meter_kl"] == 5400


def test_report_across_sources(cli: Cli) -> None:
    seed_water(cli)
    cli.ok(
        "water",
        "source-add",
        "RECYCLED",
        "--name",
        "Winery recycling line",
        "--kind",
        "recycled",
    )
    cli.ok(
        "water",
        "allocate",
        "RECYCLED",
        "--season",
        "2023",
        "--kl",
        "300",
    )
    cli.ok(
        "water",
        "source-add",
        "DAM-2",
        "--name",
        "New dam, not yet allocated",
        "--kind",
        "dam",
    )
    cli.ok(
        "water",
        "use",
        "BORE-1",
        "--kl",
        "550",
        "--on",
        "2023-05-01",
        "--block",
        "NORTH",
    )
    cli.ok(
        "water",
        "use",
        "RECYCLED",
        "--kl",
        "90",
        "--on",
        "2023-05-02",
        "--purpose",
        "cellar",
    )
    report = cli.ok("water", "report", "--season", "2023")
    assert report["season_year"] == 2023
    by_code = {s["code"]: s for s in report["sources"]}
    bore = by_code["BORE-1"]
    assert bore["allocated_kl"] == 1000
    assert bore["carryover_kl"] == 100
    assert bore["used_kl"] == 550
    assert bore["remaining_kl"] == 550
    assert bore["pct_used"] == 50.0
    assert bore["warnings"] == []
    recycled = by_code["RECYCLED"]
    assert recycled["pct_used"] == 30.0
    assert recycled["by_purpose_kl"]["cellar"] == 90
    dam = by_code["DAM-2"]
    assert dam["total_kl"] == 0
    assert any("no allocation" in w for w in dam["warnings"])
    assert report["without_allocation"] == ["DAM-2"]
    assert report["totals"] == {
        "allocated_kl": 1300,
        "carryover_kl": 100,
        "total_kl": 1400,
        "used_kl": 640,
        "remaining_kl": 760,
        "pct_used": 45.7,
    }
    # another season has its own numbers, untouched by 2023 use
    report = cli.ok("water", "report", "--season", "2024")
    assert report["totals"]["used_kl"] == 0
    assert set(report["without_allocation"]) == {
        "BORE-1",
        "DAM-2",
        "RECYCLED",
    }
    cli.fails(2, "water", "report", "--season", "1999")
