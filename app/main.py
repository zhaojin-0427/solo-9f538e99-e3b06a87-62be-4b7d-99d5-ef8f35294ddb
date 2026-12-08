"""标签分色与签样 FastAPI 服务。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse
from pydantic import ValidationError

from .coords import (
    coord_from_db,
    coords_from_json,
    coords_to_json,
    db_coord,
    parse_json_exact,
)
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
    version="1.1.0",
    lifespan=lifespan,
)


def _build_openapi() -> dict[str, Any]:
    """生成 OpenAPI，并把手工解析的 POST /manuscripts 请求模型注册进组件。"""
    if app.openapi_schema is not None:
        return app.openapi_schema
    from fastapi.openapi.utils import get_openapi

    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    schemas = schema.setdefault("components", {}).setdefault("schemas", {})
    # 路由为保证数字精度自行解析报文，未把 ManuscriptIn 声明为 body 参数，
    # 这里补注册请求体模型（坐标字段在 JSON Schema 中仍是 integer）。
    for model in (ManuscriptIn,):
        schemas[model.__name__] = model.model_json_schema(
            ref_template="#/components/schemas/{model}"
        )
    app.openapi_schema = schema
    return schema


app.openapi = _build_openapi  # type: ignore[method-assign]


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse(url="/docs")


@app.get("/healthz", tags=["运维"], summary="健康检查（含 SQLite 连通性）")
def healthz(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, str]:
    conn.execute("SELECT 1").fetchone()
    return {"status": "ok"}


def _layer_from_row(row: sqlite3.Row) -> dict[str, Any]:
    """把 layers 行还原为响应字典；坐标一律是精确 Python int。

    新写入的行以 ``coords_json`` 为权威精确值（支持超出 int64 的坐标）；
    旧卷行该列为 NULL，回退到 x0..y1 整数列（当时入账值，int64 内）。
    """
    if row["coords_json"]:
        x0, y0, x1, y1 = coords_from_json(row["coords_json"])
    else:
        x0 = coord_from_db(row["x0"])
        y0 = coord_from_db(row["y0"])
        x1 = coord_from_db(row["x1"])
        y1 = coord_from_db(row["y1"])
    return {
        "x0": x0,
        "y0": y0,
        "x1": x1,
        "y1": y1,
        "color": row["color"],
        "knockout": bool(row["knockout"]),
    }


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


@app.post("/manuscripts", response_model=ManuscriptOut, status_code=201, tags=["稿样"], openapi_extra={
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {"$ref": "#/components/schemas/ManuscriptIn"},
            }
        },
    },
})
async def submit_manuscript(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
) -> Any:
    """改稿交稿：提交图层，返回稿号。

    数值契约：坐标只要数学上是整数就照收——``4``、``4.0``、``4e0``、
    ``4.0e2`` 等写法等价，且全程不经过 float，不做舍入；坐标超出 SQLite
    64 位整数范围也可交稿。非整数坐标整稿 422，不写任何表，当前稿保持不变。

    本端点自行用 ``parse_float=Decimal`` 解析原始报文并以 Pydantic 校验，
    而不是让框架先用标准 json（float）解析：否则超大整值小数记号会在
    进入业务逻辑前被舍入，导致“边界挪一格”仍被判为同一墨区。
    """
    raw_body = await request.body()
    try:
        payload = ManuscriptIn.model_validate(parse_json_exact(raw_body))
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc
    except (json.JSONDecodeError, ValueError) as exc:
        raise RequestValidationError(
            [
                {
                    "type": "json_invalid",
                    "loc": ("body",),
                    "msg": f"JSON 解析失败：{exc}",
                    "input": {},
                }
            ]
        ) from exc

    # 分色是纯计算，放在写事务之外完成：既缩短 IMMEDIATE 锁持有时间，
    # 也保证算法异常时不会留下半稿。
    plates = _separate_payload(payload)

    # IMMEDIATE 事务锁定写库，保证一次交稿的多表写入原子提交，
    # 并与并发签样的判定互不穿插。
    conn.execute("BEGIN IMMEDIATE")
    cur = conn.execute(
        "INSERT INTO manuscripts (layer_count) VALUES (?)",
        (len(payload.layers),),
    )
    manuscript_id = int(cur.lastrowid)
    conn.executemany(
        """
        INSERT INTO layers
            (manuscript_id, stack_index, x0, y0, x1, y1, color, knockout, coords_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                manuscript_id,
                index,
                db_coord(layer.x0),
                db_coord(layer.y0),
                db_coord(layer.x1),
                db_coord(layer.y1),
                layer.color,
                1 if layer.knockout else 0,
                coords_to_json(layer.x0, layer.y0, layer.x1, layer.y1),
            )
            for index, layer in enumerate(payload.layers)
        ],
    )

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
    # 显式提交：确保 201 返回前整稿（稿头+图层+色版）已 durable 落库，
    # 进程在响应前后被杀都不会留下“有稿头无图层/色版”的半稿。
    conn.commit()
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
        SELECT x0, y0, x1, y1, color, knockout, coords_json
        FROM layers WHERE manuscript_id=? ORDER BY stack_index
        """,
        (manuscript_id,),
    ).fetchall()
    return {
        "manuscript_id": head["manuscript_id"],
        "layer_count": head["layer_count"],
        "created_at": head["created_at"],
        "layers": [_layer_from_row(row) for row in layer_rows],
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
    conn.commit()  # 签样判定与留痕原子落库后再返回。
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
