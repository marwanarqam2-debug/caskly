"""SQLite storage: connection handling, migrations, audit, transactions.

Conventions enforced here for every domain module:

* The database file is created with ``0600`` permissions.
* Every mutation runs inside ``BEGIN IMMEDIATE`` so writers serialize,
  and writes an audit row in the same transaction.
* Mutations require a non-empty actor; reads do not.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from caskly.errors import NotFoundError, ValidationError
from caskly.schema import MIGRATIONS, SCHEMA_VERSION
from caskly.values import now_iso, require_text

logger = logging.getLogger("caskly.store")


class Store:
    """An open Caskly database."""

    def __init__(self, path: Path, conn: sqlite3.Connection) -> None:
        self.path = path
        self.conn = conn

    @classmethod
    def open(cls, path: str | Path, *, create: bool = False) -> Store:
        db_path = Path(path).expanduser()
        exists = db_path.exists()
        if not exists and not create:
            raise NotFoundError(
                f"database {db_path} does not exist; run 'caskly init' first"
            )
        if create:
            db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        # NORMAL is the standard WAL pairing: commits stay atomic
        # and consistent, and only an OS crash or power loss can
        # drop the last transactions -- FULL would fsync every
        # one of the hundred-plus migration commits on a fresh
        # database for no consistency gain.
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        store = cls(db_path, conn)
        store._migrate()
        if create or not exists:
            restrict_file(db_path, sidecars=True)
        return store

    def _migrate(self) -> None:
        current = int(self.conn.execute("PRAGMA user_version").fetchone()[0])
        if current > SCHEMA_VERSION:
            raise ValidationError(
                f"database schema version {current} is newer than this "
                f"caskly supports ({SCHEMA_VERSION}); upgrade caskly"
            )
        for version, sql in MIGRATIONS:
            if version <= current:
                continue
            # executescript commits any pending transaction first, so
            # the BEGIN/COMMIT must live inside the script itself.
            try:
                self.conn.executescript(
                    f"BEGIN IMMEDIATE;\n{sql}\n"
                    f"PRAGMA user_version = {version};\nCOMMIT;"
                )
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise

    @property
    def schema_version(self) -> int:
        return int(self.conn.execute("PRAGMA user_version").fetchone()[0])

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def write(self, actor: str | None) -> Iterator[sqlite3.Connection]:
        """Run a mutation atomically; ``actor`` is mandatory."""
        require_text(actor, "actor (--actor)")
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
        except BaseException:
            self.conn.execute("ROLLBACK")
            logger.debug("write rolled back actor=%s", actor)
            raise
        else:
            self.conn.execute("COMMIT")
            logger.debug("write committed actor=%s", actor)

    def audit(
        self,
        actor: str,
        action: str,
        entity: str,
        entity_id: int | str,
        details: dict[str, Any] | None = None,
    ) -> None:
        logger.debug(
            "audit actor=%s action=%s entity=%s/%s", actor, action, entity, entity_id
        )
        self.conn.execute(
            "INSERT INTO audit_log (at, actor, action, entity, entity_id, details)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                now_iso(),
                actor,
                action,
                entity,
                str(entity_id),
                json.dumps(details or {}, sort_keys=True),
            ),
        )

    def one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self.conn.execute(sql, params).fetchone()
        return row

    def all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        return list(self.conn.execute(sql, params).fetchall())

    def scalar(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        row = self.one(sql, params)
        return None if row is None else row[0]


def restrict_file(path: Path, *, sidecars: bool = False) -> None:
    """Best-effort 0600 on a private file (and WAL sidecars).

    The database, its sidecars, backups and exports all carry
    the estate's records, so every one is owner-only; this is
    the single implementation the store and transfer share.
    """
    candidates = [path]
    if sidecars:
        candidates += [Path(f"{path}-wal"), Path(f"{path}-shm")]
    for candidate in candidates:
        try:
            os.chmod(candidate, 0o600)
        except OSError:
            pass


def row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def rows_dict(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(zip(row.keys(), row, strict=True)) for row in rows]
