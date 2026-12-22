"""The unit of wiring shared by every entry point (MCP, phone, CLI)."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config as config_module
from . import db
from .util import ShopError, now


class Shop:
    """Holds the data directory, configuration, database handle and clock."""

    def __init__(self, directory: Path | None = None, clock=None, actor: str = "staff"):
        self.directory = directory or config_module.data_dir()
        self.config: dict[str, Any] = config_module.load(self.directory)
        self.conn: sqlite3.Connection = db.connect(self.directory / "shop.db")
        self.actor = actor
        self._clock = clock

    def now(self) -> datetime:
        return self._clock() if self._clock else now(self.config["timezone"])

    def stamp(self) -> str:
        return self.now().isoformat()

    def tx(self):
        return db.transaction(self.conn)

    def audit(self, action: str, detail: Any) -> None:
        db.audit(self.conn, self.stamp(), self.actor, action, detail)

    def insert(self, table: str, **values: Any) -> int:
        """Insert a row. Table and column names come from code, never from input."""
        columns = ",".join(values)
        marks = ",".join("?" * len(values))
        cursor = self.conn.execute(f"INSERT INTO {table}({columns}) VALUES({marks})", tuple(values.values()))
        return int(cursor.lastrowid)

    def one(self, table: str, row_id: Any) -> dict[str, Any]:
        row = self.conn.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()
        if row is None:
            raise ShopError(f"no {table.rstrip('s')} with id {row_id}")
        return dict(row)

    def rows(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in self.conn.execute(sql, params)]

    def close(self) -> None:
        self.conn.close()
