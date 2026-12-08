#!/usr/bin/env python3
"""模拟“交稿写事务进行到一半进程被 SIGKILL”的中断场景。

用法: python scripts/crash_writer.py <sqlite_db_path>

它以 autocommit 连接打开 SQLite，执行 BEGIN IMMEDIATE，插入稿头和
一层图层（模拟一次交稿的多表写入中途），随后直接向自身发送 SIGKILL：
既不提交也不关闭连接。进程死亡后 SQLite 回滚未提交事务，下次打开库时
WAL 恢复，不会留下半稿。供中断恢复自测与 Docker/裸机演示使用。
"""

from __future__ import annotations

import os
import signal
import sqlite3
import sys


def main(db_path: str) -> None:
    conn = sqlite3.connect(db_path, isolation_level=None, timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "INSERT INTO manuscripts (layer_count) VALUES (1)"
        )
        manuscript_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO layers
                (manuscript_id, stack_index, x0, y0, x1, y1, color, knockout)
            VALUES (?, 0, 0, 0, 9, 9, 'crash-marker', 0)
            """,
            (manuscript_id,),
        )
        # 故意停在这里：事务未提交、连接未关闭，直接被 kill -9。
        sys.stderr.write(
            f"crash-writer: 已插入未提交稿头 manuscript_id={manuscript_id}，"
            "立即 SIGKILL\n"
        )
        sys.stderr.flush()
        os.kill(os.getpid(), signal.SIGKILL)
    finally:
        # 正常路径不会走到（SIGKILL 不可捕获）；保留以满足静态检查。
        conn.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: crash_writer.py <sqlite_db_path>", file=sys.stderr)
        raise SystemExit(2)
    main(sys.argv[1])
