"""Apiary: queenless detection, varroa alerts, withholding, honey."""

from __future__ import annotations

from helpers import Cli


def _seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "apiary",
        "site-add",
        "HEDGE",
        "--name",
        "Hedgerow apiary",
        "--location",
        "North boundary",
    )
    cli.ok(
        "apiary",
        "hive-add",
        "H1",
        "--site",
        "HEDGE",
        "--queen-line",
        "Buckfast",
        "--queen-year",
        "2024",
        "--on",
        "2023-04-01",
    )
    cli.ok(
        "apiary",
        "hive-add",
        "H2",
        "--site",
        "HEDGE",
        "--queen-line",
        "Local",
        "--queen-year",
        "2023",
        "--on",
        "2023-04-01",
    )


def _inspect(cli: Cli, hive: str, on: str, **extra: str) -> dict:
    argv = [
        "apiary",
        "inspect",
        hive,
        "--brood-frames",
        "8",
        "--stores-frames",
        "6",
        "--on",
        on,
    ]
    for key, value in extra.items():
        argv += [f"--{key.replace('_', '-')}", value]
    return cli.ok(*argv)


def test_queenless_detection_and_recovery(cli: Cli) -> None:
    _seed(cli)
    seen = cli.ok(
        "apiary",
        "inspect",
        "H1",
        "--queen-seen",
        "--brood-frames",
        "8",
        "--stores-frames",
        "6",
        "--on",
        "2023-05-01",
    )
    assert seen["hive"]["status"] == "active"
    # Neither queen nor eggs: the hive reads queenless.
    lost = _inspect(cli, "H1", "2023-05-20")
    assert lost["hive"]["status"] == "queenless"
    report = cli.ok("apiary", "report", "--on", "2023-05-21")
    assert report["queenless"] == ["H1"]
    # Eggs alone mean she was laying within three days: active again.
    back = cli.ok(
        "apiary",
        "inspect",
        "H1",
        "--eggs-seen",
        "--brood-frames",
        "7",
        "--stores-frames",
        "6",
        "--on",
        "2023-05-27",
    )
    assert back["hive"]["status"] == "active"


def test_varroa_alert_clears_on_treatment(cli: Cli) -> None:
    _seed(cli)
    hot = cli.ok(
        "apiary",
        "inspect",
        "H1",
        "--queen-seen",
        "--brood-frames",
        "8",
        "--stores-frames",
        "6",
        "--varroa-per-100",
        "4.5",
        "--on",
        "2023-08-01",
    )
    assert hot["inspection"]["varroa_alert"] is True
    report = cli.ok("apiary", "report", "--on", "2023-08-02")
    assert report["varroa_alerts"] == ["H1"]
    treated = cli.ok(
        "apiary",
        "treat",
        "H1",
        "--product",
        "formic_acid",
        "--withholding-days",
        "14",
        "--on",
        "2023-08-03",
    )
    assert treated["hive"]["varroa_alert"] is False
    assert treated["treatment"]["withholding_until"] == "2023-08-17"
    # A later low count keeps the alert off; a new high one re-arms it.
    _inspect(cli, "H1", "2023-09-01", varroa_per_100="1.2")
    assert cli.ok("apiary", "show", "H1")["hive"]["varroa_alert"] is False
    cli.ok(
        "apiary",
        "inspect",
        "H1",
        "--queen-seen",
        "--brood-frames",
        "6",
        "--stores-frames",
        "8",
        "--varroa-per-100",
        "3",
        "--on",
        "2023-10-01",
    )
    assert cli.ok("apiary", "show", "H1")["hive"]["varroa_alert"] is True


