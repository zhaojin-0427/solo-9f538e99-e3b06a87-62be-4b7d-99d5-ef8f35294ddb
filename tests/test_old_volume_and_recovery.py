"""旧 SQLite 卷挂回、旧签样判定、中断恢复与重交的端到端测试。

场景对应任务要求：
- 换用新服务直接挂回原 SQLite 卷：旧稿/旧图层/旧色版/旧签样原样可读，
  旧稿与签样仍以当时入账的 region_hash / rects_json 为准；
- 查版按该色“最近一次 approved 签样”判定，墨区相同即沿用（returned 留痕
  不改变最近有效签样指针）；
- 凭旧稿签样：打样稿与最新稿都有该色且墨区相同才 approved，否则 returned
  并保留原签样；
- 交稿写事务中途失败/进程被 SIGKILL 不留半稿；重启后旧数据可查，未入账稿可重交。
"""

from __future__ import annotations

import importlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import seed_old_volume as legacy_seed  # noqa: E402


@pytest.fixture()
def legacy(monkeypatch, tmp_path):
    db_path = str(tmp_path / "old-volume" / "label.db")
    # 用与修复前完全一致的旧 schema 播种（无 coords_json 列）。
    legacy_seed.seed(db_path)

    monkeypatch.setenv("LABEL_DB_PATH", db_path)

    import app.db as db_module
    import app.main as main_module

    importlib.reload(db_module)
    importlib.reload(main_module)
    # 新服务启动前先跑一次建表 + additive 迁移（TestClient lifespan 会再跑）。
    db_module.init_db(db_path)

    with TestClient(main_module.app) as client:
        yield SimpleNamespace(
            client=client, path=db_path, db=db_module, main=main_module
        )


def _raw_db_counts(path: str) -> dict[str, int]:
    conn = sqlite3.connect(path)
    try:
        return {
            "manuscripts": conn.execute("SELECT COUNT(*) FROM manuscripts").fetchone()[0],
            "layers": conn.execute("SELECT COUNT(*) FROM layers").fetchone()[0],
            "plates": conn.execute("SELECT COUNT(*) FROM plates").fetchone()[0],
            "signoffs": conn.execute("SELECT COUNT(*) FROM signoffs").fetchone()[0],
        }
    finally:
        conn.close()


