"""SQLite storage: schema, migrations, transactions and the audit log."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA_V1 = """
CREATE TABLE customers(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT UNIQUE, email TEXT,
  sms_consent INTEGER NOT NULL DEFAULT 0, email_consent INTEGER NOT NULL DEFAULT 0,
  notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE vehicles(
  id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id),
  year INTEGER, make TEXT, model TEXT, engine TEXT, vin TEXT UNIQUE, plate TEXT,
  mileage INTEGER, next_service_on TEXT);
CREATE TABLE appointments(
  id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id),
  vehicle_id INTEGER REFERENCES vehicles(id), starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
  reason TEXT NOT NULL, technician TEXT, source TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'booked'
    CHECK(status IN ('booked','arrived','completed','cancelled','no_show')),
  created_at TEXT NOT NULL);
CREATE INDEX appointments_window ON appointments(starts_at, ends_at);
CREATE TABLE parts(
  id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  brand TEXT NOT NULL DEFAULT '', fitment TEXT NOT NULL DEFAULT '',
  supplier TEXT NOT NULL DEFAULT '', unit_cost INTEGER NOT NULL DEFAULT 0,
  price INTEGER, on_hand INTEGER NOT NULL DEFAULT 0 CHECK(on_hand >= 0),
  reorder_point INTEGER NOT NULL DEFAULT 0, reorder_qty INTEGER NOT NULL DEFAULT 0,
  kind TEXT NOT NULL DEFAULT 'part' CHECK(kind IN ('part','consumable')),
  unit TEXT NOT NULL DEFAULT 'each');
CREATE TABLE stock_moves(
  id INTEGER PRIMARY KEY, part_id INTEGER NOT NULL REFERENCES parts(id),
  qty INTEGER NOT NULL, unit_cost INTEGER NOT NULL, reason TEXT NOT NULL,
  reference TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE labor_guide(
  code TEXT PRIMARY KEY, description TEXT NOT NULL, hours INTEGER NOT NULL,
  applies_to TEXT NOT NULL DEFAULT '', source TEXT NOT NULL);
CREATE TABLE jobs(
  id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id),
  vehicle_id INTEGER REFERENCES vehicles(id), concern TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN
    ('draft','sent','approved','declined','in_progress','ready','invoiced')),
  approved_by TEXT, approved_total INTEGER, approved_at TEXT,
  invoiced_at TEXT, total INTEGER, tax INTEGER, created_at TEXT NOT NULL);
CREATE TABLE job_lines(
  id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id),
  kind TEXT NOT NULL CHECK(kind IN ('labor','part','fee')),
  part_id INTEGER REFERENCES parts(id), description TEXT NOT NULL,
  qty INTEGER NOT NULL CHECK(qty > 0), unit_price INTEGER NOT NULL CHECK(unit_price >= 0));
CREATE TABLE journal(
  id INTEGER PRIMARY KEY, posted_on TEXT NOT NULL, memo TEXT NOT NULL,
  reference TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE journal_lines(
  id INTEGER PRIMARY KEY, journal_id INTEGER NOT NULL REFERENCES journal(id),
  account TEXT NOT NULL, debit INTEGER NOT NULL DEFAULT 0, credit INTEGER NOT NULL DEFAULT 0,
  CHECK(debit >= 0 AND credit >= 0 AND (debit = 0) <> (credit = 0)));
CREATE TABLE outbox(
  id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id),
  channel TEXT NOT NULL CHECK(channel IN ('sms','email')), recipient TEXT NOT NULL,
  subject TEXT NOT NULL DEFAULT '', body TEXT NOT NULL, dedupe_key TEXT UNIQUE,
  status TEXT NOT NULL DEFAULT 'queued'
    CHECK(status IN ('queued','sending','sent','dry_run','failed','cancelled')),
  error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, sent_at TEXT);
CREATE TABLE messages(
  id INTEGER PRIMARY KEY, phone TEXT NOT NULL, body TEXT NOT NULL,
  source TEXT NOT NULL, urgent INTEGER NOT NULL DEFAULT 0,
  handled INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE call_sessions(
  call_id TEXT PRIMARY KEY, state TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE audit(
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL,
  action TEXT NOT NULL, detail TEXT NOT NULL);
"""

MIGRATIONS = (SCHEMA_V1,)


def connect(path: Path) -> sqlite3.Connection:
    """Open the database, applying any pending migrations."""
    conn = sqlite3.connect(path, timeout=15, isolation_level=None)
    os.chmod(path, 0o600)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA user_version").fetchone()[0] >= len(MIGRATIONS):
        return
    with transaction(conn):
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            for statement in script.split(";"):
                if statement.strip():
                    conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {number}")


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Write transaction. Re-entrant: nested use joins the outer transaction."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def audit(conn: sqlite3.Connection, at: str, actor: str, action: str, detail: Any) -> None:
    conn.execute("INSERT INTO audit(at,actor,action,detail) VALUES(?,?,?,?)",
                 (at, actor, action, json.dumps(detail, default=str)))
