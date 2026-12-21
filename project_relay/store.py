"""SQLite persistence. One connection, one lock, explicit transactions."""

from contextlib import contextmanager
import sqlite3
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS personas (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  open_id TEXT NOT NULL UNIQUE,
  extension_reader INTEGER NOT NULL,
  send_grant INTEGER NOT NULL,
  factories TEXT NOT NULL,
  versions TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS contacts (
  open_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  factory TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  token TEXT PRIMARY KEY,
  persona_id TEXT NOT NULL,
  scope TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  family TEXT NOT NULL,
  model TEXT NOT NULL,
  name TEXT NOT NULL,
  factory TEXT NOT NULL,
  version TEXT NOT NULL,
  owner TEXT NOT NULL,
  engineer_name TEXT,
  engineer_open_id TEXT,
  group_id TEXT,
  group_name TEXT,
  stage TEXT NOT NULL,
  note TEXT NOT NULL,
  template_id TEXT NOT NULL,
  revision INTEGER NOT NULL,
  next_follow_at TEXT,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nodes (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  title TEXT NOT NULL,
  due_phrase TEXT,
  due_on TEXT,
  status TEXT NOT NULL,
  detail TEXT NOT NULL,
  sort_order INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS risks (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  text TEXT NOT NULL,
  depends_on TEXT
);
CREATE TABLE IF NOT EXISTS evidence (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  observed_at TEXT NOT NULL,
  known TEXT,
  expected TEXT,
  conflict TEXT,
  quote TEXT NOT NULL,
  raw_held TEXT,
  untrusted INTEGER NOT NULL DEFAULT 0,
  source_id TEXT,
  external_key TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS sources (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  title TEXT NOT NULL,
  external_id TEXT NOT NULL,
  field_map TEXT NOT NULL,
  cursor TEXT,
  revision TEXT,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_cursors (
  source_id TEXT NOT NULL,
  project_id TEXT NOT NULL,
  revision TEXT NOT NULL,
  PRIMARY KEY (source_id, project_id)
);
CREATE TABLE IF NOT EXISTS templates (
  id TEXT PRIMARY KEY,
  label TEXT NOT NULL,
  body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS plans (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  creator_id TEXT NOT NULL,
  state TEXT NOT NULL,
  timezone TEXT NOT NULL,
  cycle_kind TEXT NOT NULL,
  cycle_time TEXT NOT NULL,
  weekday INTEGER,
  auto_authorized INTEGER NOT NULL,
  manual_recipient TEXT,
  stop_phrases TEXT NOT NULL,
  last_checked_at TEXT,
  next_run_at TEXT NOT NULL,
  revision INTEGER NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS previews (
  id TEXT PRIMARY KEY,
  plan_id TEXT,
  project_id TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  body TEXT NOT NULL,
  recipient_type TEXT,
  recipient_id TEXT,
  recipient_label TEXT,
  status TEXT NOT NULL,
  reason TEXT,
  dedup_key TEXT,
  project_revision INTEGER NOT NULL,
  expires_at TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS receipts (
  id TEXT PRIMARY KEY,
  preview_id TEXT,
  project_id TEXT NOT NULL,
  recipient_id TEXT,
  dedup_key TEXT NOT NULL,
  body TEXT NOT NULL,
  status TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audits (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entity TEXT NOT NULL,
  entity_id TEXT NOT NULL,
  op TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  before_json TEXT,
  after_json TEXT,
  at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
  event_id TEXT PRIMARY KEY,
  nonce TEXT UNIQUE,
  event_type TEXT,
  chat_type TEXT,
  chat_id TEXT,
  sender_open_id TEXT,
  accepted INTEGER NOT NULL,
  result TEXT NOT NULL,
  received_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_messages (
  message_id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  chat_type TEXT NOT NULL,
  sender_open_id TEXT,
  text TEXT NOT NULL,
  sent_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memberships (
  chat_id TEXT NOT NULL,
  open_id TEXT NOT NULL,
  PRIMARY KEY (chat_id, open_id)
);
CREATE TABLE IF NOT EXISTS replies (
  id TEXT PRIMARY KEY,
  event_id TEXT,
  chat_id TEXT,
  chat_type TEXT,
  recipient_open_id TEXT,
  body TEXT NOT NULL,
  status TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_config (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  mode TEXT NOT NULL,
  endpoint TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  event TEXT NOT NULL,
  detail TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path):
        self.path = str(path)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('PRAGMA foreign_keys=ON')
        self.conn.executescript(SCHEMA)
        self._migrate(self.conn)
        self.conn.commit()

    def _migrate(self, conn):
        """Add columns the first schema did not have. Existing local desks keep their rows."""
        additions = (
            ('previews', 'occurrence', 'TEXT'),
            ('previews', 'seen_rowid', 'INTEGER'),
            ('previews', 'message_id', 'TEXT'),
            ('evidence', 'message_id', 'TEXT'),
            ('evidence', 'revoked', 'INTEGER NOT NULL DEFAULT 0'),
            ('evidence', 'audit_id', 'INTEGER'),
        )
        for table, name, decl in additions:
            have = {row[1] for row in conn.execute(f'PRAGMA table_info({table})')}
            if name not in have:
                conn.execute(f'ALTER TABLE {table} ADD COLUMN {name} {decl}')

    def close(self):
        with self.lock:
            self.conn.close()

    @contextmanager
    def tx(self):
        with self.lock:
            try:
                yield self.conn
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def meta(self, key):
        row = self.conn.execute('SELECT value FROM meta WHERE key = ?', (key,)).fetchone()
        return row['value'] if row else None
