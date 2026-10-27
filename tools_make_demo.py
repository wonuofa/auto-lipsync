"""生成演示素材：人物立绘、6 个口型 PNG、闭眼素材，
以及中 / 日 / 英三个演示 MIDI 和日文演示音频（wav）。

运行::

    .venv\\Scripts\\python.exe tools_make_demo.py

生成后目录::

    demo/
      assets/character.png
      assets/eyes_closed.png
      assets/mouth/{a,i,u,e,o,closed}.png
      demo_jp.mid / demo_jp.wav
      demo_zh.mid / demo_en.mid
      config.demo.json
"""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

from PIL import Image, ImageDraw
import mido

ROOT = Path(__file__).resolve().parent
DEMO = ROOT / "demo"
ASSETS = DEMO / "assets"
MOUTH_DIR = ASSETS / "mouth"


# ============================================================================
# 1. 人物立绘（不画嘴巴，嘴巴由口型素材叠加）
# ============================================================================

SKIN = (255, 224, 196, 255)
SKIN_SHADOW = (240, 200, 170, 255)
HAIR = (70, 80, 130, 255)
SHIRT = (90, 120, 180, 255)
WHITE = (255, 255, 255, 255)
DARK = (60, 50, 50, 255)


def make_character() -> None:
    size = 720
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 身体（衬衫）
    d.rounded_rectangle([180, 520, 540, 760], radius=80, fill=SHIRT)
    d.polygon([(300, 520), (420, 520), (390, 600), (330, 600)], fill=(240, 240, 240, 255))

    # 脖子
    d.rectangle([320, 440, 400, 540], fill=SKIN_SHADOW)

    # 头
    d.ellipse([170, 80, 550, 500], fill=SKIN)

    # 头发：后发 + 刘海
    d.pieslice([150, 40, 570, 420], start=180, end=360, fill=HAIR)
    d.rectangle([150, 200, 570, 260], fill=HAIR)
    d.polygon([(170, 240), (250, 250), (235, 150), (190, 130)], fill=HAIR)
    d.polygon([(550, 240), (470, 250), (485, 150), (530, 130)], fill=HAIR)
    d.polygon([(250, 250), (330, 255), (310, 140), (270, 130)], fill=HAIR)
    d.polygon([(470, 250), (390, 255), (410, 140), (450, 130)], fill=HAIR)
    d.polygon([(330, 255), (390, 255), (375, 170), (345, 170)], fill=HAIR)

    # 耳朵
    d.ellipse([150, 280, 195, 360], fill=SKIN)
    d.ellipse([525, 280, 570, 360], fill=SKIN)

    # 眼睛
    for cx in (290, 430):
        d.ellipse([cx - 42, 260, cx + 42, 320], fill=WHITE, outline=DARK, width=3)
        d.ellipse([cx - 18, 272, cx + 18, 312], fill=(70, 110, 190, 255))
        d.ellipse([cx - 9, 278, cx + 9, 306], fill=(30, 40, 80, 255))
        d.ellipse([cx - 22, 266, cx - 8, 280], fill=WHITE)
    # 眉毛
    d.arc([248, 220, 332, 268], start=200, end=340, fill=DARK, width=6)
    d.arc([388, 220, 472, 268], start=200, end=340, fill=DARK, width=6)

    # 腮红
    d.ellipse([210, 360, 275, 395], fill=(255, 170, 170, 90))
    d.ellipse([445, 360, 510, 395], fill=(255, 170, 170, 90))

    # 注意：嘴巴区域（y≈380~440）故意留空，由口型素材叠加

    img.save(ASSETS / "character.png")


def make_eyes_closed() -> None:
    """闭眼素材：与立绘同尺寸，只画两条闭眼弧线。"""
    size = 720
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for cx in (290, 430):
        d.arc([cx - 42, 268, cx + 42, 330], start=20, end=160, fill=DARK, width=6)
    img.save(ASSETS / "eyes_closed.png")


# ============================================================================
# 2. 六个口型素材
# ============================================================================

MOUTH_DARK = (80, 30, 35, 255)
TEETH = (245, 240, 230, 255)
TONGUE = (220, 120, 120, 255)


def _canvas():
    img = Image.new("RGBA", (200, 170), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img)


def make_mouths() -> None:
    MOUTH_DIR.mkdir(parents=True, exist_ok=True)

    # closed：一条微微弯曲的线
    img, d = _canvas()
    d.arc([55, 60, 145, 110], start=20, end=160, fill=MOUTH_DARK, width=6)
    img.save(MOUTH_DIR / "closed.png")

    # A：大张竖直椭圆
    img, d = _canvas()
    d.ellipse([50, 15, 150, 155], fill=MOUTH_DARK)
    d.ellipse([65, 95, 135, 150], fill=TONGUE)
    img.save(MOUTH_DIR / "a.png")

    # I：横向扁宽，露上下齿
    img, d = _canvas()
    d.ellipse([25, 55, 175, 110], fill=MOUTH_DARK)
    d.rectangle([35, 60, 165, 80], fill=TEETH)
    d.line([35, 80, 165, 80], fill=MOUTH_DARK, width=3)
    img.save(MOUTH_DIR / "i.png")

    # U：小而圆、向前噘
    img, d = _canvas()
    d.ellipse([70, 45, 130, 120], fill=MOUTH_DARK)
    d.ellipse([82, 60, 118, 105], fill=(60, 20, 25, 255))
    img.save(MOUTH_DIR / "u.png")

    # E：中等张开，露上齿
    img, d = _canvas()
    d.ellipse([45, 40, 155, 120], fill=MOUTH_DARK)
    d.rectangle([55, 48, 145, 72], fill=TEETH)
    d.ellipse([70, 85, 130, 120], fill=TONGUE)
    img.save(MOUTH_DIR / "e.png")

    # O：纵向圆洞
    img, d = _canvas()
    d.ellipse([55, 25, 145, 140], fill=MOUTH_DARK)
    d.ellipse([72, 45, 128, 120], fill=(55, 18, 22, 255))
    img.save(MOUTH_DIR / "o.png")


