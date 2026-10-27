"""命令行入口。

示例::

    # 标准路径：MIDI（自带歌词）+ 伴奏/人声音频 + 配置
    python -m lipsync --config config.json --midi song.mid --audio song.wav -o out.mp4

    # MIDI 不带歌词，用歌词文件按顺序配对音符
    python -m lipsync --config config.json --midi song.mid --lyrics lyrics.txt -o out.mp4

    # 只有音频（需要额外安装 whisperx）
    python -m lipsync --config config.json --audio vocal.mp3 --lyrics lyrics.txt -o out.mp4

    # 输出 GIF / 透明 WebM / 帧序列
    python -m lipsync --config config.json --midi song.mid -o out.gif
    python -m lipsync --config config.json --midi song.mid -o out.webm
    python -m lipsync --config config.json --midi song.mid -o frames/
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import load_config
from .g2p import text_to_morae, tokenize_lyrics
from .midi_parser import parse_midi, replace_lyrics
from .renderer import get_media_duration, render
from .timeline import PhrasedSyllable, build_timeline


def _parse_size(text: str) -> tuple[int, int]:
    if not text or "x" not in text:
        raise argparse.ArgumentTypeError(f"尺寸格式应为 宽x高，例如 1920x1080，得到: {text}")
    w, h = text.lower().split("x", 1)
    return int(w), int(h)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="lipsync",
        description="自动对口型动画生成器：MIDI/音频 + 立绘 + 口型素材 → 对口型动画",
    )
    p.add_argument("--config", required=True, help="配置文件路径（JSON）")
    p.add_argument("--midi", help="MIDI 文件路径（推荐，时间最精确）")
    p.add_argument("--audio", help="音频文件路径（wav/mp3 等；与 --midi 二选一或同时提供）")
    p.add_argument("--lyrics", help="歌词/台词文本文件（MIDI 无歌词或音频路径时使用）")
    p.add_argument("-o", "--output", default="out.mp4", help="输出路径：.mp4/.webm/.gif/目录")
    p.add_argument("--language", choices=["auto", "zh", "ja", "en"], help="覆盖配置中的语言")
    p.add_argument("--fps", type=int, help="覆盖配置中的帧率")
    p.add_argument("--size", type=_parse_size, help="覆盖画布尺寸，如 1920x1080")
    p.add_argument("--dump-timeline", help="把生成的口型时间轴导出为 JSON（调试用）")
    p.add_argument("--gpu", action="store_true",
                   help="MP4 走 GPU 管线（需 pip install moderngl；失败自动回退 CPU）")
    return p


def run(args: argparse.Namespace) -> int:
    cfg, _base_dir = load_config(args.config)

    if args.language:
        cfg["language"] = args.language
    if args.fps:
        cfg["fps"] = args.fps
    if args.size:
        cfg["canvas"]["width"], cfg["canvas"]["height"] = args.size

    if not args.midi and not args.audio:
        print("错误：必须提供 --midi 或 --audio 中的至少一个。", file=sys.stderr)
        return 2

    # ---- 第一步：取得带时间的歌词音节 ----
    if args.midi:
        from .ust_parser import parse_sequence
        syllables = parse_sequence(args.midi)   # .mid/.ust/.ustx 自动识别
        if args.lyrics:
            text = Path(args.lyrics).read_text(encoding="utf-8-sig")
            units = tokenize_lyrics(text, cfg["language"])
            syllables = replace_lyrics(syllables, units)
        n_sung = sum(1 for s in syllables if s.kind != "breath")
        print(f"[MIDI] 共 {len(syllables)} 个音符，其中 {n_sung} 个需要发音。")
    else:
        from .audio_align import align_audio

        lyric_text = Path(args.lyrics).read_text(encoding="utf-8-sig") if args.lyrics else None
        syllables = align_audio(args.audio, lyric_text, cfg["language"])
        print(f"[音频] 对齐得到 {len(syllables)} 个歌词单位。")

    # ---- 第二步：逐音节 G2P ----
    phrased: list[PhrasedSyllable] = []
    for sy in syllables:
        if sy.kind == "breath":
            phrased.append(PhrasedSyllable(sy, []))
            continue
        morae = text_to_morae(sy.text, cfg["language"])
        phrased.append(PhrasedSyllable(sy, morae))

    # ---- 第三步：确定总时长并构建时间轴 ----
    tail = cfg["timing"]["tail_seconds"]
    if args.audio:
        duration = get_media_duration(args.audio) + tail
    else:
        duration = max(sy.end for sy in syllables) + tail

    timeline = build_timeline(phrased, duration, cfg)
    print(f"[时间轴] {len(timeline.intervals)} 个口型片段，总时长 {duration:.2f} 秒。")

    if args.dump_timeline:
        data = [
            {"start": round(a, 3), "end": round(b, 3), "shape": s}
            for a, b, s in timeline.intervals
        ]
        Path(args.dump_timeline).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"[调试] 时间轴已写入 {args.dump_timeline}")

    # ---- 第四步：渲染 ----
    render(cfg, timeline, args.output, duration, audio_path=args.audio,
           gpu=args.gpu)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return run(args)
    except (ValueError, FileNotFoundError, RuntimeError) as e:
        print(f"错误: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
