"""坐标数值契约与“相邻一格不得误沿用”回归测试。

覆盖任务要求：
- 数值为整数的 JSON 数字照收：整数、``4.0`` 小数、``4e0``/``4.0e2`` 指数写法；
- 全程精确，不被 float 舍入（含 2^53 以上的整值小数记号、超出 int64 的坐标）；
- 查稿/查版返回精确 JSON 整数（响应里是整数 token，不是 4.0 / 科学计数法）；
- 非整数坐标整稿 422，且不写任何数据，当前稿保持不变；
- 蓝色挖空边界相邻移动一格后墨区指纹变化，查版不得再沿用旧签样。
"""

from __future__ import annotations

import importlib
import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(monkeypatch, tmp_path):
    db_path = str(tmp_path / "coordinate.db")
    monkeypatch.setenv("LABEL_DB_PATH", db_path)

    import app.db as db_module
    import app.main as main_module

    importlib.reload(db_module)
    importlib.reload(main_module)
    db_module.init_db(db_path)

    with TestClient(main_module.app) as test_client:
        yield SimpleNamespace(client=test_client, path=db_path, main=main_module)


def _raw_post(test_client: TestClient, body: str | bytes):
    if isinstance(body, str):
        body = body.encode("utf-8")
    return test_client.post(
        "/manuscripts", content=body, headers={"content-type": "application/json"}
    )


def _rect_body(x0: str, y0: str, x1: str, y1: str,
               color: str = "red", knockout: bool = False) -> str:
    """拼原始 JSON 报文，坐标位置直接插入数字词法（如 '4.0'、'1e3'）。"""
    return (
        '{"layers":[{"x0":%s,"y0":%s,"x1":%s,"y1":%s,'
        '"color":%s,"knockout":%s}]}'
        % (x0, y0, x1, y1, json.dumps(color), "true" if knockout else "false")
    )


@pytest.mark.parametrize(
    "token,expected",
    [
        ("4", 4),
        ("4.0", 4),
        ("4.00", 4),
        ("4e0", 4),
        ("4E0", 4),
        ("4.0e0", 4),
        ("4.0E2", 400),
        ("1.000e1", 10),
    ],
)
def test_integer_valued_number_notations_accepted_exact(client, token, expected):
    # x0/y0 用 0，x1/y1 用待测记号（期望值必须 > 0 才满足 x0<x1）。
    resp = _raw_post(client.client, _rect_body("0", "0", token, token))
    assert resp.status_code == 201, resp.text
    mid = resp.json()["manuscript_id"]

    detail_resp = client.client.get(f"/manuscripts/{mid}")
    detail = detail_resp.json()
    layer = detail["layers"][0]
    assert type(layer["x1"]) is int and layer["x1"] == expected
    assert type(layer["y1"]) is int and layer["y1"] == expected
    # 响应报文里必须是精确整数 token，不能回成 4.0 / 4e0。
    assert f'"x1":{expected}' in detail_resp.text
    assert f'"y1":{expected}' in detail_resp.text

    plates = client.client.get(f"/manuscripts/{mid}/plates").json()["plates"]
    assert plates[0]["rects"][0][2] == expected
    assert type(plates[0]["rects"][0][2]) is int


def test_negative_integer_decimal_notation(client):
    body = (
        '{"layers":[{"x0":-3.0,"y0":-2.0,"x1":1,"y1":1,'
        '"color":"red","knockout":false}]}'
    )
    resp = _raw_post(client.client, body)
    assert resp.status_code == 201, resp.text
    layer = client.client.get(f"/manuscripts/{resp.json()['manuscript_id']}").json()["layers"][0]
    assert layer["x0"] == -3 and type(layer["x0"]) is int
    assert layer["y0"] == -2 and type(layer["y0"]) is int

    # int64 下界之外的负坐标（作为左边界）同样精确收稿、精确回查。
    huge_neg = -9223372036854775809  # -(2^63 + 1)
    body2 = (
        '{"layers":[{"x0":-9223372036854775809,"y0":0,"x1":1,"y1":10,'
        '"color":"neg","knockout":false}]}'
    )
    resp2 = _raw_post(client.client, body2)
    assert resp2.status_code == 201, resp2.text
    mid2 = resp2.json()["manuscript_id"]
    layer2 = client.client.get(f"/manuscripts/{mid2}").json()["layers"][0]
    assert layer2["x0"] == huge_neg and type(layer2["x0"]) is int
    plate = client.client.get(f"/manuscripts/{mid2}/plates").json()["plates"][0]
    assert plate["rects"][0][0] == huge_neg


