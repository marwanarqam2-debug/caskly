"""Backup, export and import: getting estate data out and back in.

``backup create`` takes a consistent SQLite snapshot through the
online backup API (safe while the database is open) and writes it
``0600``; ``backup verify`` re-opens a snapshot read-only and checks
integrity, foreign keys, schema version and table counts, with a
SHA-256 of the file so copies can be compared. ``export`` dumps
every table to a single JSON document (schema version, counts and
rows) for interchange or inspection; ``import`` loads such a
document back, preserving ids, but only into an empty database
unless ``--replace`` is given -- silently merging two estates'
books is exactly the accident this refuses. Imports are validated
(known tables, schema not newer than this build, foreign keys hold
afterwards) inside one transaction, so a bad file changes nothing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from caskly import __version__
from caskly.errors import ConflictError, NotFoundError, ValidationError
from caskly.schema import SCHEMA_VERSION
from caskly.store import Store, rows_dict
from caskly.values import now_iso

EXPORT_FORMAT = "caskly-export/1"


def _tables(store: Store) -> list[str]:
    return [
        str(row[0])
        for row in store.all(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]


def _counts(store: Store, tables: list[str]) -> dict[str, int]:
    return {
        table: int(store.scalar(f"SELECT COUNT(*) FROM {table}") or 0)  # noqa: S608
        for table in tables
    }


def _prepare_target(path_text: str, force: bool) -> Path:
    path = Path(path_text).expanduser()
    if path.exists() and not force:
        raise ConflictError(f"{path} already exists; pass --force to overwrite it")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _restrict(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def backup_create(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    target = _prepare_target(args.path, args.force)
    if target.resolve() == store.path.resolve():
        raise ValidationError("backup target is the live database itself")
    dest = sqlite3.connect(str(target))
    try:
        store.conn.backup(dest)
    finally:
        dest.close()
    _restrict(target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    return {
        "backup": str(target),
        "bytes": target.stat().st_size,
        "sha256": digest,
        "schema_version": store.schema_version,
        "tables": _counts(store, _tables(store)),
    }


def backup_verify(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    path = Path(args.path).expanduser()
    if not path.exists():
        raise NotFoundError(f"no backup file {path}")
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise ValidationError(f"cannot open {path}: {exc}") from exc
    try:
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        foreign = conn.execute("PRAGMA foreign_key_check").fetchall()
        schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        tables = [
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        counts = {
            table: int(
                conn.execute(
                    f"SELECT COUNT(*) FROM {table}"  # noqa: S608
                ).fetchone()[0]
            )
            for table in tables
        }
    except sqlite3.Error as exc:
        raise ValidationError(f"{path} is not a readable database: {exc}") from exc
    finally:
        conn.close()
    return {
        "backup": str(path),
        "bytes": path.stat().st_size,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "integrity": integrity,
        "foreign_key_violations": len(foreign),
        "schema_version": schema_version,
        "supported_schema_version": SCHEMA_VERSION,
        "tables": counts,
        "healthy": integrity == "ok"
        and not foreign
        and schema_version <= SCHEMA_VERSION,
    }


def export_data(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    target = _prepare_target(args.path, args.force)
    tables = _tables(store)
    if args.table:
        unknown = [name for name in args.table if name not in tables]
        if unknown:
            raise ValidationError(
                f"unknown table(s): {', '.join(unknown)};"
                f" known: {', '.join(tables)}"
            )
        tables = list(args.table)
    payload: dict[str, Any] = {
        "format": EXPORT_FORMAT,
        "caskly_version": __version__,
        "schema_version": store.schema_version,
        "exported_at": now_iso(),
        "tables": {
            table: rows_dict(
                store.all(f"SELECT * FROM {table} ORDER BY rowid")  # noqa: S608
            )
            for table in tables
        },
    }
    payload["counts"] = {table: len(rows) for table, rows in payload["tables"].items()}
    target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    _restrict(target)
    return {
        "export": str(target),
        "bytes": target.stat().st_size,
        "schema_version": payload["schema_version"],
        "counts": payload["counts"],
        "rows": sum(payload["counts"].values()),
    }


def import_data(store: Store, args: argparse.Namespace) -> dict[str, Any]:
    path = Path(args.path).expanduser()
    if not path.exists():
        raise NotFoundError(f"no export file {path}")
    try:
        payload = json.loads(path.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValidationError(f"{path} is not a JSON export: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("format") != EXPORT_FORMAT:
        raise ValidationError(f"{path} is not a {EXPORT_FORMAT} document")
    schema_version = payload.get("schema_version")
    if not isinstance(schema_version, int) or schema_version > SCHEMA_VERSION:
        raise ValidationError(
            f"export schema version {schema_version!r} is newer than"
            f" this caskly supports ({SCHEMA_VERSION})"
        )
    tables_payload = payload.get("tables")
    if not isinstance(tables_payload, dict) or not tables_payload:
        raise ValidationError("export contains no tables")
    known = _tables(store)
    unknown = [name for name in tables_payload if name not in known]
    if unknown:
        raise ValidationError(f"unknown table(s) in export: {unknown}")
    columns = {
        table: [
            str(row[1])
            for row in store.all(f"PRAGMA table_info({table})")  # noqa: S608
        ]
        for table in tables_payload
    }
    for table, rows in tables_payload.items():
        if not isinstance(rows, list):
            raise ValidationError(f"table {table} is not a list of rows")
        for row in rows:
            if not isinstance(row, dict) or set(row) - set(columns[table]):
                raise ValidationError(
                    f"table {table} has a row with unknown columns:"
                    f" {sorted(set(row) - set(columns[table]))}"
                    if isinstance(row, dict)
                    else f"table {table} has a non-object row"
                )
    existing = _counts(store, known)
    non_empty = {
        table: count
        for table, count in existing.items()
        if count and table != "audit_log"
    }
    if non_empty and not args.replace:
        raise ConflictError(
            "database already holds data ("
            + ", ".join(f"{t}={c}" for t, c in sorted(non_empty.items()))
            + "); import into a fresh database or pass --replace"
        )
    imported: dict[str, int] = {}
    with store.write(args.actor):
        # FK enforcement is deferred to the explicit check below so
        # tables can load in any order within the one transaction.
        store.conn.execute("PRAGMA defer_foreign_keys = ON")
        if args.replace:
            for table in reversed(known):
                if table != "audit_log":
                    store.conn.execute(f"DELETE FROM {table}")  # noqa: S608
        for table, rows in tables_payload.items():
            if table == "audit_log":
                continue  # the importing database keeps its own trail
            cols = columns[table]
            sql = (
                f"INSERT INTO {table} ({', '.join(cols)})"  # noqa: S608
                f" VALUES ({', '.join('?' for _ in cols)})"
            )
            try:
                store.conn.executemany(
                    sql, [tuple(row.get(col) for col in cols) for row in rows]
                )
            except sqlite3.IntegrityError as exc:
                raise ValidationError(f"importing {table} failed: {exc}") from exc
            imported[table] = len(rows)
        violations = store.all("PRAGMA foreign_key_check")
        if violations:
            raise ValidationError(
                f"import would break {len(violations)} foreign key(s);"
                " nothing was imported"
            )
        store.audit(
            args.actor,
            "import",
            "database",
            str(path),
            {
                "rows": sum(imported.values()),
                "replace": bool(args.replace),
                "schema_version": schema_version,
            },
        )
    return {
        "import": str(path),
        "schema_version": schema_version,
        "imported": imported,
        "rows": sum(imported.values()),
        "replaced": bool(args.replace),
    }


def register(sub: argparse._SubParsersAction[Any]) -> None:
    backup = sub.add_parser("backup", help="database backup snapshots").add_subparsers(
        dest="backup_command", required=True
    )
    p = backup.add_parser("create", help="snapshot the database")
    p.add_argument("path")
    p.add_argument("--force", action="store_true")
    p.set_defaults(handler=backup_create)
    p = backup.add_parser("verify", help="check a snapshot file")
    p.add_argument("path")
    p.set_defaults(handler=backup_verify)
    p = sub.add_parser("export", help="dump tables to a JSON document")
    p.add_argument("path")
    p.add_argument("--table", action="append", help="only this table (repeatable)")
    p.add_argument("--force", action="store_true")
    p.set_defaults(handler=export_data)
    p = sub.add_parser("import", help="load a JSON export")
    p.add_argument("path")
    p.add_argument("--replace", action="store_true", help="clear existing data first")
    p.set_defaults(handler=import_data)
