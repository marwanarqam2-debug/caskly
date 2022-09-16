"""Wine shows: entries, fee gates, sample shipping and medals."""

from __future__ import annotations

from helpers import Cli
from test_sales import stocked


def add_show(cli: Cli, code: str = "IWSC26", **overrides: str) -> dict:
    argv = [
        "show",
        "add",
        code,
        "--name",
        overrides.get("name", "International Wine Challenge"),
        "--region",
        "London",
        "--entry-deadline",
        overrides.get("deadline", "2026-03-01"),
        "--judging-on",
        overrides.get("judging", "2026-04-10"),
        "--entry-fee",
        overrides.get("fee", "85"),
        "--bottles",
        overrides.get("bottles", "4"),
    ]
    for flag in ("gold", "silver", "bronze"):
        if flag in overrides:
            argv += [f"--{flag}", overrides[flag]]
    return cli.ok(*argv)["show"]


def enter(cli: Cli, code: str = "IWSC26", class_name: str = "Cabernet") -> dict:
    return cli.ok(
        "show",
        "enter",
        code,
        "--stock",
        "BOT1",
        "--class",
        class_name,
        "--on",
        "2026-02-01",
    )["entry"]


def test_show_validation(cli: Cli) -> None:
    stocked(cli, cases=10)
    # Judging before the deadline and inverted medal bands refuse.
    cli.fails(
        2,
        "show",
        "add",
        "BAD1",
        "--name",
        "Bad",
        "--entry-deadline",
        "2026-03-01",
        "--judging-on",
        "2026-02-01",
    )
    cli.fails(
        2,
        "show",
        "add",
        "BAD2",
        "--name",
        "Bad",
        "--entry-deadline",
        "2026-03-01",
        "--judging-on",
        "2026-04-01",
        "--gold",
        "90",
        "--silver",
        "92",
    )
    show = add_show(cli)
    assert show["status"] == "open"
    assert show["entry_fee"] == "$85.00"
    assert show["gold_threshold"] == "95"
    # Duplicate code conflicts.
    cli.fails(
        1,
        "show",
        "add",
        "iwsc26",
        "--name",
        "Again",
        "--entry-deadline",
        "2026-03-01",
        "--judging-on",
        "2026-04-10",
    )


def test_entry_deadline_and_duplicates(cli: Cli) -> None:
    stocked(cli, cases=10)
    add_show(cli)
    entry = enter(cli)
    assert entry["status"] == "entered"
    assert entry["fee_outstanding"] == "$85.00"
    assert entry["lot_vintage"] == 2026
    # Same stock, same class: refused. A second class is fine.
    cli.fails(
        1,
        "show",
        "enter",
        "IWSC26",
        "--stock",
        "BOT1",
        "--class",
        "cabernet",
        "--on",
        "2026-02-02",
    )
    second = enter(cli, class_name="Bordeaux Blend")
    assert second["id"] != entry["id"]
    # After the deadline entries refuse.
    cli.fails(
        1,
        "show",
        "enter",
        "IWSC26",
        "--stock",
        "BOT1",
        "--class",
        "Reserve",
        "--on",
        "2026-03-02",
    )
    # Unknown stock / show are unusable input.
    cli.fails(
        2,
        "show",
        "enter",
        "IWSC26",
        "--stock",
        "NOPE",
        "--class",
        "Reserve",
        "--on",
        "2026-02-02",
    )
    cli.fails(2, "show", "show", "NOPE")