def test_old_volume_data_intact_and_reuse_follows_latest_valid_signoff(legacy):
    c = legacy.client

    # 旧稿列表与详情：坐标仍是当时入账的整数。
    manuscripts = c.get("/manuscripts").json()
    assert [m["manuscript_id"] for m in manuscripts] == [1]
    detail = c.get("/manuscripts/1").json()
    assert detail["created_at"] == "2026-12-01T08:00:00.000Z"
    blue_layer = detail["layers"][1]
    assert blue_layer == {
        "x0": 4, "y0": 0, "x1": 6, "y1": 10,
        "color": "blue", "knockout": True,
    }
    assert type(blue_layer["x0"]) is int

    # 旧稿色版：蓝的最近有效签样是 id=1（id=2 是 returned 留痕），红是 id=3。
    plates = {p["color"]: p for p in c.get("/manuscripts/1/plates").json()["plates"]}
    assert plates["blue"]["rects"] == [[4, 0, 6, 10]]
    assert plates["blue"]["reused"] is True
    assert plates["blue"]["source_signoff_id"] == 1
    assert plates["blue"]["source_manuscript_id"] == 1
    assert plates["red"]["rects"] == [[0, 0, 4, 10], [6, 0, 10, 10]]
    assert plates["red"]["reused"] is True
    assert plates["red"]["source_signoff_id"] == 3

    # 旧签样留痕完整：1 approved / 2 returned(prev=1) / 3 approved(red)。
    blue_signoffs = c.get("/signoffs", params={"color": "blue"}).json()
    assert [(s["signoff_id"], s["status"], s["previous_signoff_id"])
            for s in blue_signoffs] == [(1, "approved", None), (2, "returned", 1)]
    approved_blue = c.get("/signoffs", params={"color": "blue", "status": "approved"}).json()
    assert [s["signoff_id"] for s in approved_blue] == [1]

    # 新服务交同墨区稿（稿 2）→ 两色均沿用旧签样。
    m2 = c.post("/manuscripts", json={"layers": [
        {"x0": 0, "y0": 0, "x1": 10, "y1": 10, "color": "red", "knockout": False},
        {"x0": 4.0, "y0": 0, "x1": 6.0, "y1": 10, "color": "blue", "knockout": True},
    ]}).json()
    assert m2["manuscript_id"] == 2
    p2 = {p["color"]: p for p in c.get(f"/manuscripts/2/plates").json()["plates"]}
    assert p2["blue"]["reused"] is True and p2["blue"]["source_signoff_id"] == 1
    assert p2["red"]["reused"] is True and p2["red"]["source_signoff_id"] == 3

    # 蓝边相邻挪一格（稿 3，小数写法）→ 蓝/红都不再沿用，矩形精确。
    m3 = c.post("/manuscripts", content=(
        b'{"layers":['
        b'{"x0":0,"y0":0,"x1":10,"y1":10,"color":"red","knockout":false},'
        b'{"x0":5.0,"y0":0,"x1":7.0,"y1":10,"color":"blue","knockout":true}'
        b']}'
    ), headers={"content-type": "application/json"}).json()
    assert m3["manuscript_id"] == 3
    p3 = {p["color"]: p for p in c.get(f"/manuscripts/3/plates").json()["plates"]}
    assert p3["blue"]["rects"] == [[5, 0, 7, 10]]
    assert p3["blue"]["reused"] is False and p3["blue"]["source_signoff_id"] is None
    assert p3["red"]["reused"] is False

    # 凭旧稿 1 的蓝签样去签：最新稿是变化后的稿 3 → 退回，原签样保留。
    returned = c.post("/signoffs", json={
        "proof_manuscript_id": 1, "color": "blue", "worker": "new-li",
    }).json()
    assert returned["status"] == "returned"
    assert returned["previous_signoff_id"] == 1
    assert "不一致" in returned["reason"]
    assert [s["signoff_id"] for s in
            c.get("/signoffs", params={"color": "blue", "status": "approved"}).json()] == [1]

    # 再交一稿回到旧墨区（稿 4），最新稿与旧打样稿墨区相同 → 凭旧稿签样入账。
    m4 = c.post("/manuscripts", json={"layers": [
        {"x0": 0, "y0": 0, "x1": 10, "y1": 10, "color": "red", "knockout": False},
        {"x0": 4, "y0": 0, "x1": 6, "y1": 10, "color": "blue", "knockout": True},
    ]}).json()
    assert m4["manuscript_id"] == 4
    approved = c.post("/signoffs", json={
        "proof_manuscript_id": 1, "color": "blue", "worker": "new-li",
    }).json()
    assert approved["status"] == "approved", approved
    assert approved["previous_signoff_id"] == 1
    # 新的有效签样成为该色最近一次有效签样。
    latest_blue = c.get("/signoffs", params={"color": "blue", "status": "approved"}).json()
    assert [s["signoff_id"] for s in latest_blue] == [1, approved["signoff_id"]]
    p4_blue = {p["color"]: p for p in c.get(f"/manuscripts/4/plates").json()["plates"]}["blue"]
    assert p4_blue["reused"] is True
    assert p4_blue["source_signoff_id"] == approved["signoff_id"]
    assert p4_blue["source_manuscript_id"] == 1  # 回指旧打样稿


