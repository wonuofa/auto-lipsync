"""UST / USTX（UTAU / OpenUtau 工程文件）解析。

输出与 midi_parser.parse_midi 相同的 Syllable 列表，下游完全复用。

- .ust：纯文本 ini 结构，[#xxxx] 一节一个音符；编码多为 Shift-JIS，兼容 UTF-8/GBK；
- .ustx：OpenUtau 的 JSON 工程文件，支持变速（tempos 列表）；
- 语义对齐 MIDI 路径：R=休止（只推进时间）、-/+=延音（延长上一音节）、br=换气；
- UST 里的罗马音歌词（a/ka/kyo）自动转平假名，避免被误判成中文拼音/英文。
"""

from __future__ import annotations

import json
from bisect import bisect_right
from pathlib import Path

from .midi_parser import Syllable

# ============================================================================
# 罗马音 → 平假名（UTAU 常见写法；识别不了的原样返回）
# ============================================================================

_ROMAJI = {
    # 三字母拗音/特殊
    "kya": "きゃ", "kyu": "きゅ", "kyo": "きょ",
    "gya": "ぎゃ", "gyu": "ぎゅ", "gyo": "ぎょ",
    "sha": "しゃ", "shu": "しゅ", "sho": "しょ", "she": "しぇ", "shi": "し",
    "ja": "じゃ", "ju": "じゅ", "jo": "じょ", "je": "じぇ", "ji": "じ",
    "cha": "ちゃ", "chu": "ちゅ", "cho": "ちょ", "che": "ちぇ", "chi": "ち",
    "nya": "にゃ", "nyu": "にゅ", "nyo": "にょ",
    "hya": "ひゃ", "hyu": "ひゅ", "hyo": "ひょ",
    "bya": "びゃ", "byu": "びゅ", "byo": "びょ",
    "pya": "ぴゃ", "pyu": "ぴゅ", "pyo": "ぴょ",
    "mya": "みゃ", "myu": "みゅ", "myo": "みょ",
    "rya": "りゃ", "ryu": "りゅ", "ryo": "りょ",
    "tsu": "つ", "tsa": "つぁ", "tsi": "つぃ", "tse": "つぇ", "tso": "つぉ",
    "fa": "ふぁ", "fi": "ふぃ", "fe": "ふぇ", "fo": "ふぉ",
    "va": "ゔぁ", "vi": "ゔぃ", "vu": "ゔ", "ve": "ゔぇ", "vo": "ゔぉ",
    "ltu": "っ", "xtu": "っ",
    # 两字母
    "ka": "か", "ki": "き", "ku": "く", "ke": "け", "ko": "こ",
    "ga": "が", "gi": "ぎ", "gu": "ぐ", "ge": "げ", "go": "ご",
    "sa": "さ", "su": "す", "se": "せ", "so": "そ",
    "za": "ざ", "zu": "ず", "ze": "ぜ", "zo": "ぞ",
    "ta": "た", "te": "て", "to": "と",
    "da": "だ", "de": "で", "do": "ど",
    "na": "な", "ni": "に", "nu": "ぬ", "ne": "ね", "no": "の",
    "ha": "は", "hi": "ひ", "fu": "ふ", "he": "へ", "ho": "ほ",
    "ba": "ば", "bi": "び", "bu": "ぶ", "be": "べ", "bo": "ぼ",
    "pa": "ぱ", "pi": "ぴ", "pu": "ぷ", "pe": "ぺ", "po": "ぽ",
    "ma": "ま", "mi": "み", "mu": "む", "me": "め", "mo": "も",
    "ya": "や", "yu": "ゆ", "yo": "よ",
    "ra": "ら", "ri": "り", "ru": "る", "re": "れ", "ro": "ろ",
    "wa": "わ", "wo": "を",
    "si": "し", "zi": "じ", "ti": "ち", "di": "ぢ", "tu": "つ", "du": "づ",
    "hu": "ふ", "wi": "うぃ", "we": "うぇ", "ye": "いぇ",
    # 单字母
    "a": "あ", "i": "い", "u": "う", "e": "え", "o": "お", "n": "ん",
}

_ROMAJI_KEYS = sorted(_ROMAJI, key=len, reverse=True)


def _norm_lyric(token: str) -> str:
    """UST 歌词归一化。

    - 已是 CJK/假名：原样；
    - 纯拉丁字母：能切成合法拼音音节的视为**中文拼音罗马音**（保留原文，
      下游中文路径解析，口型与假名等价）；转不成拼音的才按日文罗马音转假名。
    """
    from .g2p import looks_like_pinyin

    if any(not ch.isascii() for ch in token):
        return token
    if looks_like_pinyin(token):
        return token
    return romaji_to_kana(token)


def romaji_to_kana(text: str) -> str:
    """整段罗马音 → 平假名。含非 ASCII 字符或无法完整转换时原样返回。"""
    t = text.strip()
    if not t or not t.isascii() or not t.isalpha():
        return text
    t = t.lower()
    out: list[str] = []
    i = 0
    while i < len(t):
        # 促音：重复辅音 → っ
        if i + 1 < len(t) and t[i] == t[i + 1] and t[i] != "n" and t[i] in "bcdfg hjkmprstvwyz".replace(" ", ""):
            out.append("っ")
            i += 1
            continue
        matched = False
        for key in _ROMAJI_KEYS:
            if t.startswith(key, i):
                out.append(_ROMAJI[key])
                i += len(key)
                matched = True
                break
        if not matched:
            return text  # 无法完整转换就放弃（可能是英文歌词）
    return "".join(out)


