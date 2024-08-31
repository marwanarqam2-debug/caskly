"""Re-corking clinics: verdict gate, topping cap, clearing releases."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli

from caskly.recork import topping_ml_per_bottle


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.ok("init")
    c.ok(
        "library",
        "add",
        "LIB1",
        "--wine",
        "Estate Cabernet",
        "--vintage",
        "2015",
        "--bottles",
        "120",
        "--location",
        "Cellar B",
        "--estimate",
        "85",
        "--release-not-before",
        "2023-01-01",
        "--on",
        "2017-06-01",
    )
    return c


def make_recork_due(cli: Cli) -> None:
    cli.ok(
        "library",
        "inspect",
        "LIB1",
        "--sampled",
        "20",
        "--seeping",
        "3",
        "--ullage-mm",
        "18",
        "--on",
        "2023-02-01",
    )


def book(cli: Cli, code: str = "RC1", expect: int = 0, **over: str) -> dict[str, Any]:
    args = {
        "--holding": "LIB1",
        "--bottles": "60",
        "--provider": "Clinic Co",
        "--quoted-per-bottle": "12",
        "--promised-on": "2023-03-15",
        "--on": "2023-02-05",
    }
    args.update({("--" + k.replace("_", "-")): v for k, v in over.items()})
    argv = ["recork", "book", code]
    for key, value in args.items():
        if value:
            argv += [key, value]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def test_topping_arithmetic() -> None:
    assert topping_ml_per_bottle(0, 60) == 0
    assert topping_ml_per_bottle(1800, 60) == 30
    assert topping_ml_per_bottle(100, 3) == 33
    assert topping_ml_per_bottle(101, 2) == 51  # half rounds up
    assert topping_ml_per_bottle(500, 0) == 0


def test_booking_requires_recork_due_verdict(cli: Cli) -> None:
    err = book(cli, expect=2)
    assert "re-cork-due" in err["message"]
    make_recork_due(cli)
    err = book(cli, bottles="200", expect=2)
    assert "passes the 120" in err["message"]
    clinic = book(cli)["clinic"]
    assert clinic["status"] == "booked"
    assert clinic["quoted"] == "$720.00"
    err = book(cli, "RC2", expect=2)
    assert "already has open clinic" in err["message"]


def test_certify_gates(cli: Cli) -> None:
    make_recork_due(cli)
    book(cli)
    cli.ok("recork", "start", "RC1", "--on", "2023-02-10")
    base = [
        "recork",
        "certify",
        "RC1",
        "--passed",
        "57",
        "--condemned",
        "3",
        "--topping-vintage",
        "2022",
        "--topping-l",
        "1.7",
        "--cork-lot",
        "CORK-9",
        "--actual",
        "760",
        "--on",
        "2023-02-20",
    ]
    err = cli.fails(2, *base[:5], "--condemned", "2", *base[7:])
    assert "account for" in err["message"]
    argv = list(base)
    argv[argv.index("2022")] = "2010"
    err = cli.fails(2, *argv)
    assert "older than the holding" in err["message"]
    argv = list(base)
    argv[argv.index("1.7")] = "4.0"  # 70ml a bottle, over the 60 cap
    err = cli.fails(2, *argv)
    assert "condemnation" in err["message"]
    argv = list(base)
    argv[argv.index("760")] = "950"  # ceiling is 125% of $720 = $900
    err = cli.fails(2, *argv)
    assert "passes the ceiling" in err["message"]
    clinic = cli.ok(*base)["clinic"]
    assert clinic["status"] == "certified"
    assert clinic["topping_ml_per_bottle"] == 30
    assert clinic["pass_rate_pct"] == 95.0


def test_return_clears_verdict_and_unblocks_release(cli: Cli) -> None:
    make_recork_due(cli)
    book(cli)
    cli.ok("recork", "start", "RC1", "--on", "2023-02-10")
    cli.ok(
        "recork",
        "certify",
        "RC1",
        "--passed",
        "57",
        "--condemned",
        "3",
        "--topping-vintage",
        "2022",
        "--topping-l",
        "1.7",
        "--cork-lot",
        "CORK-9",
        "--actual",
        "760",
        "--on",
        "2023-02-20",
    )
    # Still blocked until the bottles are home.
    cli.fails(
        2,
        "library",
        "release",
        "LIB1",
        "--bottles",
        "6",
        "--price",
        "95",
        "--channel",
        "club",
        "--on",
        "2023-02-21",
    )
    clinic = cli.ok("recork", "return", "RC1", "--on", "2023-02-25")["clinic"]
    assert clinic["status"] == "returned"
    assert clinic["balance"] == "$760.00"
    holding = cli.ok("library", "show", "LIB1", "--as-of", "2023-02-26")["holding"]
    assert holding["bottles_on_hand"] == 117  # 3 condemned left the count
    assert holding["last_verdict"] == "sound"
    released = cli.ok(
        "library",
        "release",
        "LIB1",
        "--bottles",
        "6",
        "--price",
        "95",
        "--channel",
        "club",
        "--on",
        "2023-02-26",
    )["holding"]
    assert released["bottles_on_hand"] == 111


def test_pay_close_cancel_and_report(cli: Cli) -> None:
    make_recork_due(cli)
    book(cli)
    view = cli.ok(
        "recork",
        "cancel",
        "RC1",
        "--reason",
        "provider double-booked",
        "--on",
        "2023-02-06",
    )["clinic"]
    assert view["status"] == "cancelled"
    book(cli, "RC2")
    cli.ok("recork", "start", "RC2", "--on", "2023-02-10")
    cli.ok(
        "recork",
        "certify",
        "RC2",
        "--passed",
        "60",
        "--topping-vintage",
        "2015",
        "--topping-l",
        "1.2",
        "--cork-lot",
        "CORK-9",
        "--actual",
        "720",
        "--on",
        "2023-02-20",
    )
    cli.ok("recork", "return", "RC2", "--on", "2023-02-25")
    err = cli.fails(2, "recork", "close", "RC2", "--on", "2023-02-26")
    assert "still owed" in err["message"]
    err = cli.fails(
        2,
        "recork",
        "pay",
        "RC2",
        "--amount",
        "800",
        "--reference",
        "INV1",
        "--on",
        "2023-02-26",
    )
    assert "passes the balance" in err["message"]
    cli.ok(
        "recork",
        "pay",
        "RC2",
        "--amount",
        "720",
        "--reference",
        "INV1",
        "--on",
        "2023-02-26",
    )
    view = cli.ok("recork", "close", "RC2", "--on", "2023-02-27")["clinic"]
    assert view["status"] == "closed"
    report = cli.ok("recork", "report", "--as-of", "2023-03-01")
    assert report["clinics"] == 2
    assert report["bottles_recorked"] == 60
    assert report["balance_owed"] == "$0.00"
    kinds = cli.ok("recork", "kinds")
    assert kinds["max_topping_ml_per_bottle"] == 60