def test_fee_gate_and_shipping_breaks_cases(cli: Cli) -> None:
    stocked(cli, cases=10)  # 10 cases, 0 loose bottles
    add_show(cli)
    entry = enter(cli)
    # Unpaid fee blocks shipping.
    cli.fails(1, "show", "ship", "IWSC26", "--entry", str(entry["id"]))
    # Partial payment still blocks; overpayment refuses.
    paid = cli.ok(
        "show", "pay", "IWSC26", "--entry", str(entry["id"]), "--amount", "40"
    )["entry"]
    assert paid["fee_outstanding"] == "$45.00"
    cli.fails(
        2,
        "show",
        "pay",
        "IWSC26",
        "--entry",
        str(entry["id"]),
        "--amount",
        "50",
    )
    cli.fails(1, "show", "ship", "IWSC26", "--entry", str(entry["id"]))
    cli.ok("show", "pay", "IWSC26", "--entry", str(entry["id"]), "--amount", "45")
    shipped = cli.ok(
        "show",
        "ship",
        "IWSC26",
        "--entry",
        str(entry["id"]),
        "--on",
        "2026-02-20",
    )["entry"]
    assert shipped["status"] == "shipped"
    assert shipped["bottles_sent"] == 4
    stock = cli.ok("stock", "show", "BOT1")["stock"]
    # One case broken: 9 cases + 8 loose.
    assert stock["cases_on_hand"] == 9
    assert stock["loose_bottles"] == 8
    # Shipped entries cannot withdraw or ship again.
    cli.fails(1, "show", "withdraw", "IWSC26", "--entry", str(entry["id"]))
    cli.fails(1, "show", "ship", "IWSC26", "--entry", str(entry["id"]))


def test_waiver_and_withdraw(cli: Cli) -> None:
    stocked(cli, cases=10)
    add_show(cli)
    entry = enter(cli)
    waived = cli.ok(
        "show",
        "waive",
        "IWSC26",
        "--entry",
        str(entry["id"]),
        "--reason",
        "sponsor comp",
    )["entry"]
    assert waived["fee_waived"] is True
    shipped = cli.ok(
        "show", "ship", "IWSC26", "--entry", str(entry["id"]), "--on", "2026-02-20"
    )["entry"]
    assert shipped["status"] == "shipped"
    # A paid entry cannot be waived after the fact.
    second = enter(cli, class_name="Bordeaux Blend")
    cli.ok("show", "pay", "IWSC26", "--entry", str(second["id"]), "--amount", "10")
    cli.fails(
        1,
        "show",
        "waive",
        "IWSC26",
        "--entry",
        str(second["id"]),
        "--reason",
        "too late",
    )
    # Withdrawing frees the class for a fresh entry.
    withdrawn = cli.ok(
        "show",
        "withdraw",
        "IWSC26",
        "--entry",
        str(second["id"]),
        "--reason",
        "not ready",
    )["entry"]
    assert withdrawn["status"] == "withdrawn"
    again = enter(cli, class_name="Bordeaux Blend")
    assert again["status"] == "entered"


def test_insufficient_bottles_respects_reservations(cli: Cli) -> None:
    stocked(cli, cases=1)  # 12 bottles total
    add_show(cli, bottles="13")
    entry = enter(cli)
    cli.ok("show", "pay", "IWSC26", "--entry", str(entry["id"]), "--amount", "85")
    result = cli.fails(1, "show", "ship", "IWSC26", "--entry", str(entry["id"]))
    assert "12 bottles available" in result["message"]


def test_judging_medals_and_trophy(cli: Cli) -> None:
    stocked(cli, cases=10)
    add_show(cli)
    entries = []
    for class_name in ("Cabernet", "Bordeaux Blend", "Reserve", "Estate"):
        entry = enter(cli, class_name=class_name)
        cli.ok(
            "show",
            "pay",
            "IWSC26",
            "--entry",
            str(entry["id"]),
            "--amount",
            "85",
        )
        cli.ok(
            "show",
            "ship",
            "IWSC26",
            "--entry",
            str(entry["id"]),
            "--on",
            "2026-02-20",
        )
        entries.append(entry)
    # Results before judging day refuse.
    cli.fails(
        1,
        "show",
        "judge",
        "IWSC26",
        "--entry",
        str(entries[0]["id"]),
        "--score",
        "96",
        "--on",
        "2026-04-01",
    )
    # Trophy needs gold.
    cli.fails(
        2,
        "show",
        "judge",
        "IWSC26",
        "--entry",
        str(entries[1]["id"]),
        "--score",
        "91",
        "--trophy",
        "--on",
        "2026-04-10",
    )
    scores = ["96.5", "91", "86", "80"]
    medals = []
    for entry, score in zip(entries, scores, strict=True):
        argv = [
            "show",
            "judge",
            "IWSC26",
            "--entry",
            str(entry["id"]),
            "--score",
            score,
            "--on",
            "2026-04-10",
        ]
        if score == "96.5":
            argv.append("--trophy")
        judged = cli.ok(*argv)["entry"]
        medals.append(judged["medal"])
    assert medals == ["gold", "silver", "bronze", "none"]
    show = cli.ok("show", "show", "IWSC26")["show"]
    # Every shipped entry judged: the show itself is judged.
    assert show["status"] == "judged"
    assert show["medals"] == {"gold": 1, "silver": 1, "bronze": 1, "none": 1}
    assert show["trophies"] == 1
    assert show["fees_outstanding"] == "$0.00"