# ============================================================================
# .ust（UTAU 经典文本格式）
# ============================================================================

def _decode_ust(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp932", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_ust(path: str | Path) -> list[Syllable]:
    text = _decode_ust(Path(path).read_bytes())

    tempo = 120.0
    notes: list[dict] = []
    cur: dict | None = None
    in_setting = False

    for line in text.splitlines():
        line = line.strip("\ufeff").strip()
        if not line:
            continue
        if line.startswith("[#") and line.endswith("]"):
            if cur is not None:
                notes.append(cur)
                cur = None
            name = line[2:-1].upper()
            in_setting = (name == "SETTING")
            if name in ("SETTING", "PREV", "NEXT", "TRACKEND"):
                continue
            cur = {"Length": None, "Lyric": ""}
            continue
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        if in_setting:
            if key == "Tempo":
                try:
                    tempo = float(val)
                except ValueError:
                    pass
        elif cur is not None and key in ("Length", "Lyric"):
            cur[key] = val
    if cur is not None:
        notes.append(cur)

    tick_sec = 60.0 / tempo / 480.0  # UTAU 固定 480 tick = 1 拍
    return _notes_to_syllables(
        [(n.get("Lyric") or "", int(float(n.get("Length") or 0))) for n in notes],
        tick_sec)


def _notes_to_syllables(notes: list[tuple[str, int]], tick_sec: float) -> list[Syllable]:
    """(歌词, 时长tick) 序列 → Syllable 列表。语义与 MIDI 路径对齐。"""
    out: list[Syllable] = []
    t = 0.0
    for lyric, ln in notes:
        dur = ln * tick_sec
        token = lyric.strip()
        low = token.lower()
        if ln <= 0 or low == "r" or token == "":
            t += dur
            continue
        if low in ("br", "breath", "cl") or (low.startswith("br") and low[2:].isdigit()):
            out.append(Syllable(text="", kind="breath", start=t, end=t + dur, note=0))
        elif token in ("-", "－", "–", "+"):
            if out:
                out[-1].end = t + dur   # 延音：延长上一音节
            # 列表为空时的延音：按换气处理，避免丢时间
            else:
                out.append(Syllable(text="", kind="breath", start=t, end=t + dur, note=0))
        else:
            out.append(Syllable(text=_norm_lyric(token), kind="normal",
                                start=t, end=t + dur, note=0))
        t += dur
    return out


# ============================================================================
# .ustx（OpenUtau JSON 工程）
# ============================================================================

def parse_ustx(path: str | Path) -> list[Syllable]:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))

    tempos = data.get("tempos") or [{"position": 0, "bpm": 120.0}]
    events = sorted((int(t.get("position", 0)), float(t.get("bpm", 120.0)))
                    for t in tempos)
    if events[0][0] > 0:
        events.insert(0, (0, events[0][1]))

    ticks = [p for p, _ in events]
    bpms = [b for _, b in events]
    cum = [0.0]
    for i in range(1, len(events)):
        cum.append(cum[-1] + (ticks[i] - ticks[i - 1]) * (60.0 / bpms[i - 1]) / 480.0)

    def conv(tick: int) -> float:
        i = bisect_right(ticks, tick) - 1
        if i < 0:
            return tick * (60.0 / bpms[0]) / 480.0
        return cum[i] + (tick - ticks[i]) * (60.0 / bpms[i]) / 480.0

    out: list[Syllable] = []
    notes = []
    for part in data.get("voiceParts") or []:
        for n in part.get("notes") or []:
            notes.append(n)
    notes.sort(key=lambda n: int(n.get("position", 0)))

    for n in notes:
        start = conv(int(n.get("position", 0)))
        end = conv(int(n.get("position", 0)) + int(n.get("duration", 0)))
        lyric = str(n.get("lyric") or "").strip()
        low = lyric.lower()
        if end <= start:
            continue
        if low == "r" or lyric == "":
            continue  # ustx 里休止通常只是空隙；R 记法兼容
        if low in ("br", "breath"):
            out.append(Syllable(text="", kind="breath", start=start, end=end, note=0))
        elif lyric in ("-", "－", "–", "+"):
            if out:
                out[-1].end = end
            else:
                out.append(Syllable(text="", kind="breath", start=start, end=end, note=0))
        else:
            out.append(Syllable(text=_norm_lyric(lyric), kind="normal",
                                start=start, end=end, note=int(n.get("tone", 0))))
    return out


def read_sequence_tempo(path: str | Path) -> float | None:
    """读取乐谱文件的 BPM（MIDI tempo 事件 / UST Tempo / USTX tempos 首项）。"""
    ext = Path(path).suffix.lower()
    try:
        if ext == ".ust":
            for line in _decode_ust(Path(path).read_bytes()).splitlines():
                line = line.strip()
                if line.startswith("Tempo="):
                    return float(line.partition("=")[2])
            return None
        if ext == ".ustx":
            data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            tempos = data.get("tempos") or []
            return float(tempos[0].get("bpm")) if tempos else None
        from .midi_parser import read_midi_tempo
        return read_midi_tempo(path)
    except Exception:
        return None


def parse_sequence(path: str | Path) -> list[Syllable]:
    """按扩展名分发：.ust / .ustx → UTAU 解析；其余 → MIDI。"""
    ext = Path(path).suffix.lower()
    if ext == ".ust":
        return parse_ust(path)
    if ext == ".ustx":
        return parse_ustx(path)
    from .midi_parser import parse_midi
    return parse_midi(path)
