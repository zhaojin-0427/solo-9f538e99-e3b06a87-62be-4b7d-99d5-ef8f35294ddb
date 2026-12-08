"""FastAPI 接口端到端测试（隔离的临时 SQLite 库）。"""

from __future__ import annotations

import importlib
import os
import tempfile

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(monkeypatch):
    tmpdir = tempfile.mkdtemp()
    db_path = os.path.join(tmpdir, "test.db")
    monkeypatch.setenv("LABEL_DB_PATH", db_path)

    import app.db as db_module
    import app.main as main_module

    importlib.reload(db_module)
    importlib.reload(main_module)
    db_module.init_db(db_path)

    with TestClient(main_module.app) as test_client:
        yield test_client


def _layer(x0, y0, x1, y1, color, knockout=False):
    return {
        "x0": x0, "y0": y0, "x1": x1, "y1": y1,
        "color": color, "knockout": knockout,
    }


def _submit(client, layers):
    resp = client.post("/manuscripts", json={"layers": layers})
    assert resp.status_code == 201, resp.text
    return resp.json()["manuscript_id"]


def test_submit_and_get_manuscript_persists_layers(client):
    mid = _submit(client, [_layer(0, 0, 10, 10, "red")])
    assert mid == 1

    detail = client.get(f"/manuscripts/{mid}").json()
    assert detail["layer_count"] == 1
    assert detail["layers"][0]["color"] == "red"
    assert detail["layers"][0]["knockout"] is False

    assert client.get("/manuscripts/999").status_code == 404


def test_plate_reuse_after_signoff_then_unchanged_revision(client):
    # 稿 1：红 + 蓝叠印。
    m1 = _submit(client, [
        _layer(0, 0, 10, 10, "red"),
        _layer(5, 0, 8, 10, "blue"),
    ])
    plates_1 = client.get(f"/manuscripts/{m1}/plates").json()["plates"]
    assert {p["color"] for p in plates_1} == {"red", "blue"}
    assert all(not p["reused"] for p in plates_1)

    # 工人凭稿 1 签红、蓝，均入账。
    for color in ("red", "blue"):
        resp = client.post("/signoffs", json={
            "proof_manuscript_id": m1, "color": color, "worker": "zhang",
        })
        assert resp.status_code == 201
        body = resp.json()
        assert body["status"] == "approved"

    # 稿 2：墨区完全相同（图层坐标一致）→ 沿用签过的版。
    m2 = _submit(client, [
        _layer(0, 0, 10, 10, "red"),
        _layer(5, 0, 8, 10, "blue"),
    ])
    plates_2 = client.get(f"/manuscripts/{m2}/plates").json()["plates"]
    by_color = {p["color"]: p for p in plates_2}
    assert by_color["red"]["reused"] is True
    assert by_color["red"]["source_signoff_id"] == 1
    assert by_color["red"]["source_manuscript_id"] == m1
    assert by_color["blue"]["reused"] is True

    # 稿 3：蓝版墨区变化 → 蓝不沿用，红仍沿用。
    m3 = _submit(client, [
        _layer(0, 0, 10, 10, "red"),
        _layer(6, 0, 9, 10, "blue"),
    ])
    plates_3 = client.get(f"/manuscripts/{m3}/plates").json()["plates"]
    by_color = {p["color"]: p for p in plates_3}
    assert by_color["red"]["reused"] is True
    assert by_color["blue"]["reused"] is False
    assert by_color["blue"]["source_signoff_id"] is None
    # 制版矩形互不重叠。
    for plate in plates_3:
        rects = plate["rects"]
        for i, a in enumerate(rects):
            for b in rects[i + 1:]:
                assert not (a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3])


