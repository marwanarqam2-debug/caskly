"""DTC shipping permits, recipient/state caps, dry areas and tax."""

from __future__ import annotations

from helpers import Cli


def seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "shipping",
        "permit-add",
        "CA-DTC",
        "--state",
        "CA",
        "--permit-no",
        "CA-12345",
        "--issued",
        "2023-01-01",
        "--expires",
        "2023-12-31",
        "--recipient-cap-l",
        "27",
        "--state-cap-l",
        "90",
        "--tax-percent",
        "7.25",
        "--fee",
        "500",
    )


def ship(cli: Cli, code: str, cases: int, **extra: str) -> dict:
    argv = [
        "shipping",
        "ship-add",
        code,
        "--permit",
        "CA-DTC",
        "--recipient",
        "Jamie Rivera",
        "--zip",
        "94110",
        "--cases",
        str(cases),
        "--value",
        "240",
        "--age-verified",
        "--on",
        "2023-06-01",
    ]
    for key, value in extra.items():
        argv += [f"--{key.replace('_', '-')}", value]
    return cli.ok(*argv)["shipment"]


def test_permit_rules_and_overlap(cli: Cli) -> None:
    seed(cli)
    permit = cli.ok("shipping", "permits", "--on", "2023-06-01")["permits"][0]
    assert permit["status"] == "active"
    assert permit["recipient_cap_l"] == "27"
    assert permit["tax_percent"] == "7.25"
    assert permit["fee"] == "$500.00"
    # Overlapping permit for the same state and channel conflicts.
    err = cli.fails(
        1,
        "shipping",
        "permit-add",
        "CA-DTC-2",
        "--state",
        "CA",
        "--permit-no",
        "CA-999",
        "--issued",
        "2023-06-01",
        "--expires",
        "2024-05-31",
    )
    assert "already covers" in err["message"]
    # A different channel may overlap.
    cli.ok(
        "shipping",
        "permit-add",
        "CA-WS",
        "--state",
        "CA",
        "--channel",
        "wholesale",
        "--permit-no",
        "CA-777",
        "--issued",
        "2023-01-01",
        "--expires",
        "2023-12-31",
    )
    # Bad state, inverted dates and a state cap below recipient cap fail.
    cli.fails(
        2,
        "shipping",
        "permit-add",
        "BAD",
        "--state",
        "California",
        "--permit-no",
        "X",
        "--issued",
        "2023-01-01",
        "--expires",
        "2023-12-31",
    )
    cli.fails(
        2,
        "shipping",
        "permit-add",
        "BAD2",
        "--state",
        "NV",
        "--permit-no",
        "X",
        "--issued",
        "2023-12-31",
        "--expires",
        "2023-01-01",
    )
    cli.fails(
        2,
        "shipping",
        "permit-add",
        "BAD3",
        "--state",
        "NV",
        "--permit-no",
        "X",
        "--issued",
        "2023-01-01",
        "--expires",
        "2023-12-31",
        "--recipient-cap-l",
        "50",
        "--state-cap-l",
        "40",
    )
    # Expiry is derived from the as-of date.
    expired = cli.ok(
        "shipping",
        "permits",
        "--state",
        "CA",
        "--channel",
        "dtc",
        "--on",
        "2024-02-01",
    )["permits"][0]
    assert expired["status"] == "expired"


