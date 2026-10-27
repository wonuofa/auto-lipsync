"""MIDI 解析：提取歌词事件 + 音符起止时间。

Vocaloid / 术力口编辑器导出的标准 MIDI 中：
- 每个音符开头（同一 tick）有一个 lyrics Meta 事件（类型 0x05），内容是该音符的歌词；
- 音符的起止时间结合 tempo map（set_tempo 事件）可换算成精确秒数。

特殊歌词记号（Vocaloid 惯例）：
- "-"        ：延音记号，表示上一个字的元音延续，本音符不产生新口型；
- "br"/"cl"  ：换气 / 静音，口型闭合；
- "？"/空     ：无发音，跳过。
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path

import mido

# 换气记号（Vocaloid 的 br0~br5、以及静音记号 cl）
BREATH_TOKENS = {"br", "cl"}


@dataclass
class Syllable:
    """一个音符对应的歌词片段。

    Attributes:
        text: 歌词文本（已解码、去空白）；延音/换气时可能为空
        kind: normal（正常歌词）/ breath（换气）/ continuation（延音）
        start: 开始时间（秒）
        end: 结束时间（秒）
        note: MIDI 音高（0-127）
    """

    text: str
    kind: str
    start: float
    end: float
    note: int

    @property
    def duration(self) -> float:
        return self.end - self.start


def _decode_text(raw: str) -> str:
    """mido 对 Meta 文本的解码可能是 latin-1，这里尝试还原为正确编码。

    日文 MIDI 常见 Shift-JIS / CP932，中文常见 UTF-8 / GB18030。
    """
    try:
        data = raw.encode("latin-1")
    except (UnicodeEncodeError, AttributeError):
        return raw  # 已经是正确解码的 str
    for enc in ("utf-8", "cp932", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw


def read_midi_tempo(midi_path: str | Path) -> float | None:
    """读取 MIDI 的第一个 tempo 事件的 BPM（找不到返回 None）。"""
    mid = mido.MidiFile(str(midi_path))
    for track in mid.tracks:
        for msg in track:
            if msg.type == "set_tempo":
                return mido.tempo2bpm(msg.tempo)
    return None


def _make_tick_to_seconds(tempo_events: list[tuple[int, int]], ticks_per_beat: int):
    """根据 tempo 事件列表构造 tick -> 秒 的换算函数。

    旧实现每个音符都从头遍历全部 tempo 事件，总复杂度 O(音符 × tempo)，
    长曲（tempo 自动化多的导出）会卡数秒。
    现改为预计算断点累计秒数 + 二分定位：O(T + N log T)。

    注意：本实现刻意复刻旧语义——tempo 事件作用于它"之前"的区间
    （第 i 段 [ticks[i-1], ticks[i]) 使用 tempos[i]），与旧代码逐位一致；
    事件之前的 tick 使用默认 500000（120 BPM）。
    """
    if not tempo_events:
        def convert(tick: int) -> float:
            return tick * 500_000 / 1_000_000 / ticks_per_beat
        return convert

    # 同 tick 的重复事件不能去重：旧实现里，"结束于该 tick 的区间"用第一个重复事件
    # 的 tempo，"该 tick 之后"用最后一个——保留零长度段才能逐位一致
    events = sorted(tempo_events)

    ticks = [t for t, _ in events]
    tempos = [tp for _, tp in events]
    # cum[i] = ticks[i] 处的累计秒数。
    # 旧语义：0 → ticks[0] 这段也用第一个事件的 tempo；第一个事件之前的 tick
    # 用默认 500000。第 i 段 (ticks[i-1], ticks[i]) 使用 tempos[i]。
    cum = [ticks[0] * tempos[0] / 1_000_000 / ticks_per_beat]
    for i in range(1, len(events)):
        cum.append(cum[-1] + (ticks[i] - ticks[i - 1]) * tempos[i]
                   / 1_000_000 / ticks_per_beat)

    def convert(tick: int) -> float:
        i = bisect_right(ticks, tick) - 1
        if i < 0:  # 第一个 tempo 事件之前：旧实现走默认 120 BPM
            return tick * 500_000 / 1_000_000 / ticks_per_beat
        return cum[i] + (tick - ticks[i]) * tempos[i] / 1_000_000 / ticks_per_beat

    return convert


def parse_midi(midi_path: str | Path) -> list[Syllable]:
    """解析 MIDI，返回按时间排序的 Syllable 列表。"""
    mid = mido.MidiFile(str(midi_path))
    ticks_per_beat = mid.ticks_per_beat

    tempo_events: list[tuple[int, int]] = []
    # (track_idx, tick, 原始文本)
    lyric_events: list[tuple[int, int, str]] = []
    # (track_idx, channel, start_tick, end_tick, note, velocity)
    note_events: list[tuple[int, int, int, int, int, int]] = []

    for ti, track in enumerate(mid.tracks):
        now = 0
        active: dict[tuple[int, int], tuple[int, int]] = {}
        for msg in track:
            now += msg.time
            if msg.type == "set_tempo":
                tempo_events.append((now, msg.tempo))
            elif msg.type == "lyrics":
                lyric_events.append((ti, now, msg.text))
            elif msg.type == "note_on" and msg.velocity > 0:
                active[(msg.channel, msg.note)] = (now, msg.velocity)
            elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
                key = (msg.channel, msg.note)
                if key in active:
                    start_tick, vel = active.pop(key)
                    note_events.append((ti, msg.channel, start_tick, now, msg.note, vel))
        # 没有 note_off 的音符在音轨结束时收口
        for (ch, note), (start_tick, vel) in active.items():
            note_events.append((ti, ch, start_tick, now, note, vel))

    tick_to_sec = _make_tick_to_seconds(tempo_events, ticks_per_beat)

    # ---- 歌词与音符配对 ----
    # 主规则：同 track、同 tick 的歌词属于该音符（Vocaloid 标准导出）
    lyrics_lookup: dict[tuple[int, int], list[str]] = {}
    for ti, tick, raw in lyric_events:
        text = _decode_text(raw).strip()
        lyrics_lookup.setdefault((ti, tick), []).append(text)

    note_events.sort(key=lambda x: (x[2], x[0]))

    syllables: list[Syllable] = []
    used_lyrics: set[int] = set()
    for idx, (ti, ch, st, en, note, vel) in enumerate(note_events):
        bucket = lyrics_lookup.get((ti, st))
        text = ""
        if bucket:
            text = bucket.pop(0)
            used_lyrics.add(idx)
        start = tick_to_sec(st)
        end = tick_to_sec(en)
        if end <= start:
            end = start + 0.1
        syllables.append(Syllable(text=text, kind="normal", start=start, end=end, note=note))

    # 兜底：没配对上的歌词，按时间顺序补给没有歌词的音符
    leftover: list[str] = []
    for bucket in lyrics_lookup.values():
        leftover.extend(bucket)
    if leftover:
        no_text = [s for s in syllables if not s.text]
        for sy, text in zip(no_text, leftover):
            sy.text = text

    # ---- 处理特殊记号 ----
    cleaned: list[Syllable] = []
    for sy in syllables:
        token = sy.text.strip()
        low = token.lower()
        if token in ("-", "－", "–"):
            sy.kind = "continuation"
            sy.text = ""
            cleaned.append(sy)
        elif low in BREATH_TOKENS or low.startswith("br") and low[2:].isdigit():
            sy.kind = "breath"
            sy.text = ""
            cleaned.append(sy)
        elif token in ("", "？", "?"):
            # 无发音的音符：按换气处理（闭口）
            sy.kind = "breath"
            sy.text = ""
            cleaned.append(sy)
        else:
            sy.text = token
            cleaned.append(sy)

    cleaned.sort(key=lambda s: s.start)

    # 延音记号：把上一个正常音节的结束时间延伸到本音符结束，
    # 中间不产生新口型（本音符从列表中移除）。
    merged: list[Syllable] = []
    for sy in cleaned:
        if sy.kind == "continuation" and merged:
            prev = merged[-1]
            prev.end = sy.end
            continue
        merged.append(sy)

    return merged


def replace_lyrics(syllables: list[Syllable], lyric_units: list[str]) -> list[Syllable]:
    """用外部歌词文件覆盖 MIDI 里的歌词文本（时间仍用 MIDI 音符时间）。

    用于 MIDI 里没带歌词、只有音符的情况。歌词单位与音符按顺序一一对应；
    换气/延音记号仍按文本规则识别。
    """
    # 只给非 breath 的音符分配歌词；continuation 已在 parse 阶段合并
    target_positions = [i for i, s in enumerate(syllables) if s.kind != "breath"]
    if len(lyric_units) != len(target_positions):
        raise ValueError(
            f"歌词单位数量（{len(lyric_units)}）与 MIDI 中需要发音的音符数量"
            f"（{len(target_positions)}）不一致，请检查歌词切分或增删音符。"
        )
    for pos, text in zip(target_positions, lyric_units):
        token = text.strip()
        low = token.lower()
        if token in ("-", "－"):
            syllables[pos].kind = "continuation"
            syllables[pos].text = ""
        elif low in BREATH_TOKENS or (low.startswith("br") and low[2:].isdigit()):
            syllables[pos].kind = "breath"
            syllables[pos].text = ""
        else:
            syllables[pos].kind = "normal"
            syllables[pos].text = token
    return syllables