def test_signoff_returned_when_ink_region_changed_keeps_old(client):
    m1 = _submit(client, [_layer(0, 0, 10, 10, "red")])
    first = client.post("/signoffs", json={
        "proof_manuscript_id": m1, "color": "red", "worker": "li",
    }).json()
    assert first["status"] == "approved"
    first_id = first["signoff_id"]

    # 改稿：红版缩小。
    _submit(client, [_layer(0, 0, 8, 8, "red")])

    # 拿旧稿号签红 → 退回，原签样保留。
    returned = client.post("/signoffs", json={
        "proof_manuscript_id": m1, "color": "red", "worker": "li",
    }).json()
    assert returned["status"] == "returned"
    assert returned["previous_signoff_id"] == first_id
    assert "保留原签样" in returned["reason"]

    # 最近有效签样仍是第一次。
    latest = client.get("/signoffs", params={"color": "red", "status": "approved"}).json()
    assert [s["signoff_id"] for s in latest] == [first_id]


def test_signoff_color_without_ink_is_returned(client):
    m1 = _submit(client, [_layer(0, 0, 10, 10, "red")])
    resp = client.post("/signoffs", json={
        "proof_manuscript_id": m1, "color": "ghost", "worker": "wang",
    })
    body = resp.json()
    assert body["status"] == "returned"
    assert body["region_hash"] is None
    assert "打样稿中无墨" in body["reason"]


def test_signoff_unknown_proof_manuscript_404(client):
    resp = client.post("/signoffs", json={
        "proof_manuscript_id": 42, "color": "red", "worker": "wang",
    })
    assert resp.status_code == 404


def test_validation_layer_limit_and_bad_rect(client):
    layers = [_layer(0, 0, 1, 1, "red") for _ in range(81)]
    resp = client.post("/manuscripts", json={"layers": layers})
    assert resp.status_code == 422

    resp = client.post("/manuscripts", json={
        "layers": [_layer(5, 5, 5, 6, "red")]
    })
    assert resp.status_code == 422

    resp = client.post("/manuscripts", json={"layers": [
        {**_layer(0, 0, 1, 1, "red"), "color": "  "}
    ]})
    assert resp.status_code == 422


def test_empty_manuscript_has_no_plates(client):
    mid = _submit(client, [])
    plates = client.get(f"/manuscripts/{mid}/plates").json()["plates"]
    assert plates == []


def test_knockout_end_to_end(client):
    mid = _submit(client, [
        _layer(0, 0, 10, 10, "red", knockout=False),
        _layer(4, 0, 6, 10, "blue", knockout=True),
    ])
    plates = {p["color"]: p for p in client.get(f"/manuscripts/{mid}/plates").json()["plates"]}
    assert plates["red"]["rects"] == [[0, 0, 4, 10], [6, 0, 10, 10]]
    assert plates["blue"]["rects"] == [[4, 0, 6, 10]]


def test_concurrent_signoff_and_revision(client):
    # 打样稿 1 签样与改稿（稿 2，墨区变化）同时发生：
    # 写库事务串行化后，若改稿先落库，则旧稿签样必然退回；
    # 若签样先落库，则入账。两种结果都符合“以最新稿为准”的规则。
    m1 = _submit(client, [_layer(0, 0, 10, 10, "red")])

    import threading

    results = {}

    def signoff():
        results["signoff"] = client.post("/signoffs", json={
            "proof_manuscript_id": m1, "color": "red", "worker": "zhao",
        }).json()

    def revise():
        results["revise"] = client.post("/manuscripts", json={
            "layers": [_layer(0, 0, 9, 9, "red")]
        }).json()

    t1 = threading.Thread(target=signoff)
    t2 = threading.Thread(target=revise)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert results["revise"]["manuscript_id"] == 2
    assert results["signoff"]["status"] in ("approved", "returned")
    # 无论顺序如何，最终各稿色版均可查且哈希稳定。
    p1 = client.get(f"/manuscripts/1/plates").json()["plates"][0]
    p2 = client.get("/manuscripts/2/plates").json()["plates"][0]
    assert p1["region_hash"] != p2["region_hash"]
