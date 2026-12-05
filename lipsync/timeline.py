"""口型关键帧时间轴。

把所有音符的口型片段汇总成一条覆盖全曲的时间轴：
- 音符之间的间隙大于阈值 → 插入闭口；
- 小于阈值 → 保持上一个口型（自然连读）；
- 全曲开头/结尾用默认口型补齐。

渲染时按帧时间查询 shape_at(t) 即可。
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass

from .g2p import Mora
from .midi_parser import Syllable
from .visemes import Segment, mora_segments


@dataclass
class PhrasedSyllable:
    """一个音符 + 它的发音（Mora 列表）。"""

    syllable: Syllable
    morae: list[Mora]


@dataclass
class Timeline:
    intervals: list[Segment]                      # 已按开始时间排序
    default_shape: str = "closed"

    def shape_at(self, t: float) -> str:
        """查询 t 时刻应显示的口型。"""
        if not self.intervals:
            return self.default_shape
        starts = [seg[0] for seg in self.intervals]
        idx = bisect_right(starts, t) - 1
        if idx < 0:
            return self.default_shape
        _, end, shape = self.intervals[idx]
        if t >= end:
            return self.default_shape
        return shape

    @property
    def end_time(self) -> float:
        return self.intervals[-1][1] if self.intervals else 0.0


def build_timeline(phrased: list[PhrasedSyllable], total_duration: float, cfg: dict) -> Timeline:
    """根据发音结果构建完整时间轴。"""
    timing = cfg["timing"]
    raw: list[Segment] = []

    for item in phrased:
        sy = item.syllable
        if sy.kind == "breath":
            raw.append((sy.start, sy.end, "closed"))
            continue

        morae = item.morae
        if not morae:
            raw.append((sy.start, sy.end, "closed"))
            continue

        # 一个音符内有多拍（英文多音节词 / 日文汉字多假名）时均分时长
        n = len(morae)
        unit = sy.duration / n
        for j, mora in enumerate(morae):
            t0 = sy.start + j * unit
            t1 = sy.start + (j + 1) * unit
            raw.extend(mora_segments(mora, t0, t1, timing))

    raw.sort(key=lambda s: s[0])

    # ---- 填充间隙 ----
    filled: list[Segment] = []
    for seg in raw:
        if not filled:
            filled.append(seg)
            continue
        prev = filled[-1]
        gap = seg[0] - prev[1]
        if gap < -1e-6:
            # 片段重叠（极少见）：截断
            seg = (prev[1], seg[1], seg[2])
            if seg[1] <= seg[0]:
                continue
        if gap >= timing["gap_threshold"]:
            filled.append((prev[1], seg[0], "closed"))
        elif gap > 1e-6:
            # 小间隙：延长上一个口型，保持连读
            filled[-1] = (prev[0], seg[0], prev[2])
        filled.append(seg)

    # ---- 开头 / 结尾补齐 ----
    result = list(filled)
    if result:
        first = result[0]
        if first[0] > timing["gap_threshold"]:
            result.insert(0, (0.0, first[0], timing["default_shape"]))
        elif first[0] > 1e-6:
            result[0] = (0.0, first[1], first[2])

        last = result[-1]
        if total_duration > last[1] + 1e-6:
            result.append((last[1], total_duration, timing["default_shape"]))
    else:
        result = [(0.0, total_duration, timing["default_shape"])]

    # 合并相邻同口型片段
    merged: list[Segment] = []
    for seg in result:
        if merged and merged[-1][2] == seg[2] and abs(seg[0] - merged[-1][1]) < 1e-6:
            merged[-1] = (merged[-1][0], seg[1], seg[2])
        else:
            merged.append(seg)

    # 同元音变体（长音切分 / 同元音连读）：素材里有 a2.png 这类图才生效
    from .vowel_variant import apply_variants
    merged = list(apply_variants(merged, cfg))

    return Timeline(intervals=merged, default_shape=timing["default_shape"])