def test_shipment_caps_tax_and_dry_areas(cli: Cli) -> None:
    seed(cli)
    # 3 cases x 12 x 750 ml = 27 l, exactly the recipient cap.
    first = ship(cli, "SHIP-1", 3)
    assert first["volume_l"] == "27"
    assert first["bottles"] == 36
    assert first["tax"] == "$17.40"  # 7.25% of $240
    assert first["status"] == "planned"
    # One more case to the same recipient breaks the cap.
    err = cli.fails(
        1,
        "shipping",
        "ship-add",
        "SHIP-2",
        "--permit",
        "CA-DTC",
        "--recipient",
        "jamie rivera",
        "--zip",
        "94110",
        "--cases",
        "1",
        "--age-verified",
        "--on",
        "2023-06-02",
    )
    assert "per-recipient cap" in err["message"]
    # Check answers without recording, and names the headroom.
    check = cli.ok(
        "shipping",
        "check",
        "--permit",
        "CA-DTC",
        "--recipient",
        "Jamie Rivera",
        "--zip",
        "94110",
        "--volume-l",
        "9",
        "--age-verified",
        "--on",
        "2023-06-02",
    )
    assert check["eligible"] is False
    assert check["recipient_headroom_l"] == "0"
    # Without age verification nothing may go.
    check = cli.ok(
        "shipping",
        "check",
        "--permit",
        "CA-DTC",
        "--recipient",
        "Other Person",
        "--zip",
        "94110",
        "--volume-l",
        "9",
        "--on",
        "2023-06-02",
    )
    assert check["eligible"] is False
    assert any("age verification" in r for r in check["reasons"])
    # Dry areas block by ZIP prefix until removed.
    cli.ok(
        "shipping",
        "dry-add",
        "--state",
        "CA",
        "--zip-prefix",
        "902",
        "--note",
        "dry county",
    )
    err = cli.fails(
        1,
        "shipping",
        "ship-add",
        "SHIP-3",
        "--permit",
        "CA-DTC",
        "--recipient",
        "Other Person",
        "--zip",
        "90210",
        "--cases",
        "1",
        "--age-verified",
        "--on",
        "2023-06-02",
    )
    assert "dry area" in err["message"]
    cli.ok("shipping", "dry-remove", "--state", "CA", "--zip-prefix", "902")
    assert cli.ok("shipping", "dry", "--state", "CA")["count"] == 0
    # State cap: 27 l used of 90; two more recipients at 27 l fit, a
    # fourth shipment of 27 l would take the state to 108 l.
    ship(cli, "SHIP-4", 3, recipient="Second Person")
    ship(cli, "SHIP-5", 3, recipient="Third Person")
    err = cli.fails(
        1,
        "shipping",
        "ship-add",
        "SHIP-6",
        "--permit",
        "CA-DTC",
        "--recipient",
        "Fourth Person",
        "--zip",
        "94110",
        "--cases",
        "3",
        "--age-verified",
        "--on",
        "2023-06-03",
    )
    assert "state cap" in err["message"]
    # Wrong state for the permit is unusable input.
    cli.fails(
        2,
        "shipping",
        "ship-add",
        "SHIP-7",
        "--permit",
        "CA-DTC",
        "--recipient",
        "Fourth Person",
        "--zip",
        "94110",
        "--state",
        "NV",
        "--cases",
        "1",
        "--age-verified",
        "--on",
        "2023-06-03",
    )


