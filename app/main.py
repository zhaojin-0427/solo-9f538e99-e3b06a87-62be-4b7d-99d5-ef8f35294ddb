"""标签分色与签样 FastAPI 服务。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import RedirectResponse

from .db import get_conn, init_db
from .models import (
    ManuscriptDetailOut,
    ManuscriptIn,
    ManuscriptOut,
    PlateOut,
    PlatesOut,
    SignoffIn,
    SignoffOut,
)
from .separation import Layer, region_hash, separate


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="标签分色与签样接口",
    description=(
        "单款标签印前分色/签样：每稿提交至多 80 个轴对齐矩形图层（从底到顶），"
        "支持专色叠印与挖空；按现稿列出有墨色版，墨区与最近签样相同则沿用，"
        "否则输出互不重叠的着墨矩形供制版。"
    ),
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse(url="/docs")


def _separate_payload(payload: ManuscriptIn) -> dict[str, list[tuple[int, int, int, int]]]:
    layers = [
        Layer(
            x0=item.x0,
            y0=item.y0,
            x1=item.x1,
            y1=item.y1,
            color=item.color,
            knockout=item.knockout,
        )
        for item in payload.layers
    ]
    return separate(layers)


@app.post("/manuscripts", response_model=ManuscriptOut, status_code=201, tags=["稿样"])
def submit_manuscript(payload: ManuscriptIn, conn: sqlite3.Connection = Depends(get_conn)) -> Any:
    """改稿交稿：提交图层，返回稿号。"""
    # IMMEDIATE 事务锁定写库，保证与并发签样的判定互不穿插。
    conn.execute("BEGIN IMMEDIATE")
    cur = conn.execute(
        "INSERT INTO manuscripts (layer_count) VALUES (?)", (len(payload.layers),)
    )
    manuscript_id = int(cur.lastrowid)
    conn.executemany(
        """
        INSERT INTO layers (manuscript_id, stack_index, x0, y0, x1, y1, color, knockout)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                manuscript_id,
                index,
                layer.x0,
                layer.y0,
                layer.x1,
                layer.y1,
                layer.color,
                1 if layer.knockout else 0,
            )
            for index, layer in enumerate(payload.layers)
        ],
    )

    plates = _separate_payload(payload)
    conn.executemany(
        """
        INSERT INTO plates (manuscript_id, color, rects_json, region_hash)
        VALUES (?, ?, ?, ?)
        """,
        [
            (manuscript_id, color, json.dumps(rects), region_hash(rects))
            for color, rects in plates.items()
        ],
    )
    row = conn.execute(
        "SELECT manuscript_id, layer_count, created_at FROM manuscripts WHERE manuscript_id=?",
        (manuscript_id,),
    ).fetchone()
    return dict(row)


@app.get("/manuscripts", response_model=list[ManuscriptOut], tags=["稿样"])
def list_manuscripts(conn: sqlite3.Connection = Depends(get_conn)) -> Any:
    rows = conn.execute(
        "SELECT manuscript_id, layer_count, created_at FROM manuscripts ORDER BY manuscript_id"
    ).fetchall()
    return [dict(row) for row in rows]


