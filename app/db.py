"""SQLite 存储层：稿、图层、色版、签样。

兼容性约定：

- 表结构保持最初四表形态，新增列一律用 ``ALTER TABLE ADD COLUMN``  additive
  迁移，旧 SQLite 卷（含已入账的稿件/签样）可直接挂回，不重建、不搬移旧数据；
- ``layers.coords_json`` 保存每个图层四元组坐标的精确 JSON 整数
  （任意精度，含超出 int64 的坐标）；旧行该列为 NULL，读取时回退到
  x0..y1 四个 INTEGER 列——旧卷坐标均在 64 位范围内且为当时入账值。
"""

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
    coords_json TEXT,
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
    # isolation_level=None：关闭 sqlite3 模块的隐式事务，由路由显式
    # BEGIN IMMEDIATE / COMMIT，保证一次交稿的多表写入原子提交。
    # check_same_thread=False：FastAPI 对同步生成器依赖用线程池驱动
    # （连接在工作线程创建），而 async 路由在事件循环线程使用；每请求
    # 一个连接且请求内串行使用，SQLite 默认 serialized 线程模式下安全。
    conn = sqlite3.connect(
        path, timeout=30, isolation_level=None, check_same_thread=False
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    """对旧卷做 additive 迁移（幂等）。"""
    layer_cols = {row["name"] for row in conn.execute("PRAGMA table_info(layers)").fetchall()}
    if "coords_json" not in layer_cols:
        conn.execute("ALTER TABLE layers ADD COLUMN coords_json TEXT")


def init_db(db_path: str | None = None) -> None:
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
        migrate(conn)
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
