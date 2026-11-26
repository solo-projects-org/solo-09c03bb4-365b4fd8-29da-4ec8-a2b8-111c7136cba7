"""API 全流程自测：换版、待处理、旧版确认、撤销/冲突、原子回滚、校验。"""
from __future__ import annotations

import sqlite3

from fastapi.testclient import TestClient


def archive(client, depth=3):
    r = client.post(
        "/archive",
        json={"hole_code": "ZK-T", "indicator_code": "Au",
              "total_depth_m": depth},
    )
    assert r.status_code == 201, r.text
    return r.json()


def add(client, seg_no, s, e, grade, kind="original"):
    return client.post("/assays", json={
        "seg_no": seg_no, "start_cm": s, "end_cm": e,
        "grade": grade, "kind": kind,
    })


# --------------------------------------------------------------------------- #
def test_archive_required_before_assay(client):
    r = add(client, "S1", 0, 100, 1.0)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "archive_required"


def test_full_retest_cancel_stale_confirm_flow(client):
    archive(client, 3)

    # 米1：整米一段
    r = add(client, "S1", 0, 100, 2.0)
    assert r.status_code == 201, r.text
    changes = {(c["meter_no"]): c["version"] for c in r.json()["supply_changes"]}
    assert changes == {1: 1}

    # 米2：先加半段 -> 异常 v1
    r = add(client, "S2A", 100, 150, 4.0)
    assert {c["meter_no"]: c["version"] for c in r.json()["supply_changes"]} == {2: 1}

    # 补齐米2 -> 内容变化，米2 换 v2，加权 5.0
    r = add(client, "S2B", 150, 200, 6.0)
    assert {c["meter_no"]: c["version"] for c in r.json()["supply_changes"]} == {2: 2}
    m2 = client.get("/supply/meters/2").json()
    assert m2["status"] == "ok"
    assert m2["grade"] == 5.0
    assert m2["version"] == 2

    # 米3
    assert add(client, "S3", 200, 300, 4.0).status_code == 201

    pending = client.get("/supply/pending").json()
    assert pending["count"] == 3
    by_meter = {i["meter_no"]: i for i in pending["items"]}
    assert by_meter[1]["version"] == 1
    assert by_meter[2]["version"] == 2
    assert by_meter[3]["version"] == 1

    # 复测 S1R 覆盖米1 -> 米1 换 v2
    r = add(client, "S1R", 0, 100, 3.0, "retest")
    assert {c["meter_no"]: c["version"] for c in r.json()["supply_changes"]} == {1: 2}

    # 迟到的 v1 确认：必须 409，且不能清掉 v2 待处理
    r = client.post("/supply/meters/1/confirm", json={"version": 1})
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "stale_version"
    assert detail["latest_version"] == 2
    assert detail["pending_version"] == 2

    m1 = client.get("/supply/meters/1").json()
    assert m1["pending"] is True
    assert m1["pending_version"] == 2
    assert m1["grade"] == 3.0
    assert m1["adopted"][0]["seg_no"] == "S1R"

    # 待处理查询返回的也是最新 v2 内容
    pending = client.get("/supply/pending").json()
    m1p = next(i for i in pending["items"] if i["meter_no"] == 1)
    assert m1p["version"] == 2
    assert m1p["grade"] == 3.0

    # 正确确认 v2 -> 待处理清除
    r = client.post("/supply/meters/1/confirm", json={"version": 2})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "confirmed"
    assert client.get("/supply/pending").json()["count"] == 2

    # 重复确认 v2 幂等；再拿迟到 v1 来确认仍然 409，且不影响任何状态
    assert client.post("/supply/meters/1/confirm",
                       json={"version": 2}).json()["status"] == "already_confirmed"
    assert client.post("/supply/meters/1/confirm",
                       json={"version": 1}).status_code == 409
    m1 = client.get("/supply/meters/1").json()
    assert m1["pending"] is False
    assert m1["confirmed_version"] == 2

    # 撤销复测 -> 相对最新 v2 内容又变了（回到 S1/2.0）-> v3 重新待处理
    r = client.post("/assays/S1R/cancel", json={"reason": "复测作废"})
    assert r.status_code == 200
    assert {c["meter_no"]: c["version"] for c in r.json()["supply_changes"]} == {1: 3}
    m1 = client.get("/supply/meters/1").json()
    assert m1["pending"] is True
    assert m1["version"] == 3
    assert m1["grade"] == 2.0
    assert m1["adopted"][0]["seg_no"] == "S1"

    # 再撤销原测 S1 -> 整米缺测 -> v4 异常，提示撤下旧值
    r = client.post("/assays/S1/cancel")
    assert {c["meter_no"]: c["version"] for c in r.json()["supply_changes"]} == {1: 4}
    m1 = client.get("/supply/meters/1").json()
    assert m1["status"] == "abnormal"
    assert m1["grade"] is None
    assert [[i["start_cm"], i["end_cm"]] for i in m1["missing"]] == [[0, 100]]
    assert m1["action"] == "withdraw_old_value"
    assert m1["pending"] is True

    # 撤销幂等：再来一次不产生新版本
    r2 = client.post("/assays/S1/cancel")
    assert r2.json().get("idempotent") is True
    assert r2.json()["supply_changes"] == []
    assert client.get("/supply/meters/1").json()["version"] == 4