def test_custom_thresholds(cli: Cli) -> None:
    stocked(cli, cases=10)
    add_show(cli, code="LOCAL26", gold="90", silver="85", bronze="80")
    entry = enter(cli, code="LOCAL26")
    cli.ok("show", "pay", "LOCAL26", "--entry", str(entry["id"]), "--amount", "85")
    cli.ok("show", "ship", "LOCAL26", "--entry", str(entry["id"]), "--on", "2026-02-20")
    judged = cli.ok(
        "show",
        "judge",
        "LOCAL26",
        "--entry",
        str(entry["id"]),
        "--score",
        "90",
        "--on",
        "2026-04-10",
    )["entry"]
    assert judged["medal"] == "gold"


def test_close_cancel_and_report(cli: Cli) -> None:
    stocked(cli, cases=10)
    add_show(cli)
    entry = enter(cli)
    # Cancelling with only unshipped entries works, with a reason.
    add_show(cli, code="DEAD26")
    cancelled = cli.ok("show", "cancel", "DEAD26", "--reason", "show folded")["show"]
    assert cancelled["status"] == "cancelled"
    cli.fails(
        1,
        "show",
        "enter",
        "DEAD26",
        "--stock",
        "BOT1",
        "--class",
        "Cabernet",
        "--on",
        "2026-02-01",
    )
    # A shipped entry blocks cancellation.
    cli.ok("show", "pay", "IWSC26", "--entry", str(entry["id"]), "--amount", "85")
    cli.ok("show", "ship", "IWSC26", "--entry", str(entry["id"]), "--on", "2026-02-20")
    cli.fails(1, "show", "cancel", "IWSC26", "--reason", "changed mind")
    closed = cli.ok("show", "close", "IWSC26")["show"]
    assert closed["status"] == "closed"
    cli.ok(
        "show",
        "judge",
        "IWSC26",
        "--entry",
        str(entry["id"]),
        "--score",
        "93",
        "--on",
        "2026-04-10",
    )
    report = cli.ok("show", "report", "--as-of", "2026-05-01")
    assert report["show_count"] == 2
    assert report["entries"] == 1
    assert report["judged"] == 1
    assert report["medals"]["silver"] == 1
    assert report["medal_rate_pct"] == 100.0
    assert report["best_scores"][0]["score"] == "93"
    assert report["fees"] == "$85.00"
    listed = cli.ok("show", "list", "--status", "judged")
    assert listed["count"] == 1


def test_deadline_warnings(cli: Cli) -> None:
    stocked(cli, cases=10)
    add_show(cli)
    enter(cli)
    show = cli.ok("show", "show", "IWSC26", "--as-of", "2026-02-25")["show"]
    assert show["days_to_deadline"] == 4
    assert any("not yet shipped" in w for w in show["warnings"])
    assert any("fees outstanding" in w for w in show["warnings"])
    report = cli.ok("show", "report", "--as-of", "2026-02-25")
    assert report["upcoming_deadlines"][0]["code"] == "IWSC26"
    assert report["warnings"]