@pytest.mark.parametrize(
    "token",
    [
        "100000000000000000000",          # 1e20，整数记号，超出 int64
        "99999999999999999999",          # 20 位整数，超出 int64
        "99999999999999999999.0",        # 超范围整值小数记号（float 必舍入）
        "1e30",                           # 指数写法且超出 int64
        "9007199254740993.0",            # 2^53+1 的 .0 记号，float 会舍回 2^53
    ],
)
def test_coordinates_beyond_int64_persist_and_return_exact(client, token):
    body = (
        '{"layers":[{"x0":0,"y0":0,"x1":%s,"y1":10,'
        '"color":"big","knockout":false}]}' % token
    )
    resp = _raw_post(client.client, body)
    assert resp.status_code == 201, resp.text
    mid = resp.json()["manuscript_id"]

    # 用 Decimal 求数字词法对应的精确整数值作为预期（不经 float）。
    from decimal import Decimal

    expected = int(Decimal(token))
    assert expected > 2**63 - 1 or expected < -(2**63 - 1) or token.startswith("9007")

    detail = client.client.get(f"/manuscripts/{mid}").json()
    x1 = detail["layers"][0]["x1"]
    assert type(x1) is int
    assert x1 == expected, (token, x1, expected)
    assert str(expected) in client.client.get(f"/manuscripts/{mid}").text

    plate = client.client.get(f"/manuscripts/{mid}/plates").json()["plates"][0]
    assert plate["rects"] == [[0, 0, expected, 10]]
    assert type(plate["rects"][0][2]) is int

    # 数据库里 coords_json 权威保存精确值。
    raw = sqlite3.connect(client.path)
    try:
        coords_json = raw.execute(
            "SELECT coords_json FROM layers WHERE manuscript_id=?", (mid,)
        ).fetchone()[0]
    finally:
        raw.close()
    assert json.loads(coords_json)[2] == expected


@pytest.mark.parametrize("bad_token", ["4.5", "0.5", "1.2e0", "3.14159", "1e-1",
                                       "1.0000000000000001", "NaN"])
def test_non_integer_coordinate_returns_422_and_keeps_current_manuscript(client, bad_token):
    before_list = client.client.get("/manuscripts").json()

    body = (
        '{"layers":[{"x0":0,"y0":0,"x1":%s,"y1":10,'
        '"color":"red","knockout":false}]}' % bad_token
    )
    resp = _raw_post(client.client, body)
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert isinstance(detail, list) and detail

    after_list = client.client.get("/manuscripts").json()
    assert after_list == before_list  # 当前稿/稿列表原样保留

    raw = sqlite3.connect(client.path)
    try:
        m_count = raw.execute("SELECT COUNT(*) FROM manuscripts").fetchone()[0]
        l_count = raw.execute("SELECT COUNT(*) FROM layers").fetchone()[0]
        p_count = raw.execute("SELECT COUNT(*) FROM plates").fetchone()[0]
    finally:
        raw.close()
    # 每个参数用例都是全新库：整稿被拒后三表必须为空（当前稿即空列表）。
    assert (m_count, l_count, p_count) == (0, 0, 0)


def test_mixed_valid_and_non_integer_layer_rejects_whole_submission(client):
    resp = client.client.post("/manuscripts", json={"layers": [
        {"x0": 0, "y0": 0, "x1": 1, "y1": 1, "color": "a", "knockout": False},
        {"x0": 0, "y0": 0, "x1": 1.25, "y1": 1, "color": "b", "knockout": False},
    ]})
    assert resp.status_code == 422
    assert client.client.get("/manuscripts").json() == []
    raw = sqlite3.connect(client.path)
    try:
        assert raw.execute("SELECT COUNT(*) FROM manuscripts").fetchone()[0] == 0
        assert raw.execute("SELECT COUNT(*) FROM layers").fetchone()[0] == 0
    finally:
        raw.close()

    # 被拒后重交合法稿，稿号从 1 开始（失败的校验阶段根本未开写事务）。
    ok = client.client.post("/manuscripts", json={"layers": [
        {"x0": 0, "y0": 0, "x1": 2, "y1": 2, "color": "a", "knockout": False}
    ]})
    assert ok.status_code == 201
    assert ok.json()["manuscript_id"] == 1