def test_dispatch_rechecks_permit_and_lifecycle(cli: Cli) -> None:
    seed(cli)
    ship(cli, "SHIP-1", 1)
    # Suspending the permit after planning stops dispatch.
    cli.ok(
        "shipping",
        "permit-suspend",
        "CA-DTC",
        "--reason",
        "audit hold",
        "--on",
        "2023-06-02",
    )
    err = cli.fails(1, "shipping", "ship-dispatch", "SHIP-1", "--on", "2023-06-03")
    assert "suspended" in err["message"]
    cli.ok("shipping", "permit-reinstate", "CA-DTC", "--on", "2023-06-04")
    dispatched = cli.ok(
        "shipping",
        "ship-dispatch",
        "SHIP-1",
        "--carrier",
        "CarrierCo",
        "--tracking",
        "TRK-1",
        "--on",
        "2023-06-05",
    )["shipment"]
    assert dispatched["status"] == "shipped"
    assert dispatched["tracking"] == "TRK-1"
    # Delivery cannot predate dispatch.
    cli.fails(2, "shipping", "ship-deliver", "SHIP-1", "--on", "2023-06-04")
    delivered = cli.ok("shipping", "ship-deliver", "SHIP-1", "--on", "2023-06-07")[
        "shipment"
    ]
    assert delivered["status"] == "delivered"
    # A refused shipment frees the recipient's cap headroom.
    ship(cli, "SHIP-2", 2)  # 9 + 18 = 27 l, at cap
    cli.ok("shipping", "ship-dispatch", "SHIP-2", "--on", "2023-06-08")
    refused = cli.ok(
        "shipping",
        "ship-refuse",
        "SHIP-2",
        "--reason",
        "no adult signature",
        "--on",
        "2023-06-09",
    )["shipment"]
    assert refused["status"] == "refused"
    ship(cli, "SHIP-3", 2, on="2023-06-10")
    # Cancel only works while planned; return needs a reason.
    cli.ok("shipping", "ship-cancel", "SHIP-3", "--on", "2023-06-11")
    cli.fails(1, "shipping", "ship-cancel", "SHIP-1", "--on", "2023-06-11")
    cli.fails(2, "shipping", "ship-return", "SHIP-1", "--on", "2023-06-12")
    returned = cli.ok(
        "shipping",
        "ship-return",
        "SHIP-1",
        "--reason",
        "damaged in transit",
        "--on",
        "2023-06-12",
    )["shipment"]
    assert returned["status"] == "returned"


def test_renew_revoke_and_report(cli: Cli) -> None:
    seed(cli)
    ship(cli, "SHIP-1", 2)
    cli.ok("shipping", "ship-dispatch", "SHIP-1", "--on", "2023-06-02")
    cli.ok("shipping", "ship-deliver", "SHIP-1", "--on", "2023-06-04")
    report = cli.ok("shipping", "report", "--year", "2023", "--on", "2023-11-15")
    assert report["totals"]["volume_l"] == "18"
    assert report["totals"]["tax_due"] == "$17.40"
    entry = report["by_permit"][0]
    assert entry["state_cap_used_percent"] == 20.0
    assert entry["recipients"] == 1
    # Expiring within sixty days of 2023-11-15.
    assert report["permits_expiring_within_60_days"][0]["permit"] == "CA-DTC"
    # Renewal must extend; then the permit leaves the expiring list.
    cli.fails(
        2,
        "shipping",
        "permit-renew",
        "CA-DTC",
        "--expires",
        "2023-12-31",
        "--on",
        "2023-11-15",
    )
    renewed = cli.ok(
        "shipping",
        "permit-renew",
        "CA-DTC",
        "--expires",
        "2024-12-31",
        "--fee",
        "550",
        "--on",
        "2023-11-15",
    )["permit"]
    assert renewed["expires_on"] == "2024-12-31"
    assert renewed["fee"] == "$550.00"
    report = cli.ok("shipping", "report", "--year", "2023", "--on", "2023-11-15")
    assert report["permits_expiring_within_60_days"] == []
    # Revocation is terminal and needs a reason.
    cli.fails(2, "shipping", "permit-revoke", "CA-DTC", "--on", "2023-11-16")
    cli.ok(
        "shipping",
        "permit-revoke",
        "CA-DTC",
        "--reason",
        "licence surrendered",
        "--on",
        "2023-11-16",
    )
    cli.fails(
        1,
        "shipping",
        "permit-renew",
        "CA-DTC",
        "--expires",
        "2024-12-31",
        "--on",
        "2023-11-17",
    )
    err = cli.fails(
        1,
        "shipping",
        "ship-add",
        "SHIP-9",
        "--permit",
        "CA-DTC",
        "--recipient",
        "Jamie Rivera",
        "--zip",
        "94110",
        "--cases",
        "1",
        "--age-verified",
        "--on",
        "2023-11-17",
    )
    assert "revoked" in err["message"]
    listed = cli.ok("shipping", "shipments", "--state", "CA", "--year", "2023")
    assert listed["count"] == 1
    shown = cli.ok("shipping", "ship-show", "SHIP-1")["shipment"]
    assert shown["permit"] == "CA-DTC"
