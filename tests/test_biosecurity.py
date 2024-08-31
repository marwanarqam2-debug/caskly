"""Biosecurity: zones, hygiene gates, quarantine and plant material."""

from __future__ import annotations

from helpers import Cli


def _seed(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok(
        "biosecurity",
        "zone-add",
        "HOME",
        "--name",
        "Home blocks",
        "--risk",
        "low",
    )
    cli.ok(
        "biosecurity",
        "zone-add",
        "EDGE",
        "--name",
        "Boundary blocks",
        "--risk",
        "high",
    )
    cli.ok("biosecurity", "zone-assign", "HOME", "--block", "NORTH")


def test_block_sits_in_one_zone(cli: Cli) -> None:
    _seed(cli)
    zone = cli.ok("biosecurity", "zone-list")["zones"][1]
    assert zone["code"] == "HOME"
    assert zone["blocks"] == ["NORTH"]
    # Re-assigning to the same zone is a no-op; another zone refuses.
    cli.ok("biosecurity", "zone-assign", "HOME", "--block", "NORTH")
    err = cli.fails(1, "biosecurity", "zone-assign", "EDGE", "--block", "NORTH")
    assert err["error"] == "illegal_transition"
    cli.ok("biosecurity", "zone-unassign", "HOME", "--block", "NORTH")
    cli.ok("biosecurity", "zone-assign", "EDGE", "--block", "NORTH")
    cli.fails(1, "biosecurity", "zone-unassign", "HOME", "--block", "NORTH")


def test_hygiene_gate_rules(cli: Cli) -> None:
    _seed(cli)
    # Low-risk zone: entry without hygiene is logged, not refused.
    entry = cli.ok(
        "biosecurity",
        "entry-log",
        "--zone",
        "HOME",
        "--kind",
        "person",
        "--name",
        "Marwan",
    )["entry"]
    assert entry["hygiene_done"] is False
    # High-risk zone refuses without hygiene.
    err = cli.fails(
        1,
        "biosecurity",
        "entry-log",
        "--zone",
        "EDGE",
        "--kind",
        "person",
        "--name",
        "Visitor",
    )
    assert err["error"] == "illegal_transition"
    cli.ok(
        "biosecurity",
        "entry-log",
        "--zone",
        "EDGE",
        "--kind",
        "person",
        "--name",
        "Visitor",
        "--hygiene-done",
    )
    # Off-estate machinery needs a washdown even in a low zone.
    cli.fails(
        1,
        "biosecurity",
        "entry-log",
        "--zone",
        "HOME",
        "--kind",
        "machinery",
        "--name",
        "Contract harvester",
        "--origin",
        "contractor",
    )
    cli.ok(
        "biosecurity",
        "entry-log",
        "--zone",
        "HOME",
        "--kind",
        "machinery",
        "--name",
        "Contract harvester",
        "--origin",
        "contractor",
        "--hygiene-done",
    )
    entries = cli.ok("biosecurity", "entry-list", "HOME")
    assert entries["count"] == 2
    report = cli.ok("biosecurity", "report")
    assert report["entries_total"] == 3
    assert report["entries_with_hygiene_percent"] == 66.7


def test_confirmed_phylloxera_quarantines_and_lift_needs_clear(
    cli: Cli,
) -> None:
    _seed(cli)
    result = cli.ok(
        "biosecurity",
        "inspect",
        "--zone",
        "HOME",
        "--block",
        "NORTH",
        "--pest",
        "phylloxera",
        "--method",
        "root_dig",
        "--vines-checked",
        "200",
        "--positives",
        "3",
        "--result",
        "confirmed",
        "--on",
        "2023-03-01",
    )["inspection"]
    assert result["zone_quarantined"] is True
    assert result["positive_percent"] == 1.5
    zones = {z["code"]: z for z in cli.ok("biosecurity", "zone-list")["zones"]}
    assert zones["HOME"]["status"] == "quarantined"
    assert zones["HOME"]["quarantined_since"] == "2023-03-01"
    # Quarantined zone now gates entry like a high-risk one.
    cli.fails(
        1,
        "biosecurity",
        "entry-log",
        "--zone",
        "HOME",
        "--kind",
        "person",
        "--name",
        "Marwan",
    )
    # Lifting without a later clear inspection is refused; a clear
    # inspection on the quarantine day itself does not count.
    cli.fails(1, "biosecurity", "zone-lift", "HOME")
    cli.ok(
        "biosecurity",
        "inspect",
        "--zone",
        "HOME",
        "--pest",
        "phylloxera",
        "--vines-checked",
        "200",
        "--on",
        "2023-03-01",
    )
    cli.fails(1, "biosecurity", "zone-lift", "HOME")
    cli.ok(
        "biosecurity",
        "inspect",
        "--zone",
        "HOME",
        "--pest",
        "phylloxera",
        "--vines-checked",
        "400",
        "--on",
        "2023-06-01",
    )
    zone = cli.ok("biosecurity", "zone-lift", "HOME")["zone"]
    assert zone["status"] == "active"
    assert zone["quarantined_since"] is None


def test_inspection_arithmetic_gates(cli: Cli) -> None:
    _seed(cli)
    # Clear with positives, suspect without, positives over checked.
    cli.fails(
        2,
        "biosecurity",
        "inspect",
        "--zone",
        "HOME",
        "--pest",
        "mealybug",
        "--vines-checked",
        "100",
        "--positives",
        "2",
        "--result",
        "clear",
    )
    cli.fails(
        2,
        "biosecurity",
        "inspect",
        "--zone",
        "HOME",
        "--pest",
        "mealybug",
        "--vines-checked",
        "100",
        "--result",
        "suspect",
    )
    cli.fails(
        2,
        "biosecurity",
        "inspect",
        "--zone",
        "HOME",
        "--pest",
        "mealybug",
        "--vines-checked",
        "10",
        "--positives",
        "11",
        "--result",
        "suspect",
    )
    # A block outside the zone cannot be inspected under it.
    cli.fails(
        2,
        "biosecurity",
        "inspect",
        "--zone",
        "EDGE",
        "--block",
        "NORTH",
        "--pest",
        "mealybug",
        "--vines-checked",
        "100",
    )
    # Suspect mealybug does not quarantine; only confirmed
    # phylloxera does.
    result = cli.ok(
        "biosecurity",
        "inspect",
        "--zone",
        "HOME",
        "--pest",
        "mealybug",
        "--vines-checked",
        "100",
        "--positives",
        "5",
        "--result",
        "suspect",
    )["inspection"]
    assert result["zone_quarantined"] is False


def test_station_service_overdue(cli: Cli) -> None:
    _seed(cli)
    station = cli.ok(
        "biosecurity",
        "station-add",
        "FB1",
        "--zone",
        "EDGE",
        "--kind",
        "footbath",
        "--service-interval-days",
        "14",
    )["station"]
    assert station["overdue"] is True  # never serviced
    station = cli.ok(
        "biosecurity",
        "station-service",
        "FB1",
        "--on",
        "2023-01-01",
    )["station"]
    assert station["service_due_on"] == "2023-01-15"
    report = cli.ok("biosecurity", "report")
    # Serviced long ago relative to today: overdue again.
    assert [s["code"] for s in report["overdue_stations"]] == ["FB1"]


def test_plant_material_quarantine(cli: Cli) -> None:
    _seed(cli)
    material = cli.ok(
        "biosecurity",
        "material-add",
        "CUT26",
        "--kind",
        "cuttings",
        "--variety",
        "Syrah",
        "--quantity",
        "5000",
        "--source",
        "Certified nursery",
        "--certificate-ref",
        "PHYTO-2023-118",
        "--quarantine-days",
        "90",
        "--on",
        "2023-01-10",
    )["material"]
    assert material["quarantine_until"] == "2023-04-10"
    assert material["status"] == "in_quarantine"
    # Early release refused even with a clear inspection.
    cli.ok(
        "biosecurity",
        "material-inspect",
        "CUT26",
        "--result",
        "clear",
        "--on",
        "2023-02-01",
    )
    err = cli.fails(
        1,
        "biosecurity",
        "material-release",
        "CUT26",
        "--on",
        "2023-04-09",
    )
    assert err["error"] == "illegal_transition"
    material = cli.ok(
        "biosecurity",
        "material-release",
        "CUT26",
        "--on",
        "2023-04-10",
    )["material"]
    assert material["status"] == "released"
    assert material["released_on"] == "2023-04-10"
    # No certificate reference, no consignment.
    cli.fails(
        2,
        "biosecurity",
        "material-add",
        "CUT27",
        "--kind",
        "cuttings",
        "--quantity",
        "100",
        "--source",
        "Neighbour",
        "--certificate-ref",
        "  ",
    )


def test_material_release_needs_clear_and_reject_flow(cli: Cli) -> None:
    _seed(cli)
    cli.ok(
        "biosecurity",
        "material-add",
        "ROOT26",
        "--kind",
        "rootlings",
        "--quantity",
        "800",
        "--source",
        "Nursery",
        "--certificate-ref",
        "PHYTO-9",
        "--quarantine-days",
        "30",
        "--on",
        "2023-01-01",
    )
    # Quarantine served but never inspected: still refused.
    cli.fails(
        1,
        "biosecurity",
        "material-release",
        "ROOT26",
        "--on",
        "2023-02-15",
    )
    cli.ok(
        "biosecurity",
        "material-inspect",
        "ROOT26",
        "--result",
        "suspect",
        "--on",
        "2023-02-10",
    )
    cli.fails(
        1,
        "biosecurity",
        "material-release",
        "ROOT26",
        "--on",
        "2023-02-15",
    )
    material = cli.ok(
        "biosecurity",
        "material-reject",
        "ROOT26",
        "--status",
        "destroyed",
        "--reason",
        "suspect root galls",
    )["material"]
    assert material["status"] == "destroyed"
    cli.fails(
        1,
        "biosecurity",
        "material-inspect",
        "ROOT26",
        "--result",
        "clear",
    )
    report = cli.ok("biosecurity", "report")
    assert report["material_in_quarantine"] == []
    assert report["unassigned_active_blocks"] == []


def test_incident_lifecycle(cli: Cli) -> None:
    _seed(cli)
    incident = cli.ok(
        "biosecurity",
        "incident-add",
        "INC1",
        "--zone",
        "EDGE",
        "--pest",
        "leafroll_virus",
        "--summary",
        "Symptomatic vines along the boundary row",
        "--on",
        "2023-02-01",
    )["incident"]
    assert incident["status"] == "reported"
    cli.ok(
        "biosecurity",
        "incident-status",
        "INC1",
        "--status",
        "contained",
    )
    cli.ok(
        "biosecurity",
        "incident-status",
        "INC1",
        "--status",
        "monitoring",
    )
    incident = cli.ok(
        "biosecurity",
        "incident-status",
        "INC1",
        "--status",
        "eradicated",
        "--on",
        "2023-09-01",
    )["incident"]
    assert incident["closed_on"] == "2023-09-01"
    # Eradicated is terminal.
    cli.fails(
        1,
        "biosecurity",
        "incident-status",
        "INC1",
        "--status",
        "monitoring",
    )
    report = cli.ok("biosecurity", "report")
    assert report["open_incidents"] == []
    # Duplicate codes conflict; unknown zones are not found.
    cli.fails(
        1,
        "biosecurity",
        "zone-add",
        "home",
        "--name",
        "Copy",
    )
    cli.fails(2, "biosecurity", "entry-list", "NOPE")
