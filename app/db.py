"""SQLite 存储层：稿、图层、色版、签样。"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator

DB_PATH = os.environ.get("LABEL_DB_PATH", os.path.join(os.getcwd(), "data", "label.db"))

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS manuscripts (
    manuscript_id INTEGER PRIMARY KEY AUTOINCREMENT,
    layer_count   INTEGER NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS layers (
    layer_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    manuscript_id INTEGER NOT NULL REFERENCES manuscripts(manuscript_id),
    stack_index   INTEGER NOT NULL,
    x0 INTEGER NOT NULL, y0 INTEGER NOT NULL,
    x1 INTEGER NOT NULL, y1 INTEGER NOT NULL,
    color    TEXT NOT NULL,
    knockout INTEGER NOT NULL,
    UNIQUE(manuscript_id, stack_index)
);

CREATE TABLE IF NOT EXISTS plates (
    plate_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    manuscript_id INTEGER NOT NULL REFERENCES manuscripts(manuscript_id),
    color        TEXT NOT NULL,
    rects_json   TEXT NOT NULL,
    region_hash  TEXT NOT NULL,
    UNIQUE(manuscript_id, color)
);

CREATE TABLE IF NOT EXISTS signoffs (
    signoff_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    proof_manuscript_id  INTEGER NOT NULL REFERENCES manuscripts(manuscript_id),
    color                TEXT NOT NULL,
    worker               TEXT NOT NULL,
    status               TEXT NOT NULL CHECK (status IN ('approved', 'returned')),
    reason               TEXT NOT NULL,
    region_hash          TEXT,
    previous_signoff_id  INTEGER REFERENCES signoffs(signoff_id),
    created_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_signoffs_color_status
    ON signoffs(color, status, signoff_id);
CREATE INDEX IF NOT EXISTS idx_layers_manuscript ON layers(manuscript_id);
CREATE INDEX IF NOT EXISTS idx_plates_manuscript ON plates(manuscript_id);
"""


def connect(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or DB_PATH
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db(db_path: str | None = None) -> None:
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def get_conn() -> Iterator[sqlite3.Connection]:
    """FastAPI 依赖：每请求一个连接，写操作串行化以保证签样判定一致。"""
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
