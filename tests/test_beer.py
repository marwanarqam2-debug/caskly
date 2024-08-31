"""Beer: grist bill, kettle IBU, pitch rate, carbonation sums."""

from __future__ import annotations

from typing import Any

import pytest
from helpers import Cli


@pytest.fixture()
def cli(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> Cli:
    c = Cli(tmp_path / "caskly.db", capsys)
    c.seed_vineyard()
    c.ok("vessel", "add", "T1", "--kind", "tank", "--capacity-l", "1000")
    c.ok("vessel", "add", "T2", "--kind", "tank", "--capacity-l", "1000")
    c.ok("vessel", "add", "BAR1", "--kind", "barrel", "--capacity-l", "500")
    c.ok("vessel", "add", "BIN1", "--kind", "bin", "--capacity-l", "1000")
    return c


def call(
    cli: Cli, argv: list[str], base: str, expect: int, over: dict[str, str]
) -> dict[str, Any]:
    """Run a command with flag defaults; overrides use flag names
    with underscores (batch_volume_l) and '' drops a flag. Every
    dated command carries an explicit --on in its defaults, so
    the suite never depends on the day it runs."""
    parts = base.split()
    flags = dict(zip(parts[::2], parts[1::2], strict=True))
    flags.update({"--" + k.replace("_", "-"): v for k, v in over.items()})
    for key, value in flags.items():
        if value:
            argv += [key, value]
    return cli.fails(expect, *argv) if expect else cli.ok(*argv)


def start(cli: Cli, code: str = "BR1", expect: int = 0, **over: str) -> dict[str, Any]:
    base = (
        "--vessel T1 --style pilsner --batch-volume-l 800"
        " --base-malt-kg 150 --specialty-malt-kg 10 --adjunct-kg 0"
        " --wheat-pct 0 --strike-water-l 480 --mash-temp-c 66"
        " --mash-minutes 60 --mash-ph 5.4 --on 2023-01-05"
    )
    return call(cli, ["beer", "start", code], base, expect, over)


def hop(cli: Cli, code: str = "BR1", expect: int = 0, **over: str) -> dict[str, Any]:
    base = (
        "--variety Saaz --grams 1800 --alpha-acid-pct 5"
        " --boil-minutes 60 --on 2023-01-05"
    )
    return call(cli, ["beer", "hop", code], base, expect, over)


def boil(cli: Cli, code: str = "BR1", expect: int = 0, **over: str) -> dict[str, Any]:
    base = (
        "--conversion-pct 98 --boil-minutes 90 --pre-boil-volume-l 880"
        " --post-boil-volume-l 800 --efficiency-pct 75"
        " --original-gravity 1.050 --on 2023-01-05"
    )
    return call(cli, ["beer", "boil", code], base, expect, over)


def pitch(cli: Cli, code: str = "BR1", expect: int = 0, **over: str) -> dict[str, Any]:
    base = (
        "--yeast W-34/70 --yeast-type lager --cells-billion 15000"
        " --temperature-c 10 --on 2023-01-05"
    )
    return call(cli, ["beer", "pitch", code], base, expect, over)


def read(cli: Cli, code: str = "BR1", expect: int = 0, **over: str) -> dict[str, Any]:
    base = "--gravity 1.030 --temperature-c 11 --on 2023-01-12"
    return call(cli, ["beer", "read", code], base, expect, over)


def condition(
    cli: Cli, code: str = "BR1", expect: int = 0, **over: str
) -> dict[str, Any]:
    base = (
        "--method force --package keg --target-co2-volumes 2.5"
        " --temperature-c 4 --pressure-kpa 83 --on 2023-01-26"
    )
    return call(cli, ["beer", "condition", code], base, expect, over)


def finish(cli: Cli, code: str = "BR1", expect: int = 0, **over: str) -> dict[str, Any]:
    base = (
        "--final-gravity 1.012 --final-volume-l 760 --clarity bright"
        " --label-abv-pct 5.0 --final-ph 4.4 --on 2023-02-02"
    )
    return call(cli, ["beer", "finish", code], base, expect, over)


def brew_pilsner(cli: Cli, code: str = "BR1") -> None:
    """Mash, hops, boil and pitch the standard pilsner."""
    start(cli, code)
    hop(cli, code)
    hop(cli, code, grams="1000", alpha_acid_pct="4", boil_minutes="10")
    boil(cli, code)
    pitch(cli, code)


def ferment_pilsner(cli: Cli, code: str = "BR1") -> None:
    """Readings and the diacetyl rest, ending stable at 1.012."""
    read(cli, code)
    read(cli, code, gravity="1.014", on="2023-01-19")
    cli.ok("beer", "rest", code, "--temperature-c", "17", "--on", "2023-01-20")
    read(cli, code, gravity="1.013", temperature_c="12", on="2023-01-21")
    read(cli, code, gravity="1.012", temperature_c="10", on="2023-01-23")


def test_happy_path_pilsner(cli: Cli) -> None:
    lot = start(cli)["lot"]
    assert lot["status"] == "brewing"
    assert lot["grist_kg"] == "160"
    assert lot["strike_ratio_l_kg"] == "3"
    assert lot["fermentability"] == "medium"
    assert lot["expected_attenuation_pct"] == [75, 85]
    # 1800 g at 5% alpha, 60 min (21% utilisation) in 800 L is
    # 23.6 IBU; 1000 g at 4%, 10 min (8%) adds 4.0.
    assert hop(cli)["lot"]["predicted_ibu"] == "23.6"
    hopped = hop(cli, grams="1000", alpha_acid_pct="4", boil_minutes="10")["lot"]
    assert hopped["predicted_ibu"] == "27.6"
    assert hopped["kettle_hop_additions"] == 2
    boiled = boil(cli)["lot"]
    assert boiled["original_gravity"] == "1.05"
    pitched = pitch(cli)["lot"]
    assert pitched["status"] == "fermenting"
    ferment_pilsner(cli)
    conditioned = condition(cli)["lot"]
    assert conditioned["status"] == "conditioning"
    # 83 kPa gauge at 4 C predicts 2.49 volumes against the 2.5 target.
    assert conditioned["predicted_co2_volumes"] == "2.5"
    assert conditioned["diacetyl_rest_done"] is True
    done = finish(cli)["lot"]
    assert done["status"] == "finished"
    assert done["attenuation_pct"] == 76
    # (50 - 12) points x 0.13125 = 4.99% ABV, label says 5.0.
    assert done["derived_abv_pct"] == "4.99"
    assert done["days_fermenting"] == 21
    assert done["days_conditioning"] == 7


def test_start_contracts(cli: Cli) -> None:
    # Beer ferments in a tank, not a bin, and must fit the vessel.
    start(cli, "X1", expect=2, vessel="BIN1")
    start(cli, "X2", expect=2, batch_volume_l="1200")
    # The grist bill: base carries the enzymes, the rest is capped.
    start(cli, "X3", expect=2, base_malt_kg="50", specialty_malt_kg="60")
    start(cli, "X4", expect=2, base_malt_kg="100", specialty_malt_kg="80")
    start(
        cli, "X5", expect=2, base_malt_kg="100", specialty_malt_kg="0", adjunct_kg="50"
    )
    # Wheat share is a style claim in both directions.
    start(cli, "X6", expect=2, style="wheat", wheat_pct="20")
    start(cli, "X7", expect=2, wheat_pct="30")
    # Strike ratio bounds the mash thickness.
    start(cli, "X8", expect=2, strike_water_l="240")
    start(cli, "X9", expect=2, strike_water_l="800")
    # Mash temperature and pH stay in the enzyme window.
    start(cli, "X10", expect=2, mash_temp_c="75")
    start(cli, "X11", expect=2, mash_ph="5.9")
    start(cli)
    start(cli, expect=1)  # duplicate code


def test_boil_arithmetic(cli: Cli) -> None:
    start(cli)
    # Pitching waits for the boil.
    pitch(cli, expect=1)
    hop(cli)
    # Unconverted starch does not go to the kettle.
    boil(cli, expect=2, conversion_pct="90")
    # Evaporation far past the kettle band is a bad volume reading.
    boil(cli, expect=2, post_boil_volume_l="600")
    boil(cli, expect=2, pre_boil_volume_l="800", post_boil_volume_l="880")
    # 160 kg at 75% efficiency in 800 L predicts 46.2 points;
    # 1.065 is a measurement error no override waives.
    boil(cli, expect=2, original_gravity="1.065", override="brewer insists")
    # Off-style gravity is a style deviation: at 85% efficiency
    # the prediction is 52.4 points, so 1.058 is honest wort
    # that a pilsner may not claim without a recorded reason.
    boil(cli, expect=2, efficiency_pct="85", original_gravity="1.058")
    boiled = boil(
        cli,
        efficiency_pct="85",
        original_gravity="1.058",
        override="festbier strength, sold as such",
    )["lot"]
    assert boiled["override_reason"] == "festbier strength, sold as such"
    # The hop bill closed at the boil, and the boil happens once.
    hop(cli, expect=1, grams="100")
    boil(cli, expect=1)
    # A second lot boiled without hops cannot pitch.
    start(cli, "BR2", vessel="T2")
    boil(cli, "BR2")
    pitch(cli, "BR2", expect=2)


def test_pitch_rules(cli: Cli) -> None:
    start(cli)
    hop(cli)
    boil(cli)
    # A pilsner is a lager; ale yeast needs a recorded reason.
    pitch(cli, expect=2, yeast_type="ale", cells_billion="7500", temperature_c="19")
    # Pitch rate: 15000 billion in 800 L at 1.050 is 1.50 million
    # cells/mL/degP; a third of that underpitches a lager.
    pitch(cli, expect=2, cells_billion="5000")
    pitch(cli, expect=2, cells_billion="40000")
    # Warm wort is not lager pitching temperature.
    pitch(cli, expect=2, temperature_c="20")
    assert pitch(cli)["lot"]["yeast_type"] == "lager"
    pitch(cli, expect=1)  # already fermenting


def test_readings_rest_and_dry_hop(cli: Cli) -> None:
    brew_pilsner(cli)
    # Gravity only falls, and one reading per day.
    read(cli, expect=2, gravity="1.060")
    early = read(cli, gravity="1.040", on="2023-01-08")["lot"]
    assert early["attenuation_pct"] == 20
    # Too early for a diacetyl rest, and a rest is warm.
    cli.fails(2, "beer", "rest", "BR1", "--temperature-c", "17", "--on", "2023-01-09")
    read(cli, gravity="1.020", temperature_c="16", on="2023-01-12")
    read(cli, expect=1, gravity="1.019", on="2023-01-12")
    read(cli, expect=2, gravity="1.025", on="2023-01-13")
    cli.fails(2, "beer", "rest", "BR1", "--temperature-c", "10", "--on", "2023-01-14")
    rested = cli.ok(
        "beer", "rest", "BR1", "--temperature-c", "17", "--on", "2023-01-14"
    )["lot"]
    assert rested["diacetyl_rest_done"] is True
    assert rested["hot_readings"] == 1  # the 16 C reading
    # Dry-hop rate is capped by the wort volume.
    cli.fails(
        2,
        "beer",
        "dry-hop",
        "BR1",
        "--variety",
        "Saaz",
        "--grams",
        "13000",
        "--on",
        "2023-01-15",
    )
    dried = cli.ok(
        "beer",
        "dry-hop",
        "BR1",
        "--variety",
        "Saaz",
        "--grams",
        "800",
        "--on",
        "2023-01-15",
    )["lot"]
    assert dried["dry_hop_g_l"] == "1"


def test_condition_gates(cli: Cli) -> None:
    brew_pilsner(cli)
    read(cli)
    # One reading proves nothing about stability.
    condition(cli, expect=2)
    read(cli, gravity="1.014", on="2023-01-19")
    # Still dropping, then stable but no diacetyl rest yet.
    condition(cli, expect=2)
    read(cli, gravity="1.013", on="2023-01-21")
    read(cli, gravity="1.012", on="2023-01-23")
    condition(cli, expect=2)
    cli.ok("beer", "rest", "BR1", "--temperature-c", "17", "--on", "2023-01-24")
    # Carbonation arithmetic is not waivable: 60 kPa at 4 C is
    # 2.18 volumes, not the 2.5 target.
    condition(cli, expect=2, pressure_kpa="60", override="close enough")
    # The cask safety cap is not waivable either.
    condition(cli, expect=2, package="cask", override="sturdy cask")
    # Priming needs its sugar declared.
    condition(cli, expect=2, method="priming", package="bottle", pressure_kpa="")
    # Off-style carbonation is a style deviation an override covers:
    # 61 kPa at 4 C predicts 2.19 volumes against a 2.2 target.
    condition(cli, expect=2, target_co2_volumes="2.2", pressure_kpa="61")
    conditioned = condition(
        cli,
        target_co2_volumes="2.2",
        pressure_kpa="61",
        override="cask-style soft carbonation",
    )["lot"]
    assert conditioned["status"] == "conditioning"
    assert conditioned["override_reason"] == "cask-style soft carbonation"


def brew_pale(cli: Cli, code: str = "BR2") -> None:
    """Pale ale in T2: 400 L, primed bottles, dry hopped."""
    start(
        cli,
        code,
        vessel="T2",
        style="pale-ale",
        batch_volume_l="400",
        base_malt_kg="80",
        specialty_malt_kg="8",
        strike_water_l="264",
        mash_temp_c="67",
        on="2023-02-02",
    )
    hop(cli, code, variety="Cascade", grams="900", alpha_acid_pct="6", on="2023-02-02")
    hop(
        cli,
        code,
        variety="Cascade",
        grams="500",
        alpha_acid_pct="5",
        boil_minutes="15",
        on="2023-02-02",
    )
    boil(
        cli,
        code,
        conversion_pct="97",
        boil_minutes="60",
        pre_boil_volume_l="440",
        post_boil_volume_l="400",
        original_gravity="1.052",
        on="2023-02-02",
    )
    pitch(
        cli,
        code,
        yeast="US-05",
        yeast_type="ale",
        cells_billion="3900",
        temperature_c="19",
        on="2023-02-02",
    )


def test_pale_priming_and_hop_creep(cli: Cli) -> None:
    brew_pale(cli)
    # 28.3 + 6.8 IBU from the two Cascade additions.
    read(cli, "BR2", gravity="1.020", temperature_c="20", on="2023-02-06")
    cli.ok(
        "beer",
        "dry-hop",
        "BR2",
        "--variety",
        "Citra",
        "--grams",
        "800",
        "--on",
        "2023-02-07",
    )
    read(cli, "BR2", gravity="1.013", temperature_c="20", on="2023-02-09")
    lot = read(cli, "BR2", gravity="1.012", temperature_c="20", on="2023-02-11")["lot"]
    assert lot["predicted_ibu"] == "35.1"
    assert lot["dry_hop_g_l"] == "2"
    # Priming sums: at 20 C the beer holds 0.90 volumes, so
    # 4 g/L sugar lands at 1.90, not the 2.4 target -- and an
    # override does not change the arithmetic.
    pale_condition = dict(
        method="priming",
        package="bottle",
        target_co2_volumes="2.4",
        temperature_c="20",
        pressure_kpa="",
        on="2023-02-12",
    )
    condition(
        cli,
        "BR2",
        expect=2,
        priming_sugar_g_l="4",
        override="lightly carbonated",
        **pale_condition,
    )
    conditioned = condition(cli, "BR2", priming_sugar_g_l="6", **pale_condition)["lot"]
    assert conditioned["predicted_co2_volumes"] == "2.4"
    pale_finish = dict(
        final_volume_l="380",
        clarity="hazy",
        label_abv_pct="5.3",
        final_ph="",
        on="2023-02-23",
    )
    # Bottles need their ten days of conditioning.
    finish(cli, "BR2", expect=2, **{**pale_finish, "on": "2023-02-15"})
    # A late dry hop restarts fermentation; finishing waits for
    # a reading at least two days after it.
    cli.ok(
        "beer",
        "dry-hop",
        "BR2",
        "--variety",
        "Citra",
        "--grams",
        "400",
        "--on",
        "2023-02-20",
    )
    finish(cli, "BR2", expect=2, **pale_finish)
    read(cli, "BR2", gravity="1.012", temperature_c="20", on="2023-02-22")
    done = finish(cli, "BR2", **pale_finish)["lot"]
    assert done["status"] == "finished"
    assert done["derived_abv_pct"] == "5.25"
    assert done["attenuation_pct"] == 76


def test_finish_gates_and_label_honesty(cli: Cli) -> None:
    brew_pilsner(cli)
    ferment_pilsner(cli)
    condition(cli)
    # Label honesty and gravity accounting take no override.
    finish(cli, expect=2, label_abv_pct="5.6", override="marketing")
    finish(cli, expect=2, final_gravity="1.008", override="hydrometer")
    # Volume only leaves; it does not arrive.
    finish(cli, expect=2, final_volume_l="900")
    finish(cli, expect=2, final_volume_l="500")
    # A hazy pilsner is a style deviation: refused bare, then
    # finished with the reason on record.
    finish(cli, expect=2, clarity="hazy")
    done = finish(cli, clarity="hazy", override="unfiltered kellerbier")["lot"]
    assert done["status"] == "finished"
    assert done["clarity"] == "hazy"
    assert done["override_reason"] == "unfiltered kellerbier"
    cli.fails(1, "beer", "discard", "BR1", "--reason", "late")


def test_discard_list_kinds_report(cli: Cli) -> None:
    brew_pilsner(cli)
    ferment_pilsner(cli)
    condition(cli)
    finish(cli)
    # A wheat beer built on wheat, and a sour that gets discarded.
    wheat = start(
        cli,
        "BR3",
        vessel="BAR1",
        style="wheat",
        batch_volume_l="400",
        base_malt_kg="100",
        specialty_malt_kg="10",
        wheat_pct="55",
        strike_water_l="330",
        mash_temp_c="65",
        on="2023-02-03",
    )["lot"]
    assert wheat["fermentability"] == "high"
    assert wheat["expected_attenuation_pct"] == [75, 87]
    start(
        cli,
        "BR4",
        vessel="T2",
        style="sour",
        batch_volume_l="400",
        base_malt_kg="70",
        specialty_malt_kg="5",
        strike_water_l="225",
        mash_temp_c="66",
        on="2023-02-04",
    )
    discarded = cli.ok("beer", "discard", "BR4", "--reason", "acetic takeover")["lot"]
    assert discarded["status"] == "discarded"
    listed = cli.ok("beer", "list", "--style", "pilsner", "--as-of", "2023-02-10")[
        "lots"
    ]
    assert [lot["code"] for lot in listed] == ["BR1"]
    kinds = cli.ok("beer", "kinds")
    assert kinds["styles"]["pilsner"]["ibu"] == [25, 45]
    assert kinds["styles"]["wheat"]["yeast"] == ["wheat", "ale"]
    assert kinds["yeasts"]["lager"]["minimum_ferment_days"] == 14
    assert kinds["packages"]["bottle"]["co2_cap_volumes"] == "3"
    assert kinds["utilisation_pct_by_boil_minutes"]["60"] == 21
    report = cli.ok("beer", "report", "--as-of", "2023-02-10")
    assert report["lots"] == 3
    assert report["finished"] == 1
    assert report["finished_by_style"]["pilsner"] == 1
    assert report["brewing"] == 1
    assert report["finished_volume_l"] == "760"
