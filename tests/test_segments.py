"""高品位段：划段规则、继承最优性 / 并列规则、API 拆段并段与事务性。"""
from __future__ import annotations

import random
from itertools import permutations

from fastapi.testclient import TestClient

from app.segments import (
    OldSegment,
    Span,
    compute_runs,
    overlap_meters,
    plan_inheritance,
)


# --------------------------------------------------------------------------- #
# 纯领域逻辑
# --------------------------------------------------------------------------- #
def test_compute_runs_breaks_on_low_and_missing_meters():
    grades = [(1, 5.0), (2, 5.0), (3, None), (4, 5.0), (5, 1.0), (6, 3.0)]
    assert compute_runs(grades, 3.0) == [Span(1, 2), Span(4, 4), Span(6, 6)]


def test_compute_runs_threshold_is_inclusive():
    assert compute_runs([(1, 3.0), (2, 2.999)], 3.0) == [Span(1, 1)]


def test_inheritance_prefers_max_total_overlap():
    new = [Span(1, 2), Span(3, 5)]
    old = [OldSegment(7, 1, 3), OldSegment(9, 5, 5)]
    plan = plan_inheritance(new, old)
    # 新1 与 7 重叠 2 米；新2 若也抢 7 只能重叠 1 米且 9 空置。
    # 最优是 新1->7(2m) + 新2->9(1m) = 3m。
    assert plan.inherited_ids() == [7, 9]
    assert plan.total_overlap_meters == 3


def test_inheritance_tie_breaks_by_smaller_id():
    new = [Span(1, 3)]
    old = [OldSegment(5, 1, 1), OldSegment(1, 3, 3)]
    plan = plan_inheritance(new, old)
    # 两者都只重叠 1 米；并列时取编号更小的 1。
    assert plan.inherited_ids() == [1]
    assert plan.total_overlap_meters == 1


def test_inheritance_tie_breaks_position_by_position_shallow_first():
    # 两种方案总重叠都是 2 米：
    #   (a) 新1->9(1m)、新2->1(1m)，编号序列 [9, 1]
    #   (b) 新1->2(1m)、新2->1(1m)，编号序列 [2, 1]
    # 按新段由浅到深逐位比较，位置 0 上 2 < 9，取 (b)。
    new = [Span(1, 1), Span(2, 2)]
    old = [OldSegment(9, 1, 1), OldSegment(2, 1, 2), OldSegment(1, 2, 2)]
    plan = plan_inheritance(new, old)
    assert plan.inherited_ids() == [2, 1]
    assert plan.total_overlap_meters == 2


def test_inheritance_unmatched_new_segment_ranked_after_all_ids():
    # 总量并列且位置 0 都未继承时，位置 1 比较：0 号方案位置1未继承，
    # 1 号方案位置1继承编号 7；未继承排在所有旧号之后 => 取 [None, 7]。
    new = [Span(1, 1), Span(2, 2)]
    old = [OldSegment(7, 2, 2)]
    plan = plan_inheritance(new, old)
    assert plan.inherited_ids() == [None, 7]
    assert plan.total_overlap_meters == 1


def test_inheritance_handles_full_cover_and_disjoint_old():
    # 旧1=[4,5] 只与新1=[1,4] 重叠 1 米；旧2=[1,8] 与新1、新2 各重叠 4 米。
    # 最大总量是把旧1配给新1(1m)、旧2配给新2(4m) = 5 米（一对一且互不交叉）。
    new = [Span(1, 4), Span(5, 8)]
    old = [OldSegment(1, 4, 5), OldSegment(2, 1, 8)]
    plan = plan_inheritance(new, old)
    assert plan.total_overlap_meters == 5
    assert plan.inherited_ids() == [1, 2]


