"""音频路径（可选插件）：用 WhisperX 从音频中识别歌词并得到逐字时间戳。

适用场景：没有 MIDI，只有 wav/mp3（+ 可选歌词文本）。
与 MIDI 路径相比，这是 ASR / 强制对齐，精度受模型影响，属于近似结果。

安装（需要 torch；建议 Python 3.10 ~ 3.12）::

    pip install whisperx

流程：
1. WhisperX 转写（可指定中/日/英）；
2. 强制对齐，中文/日文取字符级时间戳，英文取单词级时间戳；
3. 如果提供了歌词文本，按顺序把识别结果与歌词单位匹配（difflib 模糊匹配）；
   不提供则直接使用识别出的文字。
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from pathlib import Path

from .g2p import tokenize_lyrics
from .midi_parser import Syllable

_WHISPER_LANG_CODE = {"zh": "zh", "ja": "ja", "en": "en"}


def _norm(s: str) -> str:
    """归一化：去标点空白、转小写、片假名转平假名，便于匹配。"""
    s = unicodedata.normalize("NFKC", s).lower()
    out = []
    for ch in s:
        if "ァ" <= ch <= "ヶ":
            ch = chr(ord(ch) - 0x60)
        if ch.isalnum() or "぀" <= ch <= "ん":
            out.append(ch)
    return "".join(out)


def align_audio(
    audio_path: str | Path,
    lyric_text: str | None = None,
    language: str = "auto",
    model_size: str = "medium",
) -> list[Syllable]:
    """音频 → Syllable 列表（与 MIDI 解析输出同构）。"""
    try:
        import torch
        import whisperx
    except ImportError as exc:
        raise ImportError(
            "音频路径需要 WhisperX，请在支持 torch 的环境（建议 Python 3.10~3.12）中执行：\n"
            "    pip install whisperx\n"
            "MIDI 用户不需要该依赖。"
        ) from exc

    device = "cuda" if torch.cuda.is_available() else "cpu"
    compute_type = "float16" if device == "cuda" else "int8"
    lang_code = _WHISPER_LANG_CODE.get(language) if language != "auto" else None

    print(f"[音频对齐] 加载 WhisperX 模型 '{model_size}'（device={device}）...")
    asr_model = whisperx.load_model(
        model_size, device, compute_type=compute_type, language=lang_code
    )
    audio = whisperx.load_audio(str(audio_path))
    result = asr_model.transcribe(audio, batch_size=8)
    detected = result.get("language") or lang_code or "en"
    print(f"[音频对齐] 识别语言: {detected}，开始强制对齐...")

    align_model, meta = whisperx.load_align_model(language_code=detected, device=device)
    result = whisperx.align(
        result["segments"],
        align_model,
        meta,
        audio,
        device,
        return_char_alignments=detected in ("zh", "ja"),
    )

    # ---- 收集带时间戳的单位：中/日取字符，英文取单词 ----
    timed_units: list[tuple[str, float, float]] = []
    if detected in ("zh", "ja"):
        for seg in result["segments"]:
            for ch in seg.get("chars") or []:
                token = ch.get("char", "").strip()
                if token and ch.get("start") is not None:
                    timed_units.append((token, float(ch["start"]), float(ch["end"])))
    if not timed_units:  # 英文 / 字符级不可用时退回单词级
        for seg in result["segments"]:
            for w in seg.get("words") or []:
                token = w.get("word", "").strip()
                if token and w.get("start") is not None:
                    timed_units.append((token, float(w["start"]), float(w["end"])))

    if not timed_units:
        raise RuntimeError("音频对齐失败：未获得任何带时间戳的歌词单位。")

    # ---- 与提供的歌词匹配 ----
    if lyric_text and lyric_text.strip():
        units = tokenize_lyrics(lyric_text, {"zh": "zh", "ja": "ja", "en": "en"}.get(detected, "auto"))
        timed_units = _match_units(units, timed_units)

    # ---- 构造 Syllable（end 缺省时延伸到下一单位开始） ----
    syllables: list[Syllable] = []
    for i, (text, start, end) in enumerate(timed_units):
        if i + 1 < len(timed_units):
            end = max(end, timed_units[i + 1][1])
        syllables.append(
            Syllable(text=text, kind="normal", start=start, end=max(end, start + 0.05), note=0)
        )

    # ---- 导出校对字幕（UTF-8 BOM，可直接回选复用，下次跳过 ASR） ----
    try:
        from .srt_parser import export_srt

        audio_path = Path(audio_path)
        out = audio_path.with_name(audio_path.stem + ".对齐.srt")
        export_srt(syllables, out)
        print(f"已导出校对字幕：{out.name}（下次直接选它即可复用）")
    except Exception as exc:  # 导出失败不阻断主流程
        print(f"[音频对齐] 校对字幕导出失败（不影响渲染）：{exc}")

    return syllables


def _match_units(
    provided: list[str],
    recognized: list[tuple[str, float, float]],
) -> list[tuple[str, float, float]]:
    """按顺序把歌词单位匹配到识别时间戳上。

    策略：维护识别序列游标，对每个歌词单位在窗口内找归一化后最相似的识别项；
    找不到则用相邻时间插值（仍保留该字，时间为近似值）。
    """
    rec_norm = [_norm(t) for t, _, _ in recognized]
    out: list[tuple[str, float, float]] = []
    cursor = 0

    for unit in provided:
        target = _norm(unit)
        window = rec_norm[cursor : cursor + 12]
        best_local = -1
        best_ratio = 0.0
        for j, cand in enumerate(window):
            ratio = difflib.SequenceMatcher(None, target, cand).ratio()
            contained = target and (target in cand or cand in target)
            score = max(ratio, 0.85 if contained else 0.0)
            if score > best_ratio:
                best_ratio, best_local = score, j

        if best_local >= 0 and best_ratio >= 0.55:
            idx = cursor + best_local
            text, st, en = recognized[idx]
            out.append((unit, st, en))
            cursor = idx + 1
        else:
            # 没找到：用游标位置前后的时间插值
            if cursor < len(recognized):
                st = recognized[cursor][1]
                en = recognized[cursor][2]
            elif out:
                st = out[-1][2]
                en = st + 0.1
            else:
                st, en = 0.0, 0.1
            out.append((unit, st, max(en, st + 0.08)))

    out.sort(key=lambda x: x[1])
    return out
