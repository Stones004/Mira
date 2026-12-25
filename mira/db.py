"""SQLite storage. Each thread gets its own connection (the scheduler runs in one)."""
import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE facts (
  id INTEGER PRIMARY KEY,
  category TEXT, content TEXT, sensitive INTEGER DEFAULT 0,
  created_at TEXT, updated_at TEXT,
  superseded_by INTEGER
);
CREATE TABLE reminders (
  id INTEGER PRIMARY KEY,
  text TEXT NOT NULL,
  due_at TEXT NOT NULL,                      -- UTC
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','fired','done','cancelled')),
  snooze_count INTEGER NOT NULL DEFAULT 0,
  kind TEXT NOT NULL DEFAULT 'reminder',
  created_at TEXT NOT NULL,
  fired_at TEXT,
  nag_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX reminders_due ON reminders(status, due_at);
CREATE TABLE messages (
  id INTEGER PRIMARY KEY,
  role TEXT NOT NULL CHECK (role IN ('user','assistant')),
  content TEXT NOT NULL,
  created_at TEXT NOT NULL,
  summarised INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE contacts (id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL, source TEXT);
CREATE TABLE aliases (
  kind TEXT NOT NULL, alias TEXT NOT NULL, target TEXT NOT NULL,
  PRIMARY KEY (kind, alias)
);
CREATE TABLE actions (
  id INTEGER PRIMARY KEY,
  tool TEXT NOT NULL, entity TEXT NOT NULL, entity_id INTEGER NOT NULL,
  before TEXT, after TEXT,                    -- JSON rows; before is NULL for a new row
  created_at TEXT NOT NULL, turn INTEGER NOT NULL,
  undone INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
V2 = """
ALTER TABLE messages ADD COLUMN extracted INTEGER NOT NULL DEFAULT 1;  -- 0 = memory step still to run
CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE drafts (
  id INTEGER PRIMARY KEY, to_name TEXT, to_email TEXT,
  subject TEXT NOT NULL, body TEXT NOT NULL, request TEXT NOT NULL, created_at TEXT NOT NULL
);
"""
V3 = """
CREATE TABLE mistakes (
  id INTEGER PRIMARY KEY, created_at TEXT NOT NULL,
  message TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
  trace TEXT NOT NULL                         -- JSON: the model's plan, what code did with it, what was shown
);
"""
V4 = """
CREATE TABLE contacts2 (id INTEGER PRIMARY KEY, name TEXT NOT NULL,
  email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '', source TEXT);
INSERT INTO contacts2 (id, name, email, source) SELECT id, name, email, source FROM contacts;
DROP TABLE contacts;
ALTER TABLE contacts2 RENAME TO contacts;
ALTER TABLE drafts ADD COLUMN channel TEXT NOT NULL DEFAULT 'email';
ALTER TABLE drafts ADD COLUMN phone TEXT NOT NULL DEFAULT '';
ALTER TABLE reminders ADD COLUMN link TEXT NOT NULL DEFAULT '';   -- button shown when it goes off
"""
STEPS = {1: SCHEMA, 2: V2, 3: V3, 4: V4}
VERSION = 4


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path == ":memory:":
            raise ValueError("Use a file: in-memory databases are not shared between threads.")
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        found = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if found > VERSION:
            raise RuntimeError(f"Database is version {found}, this code only knows {VERSION}.")
        for v in range(found + 1, VERSION + 1):
            self.conn.executescript(f"BEGIN;{STEPS[v]}PRAGMA user_version={v};COMMIT;")

    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA secure_delete=ON")
            self._local.conn = conn
        return conn

    @contextmanager
    def tx(self):
        """All-or-nothing write. Nested use joins the outer transaction."""
        c = self.conn
        if c.in_transaction:
            yield c
            return
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
        except BaseException:
            c.execute("ROLLBACK")
            raise
        c.execute("COMMIT")

    def one(self, sql, args=()):
        row = self.conn.execute(sql, args).fetchone()
        return dict(row) if row else None

    def all(self, sql, args=()):
        return [dict(r) for r in self.conn.execute(sql, args)]

    def get_state(self, key, default=None):
        row = self.one("SELECT value FROM state WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default

    def set_state(self, key, value):
        with self.tx() as c:
            if value is None:
                c.execute("DELETE FROM state WHERE key=?", (key,))
            else:
                c.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (key, json.dumps(value)))

    def close(self):
        conn = getattr(self._local, "conn", None)
        if conn:
            conn.close()
            self._local.conn = None
