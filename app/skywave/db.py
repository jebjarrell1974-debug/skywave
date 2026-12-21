import sqlite3
import threading
from contextlib import contextmanager

from . import config

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
  id INTEGER PRIMARY KEY,
  path TEXT UNIQUE NOT NULL,
  title TEXT, artist TEXT, album TEXT, genre TEXT, year INTEGER,
  duration REAL, category TEXT NOT NULL DEFAULT 'General',
  gain_db REAL,
  pool TEXT,                       -- DJ pool the file came from
  intro_sec REAL,                  -- measured talk-over window; -1 = none
  enabled INTEGER NOT NULL DEFAULT 1,
  play_count INTEGER NOT NULL DEFAULT 0,
  last_played REAL,
  added_at REAL NOT NULL,
  mtime REAL
);
CREATE INDEX IF NOT EXISTS tracks_cat ON tracks(category, enabled);
CREATE TABLE IF NOT EXISTS log (
  id INTEGER PRIMARY KEY,
  position REAL NOT NULL,
  kind TEXT NOT NULL,              -- song | voice | show
  track_id INTEGER,
  episode_id INTEGER,              -- for show items
  path TEXT,                       -- for voice items once rendered
  text TEXT,                       -- voice break script
  status TEXT NOT NULL DEFAULT 'ready',  -- ready | pending | failed | sent
  source TEXT NOT NULL DEFAULT 'rotation', -- rotation | director | manual
  note TEXT,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
  id INTEGER PRIMARY KEY,
  aired_at REAL NOT NULL,
  log_id INTEGER, track_id INTEGER,
  kind TEXT, title TEXT, artist TEXT, source TEXT
);
CREATE TABLE IF NOT EXISTS shows (
  id INTEGER PRIMARY KEY,
  feed_url TEXT UNIQUE NOT NULL,
  title TEXT NOT NULL, author TEXT,
  auto_air INTEGER NOT NULL DEFAULT 1,
  last_checked REAL, error TEXT,
  added_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS episodes (
  id INTEGER PRIMARY KEY,
  show_id INTEGER NOT NULL,
  guid TEXT NOT NULL,
  title TEXT NOT NULL,
  edition TEXT NOT NULL DEFAULT '',      -- e.g. "Cybersecurity Report", "A.I. News"
  published REAL NOT NULL,
  audio_url TEXT NOT NULL,
  path TEXT, duration REAL, gain_db REAL,
  attempts INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL,                  -- new | ready | queued | aired | skipped | failed
  UNIQUE(show_id, guid)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def _add_missing_columns(c: sqlite3.Connection) -> None:
    """Bring a database made by an earlier version up to date."""
    for table, column, kind in (("log", "episode_id", "INTEGER"), ("tracks", "pool", "TEXT"),
                                ("tracks", "intro_sec", "REAL")):
        if column in {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}:
            continue
        c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        if column == "pool":
            c.execute("UPDATE tracks SET mtime=NULL")  # the next scan re-reads every file and fills it in


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(config.DB_PATH, check_same_thread=False, isolation_level=None)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.executescript(SCHEMA)
        _add_missing_columns(_conn)
        for k, v in config.DEFAULT_SETTINGS.items():
            _conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
    return _conn


@contextmanager
def tx():
    with _lock:
        c = conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise


def q(sql: str, args=()) -> list[sqlite3.Row]:
    with _lock:
        return conn().execute(sql, args).fetchall()


def q1(sql: str, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def ex(sql: str, args=()) -> int:
    with _lock:
        cur = conn().execute(sql, args)
        return cur.lastrowid


def get_settings() -> dict[str, str]:
    return {r["key"]: r["value"] for r in q("SELECT key, value FROM settings")}


def setting(key: str) -> str:
    r = q1("SELECT value FROM settings WHERE key=?", (key,))
    return r["value"] if r else config.DEFAULT_SETTINGS.get(key, "")


def set_setting(key: str, value: str) -> None:
    ex("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
       (key, value))