@app.get("/manuscripts/{manuscript_id}", response_model=ManuscriptDetailOut, tags=["稿样"])
def get_manuscript(manuscript_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> Any:
    head = conn.execute(
        "SELECT manuscript_id, layer_count, created_at FROM manuscripts WHERE manuscript_id=?",
        (manuscript_id,),
    ).fetchone()
    if head is None:
        raise HTTPException(status_code=404, detail=f"稿号 {manuscript_id} 不存在")
    layer_rows = conn.execute(
        """
        SELECT x0, y0, x1, y1, color, knockout
        FROM layers WHERE manuscript_id=? ORDER BY stack_index
        """,
        (manuscript_id,),
    ).fetchall()
    return {
        "manuscript_id": head["manuscript_id"],
        "layer_count": head["layer_count"],
        "created_at": head["created_at"],
        "layers": [
            {
                "x0": row["x0"],
                "y0": row["y0"],
                "x1": row["x1"],
                "y1": row["y1"],
                "color": row["color"],
                "knockout": bool(row["knockout"]),
            }
            for row in layer_rows
        ],
    }


def _latest_approved_signoff(conn: sqlite3.Connection, color: str) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT signoff_id, proof_manuscript_id, color, region_hash
        FROM signoffs
        WHERE color=? AND status='approved'
        ORDER BY signoff_id DESC
        LIMIT 1
        """,
        (color,),
    ).fetchone()


@app.get("/manuscripts/{manuscript_id}/plates", response_model=PlatesOut, tags=["分色"])
def get_plates(manuscript_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> Any:
    """按现稿列出有墨的各色版，并判定是否沿用最近签过的版。"""
    head = conn.execute(
        "SELECT 1 FROM manuscripts WHERE manuscript_id=?", (manuscript_id,)
    ).fetchone()
    if head is None:
        raise HTTPException(status_code=404, detail=f"稿号 {manuscript_id} 不存在")

    plate_rows = conn.execute(
        "SELECT color, rects_json, region_hash FROM plates WHERE manuscript_id=? ORDER BY color",
        (manuscript_id,),
    ).fetchall()

    plates: list[PlateOut] = []
    for row in plate_rows:
        signoff = _latest_approved_signoff(conn, row["color"])
        reused = signoff is not None and signoff["region_hash"] == row["region_hash"]
        plates.append(
            PlateOut(
                color=row["color"],
                rects=json.loads(row["rects_json"]),
                region_hash=row["region_hash"],
                reused=reused,
                source_signoff_id=signoff["signoff_id"] if reused else None,
                source_manuscript_id=(
                    signoff["proof_manuscript_id"] if reused else None
                ),
            )
        )
    return PlatesOut(manuscript_id=manuscript_id, plates=plates)


@app.post("/signoffs", response_model=SignoffOut, status_code=201, tags=["签样"])
def post_signoff(payload: SignoffIn, conn: sqlite3.Connection = Depends(get_conn)) -> Any:
    """工人凭打样稿号和墨色签样。

    入账条件：该色须在打样稿与最新稿中都有墨，且两稿墨区完全相同；
    不满足则退回，保留原签样（退回记录留痕）。
    """
    conn.execute("BEGIN IMMEDIATE")

    proof = conn.execute(
        "SELECT manuscript_id FROM manuscripts WHERE manuscript_id=?",
        (payload.proof_manuscript_id,),
    ).fetchone()
    if proof is None:
        raise HTTPException(
            status_code=404, detail=f"打样稿号 {payload.proof_manuscript_id} 不存在"
        )

    proof_plate = conn.execute(
        "SELECT region_hash FROM plates WHERE manuscript_id=? AND color=?",
        (payload.proof_manuscript_id, payload.color),
    ).fetchone()

    current = conn.execute(
        "SELECT manuscript_id FROM manuscripts ORDER BY manuscript_id DESC LIMIT 1"
    ).fetchone()
    current_plate = None
    if current is not None:
        current_plate = conn.execute(
            "SELECT region_hash FROM plates WHERE manuscript_id=? AND color=?",
            (current["manuscript_id"], payload.color),
        ).fetchone()

    previous = _latest_approved_signoff(conn, payload.color)

    if proof_plate is None:
        status, reason = "returned", "该色在打样稿中无墨，不能入账，保留原签样"
    elif current_plate is None:
        status, reason = "returned", "该色在最新稿中无墨，不能入账，保留原签样"
    elif proof_plate["region_hash"] != current_plate["region_hash"]:
        status, reason = "returned", "打样稿与最新稿墨区不一致，不能入账，保留原签样"
    else:
        status, reason = "approved", "两稿均有墨且墨区完全相同，签样入账"

    cur = conn.execute(
        """
        INSERT INTO signoffs
            (proof_manuscript_id, color, worker, status, reason,
             region_hash, previous_signoff_id)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            payload.proof_manuscript_id,
            payload.color,
            payload.worker,
            status,
            reason,
            proof_plate["region_hash"] if proof_plate is not None else None,
            previous["signoff_id"] if previous is not None else None,
        ),
    )
    row = conn.execute(
        "SELECT * FROM signoffs WHERE signoff_id=?", (cur.lastrowid,)
    ).fetchone()
    return dict(row)


@app.get("/signoffs", response_model=list[SignoffOut], tags=["签样"])
def list_signoffs(
    color: str | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
    conn: sqlite3.Connection = Depends(get_conn),
) -> Any:
    """签样留痕查询，可按色名/状态过滤（参数名 status，取值 approved/returned）。"""
    sql = "SELECT * FROM signoffs WHERE 1=1"
    params: list[Any] = []
    if color:
        sql += " AND color=?"
        params.append(color.strip())
    if status_filter:
        if status_filter not in ("approved", "returned"):
            raise HTTPException(status_code=422, detail="status 仅支持 approved 或 returned")
        sql += " AND status=?"
        params.append(status_filter)
    sql += " ORDER BY signoff_id"
    rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]
