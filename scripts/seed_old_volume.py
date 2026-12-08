#!/usr/bin/env python3
"""播种一个“旧服务时代”的 SQLite 卷，用于验证新服务直接挂回旧卷。

用法: python scripts/seed_old_volume.py <sqlite_db_path>

内容（与修复前 baseline 的四表 schema 完全一致，layers 没有 coords_json 列）：
- 稿 1：红底整版 + 蓝色挖空竖条 [4,0,6,10]（即“蓝边在 x=4/6”的旧版）；
- 稿 1 的红、蓝两色各有一笔 approved 签样（蓝签样 id=1，其间还有一笔
  returned 留痕 id=2，红签样 id=3）；
- 墨区矩形与 SHA-256 指纹由当前 app.separation 按同一套分色规则计算
  （数值坐标为普通 int，新旧算法结果一致），模拟“当时入账的墨区”。

新服务首次启动会对该库做 additive 迁移（补 coords_json），旧数据原样保留。
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.separation import Layer, region_hash, separate  # noqa: E402

LEGACY_SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE manuscripts (
    manuscript_id INTEGER PRIMARY KEY AUTOINCREMENT,
    layer_count   INTEGER NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE layers (
    layer_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    manuscript_id INTEGER NOT NULL REFERENCES manuscripts(manuscript_id),
    stack_index   INTEGER NOT NULL,
    x0 INTEGER NOT NULL, y0 INTEGER NOT NULL,
    x1 INTEGER NOT NULL, y1 INTEGER NOT NULL,
    color    TEXT NOT NULL,
    knockout INTEGER NOT NULL,
    UNIQUE(manuscript_id, stack_index)
);

CREATE TABLE plates (
    plate_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    manuscript_id INTEGER NOT NULL REFERENCES manuscripts(manuscript_id),
    color        TEXT NOT NULL,
    rects_json   TEXT NOT NULL,
    region_hash  TEXT NOT NULL,
    UNIQUE(manuscript_id, color)
);

CREATE TABLE signoffs (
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

CREATE INDEX idx_signoffs_color_status ON signoffs(color, status, signoff_id);
CREATE INDEX idx_layers_manuscript ON layers(manuscript_id);
CREATE INDEX idx_plates_manuscript ON plates(manuscript_id);
"""

OLD_CREATED_AT = "2026-12-01T08:00:00.000Z"


def seed(db_path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    if os.path.exists(db_path):
        raise SystemExit(f"目标库已存在：{db_path}（拒绝覆盖旧卷）")

    layers = [
        Layer(0, 0, 10, 10, "red", knockout=False),
        Layer(4, 0, 6, 10, "blue", knockout=True),
    ]
    plates = separate(layers)
    hashes = {color: region_hash(rects) for color, rects in plates.items()}

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(LEGACY_SCHEMA)
        conn.execute(
            "INSERT INTO manuscripts (manuscript_id, layer_count, created_at) "
            "VALUES (1, 2, ?)",
            (OLD_CREATED_AT,),
        )
        conn.executemany(
            """
            INSERT INTO layers
                (layer_id, manuscript_id, stack_index, x0, y0, x1, y1, color, knockout)
            VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (1, 0, 0, 0, 10, 10, "red", 0),
                (2, 1, 4, 0, 6, 10, "blue", 1),
            ],
        )
        plate_id = 1
        for color in sorted(plates):
            rects = plates[color]
            conn.execute(
                """
                INSERT INTO plates
                    (plate_id, manuscript_id, color, rects_json, region_hash)
                VALUES (?, 1, ?, ?, ?)
                """,
                (plate_id, color, json.dumps(rects), hashes[color]),
            )
            plate_id += 1

        # 蓝版：最初一笔有效签样（id=1）；其后一次拿旧稿签“已变化”的蓝版
        # 被退回（id=2，留痕，previous 指向 1），最近有效签样仍是 id=1。
        conn.execute(
            """
            INSERT INTO signoffs
                (signoff_id, proof_manuscript_id, color, worker, status, reason,
                 region_hash, previous_signoff_id, created_at)
            VALUES (1, 1, 'blue', 'old-zhang', 'approved',
                    '两稿均有墨且墨区完全相同，签样入账（旧卷历史）',
                    ?, NULL, ?)
            """,
            (hashes["blue"], OLD_CREATED_AT),
        )
        conn.execute(
            """
            INSERT INTO signoffs
                (signoff_id, proof_manuscript_id, color, worker, status, reason,
                 region_hash, previous_signoff_id, created_at)
            VALUES (2, 1, 'blue', 'old-zhang', 'returned',
                    '打样稿与最新稿墨区不一致，不能入账，保留原签样（旧卷历史）',
                    ?, 1, '2026-12-02T09:30:00.000Z')
            """,
            (hashes["blue"],),
        )
        conn.execute(
            """
            INSERT INTO signoffs
                (signoff_id, proof_manuscript_id, color, worker, status, reason,
                 region_hash, previous_signoff_id, created_at)
            VALUES (3, 1, 'red', 'old-li', 'approved',
                    '两稿均有墨且墨区完全相同，签样入账（旧卷历史）',
                    ?, NULL, '2026-12-01T08:05:00.000Z')
            """,
            (hashes["red"],),
        )
        conn.commit()
    finally:
        conn.close()

    # 干净关闭后 WAL 通常已 checkpoint；列出产物供演示核对。
    print(f"已播种旧卷: {db_path}")
    print(f"  blue rects={plates['blue']} hash={hashes['blue'][:16]}...")
    print(f"  red  rects={plates['red']} hash={hashes['red'][:16]}...")
    print("  signoffs: 1 approved(blue) / 2 returned(blue,prev=1) / 3 approved(red)")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: seed_old_volume.py <sqlite_db_path>", file=sys.stderr)
        raise SystemExit(2)
    seed(sys.argv[1])