def test_failed_write_and_sigkill_leave_no_half_manuscript_then_restart_resubmit(legacy, monkeypatch):
    c = legacy.client
    path = legacy.path
    main_module = legacy.main

    # 新稿 2：纯红小版，并签红入账（signoff id=4，旧卷已有 1/2/3）。
    m2 = c.post("/manuscripts", json={"layers": [
        {"x0": 0, "y0": 0, "x1": 3, "y1": 3, "color": "red", "knockout": False},
    ]}).json()
    assert m2["manuscript_id"] == 2
    s2 = c.post("/signoffs", json={
        "proof_manuscript_id": 2, "color": "red", "worker": "w",
    }).json()
    assert s2["status"] == "approved" and s2["signoff_id"] == 4

    counts_before = _raw_db_counts(path)
    assert counts_before == {"manuscripts": 2, "layers": 3, "plates": 3, "signoffs": 4}

    # 1) 写事务进行中（plate 指纹计算阶段）注入异常：整稿回滚，返回 500。
    original_hash = main_module.region_hash

    def _boom(*_args, **_kwargs):
        raise RuntimeError("injected failure while computing region hash")

    main_module.region_hash = _boom
    try:
        with TestClient(main_module.app, raise_server_exceptions=False) as fault_c:
            resp = fault_c.post("/manuscripts", json={"layers": [
                {"x0": 0, "y0": 0, "x1": 8, "y1": 8, "color": "red", "knockout": False},
            ]})
        assert resp.status_code == 500
    finally:
        main_module.region_hash = original_hash

    # 回滚后行数与之前完全一致（稿头/图层/色版都没留下）。
    assert _raw_db_counts(path) == counts_before

    # 2) 模拟交稿进程在事务中途被 SIGKILL（crash_writer 插入未提交稿头后自杀）。
    script = ROOT / "scripts" / "crash_writer.py"
    proc = subprocess.run(
        [sys.executable, str(script), path],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == -9, (proc.returncode, proc.stdout, proc.stderr)
    assert _raw_db_counts(path) == counts_before  # 未提交事务被 SQLite 回滚
    raw = sqlite3.connect(path)
    try:
        markers = raw.execute(
            "SELECT COUNT(*) FROM layers WHERE color='crash-marker'"
        ).fetchone()[0]
        max_mid = raw.execute("SELECT MAX(manuscript_id) FROM manuscripts").fetchone()[0]
    finally:
        raw.close()
    assert markers == 0 and max_mid == 2

    # 3) “重启新服务”：重新加载模块、重新 init（迁移幂等），旧稿旧签样均可查。
    db_reloaded = importlib.reload(legacy.db)
    main_reloaded = importlib.reload(legacy.main)
    db_reloaded.init_db(path)
    with TestClient(main_reloaded.app) as restarted:
        ids = [m["manuscript_id"] for m in restarted.get("/manuscripts").json()]
        assert ids == [1, 2]
        d2 = restarted.get("/manuscripts/2").json()
        assert d2["layers"][0]["x1"] == 3 and type(d2["layers"][0]["x1"]) is int
        red_approved = restarted.get(
            "/signoffs", params={"color": "red", "status": "approved"}
        ).json()
        assert [s["signoff_id"] for s in red_approved] == [3, 4]

        # 4) 未入账的稿可以重交：成功且拿到稿号 3（失败/崩溃事务不消耗序列）。
        resubmitted = restarted.post("/manuscripts", json={"layers": [
            {"x0": 0, "y0": 0, "x1": 4, "y1": 4, "color": "red", "knockout": False},
        ]})
        assert resubmitted.status_code == 201, resubmitted.text
        assert resubmitted.json()["manuscript_id"] == 3
        detail = restarted.get("/manuscripts/3").json()
        assert detail["layers"][0]["x1"] == 4
        plates = restarted.get("/manuscripts/3/plates").json()["plates"]
        assert plates[0]["rects"] == [[0, 0, 4, 4]]

    # 重启后的库最终状态：3 稿、4 图层（旧 2 + 稿2 一层 + 稿3 一层）、
    # 4 色版（旧 2 + 稿2 + 稿3）、4 签样；崩溃标记不存在。
    final_counts = _raw_db_counts(path)
    assert final_counts == {"manuscripts": 3, "layers": 4, "plates": 4, "signoffs": 4}
