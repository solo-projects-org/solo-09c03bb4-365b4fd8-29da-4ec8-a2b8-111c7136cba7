"""高品位段划分与编号继承（纯领域逻辑，不碰数据库 / Web）。

规则：
* 只有“整米出数”（供数状态 ok 且品位非空）的米才可能进入高品位段；
* 品位 >= 下限的相邻米号连成一段；未出数的米、低于下限的米都会断开；
* 每笔化验落库后，按新的现行供数重新划段；
* 新段与旧段按“重叠米数”做一对一继承，要求所有继承配对的重叠米数之和最大；
* 若有多个最优方案，按新段由浅到深比较继承到的数字编号，取第一个不同位置上
  编号更小的方案；“未继承”排在所有旧编号之后；
* 没有继承到旧编号的新段，从持久递增序号里领取新编号；旧编号一旦退役，
  不再重新分配（数据库保留退役行 + 单调递增序号）。

实现说明：新旧段各自都是深度轴上互不重叠的连续米区间，因此两条正重叠的
继承边不可能交叉（交叉会要求两对区间同时互相重叠，几何上矛盾）。于是
最大权重继承等价于在“新旧段按深度排序”的序列上做非交叉匹配，可用区间 DP
在 O(新段数 × 旧段数²) 内求出，不需要枚举所有继承方案。字典序并列时，
再按“新段由浅到深、旧编号从小到大”逐位贪心，用同一张 DP 表判定某条边
是否仍属于某个最优方案。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class Span:
    """闭区间米号：[start_meter, end_meter]，米号从 1 开始。"""

    start_meter: int
    end_meter: int

    def __post_init__(self) -> None:
        if self.start_meter < 1 or self.end_meter < self.start_meter:
            raise ValueError(f"非法米段区间 [{self.start_meter}, {self.end_meter}]")

    @property
    def meter_count(self) -> int:
        return self.end_meter - self.start_meter + 1


@dataclass(frozen=True)
class OldSegment:
    """参与继承的旧段：编号 + 当前深度区间。"""

    segment_id: int
    start_meter: int
    end_meter: int

    @property
    def span(self) -> Span:
        return Span(self.start_meter, self.end_meter)


@dataclass(frozen=True)
class Assignment:
    """一个新段的继承结果。old_segment_id=None 表示未继承（将发新号）。"""

    new_index: int
    old_segment_id: int | None
    overlap_meters: int


@dataclass(frozen=True)
class InheritancePlan:
    assignments: tuple[Assignment, ...]
    total_overlap_meters: int

    def inherited_ids(self) -> list[int | None]:
        return [a.old_segment_id for a in self.assignments]


def overlap_meters(a: Span, b: Span) -> int:
    """两个闭米区间的重叠米数；不重叠为 0。"""
    return max(
        0,
        min(a.end_meter, b.end_meter) - max(a.start_meter, b.start_meter) + 1,
    )


def compute_runs(
    meter_grades: Sequence[tuple[int, float | None]], min_grade: float
) -> list[Span]:
    """按“相邻且品位 >= 下限”把米号连成段。

    meter_grades 需按米号升序给出；品位为 None 表示该米未出数，会断开分段。
    """
    runs: list[Span] = []
    start: int | None = None
    prev: int | None = None
    for meter_no, grade in meter_grades:
        high = grade is not None and float(grade) >= min_grade
        contiguous = start is not None and prev is not None and meter_no == prev + 1
        if high and contiguous:
            prev = meter_no
            continue
        if start is not None:
            runs.append(Span(start, prev if prev is not None else start))
            start = None
        if high:
            start = meter_no
        prev = meter_no
    if start is not None:
        runs.append(Span(start, prev if prev is not None else start))
    return runs


def plan_inheritance(
    new_spans: Sequence[Span], old_segments: Sequence[OldSegment]
) -> InheritancePlan:
    """求重叠米数之和最大的“新旧段一对一”继承方案。

    并列时按新段由浅到深比较继承到的数字编号（未继承视为排在所有旧号之后），
    取字典序最小者。全程只用区间 DP + 逐位判定，不枚举继承方案。
    """
    n = len(new_spans)
    m = len(old_segments)
    if n == 0:
        return InheritancePlan(assignments=(), total_overlap_meters=0)

    # w[i][k] = 新段 i 与旧段 k 的重叠米数；0 表示不能继承。
    w = [
        [overlap_meters(new_spans[i], old_segments[k].span) for k in range(m)]
        for i in range(n)
    ]

    # best[i][L]：新段 i.. 只能匹配旧段下标 >= L 时，能取得的最大重叠米数。
    best = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        row = best[i]
        nxt = best[i + 1]
        for L in range(m, -1, -1):
            value = nxt[L]  # 新段 i 不继承
            for k in range(L, m):
                weight = w[i][k]
                if weight > 0:
                    candidate = weight + nxt[k + 1]  # 新段 i 继承旧段 k
                    if candidate > value:
                        value = candidate
            row[L] = value

    # 逐位贪心：在保证总量仍为最优的前提下，为新段挑数字编号最小的可继承旧段。
    assignments: list[Assignment] = []
    total = 0
    lower_bound = 0  # 后续新段只能匹配深度下标 >= lower_bound 的旧段（非交叉）
    for i in range(n):
        target = best[i][lower_bound]
        candidates = [k for k in range(lower_bound, m) if w[i][k] > 0]
        # 字典序比较的是数字编号，不是深度顺序；旧编号可能因历史继承而非单调。
        candidates.sort(key=lambda k: old_segments[k].segment_id)

        chosen: int | None = None
        for k in candidates:
            if w[i][k] + best[i + 1][k + 1] == target:
                chosen = k
                break

        if chosen is None:
            # 这条新段必须不继承，才可能达到最优总量。
            if best[i + 1][lower_bound] != target:  # pragma: no cover - 防御性断言
                raise AssertionError("继承 DP 不一致：既无可行继承，也无法保持最优")
            assignments.append(Assignment(new_index=i, old_segment_id=None,
                                          overlap_meters=0))
        else:
            assignments.append(
                Assignment(
                    new_index=i,
                    old_segment_id=old_segments[chosen].segment_id,
                    overlap_meters=w[i][chosen],
                )
            )
            total += w[i][chosen]
            lower_bound = chosen + 1

    optimal = best[0][0]
    if total != optimal:  # pragma: no cover - 防御性断言
        raise AssertionError(f"继承总量不一致：{total} != {optimal}")
    return InheritancePlan(assignments=tuple(assignments),
                           total_overlap_meters=total)