def test_inheritance_dp_matches_bruteforce():
    def brute(new, old):
        n, m = len(new), len(old)
        best = None
        for k in range(0, min(n, m) + 1):
            for ni in permutations(range(n), k):
                for oi in permutations(range(m), k):
                    weights = [overlap_meters(new[ni[j]], old[oi[j]].span)
                               for j in range(k)]
                    if any(w == 0 for w in weights):
                        continue
                    ids = [None] * n
                    for a, b in zip(ni, oi):
                        ids[a] = old[b].segment_id
                    lex = tuple(x if x is not None else 10**9 for x in ids)
                    cand = (-sum(weights), lex)
                    if best is None or cand < best[0]:
                        best = (cand, ids, sum(weights))
        return ([None] * n, 0) if best is None else (best[1], best[2])

    def random_spans(total, count):
        if count == 0:
            return []
        if count >= total:
            return [Span(i + 1, i + 1) for i in range(min(count, total))]
        cuts = sorted(random.sample(range(1, total), count - 1)) if count > 1 else []
        bounds = [0] + cuts + [total]
        return [Span(bounds[i] + 1, bounds[i + 1]) for i in range(count)]

    rng = random.Random(20261126)
    for _ in range(2000):
        total = rng.randint(1, 8)
        n = rng.randint(0, min(4, total))
        m = rng.randint(0, min(4, total))
        new = random_spans(total, n)
        old_spans = random_spans(total, m)
        ids = rng.sample(range(1, 60), m)
        old = [OldSegment(ids[j], old_spans[j].start_meter, old_spans[j].end_meter)
               for j in range(m)]
        plan = plan_inheritance(new, old)
        expected_ids, expected_total = brute(new, old)
        assert plan.inherited_ids() == expected_ids
        assert plan.total_overlap_meters == expected_total


# --------------------------------------------------------------------------- #
# API 流程
# --------------------------------------------------------------------------- #
def archive(client, depth):
    r = client.post("/archive", json={
        "hole_code": "ZK-SEG", "indicator_code": "Au", "total_depth_m": depth})
    assert r.status_code == 201, r.text


def add(client, seg_no, s, e, grade, kind="original"):
    r = client.post("/assays", json={
        "seg_no": seg_no, "start_cm": s, "end_cm": e,
        "grade": grade, "kind": kind})
    assert r.status_code == 201, r.text
    return r.json()


def segments(client):
    body = client.get("/segments").json()
    return [(s["segment_id"], s["start_meter"], s["end_meter"])
            for s in body["items"]]


def test_set_threshold_requires_archive(client):
    r = client.put("/segments/min-grade", json={"min_grade": 3.0})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "archive_required"


def test_split_then_merge_same_assay_correction(client):
    archive(client, 6)
    # 三个样段把 6 米都做成高品位 -> 一段 [1,6]
    add(client, "A", 0, 200, 5.0)
    add(client, "B", 200, 400, 5.0)
    add(client, "C", 400, 600, 5.0)

    r = client.put("/segments/min-grade", json={"min_grade": 3.0})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["configured"] is True
    assert body["segments"] == [
        {"segment_id": 1, "start_meter": 1, "end_meter": 6, "meter_count": 6}
    ]
    # 首次划段都是新建
    assert [c["segment_id"] for c in body["created"]] == [1]

    # 同笔更正：把中间的 B 降到下限以下 -> [1,6] 拆成 [1,2] 和 [5,6]
    r = client.put("/assays/B", json={"grade": 1.0})
    assert r.status_code == 200, r.text
    seg_changes = r.json()["segment_changes"]
    assert [s["segment_id"] for s in seg_changes["segments"]] == [1, 2]
    # 旧段 [1,6] 与新段 [1,2]、[5,6] 各重叠 2 米；并列取编号较小的给浅部新段
    assert seg_changes["inherited"] == [
        {"segment_id": 1, "start_meter": 1, "end_meter": 2,
         "from_start_meter": 1, "from_end_meter": 6, "overlap_meters": 2},
    ]
    assert [c["segment_id"] for c in seg_changes["created"]] == [2]
    assert segments(client) == [(1, 1, 2), (2, 5, 6)]

    # 再更正 B 恢复高品位 -> 两段合并成 [1,6]
    r = client.put("/assays/B", json={"grade": 5.0})
    seg_changes = r.json()["segment_changes"]
    assert seg_changes["segments"] == [
        {"segment_id": 1, "start_meter": 1, "end_meter": 6, "meter_count": 6}
    ]
    assert seg_changes["inherited"] == [
        {"segment_id": 1, "start_meter": 1, "end_meter": 6,
         "from_start_meter": 1, "from_end_meter": 2, "overlap_meters": 2},
    ]
    assert [x["segment_id"] for x in seg_changes["retired"]] == [2]
    assert segments(client) == [(1, 1, 6)]