def test_same_grade_different_adopted_still_bumps_version(client):
    archive(client, 1)
    add(client, "A", 0, 100, 5.0)
    add(client, "B", 0, 100, 5.0, "retest")

    m1 = client.get("/supply/meters/1").json()
    assert m1["version"] == 2
    assert m1["grade"] == 5.0
    assert m1["adopted"][0]["seg_no"] == "B"

    versions = client.get("/supply/meters/1/versions").json()["versions"]
    assert [v["version"] for v in versions] == [2, 1]


def test_correction_changes_weighted_content_and_version(client):
    archive(client, 1)
    add(client, "S1", 0, 50, 4.0)
    add(client, "S2", 50, 100, 6.0)
    assert client.get("/supply/meters/1").json()["grade"] == 5.0

    r = client.put("/assays/S2", json={"grade": 8.0})
    assert r.status_code == 200
    m1 = client.get("/supply/meters/1").json()
    assert m1["version"] == 3  # v1 半段异常, v2 补齐, v3 更正
    assert m1["grade"] == 6.0  # (4*50 + 8*50)/100


def test_losing_assay_does_not_bump_version(client):
    archive(client, 1)
    add(client, "R", 0, 100, 3.0, "retest")
    r = add(client, "O", 20, 80, 9.0, "original")
    assert r.json()["supply_changes"] == []
    m1 = client.get("/supply/meters/1").json()
    assert m1["version"] == 1
    assert m1["adopted"][0]["seg_no"] == "R"
    assert m1["adopted"][0]["intervals"] == [[0, 100]]


def test_conflict_flow_and_pending_lists_conflict(client):
    archive(client, 3)
    add(client, "S3", 200, 300, 4.0)
    add(client, "R3A", 220, 260, 9.0, "retest")
    add(client, "R3B", 240, 280, 7.0, "retest")

    m3 = client.get("/supply/meters/3").json()
    assert m3["status"] == "abnormal"
    assert m3["grade"] is None
    assert len(m3["conflicts"]) == 1
    c = m3["conflicts"][0]
    assert [c["start_cm"], c["end_cm"]] == [240, 260]
    assert [x["seg_no"] for x in c["candidates"]] == ["R3A", "R3B"]
    assert m3["action"] == "withdraw_old_value"

    pending = client.get("/supply/pending").json()
    m3p = next(i for i in pending["items"] if i["meter_no"] == 3)
    assert m3p["status"] == "abnormal"
    assert m3p["version"] == 3  # S3 v1, R3A 仍可出品位 v2, R3B 冲突 v3


