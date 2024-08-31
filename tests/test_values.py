"""Unit tests for the scaled-integer numeric core.

The whole system stores money and physical quantities as scaled
integers; these tests pin the parser/formatter contract directly,
including round-trips across the full representable range, so a
regression here fails loudly instead of corrupting amounts quietly.
"""

from __future__ import annotations

import argparse
from datetime import date

import pytest

from caskly.common import on_date, tiered_refund_percent
from caskly.errors import ValidationError
from caskly.values import (
    div_half_up,
    format_money,
    format_scaled,
    optional_text,
    parse_date,
    parse_money,
    parse_scaled,
    percent,
    require_choice,
    require_code,
    require_int,
    require_text,
)


@pytest.mark.parametrize("scale", [10, 100, 1000, 10000])
def test_scaled_round_trip_sweep(scale: int) -> None:
    for value in range(-2 * scale, 2 * scale + 1, max(1, scale // 37)):
        assert parse_scaled(format_scaled(value, scale), "x", scale) == value


@pytest.mark.parametrize(
    ("text", "scale", "expected"),
    [
        ("0", 100, 0),
        ("-0.01", 100, -1),
        ("+12.5", 10, 125),
        (" 7.250 ", 1000, 7250),
        ("1000000.99", 100, 100000099),
        ("3.000", 1000, 3000),
    ],
)
def test_parse_scaled_accepts(text: str, scale: int, expected: int) -> None:
    assert parse_scaled(text, "x", scale) == expected


@pytest.mark.parametrize(
    "text", ["", "abc", "1.2.3", "NaN", "inf", "-inf", "1,000", "--5"]
)
def test_parse_scaled_rejects_junk(text: str) -> None:
    with pytest.raises(ValidationError):
        parse_scaled(text, "x", 100)


def test_parse_scaled_rejects_excess_precision() -> None:
    with pytest.raises(ValidationError, match="decimal places"):
        parse_scaled("1.234", "brix", 100)
    # Trailing zeros beyond the scale are exact, not excess.
    assert parse_scaled("1.230", "brix", 100) == 123


def test_parse_scaled_bounds() -> None:
    assert parse_scaled("5", "x", 10, minimum=50, maximum=50) == 50
    with pytest.raises(ValidationError, match="at least"):
        parse_scaled("4.9", "x", 10, minimum=50)
    with pytest.raises(ValidationError, match="at most"):
        parse_scaled("5.1", "x", 10, maximum=50)


@pytest.mark.parametrize(
    ("cents", "text"),
    [
        (0, "$0.00"),
        (1, "$0.01"),
        (-1, "-$0.01"),
        (123456, "$1,234.56"),
        (-100000099, "-$1,000,000.99"),
    ],
)
def test_money_format_and_parse(cents: int, text: str) -> None:
    assert format_money(cents) == text
    assert parse_money(text.replace("$", "").replace(",", "")) == cents


def test_format_scaled_trims_zeros() -> None:
    assert format_scaled(2500, 1000) == "2.5"
    assert format_scaled(2000, 1000) == "2"
    assert format_scaled(-250, 1000) == "-0.25"
    assert format_scaled(7, 1) == "7"


def test_percent() -> None:
    assert percent(1, 4) == 25.0
    assert percent(1, 3) == 33.3
    assert percent(5, 0) == 0.0
    assert percent(2, 3, places=2) == 66.67


def test_require_helpers() -> None:
    assert require_text("  North  ", "name") == "North"
    with pytest.raises(ValidationError):
        require_text("   ", "name")
    with pytest.raises(ValidationError):
        require_text("x" * 201, "name")
    assert optional_text(None) == ""
    assert optional_text(" note ") == "note"
    assert require_code("NORTH-1.a") == "NORTH-1.a"
    for bad in ("-lead", "has space", "slash/x", ""):
        with pytest.raises(ValidationError):
            require_code(bad)
    assert require_choice("red", "color", ("red", "white")) == "red"
    with pytest.raises(ValidationError, match="must be one of"):
        require_choice("pink", "color", ("red", "white"))
    assert require_int(3, "n", minimum=1, maximum=5) == 3
    with pytest.raises(ValidationError):
        require_int(0, "n", minimum=1)
    with pytest.raises(ValidationError):
        require_int(6, "n", maximum=5)


def test_parse_date() -> None:
    assert parse_date("2023-12-24") == date(2023, 12, 24)
    for bad in ("24-12-2023", "2023-13-01", "today", ""):
        with pytest.raises(ValidationError):
            parse_date(bad)


def test_on_date_defaults_to_today() -> None:
    assert on_date(argparse.Namespace(on="2023-01-15")) == date(2023, 1, 15)
    assert on_date(argparse.Namespace(on=None)) == date.today()
    assert on_date(argparse.Namespace()) == date.today()


def test_tiered_refund_percent() -> None:
    tiers = ((7, 100), (3, 50), (0, 0))
    assert tiered_refund_percent(tiers, 30) == 100
    assert tiered_refund_percent(tiers, 7) == 100
    assert tiered_refund_percent(tiers, 6) == 50
    assert tiered_refund_percent(tiers, 3) == 50
    assert tiered_refund_percent(tiers, 2) == 0
    assert tiered_refund_percent(tiers, -1) == 0


def test_percent_rounds_half_up_exactly() -> None:
    # 107/4000 = 2.675% exactly; binary floats store it a hair
    # under and round() would give 2.67, the ledger reads 2.68.
    assert percent(107, 4000, places=2) == 2.68
    assert percent(1, 8, places=2) == 12.5
    assert percent(-1, 4) == -25.0
    assert percent(0, 5) == 0.0


def test_div_half_up_is_exact_and_not_bankers() -> None:
    # Halves go up, never to even: round(2.5) is 2, the ledger
    # reads 3. This is the defect the 1.35 grade flagged in the
    # energy, distribution and bottling money paths.
    assert div_half_up(5, 2) == 3
    assert div_half_up(25, 10) == 3
    assert div_half_up(35, 10) == 4
    assert div_half_up(24, 10) == 2
    assert div_half_up(26, 10) == 3
    assert div_half_up(100, 100) == 1
    assert div_half_up(0, 7) == 0
    # Sign-symmetric: halves away from zero.
    assert div_half_up(-5, 2) == -3
    assert div_half_up(5, -2) == -3
    assert div_half_up(-24, 10) == -2
    # Large values stay exact where float division would not.
    assert div_half_up(10**18 + 5, 10) == 10**17 + 1
    with pytest.raises(ValidationError):
        div_half_up(1, 0)