def test_harvest_rules(cli: Cli) -> None:
    _seed(cli)
    cli.ok("apiary", "supers", "H1", "--change", "3")
    # Cannot harvest more supers than are on.
    cli.fails(
        1,
        "apiary",
        "harvest",
        "H1",
        "--supers",
        "4",
        "--honey-kg",
        "40",
        "--on",
        "2023-08-10",
    )
    taken = cli.ok(
        "apiary",
        "harvest",
        "H1",
        "--supers",
        "2",
        "--honey-kg",
        "24.5",
        "--on",
        "2023-08-10",
    )
    assert taken["harvest"]["kg_per_super"] == "12.25"
    assert taken["hive"]["supers_on"] == 1
    assert taken["hive"]["honey_kg_total"] == "24.5"
    # Treatment withholding blocks the next harvest.
    cli.ok(
        "apiary",
        "treat",
        "H1",
        "--product",
        "amitraz",
        "--withholding-days",
        "30",
        "--on",
        "2023-08-15",
    )
    cli.fails(
        1,
        "apiary",
        "harvest",
        "H1",
        "--supers",
        "1",
        "--honey-kg",
        "10",
        "--on",
        "2023-09-01",
    )
    ok = cli.ok(
        "apiary",
        "harvest",
        "H1",
        "--supers",
        "1",
        "--honey-kg",
        "11",
        "--on",
        "2023-09-14",
    )
    assert ok["hive"]["supers_on"] == 0
    # Queenless hives keep their stores.
    cli.ok("apiary", "supers", "H2", "--change", "2")
    _inspect(cli, "H2", "2023-08-20")
    cli.fails(
        1,
        "apiary",
        "harvest",
        "H2",
        "--supers",
        "1",
        "--honey-kg",
        "9",
        "--on",
        "2023-08-25",
    )
    # Removing more supers than present is refused.
    cli.fails(1, "apiary", "supers", "H2", "--change", "-3")


def test_queen_events_and_hive_end(cli: Cli) -> None:
    _seed(cli)
    _inspect(cli, "H2", "2023-05-01")
    assert cli.ok("apiary", "show", "H2")["hive"]["status"] == "queenless"
    requeened = cli.ok(
        "apiary",
        "queen-event",
        "H2",
        "--event",
        "requeened",
        "--queen-line",
        "Carniolan",
        "--queen-year",
        "2023",
        "--on",
        "2023-05-10",
    )
    assert requeened["hive"]["status"] == "active"
    assert requeened["hive"]["queen_line"] == "Carniolan"
    assert requeened["hive"]["queen_year"] == 2023
    cli.ok(
        "apiary",
        "queen-event",
        "H1",
        "--event",
        "swarm",
        "--on",
        "2023-05-15",
    )
    ended = cli.ok(
        "apiary",
        "hive-end",
        "H1",
        "--status",
        "dead",
        "--reason",
        "winter loss, isolation starvation",
        "--on",
        "2023-02-01",
    )
    assert ended["hive"]["status"] == "dead"
    assert ended["hive"]["supers_on"] == 0
    # A dead hive's book is closed.
    cli.fails(
        1,
        "apiary",
        "inspect",
        "H1",
        "--brood-frames",
        "0",
        "--stores-frames",
        "0",
        "--on",
        "2023-02-10",
    )
    cli.fails(
        1,
        "apiary",
        "hive-end",
        "H1",
        "--status",
        "removed",
        "--reason",
        "again",
    )
    report = cli.ok("apiary", "report", "--on", "2023-02-15")
    assert report["dead"] == 1
    assert report["loss_percent"] == 50.0


def test_overdue_and_listing(cli: Cli) -> None:
    _seed(cli)
    cli.ok(
        "apiary",
        "inspect",
        "H1",
        "--queen-seen",
        "--brood-frames",
        "8",
        "--stores-frames",
        "6",
        "--on",
        "2023-05-01",
    )
    report = cli.ok("apiary", "report", "--on", "2023-07-01")
    # H1 last seen 61 days ago, H2 never: both overdue.
    assert sorted(report["inspection_overdue"]) == ["H1", "H2"]
    listed = cli.ok("apiary", "list", "--site", "HEDGE", "--on", "2023-05-02")
    assert listed["count"] == 2
    h1 = [h for h in listed["hives"] if h["code"] == "H1"][0]
    assert h1["days_since_inspection"] == 1
    assert h1["inspection_overdue"] is False
    cli.fails(2, "apiary", "show", "NOPE")
    cli.fails(
        1,
        "apiary",
        "hive-add",
        "H1",
        "--site",
        "HEDGE",
        "--on",
        "2023-04-02",
    )
    # Inspection before establishment is nonsense input.
    cli.fails(
        2,
        "apiary",
        "inspect",
        "H2",
        "--brood-frames",
        "1",
        "--stores-frames",
        "1",
        "--on",
        "2023-03-01",
    )
