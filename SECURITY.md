# Security policy

## Threat model

Caskly is a single-operator, local-first CLI. The database is one
SQLite file on a machine the operator controls; there is no server,
no network listener, and no multi-tenant boundary inside the tool.

That shapes what the audit trail means:

- `--actor` is a self-asserted name recorded on every mutation so a
  small team sharing one estate database can see who did what. It is
  **not authentication**: anyone who can run the binary against the
  file can assert any actor. Treat filesystem access to the database
  as full access, exactly as with the cellar keys.
- The database, its WAL sidecars, exports and backups are created
  with `0600` permissions so other local users cannot read or
  rewrite them by default. Keep the file on an encrypted volume and
  back it up somewhere access-controlled.
- All SQL is parameterised. The few interpolated identifiers (table
  names in import/export and payment-ledger sums) are validated
  against known tables or a plain-identifier pattern before use and
  never come from user input.
- Import validates the file format, schema version, table and
  column names, and foreign keys inside one transaction, so a
  hostile or corrupt export changes nothing.
- Caskly has **zero runtime dependencies** (Python standard library
  only), so there is no transitive supply chain to compromise at
  runtime. Dev tools are pinned exactly in `pyproject.toml`, audited
  with `pip-audit` in CI, and kept current by Dependabot.

## Reporting a vulnerability

Email Marwan Othman at marwanarqam2@gmail.com with a description
and, if possible, a reproduction against a throwaway database.
Please do not open a public issue for anything that would let a
local user bypass the file-permission or import-validation
guarantees above until a fix is released.
