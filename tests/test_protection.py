"""Scouting and spray withholding rules."""

from __future__ import annotations

from helpers import Cli


def _spray_applied(cli: Cli) -> int:
    planned = cli.ok(
        "spray",
        "plan",
        "--block",
        "NORTH",
        "--on",
        "2023-08-20",
        "--product",
        "Sulfur WG",
        "--active-ingredient",
        "sulfur",
        "--target",
        "powdery mildew",
        "--rate-l-per-ha",
        "3.5",
        "--withholding-days",
        "14",
    )["spray"]
    applied = cli.ok(
        "spray",
        "apply",
        str(planned["id"]),
        "--on",
        "2023-08-21",
        "--operator",
        "sam",
    )["spray"]
    assert applied["clearance_on"] == "2023-09-04"
    assert applied["rate_l_per_ha"] == "3.5"
    return int(planned["id"])


def test_scout_add_list_summary(cli: Cli) -> None:
    cli.seed_vineyard()
    obs = cli.ok(
        "scout",
        "add",
        "--block",
        "NORTH",
        "--planting",
        "1",
        "--on",
        "2023-07-15",
        "--category",
        "disease",
        "--subject",
        "powdery mildew",
        "--severity",
        "3",
        "--incidence-pct",
        "12.5",
        "--stage",
        "veraison",
        "--scout",
        "lee",
    )["observation"]
    assert obs["incidence_pct"] == "12.5"
    assert obs["block_code"] == "NORTH"
    cli.ok(
        "scout",
        "add",
        "--block",
        "NORTH",
        "--on",
        "2023-07-16",
        "--category",
        "pest",
        "--subject",
        "leafhopper",
        "--severity",
        "1",
    )
    severe = cli.ok("scout", "list", "--min-severity", "2")["observations"]
    assert len(severe) == 1
    summary = cli.ok("scout", "summary", "--since", "2023-07-01")
    assert summary["by_block"][0]["max_severity"] == 3
    assert summary["by_subject"][0]["subject"] == "powdery mildew"


def test_scout_validation(cli: Cli) -> None:
    cli.seed_vineyard()
    # Severe observations need notes.
    cli.fails(
        2,
        "scout",
        "add",
        "--block",
        "NORTH",
        "--on",
        "2023-07-15",
        "--category",
        "disease",
        "--subject",
        "botrytis",
        "--severity",
        "5",
    )
    cli.ok(
        "scout",
        "add",
        "--block",
        "NORTH",
        "--on",
        "2023-07-15",
        "--category",
        "disease",
        "--subject",
        "botrytis",
        "--severity",
        "5",
        "--notes",
        "cluster rot after rain",
    )
    # Planting must belong to the block.
    cli.ok("block", "add", "SOUTH", "--name", "South", "--area-ha", "1")
    cli.fails(
        2,
        "scout",
        "add",
        "--block",
        "SOUTH",
        "--planting",
        "1",
        "--on",
        "2023-07-15",
        "--category",
        "pest",
        "--subject",
        "moth",
        "--severity",
        "1",
    )


def test_spray_lifecycle_and_withholding(cli: Cli) -> None:
    cli.seed_vineyard()
    spray_id = _spray_applied(cli)
    # Inside the withholding period: negative answer, exit 1.
    err = cli.fails(1, "spray", "check", "--block", "NORTH", "--on", "2023-09-03")
    assert err["error"] == "withholding_period"
    assert "2023-09-04" in err["message"]
    # Clearance day itself is allowed.
    ok = cli.ok("spray", "check", "--block", "NORTH", "--on", "2023-09-04")
    assert ok["harvest_clear"] is True
    # Applied sprays cannot re-apply or cancel.
    cli.fails(1, "spray", "apply", str(spray_id), "--on", "2023-08-22")
    cli.fails(1, "spray", "cancel", str(spray_id))
    listed = cli.ok("spray", "list", "--status", "applied")["sprays"]
    assert len(listed) == 1
    shown = cli.ok("spray", "show", str(spray_id))["spray"]
    assert shown["operator"] == "sam"


def test_spray_duplicate_and_cancel(cli: Cli) -> None:
    cli.seed_vineyard()
    _spray_applied(cli)
    second = cli.ok(
        "spray",
        "plan",
        "--block",
        "NORTH",
        "--on",
        "2023-08-21",
        "--product",
        "sulfur wg",
        "--withholding-days",
        "14",
    )["spray"]
    err = cli.fails(1, "spray", "apply", str(second["id"]), "--on", "2023-08-21")
    assert err["error"] == "conflict"
    cancelled = cli.ok("spray", "cancel", str(second["id"]))["spray"]
    assert cancelled["status"] == "cancelled"
    assert cancelled["clearance_on"] is None


def test_restrictions_report(cli: Cli) -> None:
    cli.seed_vineyard()
    _spray_applied(cli)
    report = cli.ok("spray", "restrictions", "--on", "2023-08-25")
    north = report["blocks"][0]
    assert north["block"] == "NORTH"
    assert north["harvest_clear"] is False
    assert north["restrictions"][0]["days_remaining"] == 10
    later = cli.ok("spray", "restrictions", "--on", "2023-09-10")
    assert later["blocks"][0]["harvest_clear"] is True
