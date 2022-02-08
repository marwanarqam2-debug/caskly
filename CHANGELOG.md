# Changelog

All notable changes to Caskly are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions
follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] - 2023-12-24

### Added

- Harvest picks with weight and Brix/pH/TA readings, guarded by spray
  withholding periods and the producing-planting rule, with a
  ripeness note against the variety's typical Brix and a
  recorded/accepted/rejected lifecycle.
- Harvest bins that subdivide a pick without exceeding its weight,
  with a full/in-transit/emptied/rejected lifecycle frozen by pick
  rejection, plus a season yield report (t/ha, kg/vine, weighted
  Brix) by block and variety.

## [0.2.0] - 2023-12-24

### Added

- Crop protection: scouting observations (category, subject, 0-5
  severity with notes required at 4-5, incidence, growth stage) with
  list filters and a severity summary by block and subject.
- Spray applications with a planned/applied/cancelled lifecycle,
  product/rate/withholding-period records, duplicate-application
  detection, `spray check` harvest clearance (exit 1 inside a
  withholding period) and an all-blocks restrictions report.

## [0.1.0] - 2023-12-24

### Added

- Project scaffold: stdlib-only Python 3.10+ CLI, SQLite storage with
  append-only migrations, `0600` database files, `BEGIN IMMEDIATE`
  mutations with same-transaction audit rows and a required actor.
- Typed errors with stable codes and the 0/1/2 exit-code contract;
  `--json` output for every command; scaled-integer quantities
  (cents, grams, millilitres, Brix ×10) parsed exactly via Decimal.
- Vineyard structure: varieties, blocks with an
  active/fallow/retired lifecycle, and plantings with clone,
  rootstock, row runs and a young/producing/grafted/removed
  lifecycle. Live row runs cannot overlap; fallow/retired blocks
  reject new plantings and blocks with producing vines cannot go
  fallow or retired.
- `vineyard` summary (area, live vines, density, variety mix),
  `doctor` integrity check and `audit` listing.
