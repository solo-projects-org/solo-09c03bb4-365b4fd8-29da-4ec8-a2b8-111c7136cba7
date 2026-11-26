"""供数内容计算（纯领域逻辑，不碰数据库 / Web）。

规则（与需求逐条对应）：
* 深度为整数厘米，化验区间 [start_cm, end_cm)，含起不含止；
* 同一深度复测(retest)优先于原测(original)；
* 同一深度若存在多条并列最高优先级记录 -> 该深度为冲突；
* 无任何有效化验覆盖的深度 -> 缺测；
* 整米既无缺测也无冲突才出品位：按各样段在本米内实际计入的厘米长度加权；
* 每个被采用样段给出它在本米内“胜出”的一个或多个区间
  （样段可能被复测段从中间截断，于是在同一米内计入两段不相邻区间）；
* 有异常时不出品位，只列缺测 / 冲突区间，并给出“撤下旧值”提示。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, Sequence

CM_PER_METER = 100

KIND_ORIGINAL = "original"
KIND_RETEST = "retest"
KIND_PRIORITY = {KIND_ORIGINAL: 1, KIND_RETEST: 2}
KIND_LABEL = {KIND_ORIGINAL: "原测", KIND_RETEST: "复测"}

ACTION_EXPORT = "export_grade"
ACTION_WITHDRAW = "withdraw_old_value"

ADVISORY_OK = "整米无缺测、无冲突：按本版加权品位供数；若米段已在待处理列表，请重导该米。"
ADVISORY_BAD = "该米存在缺测或冲突，本次不出新品位；如已下发过旧品位，请撤下旧值。"

AssayLike = Mapping[str, Any]


def meter_bounds(meter_no: int) -> tuple[int, int]:
    """第 meter_no 米（1 起）对应的厘米区间。"""
    start = (meter_no - 1) * CM_PER_METER
    return start, start + CM_PER_METER


def round_grade(value: float, ndigits: int = 6) -> float:
    """统一品位精度并消除 -0.0，保证重复计算的规范化结果稳定。"""
    r = round(float(value), ndigits)
    if r == 0:
        return 0.0
    return r


def _merge(pieces: Sequence[tuple[int, int]]) -> list[list[int]]:
    """把若干 [s, e) 片段合并成极大的连续区间（相邻即合并）。"""
    merged: list[list[int]] = []
    for s, e in sorted(pieces):
        if s >= e:
            continue
        if merged and s <= merged[-1][1]:
            if e > merged[-1][1]:
                merged[-1][1] = e
        else:
            merged.append([s, e])
    return merged


def _assay_brief(a: AssayLike) -> dict[str, Any]:
    kind = a["kind"]
    return {
        "seg_no": a["seg_no"],
        "kind": kind,
        "kind_label": KIND_LABEL.get(kind, kind),
        "grade": round_grade(a["grade"]),
    }


def build_meter_content(
    meter_no: int,
    assays: Sequence[AssayLike],
    *,
    hole_code: str | None = None,
    indicator_code: str | None = None,
) -> dict[str, Any]:
    """计算单个整米的供数内容。assays 只需包含当前有效（active）记录。"""
    m_start, m_end = meter_bounds(meter_no)

    # 所有端点 + 米边界构成切分点；任意相邻两点之间，覆盖的化验集合不变。
    points: set[int] = {m_start, m_end}
    inside: list[AssayLike] = []
    for a in assays:
        s = max(int(a["start_cm"]), m_start)
        e = min(int(a["end_cm"]), m_end)
        if s < e:
            inside.append(a)
            points.add(s)
            points.add(e)
    xs = sorted(points)

    missing_pieces: list[tuple[int, int]] = []
    # key=(并列最高样段号...) -> {"candidates": [...], "pieces": [...]}
    conflict_map: dict[tuple[str, ...], dict[str, Any]] = {}
    conflict_order: list[tuple[str, ...]] = []
    adopted_map: dict[str, dict[str, Any]] = {}

    weighted_sum = 0.0
    covered_len = 0

    for x, y in zip(xs, xs[1:]):
        length = y - x
        if length <= 0:
            continue

        covering = [
            a for a in inside if int(a["start_cm"]) <= x and int(a["end_cm"]) >= y
        ]

        if not covering:
            missing_pieces.append((x, y))
            continue

        top_priority = max(KIND_PRIORITY[a["kind"]] for a in covering)
        winners = [
            a for a in covering if KIND_PRIORITY[a["kind"]] == top_priority
        ]

        if len(winners) > 1:
            winners.sort(key=lambda a: a["seg_no"])
            key = tuple(a["seg_no"] for a in winners)
            run = conflict_map.get(key)
            if run is None:
                run = {"candidates": [_assay_brief(a) for a in winners],
                       "pieces": []}
                conflict_map[key] = run
                conflict_order.append(key)
            run["pieces"].append((x, y))
            continue

        winner = winners[0]
        seg_no = winner["seg_no"]
        slot = adopted_map.get(seg_no)
        if slot is None:
            slot = {
                "seg_no": seg_no,
                "kind": winner["kind"],
                "kind_label": KIND_LABEL.get(winner["kind"], winner["kind"]),
                "grade": round_grade(winner["grade"]),
                "pieces": [],
                "length_cm": 0,
            }
            adopted_map[seg_no] = slot
        slot["pieces"].append((x, y))
        slot["length_cm"] += length
        weighted_sum += float(winner["grade"]) * length
        covered_len += length

    missing_intervals = [
        {"start_cm": s, "end_cm": e, "length_cm": e - s}
        for s, e in _merge(missing_pieces)
    ]
    missing_length = sum(i["length_cm"] for i in missing_intervals)

    conflicts: list[dict[str, Any]] = []
    conflict_length = 0
    for key in conflict_order:
        run = conflict_map[key]
        for s, e in _merge(run["pieces"]):
            length = e - s
            conflict_length += length
            conflicts.append(
                {
                    "start_cm": s,
                    "end_cm": e,
                    "length_cm": length,
                    "candidates": run["candidates"],
                }
            )
    conflicts.sort(key=lambda c: c["start_cm"])

    adopted: list[dict[str, Any]] = []
    for slot in adopted_map.values():
        intervals = _merge(slot.pop("pieces"))
        adopted.append(
            {
                "seg_no": slot["seg_no"],
                "kind": slot["kind"],
                "kind_label": slot["kind_label"],
                "grade": slot["grade"],
                "length_cm": slot["length_cm"],
                "intervals": intervals,
            }
        )
    adopted.sort(key=lambda a: (a["intervals"][0][0], a["seg_no"]))

    clean = not missing_intervals and not conflicts
    content: dict[str, Any] = {
        "meter_no": meter_no,
        "start_cm": m_start,
        "end_cm": m_end,
        "hole_code": hole_code,
        "indicator_code": indicator_code,
        "status": "ok" if clean else "abnormal",
        "grade": None,
        "adopted": [],
        "missing": missing_intervals,
        "conflicts": conflicts,
        "missing_length_cm": missing_length,
        "conflict_length_cm": conflict_length,
        "action": ACTION_WITHDRAW,
        "advisory": ADVISORY_BAD,
    }

    if clean:
        # 整米都被唯一最高优先级记录覆盖，covered_len 理论上恰为 100。
        denom = covered_len or (m_end - m_start)
        content["grade"] = round_grade(weighted_sum / denom)
        content["adopted"] = adopted
        content["action"] = ACTION_EXPORT
        content["advisory"] = ADVISORY_OK

    return content


def canonical_json(content: Mapping[str, Any]) -> str:
    """供“内容是否变化”比较的规范化 JSON（键排序、无多余空白、非 ASCII 原样）。"""
    return json.dumps(
        content,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def content_hash(content: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(content).encode("utf-8")).hexdigest()
