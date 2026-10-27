"""音素 → 口型片段的映射规则。

把一个 Mora（一拍）落在给定的时间区间 [t0, t1] 内，拆成若干
(start, end, shape) 口型片段：

    | 声母短帧 | 元音主体（双元音继续拆分） | 韵尾闭口短帧 |

"""

from __future__ import annotations

from .g2p import Mora

# 辅音类别 → 声母阶段使用的口型
CONSONANT_SHAPE = {
    "close": "closed",
    "F": "F",
    "TH": "TH",
    "L": "L",
    "glide-I": "I",
    "glide-U": "U",
    # other / nasal 不做声母短帧（nasal 在元音前视觉上不需要先闭口）
}

Segment = tuple[float, float, str]


def mora_segments(mora: Mora, t0: float, t1: float, timing: dict) -> list[Segment]:
    """把一拍发音展开为口型片段列表。"""
    dur = t1 - t0
    if dur <= 0:
        return []

    # 无元音（ん / ng 独立拍 / 纯辅音块）→ 整拍闭口
    if mora.is_silence():
        return [(t0, t1, "closed")]

    # ---- 声母阶段 ----
    lead = 0.0
    lead_shape = None
    onset = mora.onset
    if onset in CONSONANT_SHAPE:
        if onset in ("glide-I", "glide-U"):
            lead = min(timing["glide_lead"], dur * 0.45)
        else:
            lead = min(timing["consonant_lead"], dur * 0.4)
        lead_shape = CONSONANT_SHAPE[onset]

    # ---- 韵尾阶段 ----
    trail = 0.0
    if mora.coda in ("nasal", "close"):
        trail = min(timing["coda_closure"], dur * 0.4)

    mid = dur - lead - trail
    if mid < timing["min_segment"]:
        # 音符太短：优先保证元音，压缩首尾
        if lead and trail:
            lead = trail = max(0.0, (dur - timing["min_segment"]) / 2)
        mid = dur - lead - trail

    segments: list[Segment] = []
    if lead > 0:
        segments.append((t0, t0 + lead, lead_shape))

    # ---- 元音主体：双元音按等比例切分 ----
    n = len(mora.vowels)
    for i, shape in enumerate(mora.vowels):
        a = t0 + lead + mid * i / n
        b = t0 + lead + mid * (i + 1) / n
        segments.append((a, b, shape))

    if trail > 0:
        segments.append((t1 - trail, t1, "closed"))

    return _merge_adjacent(segments, timing["min_segment"])


def _merge_adjacent(segments: list[Segment], min_len: float) -> list[Segment]:
    """合并相邻同口型片段；过短片段并入前一个。"""
    if not segments:
        return segments

    merged: list[Segment] = []
    for seg in segments:
        if merged and seg[2] == merged[-1][2] and abs(seg[0] - merged[-1][1]) < 1e-6:
            merged[-1] = (merged[-1][0], seg[1], seg[2])
        else:
            merged.append(seg)

    # 消除过短片段（与前一个合并）
    result: list[Segment] = []
    for seg in merged:
        if result and seg[1] - seg[0] < min_len:
            result[-1] = (result[-1][0], seg[1], result[-1][2])
        else:
            result.append(seg)
    return result
