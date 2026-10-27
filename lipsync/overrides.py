"""帧级口型覆盖：在自动推导的时间轴之上，对任意时间点强制指定口型。

设计原则：
- 覆盖以「秒」为单位存储（不存帧号），改帧率不会错位；
- hold=False：只覆盖一帧（1/fps 秒）；hold=True：保持到下一个自动口型变化点；
- 覆盖是最高优先级：全局参数 < 自动推导 < 帧覆盖；
- 覆盖表外挂在解析结果之外，不影响 parser / timeline 的原始数据。
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass

from .timeline import Timeline

_EPS = 1e-6
_SET_EPS = 1e-3  # 两次操作时间差小于 1ms 视为同一帧


@dataclass
class FrameOverride:
    """一次手动覆盖。

    Attributes:
        t: 生效起点（秒，对齐到帧）
        shape: 强制使用的口型名
        hold: True=保持到下一个自动口型变化；False=仅此一帧
    """

    t: float
    shape: str
    hold: bool = False


class OverrideTable:
    """按时间排序的帧覆盖集合：增删查、求值、合并进时间轴、JSON 存取。"""

    def __init__(self, items: list[FrameOverride] | None = None):
        self._items: list[FrameOverride] = sorted(items or [], key=lambda o: o.t)

    def __len__(self) -> int:
        return len(self._items)

    @property
    def items(self) -> list[FrameOverride]:
        return list(self._items)

    # ---------------- 增删 ----------------

    def _index_at(self, t: float) -> int | None:
        """找到覆盖 t 的覆盖项下标（t 落在某项的 t 附近即算）。"""
        for i, ov in enumerate(self._items):
            if abs(ov.t - t) <= _SET_EPS:
                return i
        return None

    def set(self, t: float, shape: str, hold: bool) -> FrameOverride | None:
        """在 t 设置覆盖；返回被替换掉的旧项（用于撤销），无则 None。"""
        i = self._index_at(t)
        if i is not None:
            old = self._items[i]
            self._items[i] = FrameOverride(t, shape, hold)
            return old
        ov = FrameOverride(t, shape, hold)
        pos = bisect_right([o.t for o in self._items], t)
        self._items.insert(pos, ov)
        return None

    def remove_at(self, t: float, timeline: Timeline | None = None,
                  fps: float = 30.0) -> FrameOverride | None:
        """删除覆盖 t 的覆盖项（含 hold 区间覆盖），返回被删项（用于撤销）。"""
        # 先找 t 附近的点覆盖
        i = self._index_at(t)
        if i is not None:
            return self._items.pop(i)
        # 再找 hold 区间包含 t 的项（逆序：删掉的是"当前正在生效"的那条，与 eval 一致）
        if timeline is not None:
            for i in range(len(self._items) - 1, -1, -1):
                ov = self._items[i]
                if ov.hold and ov.t - _EPS <= t < self.range_end(ov, timeline, fps) - _EPS:
                    return self._items.pop(i)
        return None

    def clear(self) -> list[FrameOverride]:
        old = self._items
        self._items = []
        return old

    def restore(self, items: list[FrameOverride]) -> None:
        self._items = sorted(items, key=lambda o: o.t)

    # ---------------- 求值 ----------------

    def range_end(self, ov: FrameOverride, timeline: Timeline, fps: float) -> float:
        """该覆盖项的失效时间。"""
        if not ov.hold:
            return ov.t + 1.0 / fps
        # 保持到下一次自动口型变化：timeline 已合并相邻同口型，
        # 因此「起点 > ov.t 的第一个片段」的起点就是下一个变化点
        starts = [s for s, _, _ in timeline.intervals]
        i = bisect_right(starts, ov.t + _EPS)
        if i < len(timeline.intervals):
            return timeline.intervals[i][0]
        return timeline.end_time

    def eval(self, t: float, timeline: Timeline, fps: float) -> str | None:
        """返回 t 时刻的强制口型；无覆盖返回 None。"""
        for ov in reversed(self._items):  # 后设置的优先
            if ov.t > t + _EPS:
                continue
            if ov.t - _EPS <= t < self.range_end(ov, timeline, fps) - _EPS:
                return ov.shape
        return None

    # ---------------- 合并进时间轴（渲染用） ----------------

    def splice(self, timeline: Timeline, fps: float) -> Timeline:
        """把全部覆盖合并进时间轴，返回新的 Timeline（不改原对象）。"""
        if not self._items:
            return timeline
        intervals = list(timeline.intervals)
        for ov in self._items:
            end = self.range_end(ov, timeline, fps)
            intervals = _cut_and_replace(intervals, ov.t, end, ov.shape)
        return Timeline(
            intervals=_merge_adjacent(intervals),
            default_shape=timeline.default_shape,
        )

    # ---------------- JSON ----------------

    def to_json(self) -> list[dict]:
        return [{"t": round(o.t, 4), "shape": o.shape, "hold": o.hold}
                for o in self._items]

    @classmethod
    def from_json(cls, data: list[dict]) -> "OverrideTable":
        items = []
        for d in data or []:
            try:
                items.append(FrameOverride(
                    t=float(d["t"]), shape=str(d["shape"]),
                    hold=bool(d.get("hold", False))))
            except (KeyError, TypeError, ValueError):
                continue  # 坏数据跳过，不让整个工程打不开
        return cls(items)


def _cut_and_replace(intervals, start: float, end: float,
                     shape: str) -> list[tuple[float, float, str]]:
    """在片段列表中，把 [start, end) 区间替换为指定口型。"""
    out: list[tuple[float, float, str]] = []
    inserted = False
    for a, b, s in intervals:
        if b <= start + _EPS or a >= end - _EPS:
            out.append((a, b, s))
            continue
        if a < start - _EPS:
            out.append((a, start, s))
        if not inserted:
            out.append((start, end, shape))
            inserted = True
        if b > end + _EPS:
            out.append((end, b, s))
    if not inserted:
        out.append((start, end, shape))
    out.sort(key=lambda x: x[0])
    return out


def _merge_adjacent(intervals):
    """合并相邻同口型片段，丢弃零长片段。"""
    merged: list[tuple[float, float, str]] = []
    for seg in intervals:
        a, b, s = seg
        if b - a <= _EPS:
            continue
        if merged and merged[-1][2] == s and abs(a - merged[-1][1]) <= _EPS:
            merged[-1] = (merged[-1][0], b, s)
        else:
            merged.append(seg)
    return merged