def test_adjacent_one_cell_shift_with_decimal_notation_must_not_reuse(client):
    """复刻线上故障：蓝色挖空边界 4→5 挪一格（用 4.0/5.0 写法），不得沿用旧签样。"""
    # 稿 1：红底整版 + 蓝色挖空竖条 [4,0,6,10]，坐标用带小数点写法。
    m1_body = (
        '{"layers":['
        '{"x0":0,"y0":0,"x1":10,"y1":10,"color":"red","knockout":false},'
        '{"x0":4.0,"y0":0.0,"x1":6.0,"y1":10.0,"color":"blue","knockout":true}'
        ']}'
    )
    m1 = _raw_post(client.client, m1_body).json()["manuscript_id"]
    assert m1 == 1

    for color in ("red", "blue"):
        s = client.client.post("/signoffs", json={
            "proof_manuscript_id": m1, "color": color, "worker": "zhang",
        })
        assert s.status_code == 201, s.text
        assert s.json()["status"] == "approved"

    approved_blue = client.client.get(
        "/signoffs", params={"color": "blue", "status": "approved"}
    ).json()
    blue_signoff_id = approved_blue[0]["signoff_id"]
    old_blue_hash = approved_blue[0]["region_hash"]

    # 稿 2：蓝条边界整体右移一格 [5,0,7,10]（小数记号）——墨区必须变化。
    m2_body = (
        '{"layers":['
        '{"x0":0,"y0":0,"x1":10,"y1":10,"color":"red","knockout":false},'
        '{"x0":5.0,"y0":0,"x1":7.0,"y1":10,"color":"blue","knockout":true}'
        ']}'
    )
    m2 = _raw_post(client.client, m2_body).json()["manuscript_id"]
    plates_m2 = {p["color"]: p for p in
                 client.client.get(f"/manuscripts/{m2}/plates").json()["plates"]}
    assert plates_m2["blue"]["rects"] == [[5, 0, 7, 10]]
    assert plates_m2["blue"]["region_hash"] != old_blue_hash
    assert plates_m2["blue"]["reused"] is False
    assert plates_m2["blue"]["source_signoff_id"] is None
    # 红版被蓝挖空的位置也随之一格，红同样不能沿用。
    assert plates_m2["red"]["reused"] is False
    assert plates_m2["red"]["rects"] == [[0, 0, 5, 10], [7, 0, 10, 10]]

    # 稿 3：蓝条回到原墨区 [4,0,6,10]（整数记号）→ 指纹相同，沿用旧签样。
    m3 = client.client.post("/manuscripts", json={"layers": [
        {"x0": 0, "y0": 0, "x1": 10, "y1": 10, "color": "red", "knockout": False},
        {"x0": 4, "y0": 0, "x1": 6, "y1": 10, "color": "blue", "knockout": True},
    ]}).json()["manuscript_id"]
    plates_m3 = {p["color"]: p for p in
                 client.client.get(f"/manuscripts/{m3}/plates").json()["plates"]}
    assert plates_m3["blue"]["reused"] is True
    assert plates_m3["blue"]["source_signoff_id"] == blue_signoff_id
    assert plates_m3["blue"]["source_manuscript_id"] == m1
    assert plates_m3["red"]["reused"] is True


def test_adjacent_shift_at_2_pow_53_decimal_tokens_not_rounded(client):
    """大坐标相邻一格 + .0 记号：float 会把 2^53+1 舍回 2^53，精确解析必须挡住。"""
    base = 9007199254740992  # 2^53

    m1_body = (
        '{"layers":[{"x0":0,"y0":0,"x1":%d.0,"y1":10,'
        '"color":"huge","knockout":false}]}' % base
    )
    m1 = _raw_post(client.client, m1_body).json()["manuscript_id"]
    s = client.client.post("/signoffs", json={
        "proof_manuscript_id": m1, "color": "huge", "worker": "w",
    }).json()
    assert s["status"] == "approved"
    old_hash = s["region_hash"]

    # 边界挪一格：token 写成 (2^53+1).0，标准 float 解析会舍入成 2^53。
    m2_body = (
        '{"layers":[{"x0":0,"y0":0,"x1":9007199254740993.0,"y1":10,'
        '"color":"huge","knockout":false}]}'
    )
    m2 = _raw_post(client.client, m2_body).json()["manuscript_id"]
    plate_m2 = client.client.get(f"/manuscripts/{m2}/plates").json()["plates"][0]
    assert plate_m2["rects"] == [[0, 0, base + 1, 10]]
    assert plate_m2["region_hash"] != old_hash
    assert plate_m2["reused"] is False

    # 回到原坐标（.0 记号）→ 仍判同一墨区、沿用。
    m3_body = (
        '{"layers":[{"x0":0,"y0":0,"x1":9007199254740992.0,"y1":10,'
        '"color":"huge","knockout":false}]}'
    )
    m3 = _raw_post(client.client, m3_body).json()["manuscript_id"]
    plate_m3 = client.client.get(f"/manuscripts/{m3}/plates").json()["plates"][0]
    assert plate_m3["rects"] == [[0, 0, base, 10]]
    assert plate_m3["reused"] is True
