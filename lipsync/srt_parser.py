r"""字幕文件解析：SRT 与基础 WebVTT → Syllable 列表（零第三方依赖）。

支持：
- SRT：序号行 + "HH:MM:SS,mmm --> HH:MM:SS,mmm" + 文本行；
- WebVTT：WEBVTT 头、NOTE 块、cue 标识行、"MM:SS.mmm" 或 "HH:MM:SS.mmm" 点号毫秒；
- 文本清理：HTML 标签、\N 换行符、空白；
- 编码自动探测：UTF-8-sig / GB18030；
- 字级、词级、整句级条目都原样输出（整句由 timeline.py 的间隙逻辑处理）。

输出与 midi_parser.parse_midi 完全同构。
"""

from __future__ import annotations

import re
from pathlib import Path

from .midi_parser import Syllable

# "00:00:12,300 --> 00:00:14,800" 或 VTT 点号毫秒（小时可选），尾部允许 cue 设置
_TS = r"(\d{1,2}:)?\d{1,2}:\d{2}[,.]\d{1,3}"
_TIMELINE_RE = re.compile(rf"^\s*({_TS})\s*-->\s*({_TS})(?:\s+.*)?$")
_TAG_RE = re.compile(r"<[^>]+>")


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_ts(ts: str) -> float:
    """"1:02:03,400" / "02:03.400" / "02:03.4" → 秒。"""
    parts = ts.replace(",", ".").split(":")
    sec = float(parts[-1])
    minutes = int(parts[-2])
    hours = int(parts[0]) if len(parts) == 3 else 0
    return hours * 3600.0 + minutes * 60.0 + sec


def _clean_text(lines: list[str]) -> str:
    text = " ".join(lines)
    text = text.replace("\\N", " ").replace("\\n", " ")
    text = _TAG_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_subtitles(path: str | Path) -> list[Syllable]:
    """解析字幕 → Syllable 列表。支持 .srt / .vtt / .lrc。"""
    if Path(path).suffix.lower() == ".lrc":
        return parse_lrc(path)
    return _parse_srt_vtt(path)


def parse_lrc(path: str | Path) -> list[Syllable]:
    """解析 LRC 歌词 → Syllable 列表。

    - 时间戳 [mm:ss.cc] / [mm:ss:cc]（点或冒号分隔厘秒），一行可多个时间戳；
    - 跳过 JSON 元信息行（QQ音乐/网易云混排的 {"t":...} 行）和 [ti:]/[ar:] 等标签行；
    - 清除增强 LRC 的行内 <mm:ss.xx> 标签；空文本行（间奏标记）转为换气；
    - 每条目的结束时间 = 下一条的开始时间；最后一条向后延伸 3 秒。
    """
    text = _decode(Path(path).read_bytes())
    tag_re = re.compile(r"\[(\d{1,2}):(\d{2})[.:](\d{1,3})\]")
    meta_re = re.compile(r"^\s*\[[a-zA-Z#]+:")
    inline_re = re.compile(r"<\d{1,2}:\d{2}[.:]\d{1,3}>")

    entries: list[tuple[float, str]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip("\ufeff").strip()
        if not line or line.startswith("{") or meta_re.match(line):
            continue
        tags = tag_re.findall(line)
        if not tags:
            continue
        txt = tag_re.sub("", line)
        txt = inline_re.sub("", txt).strip()
        for mm, ss, cc in tags:
            frac = float(f"0.{cc}")
            t = int(mm) * 60.0 + int(ss) + frac
            entries.append((t, txt))

    entries.sort(key=lambda x: x[0])
    out: list[Syllable] = []
    for i, (start, txt) in enumerate(entries):
        end = entries[i + 1][0] if i + 1 < len(entries) else start + 3.0
        if end <= start:
            end = start + 0.5
        if txt:
            out.append(Syllable(text=txt, kind="normal", start=start, end=end, note=0))
        else:
            out.append(Syllable(text="", kind="breath", start=start, end=end, note=0))
    return out


def _parse_srt_vtt(path: str | Path) -> list[Syllable]:
    """解析 .srt / .vtt 字幕 → Syllable 列表。"""
    text = _decode(Path(path).read_bytes())
    out: list[Syllable] = []
    cue_start = cue_end = None
    cue_lines: list[str] = []
    in_note = False

    def emit():
        nonlocal cue_start, cue_end, cue_lines
        if cue_start is not None:
            txt = _clean_text(cue_lines)
            if txt and cue_end > cue_start:
                out.append(Syllable(text=txt, kind="normal",
                                    start=cue_start, end=cue_end, note=0))
        cue_start = cue_end = None
        cue_lines = []

    for raw_line in text.splitlines():
        line = raw_line.strip("\ufeff").rstrip()
        if line.startswith("WEBVTT"):
            continue
        if line.startswith("NOTE"):
            in_note = True
            continue
        if in_note:
            if line.strip():
                continue
            in_note = False
            continue
        if not line.strip():
            emit()
            continue
        m = _TIMELINE_RE.match(line)
        if m:
            emit()
            cue_start = _parse_ts(m.group(1))
            cue_end = _parse_ts(m.group(3))  # group(2)/(4) 是内层"可选小时"组
            continue
        if cue_start is None:
            continue  # 序号行 / cue 标识行
        cue_lines.append(line)
    emit()
    return out


def export_srt(syllables: list[Syllable], path: str | Path) -> Path:
    """把 Syllable 列表导出为带 UTF-8 BOM 的 .srt（校对用，可直接回选复用）。"""

    def fmt(t: float) -> str:
        ms = round(t * 1000)
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    lines = []
    for i, sy in enumerate(syllables, 1):
        lines.append(str(i))
        lines.append(f"{fmt(sy.start)} --> {fmt(sy.end)}")
        lines.append(sy.text if sy.text else "（换气）" if sy.kind == "breath" else sy.text)
        lines.append("")
    Path(path).write_text("\n".join(lines), encoding="utf-8-sig")
    return Path(path)
