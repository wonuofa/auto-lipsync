"""同元音口型变体：让长音 / 相同元音连读处的口型自动变化。

素材约定（不需要在界面里配映射表）：
- 整图切换模式：character_a.png 为主素材，character_a2.png / character_a3.png 为变体；
- 贴嘴模式：mouth/a.png 为主，mouth/a2.png 为变体。
只要同元音存在第二张图，就会在长音和连读处自动轮换；没有第二张则不生效。

两条规则：
1. 长音切分：单段元音持续 ≥ min_duration 秒 → 在 switch_at 处切成两段，后半段换变体；
2. 同元音连读：相邻两段是同一个元音 → 后一段整段换变体。

不影响：声母短帧、韵尾闭口、闭口段、双元音音节（不同元音天然不触发）。
"""

from __future__ import annotations

VOWELS = ("A", "I", "U", "E", "O")


def base_of(shape: str) -> str:
    """'A2' → 'A'；'A' → 'A'；'closed' → 'closed'。"""
    i = len(shape)
    while i > 0 and shape[i - 1].isdigit():
        i -= 1
    return shape[:i]


def variant_map(cfg: dict) -> dict[str, list[str]]:
    """从 cfg.mouth.shapes 推断每个元音可用的变体名（A2/A3…）。"""
    shapes = list((cfg.get("mouth") or {}).get("shapes") or {})
    out: dict[str, list[str]] = {}
    for v in VOWELS:
        alts = sorted(k for k in shapes
                      if k.startswith(v) and k != v and k[len(v):].isdigit())
        if alts:
            out[v] = alts
    return out


def apply_variants(segments, cfg: dict):
    """在口型段序列上应用同元音变体，返回新序列（不改动输入）。"""
    vv = (cfg.get("timing") or {}).get("vowel_variant") or {}
    if not vv.get("enabled"):
        return segments

    alts = variant_map(cfg)
    if not alts:
        return segments

    min_dur = max(0.05, float(vv.get("min_duration", 0.8)))
    switch_at = min(0.9, max(0.2, float(vv.get("switch_at", 0.6))))

    out = []
    used = {v: 0 for v in alts}
    prev_base = None

    for start, end, shape in segments:
        base = base_of(shape)
        dur = end - start
        pool = alts.get(base)

        # 规则 2：与上一段同一个元音 → 整段换变体（轮换）
        if pool and prev_base == base and shape == base:
            alt = pool[used[base] % len(pool)]
            used[base] += 1
            out.append((start, end, alt))
            prev_base = alt
            continue

        # 规则 1：长音 → 后半段换变体
        if pool and shape == base and dur >= min_dur:
            cut = start + dur * switch_at
            alt = pool[used[base] % len(pool)]
            used[base] += 1
            out.append((start, cut, base))
            out.append((cut, end, alt))
            prev_base = alt
            continue

        out.append((start, end, shape))
        prev_base = shape

    return out