def test_missing_meters_break_segments_and_retired_ids_are_not_reused(client):
    archive(client, 4)
    add(client, "A", 0, 200, 5.0)
    add(client, "B", 200, 400, 5.0)
    client.put("/segments/min-grade", json={"min_grade": 3.0})
    assert segments(client) == [(1, 1, 4)]

    # 撤销 B -> 米3、米4 未出数，段断开；旧号 1 退役
    r = client.post("/assays/B/cancel")
    assert r.status_code == 200, r.text
    seg_changes = r.json()["segment_changes"]
    assert seg_changes["segments"] == [
        {"segment_id": 1, "start_meter": 1, "end_meter": 2, "meter_count": 2}
    ]
    assert [x["segment_id"] for x in seg_changes["retired"]] == []

    # 再撤销 A -> 完全没有高品位段，编号 1 退役
    r = client.post("/assays/A/cancel")
    seg_changes = r.json()["segment_changes"]
    assert seg_changes["segments"] == []
    assert [x["segment_id"] for x in seg_changes["retired"]] == [1]
    assert segments(client) == []

    # 重新化验出高品位段 -> 必须发新号 2，绝不重启旧号 1
    r = client.post("/assays", json={
        "seg_no": "A2", "start_cm": 0, "end_cm": 200,
        "grade": 5.0, "kind": "original"})
    assert r.status_code == 201, r.text
    seg_changes = r.json()["segment_changes"]
    assert seg_changes["segments"] == [
        {"segment_id": 2, "start_meter": 1, "end_meter": 2, "meter_count": 2}
    ]
    assert [c["segment_id"] for c in seg_changes["created"]] == [2]
    assert segments(client) == [(2, 1, 2)]


def test_abnormal_meter_is_not_high_grade(client):
    archive(client, 2)
    add(client, "A", 0, 100, 5.0)
    add(client, "B", 100, 200, 5.0, kind="retest")
    client.put("/segments/min-grade", json={"min_grade": 3.0})
    assert segments(client) == [(1, 1, 2)]

    # 加入两条并列最高的复测 -> 米2 异常/不出数 -> 断开
    add(client, "B2", 100, 200, 5.0, kind="retest")
    assert segments(client) == [(1, 1, 1)]


def test_one_correction_both_splits_and_merges(client):
    archive(client, 7)
    # 原测 O 覆盖 1..7，全部高品位 -> 一段 [1,7]
    add(client, "O", 0, 700, 5.0)
    client.put("/segments/min-grade", json={"min_grade": 3.0})
    assert segments(client) == [(1, 1, 7)]

    # 复测 R 只盖米4、品位 1 -> 米4 低品位，段拆成 [1,3] 与 [5,7]
    add(client, "R", 300, 400, 1.0, kind="retest")
    assert segments(client) == [(1, 1, 3), (2, 5, 7)]

    # 同一笔更正：R 从米4 挪到米5（仍低品位）。
    # 米4 回落到原测高品位（浅部 [1,3] 吸收米4 -> 并），
    # 米5 变成低品位（深部 [5,7] 丢掉米5 -> 拆）。
    r = client.put("/assays/R", json={"start_cm": 400, "end_cm": 500})
    assert r.status_code == 200, r.text
    seg_changes = r.json()["segment_changes"]
    assert seg_changes["segments"] == [
        {"segment_id": 1, "start_meter": 1, "end_meter": 4, "meter_count": 4},
        {"segment_id": 2, "start_meter": 6, "end_meter": 7, "meter_count": 2},
    ]
    # 两段各自一对一继承原编号，没有新号、没有退役
    assert [(x["segment_id"], x["from_start_meter"], x["from_end_meter"],
             x["overlap_meters"]) for x in seg_changes["inherited"]] == [
        (1, 1, 3, 3),
        (2, 5, 7, 2),
    ]
    assert seg_changes["created"] == []
    assert seg_changes["retired"] == []
    assert seg_changes["total_overlap_meters"] == 5


