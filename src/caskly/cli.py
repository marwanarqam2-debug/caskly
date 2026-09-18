"""Command-line entry point.

Global options come before the command::

    caskly --db estate.db --actor marwan --json block list

Every handler returns a plain dict; ``--json`` prints it verbatim and
the default text mode renders the same structure for humans. Errors
are typed (:mod:`caskly.errors`) and map to exit codes 1 (a negative
answer about valid input) and 2 (unusable input or environment).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from caskly import (
    __version__,
    acidity,
    additions,
    ageing,
    allocation,
    amaro,
    apiary,
    appassimento,
    auctions,
    barrels,
    beer,
    biosecurity,
    blanketing,
    blending,
    botrytis,
    bottling,
    calibration,
    canopy,
    capwork,
    carbon,
    carbonic,
    cellar,
    cellarage,
    census,
    certification,
    cider,
    climate,
    closures,
    club,
    co2,
    coldchain,
    coldsoak,
    compliance,
    compost,
    contracts,
    cooperage,
    covercrop,
    crews,
    crop,
    customcrush,
    customers,
    dealcohol,
    deposit,
    distillery,
    distribution,
    effluent,
    energy,
    enrichment,
    erosion,
    excise,
    export,
    faults,
    fermentation,
    fieldwork,
    filtration,
    flor,
    fortified,
    frost,
    futures,
    giftcards,
    grants,
    harvest,
    icewine,
    insurance,
    invoicing,
    irrigation,
    kegs,
    kombucha,
    labels,
    leases,
    lees,
    library,
    machinery,
    madeira,
    maturity,
    mead,
    microbial,
    mildew,
    mistelle,
    netting,
    nursery,
    oakalt,
    operations,
    oxygen,
    packaging,
    pallets,
    petnat,
    phenolics,
    piquette,
    pomace,
    pressing,
    pricing,
    proficiency,
    programme,
    protection,
    protein,
    provenance,
    pruning,
    recall,
    receival,
    recork,
    renewal,
    residues,
    restaurant,
    returns,
    saba,
    safety,
    sake,
    sales,
    samples,
    sanitation,
    sensory,
    settling,
    shipping,
    shows,
    skincontact,
    smoke,
    soil,
    solera,
    sparkling,
    stays,
    stock,
    sulfur,
    supplies,
    tartrate,
    tastings,
    till,
    tissue,
    topwork,
    tours,
    training,
    transfer,
    trellis,
    trials,
    trunk,
    verjus,
    vermouth,
    vigor,
    vinegar,
    vineyard,
    vinsanto,
    water,
    weather,
    weddings,
    wildlife,
    yeast,
)
from caskly.errors import CasklyError
from caskly.render import render
from caskly.schema import SCHEMA_VERSION
from caskly.store import Store, rows_dict

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
logger = logging.getLogger("caskly.cli")


def configure_logging(level: str) -> None:
    """Send operational logs to stderr, never into the JSON payload.

    The audit log in the database remains the record of who changed
    what; these logs are for the operator running the command --
    which command ran, against which database, and why it failed.
    """
    logging.basicConfig(
        level=getattr(logging, level),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
        force=True,
    )


def _init(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "database": str(store.path),
        "schema_version": store.schema_version,
        "status": "ready",
    }


def _audit(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    sql = "SELECT * FROM audit_log WHERE 1 = 1"
    params: list[Any] = []
    if args.entity:
        sql += " AND entity = ?"
        params.append(args.entity)
    if args.actor_filter:
        sql += " AND actor = ?"
        params.append(args.actor_filter)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(args.limit, 1000)))
    entries = rows_dict(store.all(sql, tuple(params)))
    for entry in entries:
        try:
            entry["details"] = json.loads(str(entry["details"]))
        except json.JSONDecodeError:
            entry["details"] = {}
    return {"audit": entries}


def _doctor(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    integrity = str(store.scalar("PRAGMA integrity_check"))
    foreign = store.all("PRAGMA foreign_key_check")
    tables = [
        str(row[0])
        for row in store.all(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    counts = {
        table: int(store.scalar(f"SELECT COUNT(*) FROM {table}") or 0)  # noqa: S608
        for table in tables
    }
    return {
        "database": str(store.path),
        "schema_version": store.schema_version,
        "supported_schema_version": SCHEMA_VERSION,
        "integrity": integrity,
        "foreign_key_violations": len(foreign),
        "tables": counts,
        "healthy": integrity == "ok" and not foreign,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="caskly",
        description="Vineyard and winery operations CLI",
    )
    # Env-backed defaults stay None here and resolve in main() on
    # every call, so the cached parser never freezes the environment
    # it was first built under.
    parser.add_argument("--db", help="database path (env CASKLY_DB)")
    parser.add_argument(
        "--actor",
        help="who is making a change (required for mutations, env CASKLY_ACTOR)",
    )
    parser.add_argument("--json", action="store_true", help="emit JSON")
    parser.add_argument(
        "--log-level",
        choices=LOG_LEVELS,
        help="operational log verbosity on stderr (env CASKLY_LOG_LEVEL)",
    )
    parser.add_argument("--version", action="version", version=f"caskly {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create or upgrade the database")
    p.set_defaults(handler=_init, creates_db=True)
    p = sub.add_parser("doctor", help="integrity and schema health check")
    p.set_defaults(handler=_doctor)
    p = sub.add_parser("audit", help="recent audit entries")
    p.add_argument("--entity")
    p.add_argument("--actor-filter")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(handler=_audit)

    vineyard.register(sub)
    protection.register(sub)
    harvest.register(sub)
    cellar.register(sub)
    fermentation.register(sub)
    ageing.register(sub)
    blending.register(sub)
    botrytis.register(sub)
    bottling.register(sub)
    stock.register(sub)
    customers.register(sub)
    sales.register(sub)
    invoicing.register(sub)
    weather.register(sub)
    operations.register(sub)
    club.register(sub)
    tastings.register(sub)
    compliance.register(sub)
    fieldwork.register(sub)
    transfer.register(sub)
    crop.register(sub)
    soil.register(sub)
    programme.register(sub)
    supplies.register(sub)
    contracts.register(sub)
    census.register(sub)
    sensory.register(sub)
    crews.register(sub)
    certification.register(sub)
    nursery.register(sub)
    water.register(sub)
    export.register(sub)
    sparkling.register(sub)
    returns.register(sub)
    barrels.register(sub)
    shows.register(sub)
    safety.register(sub)
    pricing.register(sub)
    giftcards.register(sub)
    futures.register(sub)
    insurance.register(sub)
    irrigation.register(sub)
    recall.register(sub)
    effluent.register(sub)
    excise.register(sub)
    calibration.register(sub)
    training.register(sub)
    compost.register(sub)
    tours.register(sub)
    shipping.register(sub)
    leases.register(sub)
    netting.register(sub)
    machinery.register(sub)
    cellarage.register(sub)
    till.register(sub)
    auctions.register(sub)
    weddings.register(sub)
    restaurant.register(sub)
    stays.register(sub)
    trials.register(sub)
    carbon.register(sub)
    apiary.register(sub)
    distillery.register(sub)
    biosecurity.register(sub)
    smoke.register(sub)
    solera.register(sub)
    kegs.register(sub)
    customcrush.register(sub)
    sanitation.register(sub)
    faults.register(sub)
    pomace.register(sub)
    fortified.register(sub)
    samples.register(sub)
    wildlife.register(sub)
    trellis.register(sub)
    erosion.register(sub)
    covercrop.register(sub)
    tissue.register(sub)
    topwork.register(sub)
    trunk.register(sub)
    maturity.register(sub)
    tartrate.register(sub)
    pruning.register(sub)
    protein.register(sub)
    oxygen.register(sub)
    sulfur.register(sub)
    acidity.register(sub)
    phenolics.register(sub)
    microbial.register(sub)
    mistelle.register(sub)
    frost.register(sub)
    vigor.register(sub)
    canopy.register(sub)
    yeast.register(sub)
    lees.register(sub)
    energy.register(sub)
    distribution.register(sub)
    filtration.register(sub)
    additions.register(sub)
    appassimento.register(sub)
    vermouth.register(sub)
    vinegar.register(sub)
    carbonic.register(sub)
    icewine.register(sub)
    skincontact.register(sub)
    petnat.register(sub)
    flor.register(sub)
    piquette.register(sub)
    verjus.register(sub)
    saba.register(sub)
    vinsanto.register(sub)
    amaro.register(sub)
    madeira.register(sub)
    coldsoak.register(sub)
    mead.register(sub)
    cider.register(sub)
    sake.register(sub)
    dealcohol.register(sub)
    kombucha.register(sub)
    grants.register(sub)
    coldchain.register(sub)
    closures.register(sub)
    deposit.register(sub)
    pallets.register(sub)
    cooperage.register(sub)
    library.register(sub)
    labels.register(sub)
    allocation.register(sub)
    residues.register(sub)
    provenance.register(sub)
    renewal.register(sub)
    proficiency.register(sub)
    enrichment.register(sub)
    pressing.register(sub)
    settling.register(sub)
    receival.register(sub)
    packaging.register(sub)
    co2.register(sub)
    beer.register(sub)
    capwork.register(sub)
    recork.register(sub)
    oakalt.register(sub)
    climate.register(sub)
    mildew.register(sub)
    blanketing.register(sub)
    return parser


_PARSER: argparse.ArgumentParser | None = None


def _parser() -> argparse.ArgumentParser:
    """The process-wide parser, built once.

    Registering sixty-odd subcommands costs ~100ms; a CLI process
    pays it once either way, but library callers and the test suite
    invoke main() thousands of times. argparse parsers are reusable
    across parse_args calls, and env-backed defaults resolve per
    call in main(), so caching changes nothing observable.
    """
    global _PARSER
    if _PARSER is None:
        _PARSER = build_parser()
    return _PARSER


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    args.db = args.db or os.environ.get("CASKLY_DB", "caskly.db")
    args.actor = args.actor or os.environ.get("CASKLY_ACTOR")
    env_level = os.environ.get("CASKLY_LOG_LEVEL", "WARNING").upper()
    args.log_level = args.log_level or (
        env_level if env_level in LOG_LEVELS else "WARNING"
    )
    configure_logging(args.log_level)
    logger.info("command=%s db=%s actor=%s", args.command, args.db, args.actor)
    creates = bool(getattr(args, "creates_db", False))
    try:
        store = Store.open(Path(args.db), create=creates)
        try:
            result = args.handler(store, args)
        finally:
            store.close()
    except CasklyError as exc:
        logger.warning(
            "command=%s failed code=%s exit=%s: %s",
            args.command,
            exc.code,
            exc.exit_code,
            exc.message,
        )
        if args.json:
            print(json.dumps({"error": exc.code, "message": exc.message}))
        else:
            print(f"error [{exc.code}]: {exc.message}", file=sys.stderr)
        return exc.exit_code
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(render(result))
    return 0
