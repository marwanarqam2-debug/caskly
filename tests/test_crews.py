"""Harvest crews: shifts, piece/hourly/mixed pay and productivity."""

from __future__ import annotations

from helpers import Cli


def seed_crew(cli: Cli) -> None:
    cli.seed_vineyard()
    cli.ok("crew", "add", "ALPHA", "--name", "Alpha pickers", "--leader", "Sam")
    cli.ok("crew", "member", "ALPHA", "--name", "Ana")
    cli.ok("crew", "member", "ALPHA", "--name", "Ben")
    cli.ok("crew", "member", "ALPHA", "--name", "Sam", "--role", "supervisor")


def test_piece_pay_capped_by_pick_weight(cli: Cli) -> None:
    seed_crew(cli)
    pick = cli.ok(
        "harvest",
        "add",
        "--block",
        "NORTH",
        "--planting",
        "1",
        "--on",
        "2023-09-20",
        "--kg",
        "1000",
        "--brix",
        "24.8",
    )
    pick_id = pick.get("pick", pick).get("id", 1)
    shift = cli.ok(
        "crew",
        "shift",
        "ALPHA",
        "--block",
        "NORTH",
        "--on",
        "2023-09-20",
        "--start",
        "06:00",
        "--end",
        "14:00",
        "--break-minutes",
        "30",
        "--pay-basis",
        "piece",
        "--piece-rate",
        "0.20",
        "--pick",
        str(pick_id),
    )["shift"]
    assert shift["net_minutes"] == 450
    entry = cli.ok(
        "crew",
        "entry",
        str(shift["id"]),
        "--member",
        "Ana",
        "--kg",
        "600",
        "--bins",
        "30",
    )["entry"]
    assert entry["gross"] == "$120.00"
    assert entry["kg_per_hour"] == 80.0
    # claiming more than the pick weighed is refused
    err = cli.fails(
        1, "crew", "entry", str(shift["id"]), "--member", "Ben", "--kg", "500"
    )
    assert "weighed" in err["message"]
    cli.ok("crew", "entry", str(shift["id"]), "--member", "Ben", "--kg", "400")
    cli.fails(1, "crew", "entry", str(shift["id"]), "--member", "Ana", "--kg", "1")
    closed = cli.ok("crew", "close", str(shift["id"]), "--min-hourly", "20")["shift"]
    assert closed["gross"] == "$200.00"
    assert closed["cost_per_kg"] == "$0.20"
    assert closed["claimed_share_pct"] == 100.0
    # Ana: $120 / 7.5h = $16/h, Ben: $80 / 7.5h = $10.67/h, both below $20
    assert {b["member_name"] for b in closed["below_floor"]} == {"Ana", "Ben"}
    cli.fails(1, "crew", "entry", str(shift["id"]), "--member", "Sam", "--kg", "1")
    paid = cli.ok(
        "crew",
        "pay",
        str(shift["id"]),
        "--on",
        "2023-09-25",
        "--reference",
        "PAY-101",
    )["shift"]
    assert paid["status"] == "paid"
    cli.fails(
        1,
        "crew",
        "pay",
        str(shift["id"]),
        "--on",
        "2023-09-26",
        "--reference",
        "PAY-102",
    )


def test_mixed_pay_takes_the_greater(cli: Cli) -> None:
    seed_crew(cli)
    shift = cli.ok(
        "crew",
        "shift",
        "ALPHA",
        "--block",
        "NORTH",
        "--on",
        "2023-09-21",
        "--start",
        "06:00",
        "--end",
        "10:00",
        "--pay-basis",
        "mixed",
        "--piece-rate",
        "0.20",
        "--hourly-rate",
        "15",
    )["shift"]
    # Ana picks little: hourly floor $60 beats piece $20
    ana = cli.ok("crew", "entry", str(shift["id"]), "--member", "Ana", "--kg", "100")[
        "entry"
    ]
    assert ana["piece_cents"] == 2000
    assert ana["hourly_cents"] == 6000
    assert ana["gross"] == "$60.00"
    # Ben picks a lot: piece $160 beats hourly, plus bonus less deduction
    ben = cli.ok(
        "crew",
        "entry",
        str(shift["id"]),
        "--member",
        "Ben",
        "--kg",
        "800",
        "--bonus",
        "10",
        "--deduction",
        "5",
    )["entry"]
    assert ben["gross"] == "$165.00"
    # supervisor on part hours
    sam = cli.ok("crew", "entry", str(shift["id"]), "--member", "Sam", "--hours", "2")[
        "entry"
    ]
    assert sam["gross"] == "$30.00"


