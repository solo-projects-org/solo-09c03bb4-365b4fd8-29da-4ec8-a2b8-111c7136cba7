"""领域逻辑单测：切分、优先级、冲突、加权、区间合并。"""
from __future__ import annotations

from app.domain import build_meter_content, canonical_json, content_hash


def A(seg_no, s, e, grade, kind="original"):
    return {"seg_no": seg_no, "start_cm": s, "end_cm": e,
            "grade": grade, "kind": kind}


def test_clean_weighting_across_meter_boundary():
    assays = [A("S1", 0, 160, 2.0), A("S2", 160, 300, 4.0)]

    m1 = build_meter_content(1, assays)
    assert m1["status"] == "ok"
    assert m1["grade"] == 2.0
    assert m1["adopted"][0]["seg_no"] == "S1"
    assert m1["adopted"][0]["intervals"] == [[0, 100]]

    m2 = build_meter_content(2, assays)  # 100..200
    assert m2["status"] == "ok"
    assert m2["grade"] == 2.8  # 2*60% + 4*40%
    by_seg = {x["seg_no"]: x for x in m2["adopted"]}
    assert by_seg["S1"]["intervals"] == [[100, 160]]
    assert by_seg["S1"]["length_cm"] == 60
    assert by_seg["S2"]["intervals"] == [[160, 200]]
    assert by_seg["S2"]["length_cm"] == 40

    m3 = build_meter_content(3, assays)
    assert m3["grade"] == 4.0
    assert m3["adopted"][0]["intervals"] == [[200, 300]]


def test_disjoint_counted_intervals_for_one_segment():
    # 原测 A 覆盖整米，复测 B 在中间胜出 -> A 在同一米内被截成两段
    assays = [A("A", 0, 100, 1.0), A("B", 30, 70, 3.0, "retest")]
    m1 = build_meter_content(1, assays)
    assert m1["status"] == "ok"
    by_seg = {x["seg_no"]: x for x in m1["adopted"]}
    assert by_seg["A"]["intervals"] == [[0, 30], [70, 100]]
    assert by_seg["A"]["length_cm"] == 60
    assert by_seg["B"]["intervals"] == [[30, 70]]
    assert m1["grade"] == 1.8  # (1*60 + 3*40)/100


def test_losing_segment_boundaries_do_not_split_adopted_interval():
    # R 是全覆盖复测；O 是被压住的原测，其端点给切分点添了边界，
    # 但 R 的计入区间仍应合并成完整的 [0,100]。
    assays = [A("R", 0, 100, 3.0, "retest"), A("O", 20, 80, 9.0)]
    m1 = build_meter_content(1, assays)
    assert m1["status"] == "ok"
    assert len(m1["adopted"]) == 1
    assert m1["adopted"][0]["seg_no"] == "R"
    assert m1["adopted"][0]["intervals"] == [[0, 100]]
    assert m1["grade"] == 3.0


def test_retest_priority_and_conflict_interval():
    assays = [
        A("R1", 0, 100, 5.0, "retest"),
        A("R2", 20, 80, 7.0, "retest"),  # 与 R1 并列最高 -> [20,80) 冲突
        A("O1", 30, 40, 1.0),            # 更低优先级，只贡献切分边界
    ]
    m1 = build_meter_content(1, assays)
    assert m1["status"] == "abnormal"
    assert m1["grade"] is None
    assert m1["adopted"] == []
    assert m1["missing"] == []
    assert len(m1["conflicts"]) == 1
    c = m1["conflicts"][0]
    assert [c["start_cm"], c["end_cm"]] == [20, 80]  # 跨 O1 边界仍合并
    assert [x["seg_no"] for x in c["candidates"]] == ["R1", "R2"]
    assert m1["conflict_length_cm"] == 60
    assert m1["action"] == "withdraw_old_value"


def test_original_overlap_is_also_conflict_when_no_retest():
    assays = [A("O1", 0, 60, 2.0), A("O2", 40, 100, 4.0)]
    m1 = build_meter_content(1, assays)
    assert m1["status"] == "abnormal"
    assert len(m1["conflicts"]) == 1
    assert [m1["conflicts"][0]["start_cm"], m1["conflicts"][0]["end_cm"]] == [40, 60]


def test_missing_intervals_listed():
    assays = [A("S", 20, 80, 2.0)]
    m1 = build_meter_content(1, assays)
    assert m1["status"] == "abnormal"
    assert [[i["start_cm"], i["end_cm"]] for i in m1["missing"]] == [
        [0, 20],
        [80, 100],
    ]
    assert m1["missing_length_cm"] == 40


def test_canonical_changes_when_adopted_segment_changes_but_grade_same():
    a1 = build_meter_content(1, [A("A", 0, 100, 5.0)])
    a2 = build_meter_content(1, [
        A("A", 0, 100, 5.0),
        A("B", 0, 100, 5.0, "retest"),
    ])
    assert a1["grade"] == a2["grade"] == 5.0
    assert canonical_json(a1) != canonical_json(a2)
    assert content_hash(a1) != content_hash(a2)
    assert a2["adopted"][0]["seg_no"] == "B"


def test_deterministic_hash_for_same_logical_content():
    assays = [A("S1", 0, 60, 2.0), A("S2", 60, 100, 4.0)]
    h1 = content_hash(build_meter_content(1, assays))
    h2 = content_hash(build_meter_content(1, list(reversed(assays))))
    assert h1 == h2
