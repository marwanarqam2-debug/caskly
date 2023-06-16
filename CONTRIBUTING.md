# Contributing to Caskly

Caskly is a stdlib-only Python 3.10+ CLI over one SQLite file.
Every subsystem follows the same conventions; a change that breaks
one will be asked to fix it, however good the feature is.

## Setup

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
```

## The conventions

- **Money is integer USD cents; quantities are scaled integers**
  (millilitres, grams, Brix x10). No floats in storage or arithmetic;
  the CLI parses human decimals exactly via `decimal.Decimal` and
  rejects excess precision instead of rounding.
- **Every mutation** runs in `BEGIN IMMEDIATE`, requires `--actor`,
  and writes an audit row in the same transaction.
- **Errors are typed** with stable codes: exit 0 answered, 1 a
  negative answer about valid input, 2 unusable input.
- **Schema migrations are append-only.** Append the next version to
  `MIGRATIONS` in `src/caskly/schema.py`; never edit a shipped one.
  New tables are FK-safe and carry `actor`/`created_at` where the
  neighbouring tables do.
- **Shared helpers live in `caskly.common`** (the `--on` date,
  audit writers, refund tiers, ledger sums). Bind them with your
  module's prefix instead of copying a body into a new module.
- **Handlers return plain dicts**; `--json` prints them verbatim and
  the text renderer walks the same structure.

## Before you push

```sh
ruff check src tests
ruff format src tests
mypy src
python3 -m pytest -q --cov=src/caskly --cov-fail-under=90
```

New behaviour needs tests that drive the real CLI
(`tests/helpers.py`) and assert outcomes and exit codes, including
the failure paths. Update `README.md`, `docs/ARCHITECTURE.md` and
`CHANGELOG.md` in the same change, and use conventional commit
messages (`feat:`, `fix:`, `test:`, `docs:`, `refactor:`).