# ============================================================================
# 3. 演示 MIDI
# ============================================================================

TPB = 480
TEMPO = 600_000  # 100 BPM，一拍 0.6 秒


def build_midi(parts: list[tuple[str, int, int]], path: Path) -> None:
    """parts: (歌词, MIDI音高, 拍数)。歌词 'br' = 换气。"""
    mid = mido.MidiFile(ticks_per_beat=TPB, charset="utf-8")
    track = mido.MidiTrack()
    mid.tracks.append(track)
    track.append(mido.MetaMessage("set_tempo", tempo=TEMPO, time=0))
    track.append(mido.Message("program_change", program=0, time=0))

    for lyric, note, beats in parts:
        dur = TPB * beats
        track.append(mido.MetaMessage("lyrics", text=lyric, time=0))
        track.append(mido.Message("note_on", note=note, velocity=80, time=0))
        track.append(mido.Message("note_off", note=note, velocity=0, time=dur))

    mid.save(str(path))


def note_freq(note: int) -> float:
    return 440.0 * 2 ** ((note - 69) / 12)


# ============================================================================
# 4. 演示音频（简单正弦旋律，wav）
# ============================================================================


def build_wav(parts: list[tuple[str, int, int]], path: Path) -> None:
    sr = 44_100
    beat_sec = TEMPO / 1_000_000  # 一拍秒数
    total_beats = sum(b for _, _, b in parts)
    total_samples = int(total_beats * beat_sec * sr)

    out = [0.0] * total_samples
    cursor = 0
    for lyric, note, beats in parts:
        n = int(beats * beat_sec * sr)
        if lyric.lower() != "br":
            f = note_freq(note)
            for i in range(n):
                t = i / sr
                env = min(1.0, i / (0.02 * sr)) * min(1.0, (n - i) / (0.05 * sr))
                out[cursor + i] = 0.35 * env * (
                    math.sin(2 * math.pi * f * t)
                    + 0.3 * math.sin(2 * math.pi * f * 2 * t)
                )
        cursor += n

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = b"".join(
            struct.pack("<h", max(-32767, min(32767, int(s * 32767)))) for s in out
        )
        wf.writeframes(frames)


# ============================================================================
# 5. 演示配置
# ============================================================================

CONFIG = """{
  "language": "auto",
  "fps": 30,
  "canvas": {
    "width": 1280,
    "height": 720,
    "background": [30, 32, 44, 255]
  },
  "character": {
    "path": "assets/character.png",
    "x": 640,
    "y": 380,
    "scale": 1.0,
    "breath": {"enabled": true, "scale": 0.006, "period": 3.2}
  },
  "mouth": {
    "anchor_x": 640,
    "anchor_y": 425,
    "scale": 1.0,
    "shapes": {
      "A": "assets/mouth/a.png",
      "I": "assets/mouth/i.png",
      "U": "assets/mouth/u.png",
      "E": "assets/mouth/e.png",
      "O": "assets/mouth/o.png",
      "closed": "assets/mouth/closed.png"
    },
    "aliases": {},
    "offsets": {}
  },
  "eyes": {
    "closed_path": "assets/eyes_closed.png",
    "anchor_x": 640,
    "anchor_y": 380,
    "scale": 1.0
  },
  "timing": {
    "consonant_lead": 0.07,
    "glide_lead": 0.09,
    "coda_closure": 0.10,
    "gap_threshold": 0.06,
    "min_segment": 0.025,
    "default_shape": "closed",
    "tail_seconds": 0.3
  }
}
"""


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    MOUTH_DIR.mkdir(parents=True, exist_ok=True)

    make_character()
    make_eyes_closed()
    make_mouths()

    # 日文演示：あいうえお（长音）+ 换气 + かきくけこ + ん
    jp_parts = [
        ("あ", 60, 1), ("い", 62, 1), ("う", 64, 1), ("え", 65, 1),
        ("お", 67, 2), ("br", 55, 1),
        ("か", 69, 1), ("き", 67, 1), ("く", 64, 1), ("け", 62, 1), ("こ", 60, 1),
        ("ん", 60, 1),
    ]
    build_midi(jp_parts, DEMO / "demo_jp.mid")
    build_wav(jp_parts, DEMO / "demo_jp.wav")

    # 中文演示：你好世界
    zh_parts = [("你", 60, 1), ("好", 64, 1), ("世", 67, 1), ("界", 62, 2)]
    build_midi(zh_parts, DEMO / "demo_zh.mid")

    # 英文演示：hello（一个音符内含两个元音拍） world
    en_parts = [("hello", 60, 2), ("world", 67, 2)]
    build_midi(en_parts, DEMO / "demo_en.mid")

    (DEMO / "config.demo.json").write_text(CONFIG, encoding="utf-8")
    print("演示素材已生成到:", DEMO)


if __name__ == "__main__":
    main()