def test_chinese_kind_accepted(client):
    archive(client, 1)
    r = client.post("/assays", json={
        "seg_no": "Z1", "start_cm": 0, "end_cm": 100,
        "grade": 2.0, "kind": "复测",
    })
    assert r.status_code == 201, r.text
    assert r.json()["assay"]["kind"] == "retest"


def test_input_validation(client):
    archive(client, 2)
    assert add(client, "BAD1", 60, 50, 1.0).status_code == 422
    assert client.post("/assays", json={
        "seg_no": "BAD2", "start_cm": 0, "end_cm": 12.5,
        "grade": 1.0, "kind": "original"}).status_code == 422
    assert add(client, "BAD3", 0, 250, 1.0).status_code == 422  # 超出 2m 孔深
    assert add(client, "S1", 0, 100, 2.0).status_code == 201
    assert add(client, "S1", 0, 100, 3.0).status_code == 409
    assert client.put("/assays/NOPE", json={"grade": 1}).status_code == 404
    assert client.post("/assays/NOPE/cancel").status_code == 404


def test_meter_out_of_range_404(client):
    archive(client, 2)
    assert client.get("/supply/meters/3").status_code == 404
    assert client.post("/supply/meters/9/confirm",
                       json={"version": 1}).status_code == 404


def test_atomic_rollback_when_supply_write_fails(client, tmp_path, monkeypatch):
    archive(client, 2)

    import app.service as svc
    from app.config import settings

    def boom(*_a, **_k):
        raise RuntimeError("injected supply failure")

    # 在独立上下文里打补丁，with 结束即撤销，不影响后面的恢复验证
    with monkeypatch.context() as m:
        m.setattr(svc, "recompute_all", boom)
        with TestClient(client.app, raise_server_exceptions=False) as bad:
            r = add(bad, "S1", 0, 100, 2.0)
            assert r.status_code == 500

    # 化验写入也随供数事务一起回滚 -> 照旧
    assert client.get("/assays").json()["count"] == 0
    m1 = client.get("/supply/meters/1").json()
    assert m1["version"] == 0
    assert m1["pending"] is False

    # 操作留痕同样回滚
    conn = sqlite3.connect(settings.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM assay_revision").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM supply_version").fetchone()[0] == 0
    finally:
        conn.close()

    # 故障过后服务仍可正常写入
    assert add(client, "S1", 0, 100, 2.0).status_code == 201
    assert client.get("/supply/meters/1").json()["version"] == 1


def test_reset_requires_flag(client):
    archive(client, 1)
    r = client.post("/admin/reset")
    assert r.status_code == 403


def test_patch_alias_and_query_version_confirm(client):
    archive(client, 1)
    add(client, "S1", 0, 100, 2.0)

    # PATCH 局部更正
    r = client.patch("/assays/S1", json={"grade": 2.5})
    assert r.status_code == 200
    assert client.get("/supply/meters/1").json()["grade"] == 2.5

    # 不给版号 -> 422
    assert client.post("/supply/meters/1/confirm").status_code == 422
    # query 传版号也能确认
    r = client.post("/supply/meters/1/confirm?version=2")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "confirmed"

    # GET /supply 是 /supply/pending 的别名
    assert client.get("/supply").json()["count"] == 0


def test_partial_correction_validates_merged_range(client):
    archive(client, 2)
    add(client, "S1", 0, 100, 2.0)
    # 只改 start，与库内 end=100 合并后 start>=end -> 422
    r = client.put("/assays/S1", json={"start_cm": 100})
    assert r.status_code == 422
    # 只改 end 且超出孔深 -> 422
    r = client.put("/assays/S1", json={"end_cm": 250})
    assert r.status_code == 422
    # 原记录未被破坏
    a = client.get("/assays/S1").json()
    assert [a["start_cm"], a["end_cm"], a["grade"]] == [0, 100, 2.0]