def test_segment_ids_survive_restart_and_are_not_reused(client, monkeypatch):
    archive(client, 3)
    add(client, "A", 0, 100, 5.0)
    client.put("/segments/min-grade", json={"min_grade": 3.0})
    assert segments(client) == [(1, 1, 1)]

    from app.main import app

    # 用同一 DB_PATH 新建客户端 = 模拟服务重启
    with TestClient(app) as restarted:
        assert segments(restarted) == [(1, 1, 1)]
        assert restarted.get("/segments/min-grade").json()["min_grade"] == 3.0

        # 撤销后编号 1 退役；重启后新增高品位段必须拿 2，不能复用 1
        restarted.post("/assays/A/cancel")
        assert segments(restarted) == []

    with TestClient(app) as restarted_again:
        r = restarted_again.post("/assays", json={
            "seg_no": "A2", "start_cm": 0, "end_cm": 300,
            "grade": 5.0, "kind": "original"})
        assert r.status_code == 201, r.text
        assert [s["segment_id"] for s in r.json()["segment_changes"]["segments"]] == [2]
        assert segments(restarted_again) == [(2, 1, 3)]


def test_threshold_change_immediately_resegments_and_inherits(client):
    archive(client, 4)
    add(client, "A", 0, 400, 4.0)
    client.put("/segments/min-grade", json={"min_grade": 3.0})
    assert segments(client) == [(1, 1, 4)]

    # 上限抬高 -> 全部低于下限 -> 全退役
    r = client.put("/segments/min-grade", json={"min_grade": 10.0})
    assert r.json()["segments"] == []
    assert [x["segment_id"] for x in r.json()["retired"]] == [1]

    # 下限调回 -> 发新号
    r = client.put("/segments/min-grade", json={"min_grade": 3.0})
    assert r.json()["segments"] == [
        {"segment_id": 2, "start_meter": 1, "end_meter": 4, "meter_count": 4}
    ]


def test_segments_list_and_min_grade_query(client):
    archive(client, 3)
    assert client.get("/segments/min-grade").json() == {
        "configured": False, "min_grade": None}
    assert client.get("/segments").json()["items"] == []

    add(client, "A", 0, 200, 5.0)
    client.put("/segments/min-grade", json={"min_grade": 4.0})
    info = client.get("/segments/min-grade").json()
    assert info == {"configured": True, "min_grade": 4.0}

    body = client.get("/segments").json()
    assert body["count"] == 1
    assert body["items"] == [
        {"segment_id": 1, "start_meter": 1, "end_meter": 2, "meter_count": 2}
    ]


def test_min_grade_input_validation(client):
    archive(client, 1)
    assert client.put("/segments/min-grade",
                      json={"min_grade": "3"}).status_code == 422
    assert client.put("/segments/min-grade",
                      json={"min_grade": True}).status_code == 422


def test_segment_recompute_failure_rolls_back_everything(client, monkeypatch):
    archive(client, 2)
    add(client, "A", 0, 200, 5.0)
    client.put("/segments/min-grade", json={"min_grade": 3.0})
    before = segments(client)

    import app.service as svc

    def boom(*_a, **_k):
        raise RuntimeError("injected segment failure")

    with monkeypatch.context() as m:
        m.setattr(svc, "recompute_segments", boom)
        with TestClient(client.app, raise_server_exceptions=False) as bad:
            # 化验写入、供数版本、划段必须一起失败
            r = bad.put("/assays/A", json={"grade": 1.0})
            assert r.status_code == 500
            r = bad.put("/segments/min-grade", json={"min_grade": 9.0})
            assert r.status_code == 500

    # 化验品位、供数、阈值、分段全部保持原状
    assert client.get("/assays/A").json()["grade"] == 5.0
    assert client.get("/supply/meters/1").json()["grade"] == 5.0
    assert client.get("/segments/min-grade").json()["min_grade"] == 3.0
    assert segments(client) == before

    # 故障后仍可正常写入
    r = client.put("/assays/A", json={"grade": 1.0})
    assert r.status_code == 200, r.text
    assert segments(client) == []


def test_reset_clears_segment_state(client, monkeypatch):
    monkeypatch.setenv("ALLOW_RESET", "1")
    archive(client, 2)
    add(client, "A", 0, 200, 5.0)
    client.put("/segments/min-grade", json={"min_grade": 3.0})
    assert segments(client) == [(1, 1, 2)]

    r = client.post("/admin/reset")
    assert r.status_code == 200, r.text
    # 重新建档后编号从 1 开始（仅演示重置如此）
    archive(client, 2)
    add(client, "A", 0, 200, 5.0)
    r = client.put("/segments/min-grade", json={"min_grade": 3.0})
    assert [s["segment_id"] for s in r.json()["segments"]] == [1]