def test_shift_guards(cli: Cli) -> None:
    seed_crew(cli)
    shift = cli.ok(
        "crew",
        "shift",
        "ALPHA",
        "--block",
        "NORTH",
        "--on",
        "2023-09-22",
        "--start",
        "06:00",
        "--end",
        "12:00",
        "--pay-basis",
        "hourly",
        "--hourly-rate",
        "15",
    )["shift"]
    err = cli.fails(
        1,
        "crew",
        "shift",
        "ALPHA",
        "--block",
        "NORTH",
        "--on",
        "2023-09-22",
        "--start",
        "11:00",
        "--end",
        "15:00",
        "--pay-basis",
        "hourly",
        "--hourly-rate",
        "15",
    )
    assert "overlapping" in err["message"]
    cli.fails(
        2,
        "crew",
        "shift",
        "ALPHA",
        "--block",
        "NORTH",
        "--on",
        "2023-09-23",
        "--start",
        "12:00",
        "--end",
        "06:00",
        "--hourly-rate",
        "15",
    )
    cli.fails(
        2,
        "crew",
        "shift",
        "ALPHA",
        "--block",
        "NORTH",
        "--on",
        "2023-09-23",
        "--start",
        "06:00",
        "--end",
        "12:00",
        "--pay-basis",
        "piece",
    )
    err = cli.fails(1, "crew", "close", str(shift["id"]))
    assert "no entries" in err["message"]
    err = cli.fails(1, "crew", "deactivate", "ALPHA")
    assert "open shift" in err["message"]
    cli.ok("crew", "cancel", str(shift["id"]))
    cli.ok("crew", "deactivate", "ALPHA")
    cli.fails(1, "crew", "member", "ALPHA", "--name", "Dee")
    cli.ok("crew", "activate", "ALPHA")
    cli.fails(1, "crew", "member", "ALPHA", "--name", "ana")


def test_member_leave_and_report(cli: Cli) -> None:
    seed_crew(cli)
    for day, kg in (("2023-09-20", "500"), ("2023-09-21", "700")):
        shift = cli.ok(
            "crew",
            "shift",
            "ALPHA",
            "--block",
            "NORTH",
            "--on",
            day,
            "--start",
            "06:00",
            "--end",
            "14:00",
            "--pay-basis",
            "piece",
            "--piece-rate",
            "0.20",
        )["shift"]
        cli.ok("crew", "entry", str(shift["id"]), "--member", "Ana", "--kg", kg)
        cli.ok("crew", "close", str(shift["id"]))
    report = cli.ok("crew", "report", "--season", "2023", "--min-hourly", "20")
    assert report["shifts"] == 2
    assert report["total_kg"] == "1200"
    assert report["total_gross"] == "$240.00"
    assert report["unpaid_gross"] == "$240.00"
    assert report["overall_cost_per_kg"] == "$0.20"
    assert report["by_crew"][0]["name"] == "ALPHA"
    assert report["by_block"][0]["name"] == "NORTH"
    ana = next(m for m in report["by_member"] if m["name"] == "Ana")
    assert ana["kg_per_hour"] == 75.0
    assert len(report["below_floor"]) == 2
    crew = cli.ok("crew", "show", "ALPHA")["crew"]
    ben_id = next(m["id"] for m in crew["members"] if m["name"] == "Ben")
    cli.ok("crew", "leave", str(ben_id), "--on", "2023-10-01")
    cli.fails(1, "crew", "leave", str(ben_id))
    listing = cli.ok("crew", "shifts", "--status", "closed")["shifts"]
    assert len(listing) == 2
