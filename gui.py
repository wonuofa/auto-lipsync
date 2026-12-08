"""图形界面版：文件放好 → 选进窗口（支持拖拽）→ 点"开始生成"。

支持两种素材组织方式（自动识别）：

【整图切换 swap】基础立绘自带闭嘴，每个口型是一张同尺寸完整立绘::

    我的项目/
    ├─ character.png        基础立绘（闭嘴）
    ├─ character_a.png      A / I / U / E / O 的完整立绘（character_i.png ...）
    ├─ song.mid
    ├─ song.wav             【可选】
    └─ eyes_closed.png      【可选】

也支持中文标签命名（自动识别，无需改名）：
    miku睁眼闭嘴.png / miku睁眼张嘴a.png / miku闭眼张嘴a.png（闭眼立绘用于眨眼）。

【贴嘴 overlay】无嘴立绘 + 嘴巴贴图（需要点一次嘴巴位置）::

    我的项目/
    ├─ character.png        人物立绘（不画嘴巴）
    ├─ mouth/               a.png i.png u.png e.png o.png closed.png
    └─ ...（其余同上）
"""

from __future__ import annotations

import copy
import contextlib
import io
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    _DND_AVAILABLE = True
except ImportError:  # 没有拖放库也能用按钮
    TkinterDnD = None
    _DND_AVAILABLE = False

from lipsync.audio_player import load_audio_pcm
from lipsync.config import DEFAULT_CONFIG
from lipsync.overrides import OverrideTable
from lipsync.g2p import text_to_morae
from lipsync.midi_parser import parse_midi
from lipsync.renderer import (
    Assets, _blink_windows, compose_frame, get_media_duration, render,
    subprocess_quiet_kwargs,
)
from lipsync.timeline import PhrasedSyllable, Timeline, build_timeline

SHAPE_FILES = ["a", "i", "u", "e", "o", "closed"]
SWAP_SHAPE_TAGS = ["a", "i", "u", "e", "o", "f", "th", "l"]
AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}

# 红温模块总开关：False = 界面不显示、渲染强制关闭（代码保留，改回 True 即可恢复）
ENABLE_HEAT_FEATURE = False

# 输出格式选项（下拉显示名 → (扩展名, MOV 编码器)）
FORMAT_OPTIONS = {
    "MP4 视频 (.mp4)": (".mp4", None),
    "透明 MOV·RLE 体积小推荐 (.mov)": (".mov", "qtrle"),
    "透明 MOV·ProRes 高质量大体积 (.mov)": (".mov", "prores"),
    "WebM (.webm，内置ffmpeg不支持其透明)": (".webm", None),
    "GIF 动图 (.gif)": (".gif", None),
}


# ============================================================================
# 文件识别工具
# ============================================================================


def detect_mouth_folder(folder: Path) -> dict[str, str]:
    """在文件夹里找口型，返回 {口型名: 路径}。

    支持变体：a.png 为主口型，a2.png / a3.png 为同元音的变体（自动轮换用）。
    """
    groups: dict[str, dict[int, str]] = {}
    try:
        files = list(folder.iterdir())
    except OSError:
        return {}
    for p in files:
        if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
            continue
        stem = p.stem.strip()
        # 中文闭嘴：闭嘴 / 闭口 / 闭
        if stem in ("闭嘴", "闭口", "闭"):
            groups.setdefault("closed", {}).setdefault(1, str(p))
            continue
        m = re.match(r"^(a|i|u|e|o|closed)(\d*)$", stem, re.IGNORECASE)
        if not m:
            continue
        base = m.group(1).lower()
        num = int(m.group(2)) if m.group(2) else 1
        groups.setdefault(base, {}).setdefault(num, str(p))

    found: dict[str, str] = {}
    for base, nums in groups.items():
        head = "closed" if base == "closed" else base.upper()
        for n in sorted(nums):
            found[head if n == 1 else f"{head}{n}"] = nums[n]
    return found


def detect_swap_variants(folder: Path, stem: str = "character") -> dict[str, str]:
    """整图切换模式：找 character_a.png / character_a2.png ... 完整立绘。

    character_a.png 是主口型，character_a2.png / a3.png 是该元音的变体。
    """
    found = {}
    try:
        files = list(folder.iterdir())
    except OSError:
        return found
    pat = re.compile(rf"^{re.escape(stem)}_([a-z]+)(\d*)$", re.IGNORECASE)
    for p in files:
        if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
            continue
        m = pat.match(p.stem)
        if not m:
            continue
        tag, num = m.group(1).lower(), m.group(2)
        if tag not in SWAP_SHAPE_TAGS:
            continue
        key = tag.upper() if num in ("", "1") else f"{tag.upper()}{num}"
        found.setdefault(key, str(p))
    return found


# ----------------------------------------------------------------------------
# 自定义中文命名解析：miku睁眼闭嘴.png / miku睁眼张嘴a.png / 重音teto睁眼张嘴.png
# ----------------------------------------------------------------------------

_EYE_TAG_RE = re.compile(r"(睁眼|闭眼)")
_MOUTH_CLOSED_RE = re.compile(r"闭嘴\s*(\d*)")
_MOUTH_OPEN_RE = re.compile(r"张嘴\s*(th|f|l|[aiueo])?(\d*)", re.IGNORECASE)
_OPEN_TAG_SHAPE = {
    "a": "A", "i": "I", "u": "U", "e": "E", "o": "O",
    "f": "F", "l": "L", "th": "TH",
}


def parse_image_tags(stem: str) -> tuple[str | None, str | None, str]:
    """从文件名提取（眼睛状态, 口型, 角色分组键）。

    眼睛：open（睁眼）/ closed（闭眼）/ None；
    口型：A/I/U/E/O/F/L/TH/closed / "OPEN"（裸张嘴，元音通用）/ None；
          带数字后缀表示同元音变体，如 "teto睁眼张嘴a2" → "A2"。
    """
    eye = None
    m = _EYE_TAG_RE.search(stem)
    if m:
        eye = "open" if m.group(1) == "睁眼" else "closed"

    mouth = None
    if _MOUTH_CLOSED_RE.search(stem):
        mouth = "closed"
    else:
        mo = _MOUTH_OPEN_RE.search(stem)
        if mo:
            tag = (mo.group(1) or "").lower()
            num = (mo.group(2) or "").strip()
            base = _OPEN_TAG_SHAPE.get(tag, "OPEN")
            if num and num != "1" and base != "OPEN":
                mouth = f"{base}{num}"   # 同元音变体：A2 / I2 ...
            else:
                mouth = base

    # 分组键：去掉眼/嘴标签后剩下的部分（如 "miku"、"重音teto"）
    key = _EYE_TAG_RE.sub("", stem)
    key = _MOUTH_CLOSED_RE.sub("", key)
    key = _MOUTH_OPEN_RE.sub("", key)
    return eye, mouth, key


def detect_flex_groups(folder) -> dict[str, dict]:
    """扫描文件夹，按角色分组键聚合立绘。

    返回 {分组键: {"character": 睁眼闭嘴路径,
                  "full_shapes": {口型: 睁眼立绘路径},
                  "closed_eye_shapes": {口型: 闭眼立绘路径}}}
    """
    folder = Path(folder)
    groups: dict[str, dict] = {}
    for p in sorted(folder.iterdir()):
        if not (p.is_file() and p.suffix.lower() in IMAGE_EXTS):
            continue
        eye, mouth, key = parse_image_tags(p.stem)
        if mouth is None:
            continue
        g = groups.setdefault(
            key, {"character": None, "full_shapes": {}, "closed_eye_shapes": {}})
        target = g["closed_eye_shapes"] if eye == "closed" else g["full_shapes"]
        if mouth == "OPEN":
            for s in ("A", "I", "U", "E", "O"):
                target[s] = str(p)
        else:
            target[mouth] = str(p)
        if eye != "closed" and mouth == "closed":
            g["character"] = str(p)

    # 没有睁眼闭嘴时，用闭眼闭嘴兜底
    for g in groups.values():
        if not g["character"]:
            g["character"] = g["closed_eye_shapes"].get("closed")
    return groups


def group_from_file(path) -> dict | None:
    """以用户选中的任意一张立绘为准，找到它所属的整组。"""
    path = Path(path)
    _, _, key = parse_image_tags(path.stem)
    if not key:
        return None
    return detect_flex_groups(path.parent).get(key)


def scan_project_folder(folder) -> dict:
    """扫描项目文件夹，自动识别全部素材。"""
    folder = Path(folder)
    spec = {
        "character": None, "mouth": None, "midi": None,
        "audio": None, "eyes": None, "subtitle": None, "blink": None,
        "mode": "overlay", "full_shapes": None, "closed_eye_shapes": None,
    }

    char = folder / "character.png"
    if char.exists():
        spec["character"] = str(char)

    # 优先识别标准整图切换：character.png + character_a.png 等
    variants = detect_swap_variants(folder) if spec["character"] else {}
    if variants:
        spec["mode"] = "swap"
        spec["full_shapes"] = variants
        spec["mouth"] = str(folder)  # 占位：表示口型素材已就绪
    else:
        mouth_dir = folder / "mouth"
        if mouth_dir.is_dir():
            shapes = detect_mouth_folder(mouth_dir)
            if len(shapes) >= 1:
                spec["mouth"] = str(mouth_dir)
        if not spec["mouth"]:
            # 口型零件直接放在项目根目录也可以（与立绘混放）
            shapes = detect_mouth_folder(folder)
            # 至少要有 2 个元音才算，避免把单张散图误认成口型
            vowels = sum(1 for k in shapes if k in ("A", "I", "U", "E", "O"))
            if vowels >= 2:
                spec["mouth"] = str(folder)

    # 贴嘴模式的「无嘴」命名（中文/英文都认）：
    #   teto无嘴睁眼.png → 基础立绘；teto无嘴闭眼.png → 眨眼立绘
    #   也接受 nomouth_open / mouthless_blink 这类英文写法
    if not spec["character"] or not spec.get("blink"):
        for p in sorted(folder.iterdir()):
            if not (p.is_file() and p.suffix.lower() in IMAGE_EXTS):
                continue
            stem = p.stem
            low = stem.lower()
            if not ("无嘴" in stem or "nomouth" in low or "mouthless" in low
                    or "no_mouth" in low):
                continue
            is_closed = ("闭眼" in stem or "blink" in low or "closed" in low
                         or "close" in low)
            is_open = ("睁眼" in stem or "open" in low)
            if is_closed and not spec.get("blink"):
                spec["blink"] = str(p)
            elif is_open and not spec["character"]:
                spec["character"] = str(p)
            elif not is_open and not is_closed and not spec["character"]:
                spec["character"] = str(p)      # 只写「无嘴」没写眼态 → 当基础立绘

    # 已经有 mouth/ 目录时：只写「睁眼 / 闭眼」的图也可当无嘴立绘
    # （嘴零件在 mouth 里，立绘自然不含嘴）
    if spec.get("mouth") and (not spec["character"] or not spec.get("blink")):
        for p in sorted(folder.iterdir()):
            if not (p.is_file() and p.suffix.lower() in IMAGE_EXTS):
                continue
            stem = p.stem
            if "张嘴" in stem or "闭嘴" in stem or "闭嘴" == stem:
                continue          # 这些是口型图，不是立绘
            if "睁眼" in stem and not spec["character"]:
                spec["character"] = str(p)
            elif "闭眼" in stem and not spec.get("blink"):
                spec["blink"] = str(p)

    # 再兜底：自定义中文命名（miku睁眼张嘴a / 重音teto睁眼张嘴 等）
    if not spec["mouth"]:
        groups = detect_flex_groups(folder)
        best = None
        for g in groups.values():
            score = len(g["full_shapes"]) + len(g["closed_eye_shapes"])
            if best is None or score > best[0]:
                best = (score, g)
        if best and best[1]["character"]:
            g = best[1]
            if not spec["character"]:
                spec["character"] = g["character"]
            spec["mode"] = "swap"
            spec["full_shapes"] = g["full_shapes"]
            spec["closed_eye_shapes"] = g["closed_eye_shapes"]
            spec["mouth"] = str(folder)

    # 贴嘴模式的无嘴闭眼立绘（整张身体图，比单贴一只眼睛自然）
    for name in ("character_blink", "character_eyesclosed", "character_closed_eyes",
                 "character_eyeclosed"):
        for ext in IMAGE_EXTS:
            cand = folder / f"{name}{ext}"
            if cand.exists():
                spec["blink"] = str(cand)
                break
        if spec.get("blink"):
            break

    eyes = folder / "eyes_closed.png"
    if eyes.exists():
        spec["eyes"] = str(eyes)


    audios: list[Path] = []
    for p in sorted(folder.iterdir()):
        if p.is_file():
            ext = p.suffix.lower()
            if ext in (".mid", ".midi", ".ust", ".ustx") and not spec["midi"]:
                spec["midi"] = str(p)
            elif ext in (".srt", ".vtt", ".lrc") and not spec["subtitle"]:
                spec["subtitle"] = str(p)   # 无乐谱时可用字幕（含上次导出的 .对齐.srt）
            elif ext in AUDIO_EXTS:
                audios.append(p)
    if audios:
        # 优先选与 MIDI 同名的音频（song.mid → song.wav）
        midi_stem = Path(spec["midi"]).stem if spec["midi"] else None
        same = [p for p in audios if p.stem == midi_stem]
        spec["audio"] = str((same or audios)[0])
    return spec


# 缓存：WhisperX 是否可用（GUI 的纯音频路径只在可用时放行）
_WHISPERX_OK: bool | None = None


def whisperx_available() -> bool:
    global _WHISPERX_OK
    if _WHISPERX_OK is None:
        try:
            import whisperx  # noqa: F401
            import torch  # noqa: F401
            _WHISPERX_OK = True
        except Exception:
            _WHISPERX_OK = False
    return _WHISPERX_OK


def parse_drop_paths(data: str) -> list[str]:
    """解析 Windows 拖放数据（含空格的路径会被花括号包裹）。"""
    paths = []
    for m in re.finditer(r"\{([^{}]*)\}|([^{}]+)", data):
        p = m.group(1) if m.group(1) is not None else m.group(2)
        p = p.strip()
        if p:
            paths.append(p)
    return paths


def sidecar_path(character_path: str) -> Path:
    p = Path(character_path)
    return p.parent / f".{p.stem}.lipsync.json"


# GUI 设置持久化文件（保存在程序目录，记住上次的素材路径和全部参数）
SETTINGS_PATH = Path(__file__).with_name(".lipsync_gui.json")


def load_sidecar(character_path: str) -> dict | None:
    sc = sidecar_path(character_path)
    if sc.exists():
        try:
            data = json.loads(sc.read_text(encoding="utf-8"))
            with Image.open(character_path) as im:
                if data.get("image_size") == list(im.size):
                    return data
        except Exception:
            return None
    return None


# ============================================================================
# 嘴巴位置标定窗口
# ============================================================================


class CalibrationWindow(tk.Toplevel):
    """让用户在立绘上点一下嘴巴位置，返回图像原始像素坐标。"""

    MAX_W = 900
    MAX_H = 640

    def __init__(self, master, character_path: str):
        super().__init__(master)
        self.title("嘴巴位置标定（只需一次，会自动记住）")
        self.resizable(False, False)
        self.result = None

        self.img = Image.open(character_path).convert("RGBA")
        self.scale = min(self.MAX_W / self.img.width, self.MAX_H / self.img.height)
        show = self.img.resize(
            (int(self.img.width * self.scale), int(self.img.height * self.scale)),
            Image.LANCZOS,
        )
        from PIL import ImageTk

        self.photo = ImageTk.PhotoImage(show)

        tk.Label(
            self,
            text="请用鼠标点击人物嘴巴应在的位置（点错可重新点），然后点确定",
            font=("Microsoft YaHei UI", 11),
            pady=8,
        ).pack()

        self.canvas = tk.Canvas(
            self, width=show.width, height=show.height,
            highlightthickness=1, highlightbackground="#888",
        )
        self.canvas.pack(padx=10)
        self.canvas.create_image(0, 0, anchor="nw", image=self.photo)
        self.canvas.bind("<Button-1>", self._on_click)
        self._mark = None

        btns = tk.Frame(self, pady=8)
        btns.pack()
        tk.Button(btns, text="确定", width=12, command=self._confirm).pack(side="left", padx=8)
        tk.Button(btns, text="取消", width=12, command=self._cancel).pack(side="left", padx=8)

        self.transient(master)
        self.grab_set()

    def _on_click(self, event):
        if self._mark:
            self.canvas.delete(self._mark)
        self._mark = self.canvas.create_oval(
            event.x - 8, event.y - 8, event.x + 8, event.y + 8,
            outline=(255, 0, 0), width=3,
        )
        self.result = (event.x / self.scale, event.y / self.scale)

    def _confirm(self):
        if self.result is None:
            messagebox.showinfo("提示", "请先点击嘴巴的位置", parent=self)
            return
        self.destroy()

    def _cancel(self):
        self.result = None
        self.destroy()


# ============================================================================
# 自定义口型管理对话框
# ============================================================================

RESERVED_SHAPES = {"A", "I", "U", "E", "O", "closed", "F", "TH", "L"}


class CustomShapesDialog(tk.Toplevel):
    """管理自定义口型：名称 → 图片文件。添加后在时间轴面板的覆盖按钮里出现。"""

    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.title("自定义口型管理")
        self.resizable(False, False)

        ttk.Label(self, text="名称 → 图片文件（名称任意，如「微笑」「wink」；"
                             "会出现在时间轴的口型覆盖按钮里）",
                  padding=(10, 8, 10, 2)).pack(anchor="w")
        mode = app.spec.get("mode", "overlay")
        rule = ("整图切换模式：图片必须与立绘同尺寸（整张立绘）"
                if mode == "swap"
                else "贴嘴模式：图片按嘴巴锚点叠加（建议与 mouth/ 素材同尺寸）")
        ttk.Label(self, text="尺寸要求：" + rule, foreground="#6a737d",
                  padding=(10, 0, 10, 4)).pack(anchor="w")

        self.listbox = tk.Listbox(self, width=58, height=9,
                                  font=("Microsoft YaHei UI", 9))
        self.listbox.pack(padx=10, pady=4)
        self._refresh()

        add_row = ttk.Frame(self, padding=(10, 2))
        add_row.pack(fill="x")
        ttk.Label(add_row, text="名称：").pack(side="left")
        self.name_var = tk.StringVar()
        ttk.Entry(add_row, textvariable=self.name_var, width=12).pack(side="left")
        self.file_var = tk.StringVar(value="（未选择图片）")
        ttk.Label(add_row, textvariable=self.file_var, width=24,
                  foreground="#6a737d").pack(side="left", padx=4)
        ttk.Button(add_row, text="选图...", command=self._pick).pack(side="left")
        ttk.Button(add_row, text="添加", command=self._add).pack(side="left", padx=4)

        ops = ttk.Frame(self, padding=(10, 4, 10, 8))
        ops.pack(fill="x")
        ttk.Button(ops, text="删除选中", command=self._remove).pack(side="left")
        ttk.Button(ops, text="完成", width=10, command=self.destroy).pack(side="right")

        self.transient(master)

    # ---- 数据 ----

    def _items(self) -> dict:
        return dict(self.app.spec.get("custom_shapes") or {})

    def _save(self, items: dict):
        self.app.spec["custom_shapes"] = items or None
        self._refresh()
        self.app._on_custom_shapes_changed()

    def _refresh(self):
        self.listbox.delete(0, "end")
        for name, path in self._items().items():
            self.listbox.insert("end", f"{name}  →  {Path(path).name}")

    # ---- 操作 ----

    def _pick(self):
        p = filedialog.askopenfilename(
            parent=self, title="选择口型图片",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.webp")])
        if p:
            self.file_var.set(Path(p).name)
            self._path = p

    def _add(self):
        name = self.name_var.get().strip()
        if not name:
            messagebox.showinfo("提示", "先填一个名称", parent=self)
            return
        if name in RESERVED_SHAPES:
            messagebox.showinfo("提示", f"「{name}」是内置口型名，请换一个名称", parent=self)
            return
        path = getattr(self, "_path", None)
        if not path or not Path(path).exists():
            messagebox.showinfo("提示", "先选一张图片", parent=self)
            return
        # 尺寸校验
        try:
            from PIL import Image as _Im
            with _Im.open(path) as im:
                w, h = im.size
            if self.app.spec.get("mode") == "swap":
                with _Im.open(self.app.spec["character"]) as im:
                    cw, ch = im.size
                if (w, h) != (cw, ch):
                    messagebox.showerror(
                        "尺寸不一致",
                        f"整图切换模式要求与立绘同尺寸（立绘 {cw}×{ch}，此图 {w}×{h}）。",
                        parent=self)
                    return
        except Exception as exc:
            messagebox.showerror("图片无法打开", str(exc), parent=self)
            return
        items = self._items()
        items[name] = path
        self._save(items)
        self.name_var.set("")
        self.file_var.set("（未选择图片）")
        self._path = None

    def _remove(self):
        sel = self.listbox.curselection()
        if not sel:
            return
        name = list(self._items().keys())[sel[0]]
        items = self._items()
        items.pop(name, None)
        self._save(items)


# ============================================================================
# 核心生成流程（与 CLI 等价，但配置在内存中构建）
# ============================================================================


def _num(value, default, cast=float, lo=None, hi=None):
    """安全读取界面数值：非法回退默认值；越界夹到边界（而不是悄悄改回默认）。"""
    try:
        x = cast(value)
    except (TypeError, ValueError):
        return default
    if lo is not None and x < lo:
        x = lo
    if hi is not None and x > hi:
        x = hi
    return x


def apply_advanced(cfg: dict, adv: dict, factor: float) -> None:
    """把界面高级参数写进配置。factor = 画布相对立绘原图的缩放（快速预览/实时预览 <1）。

    build_config 与实时预览共用，保证两边参数含义完全一致。
    """
    W = cfg["canvas"]["width"]
    H = cfg["canvas"]["height"]

    # ---- 立绘位置与缩放 ----
    dx = _num(adv.get("char_dx"), 0.0, float, -5000, 5000)
    dyv = _num(adv.get("char_dy"), 0.0, float, -5000, 5000)
    extra = _num(adv.get("char_scale"), 0.9, float, 0.05, 5)
    cfg["character"]["x"] = W / 2 + dx * factor
    cfg["character"]["y"] = H / 2 + dyv * factor
    cfg["character"]["scale"] = factor * extra
    # 闭眼叠加图锚点跟随立绘
    cfg["eyes"]["anchor_x"] = W / 2 + dx * factor
    cfg["eyes"]["anchor_y"] = H / 2 + dyv * factor

    # ---- 背景 ----
    bg = str(adv.get("bg_style") or "深色")
    if bg.startswith("浅"):
        cfg["canvas"]["background"] = [245, 246, 248, 255]
    elif bg.startswith("透明"):
        cfg["canvas"]["background"] = None
    else:
        cfg["canvas"]["background"] = [24, 24, 28, 255]

    # ---- 呼吸缩放（独立开关）----
    br = cfg["character"].setdefault("breath", {})
    br["enabled"] = bool(adv.get("breath_enabled", True))
    br["scale"] = _num(adv.get("breath"), 0.006, float, 0, 0.05)
    br["period"] = _num(adv.get("breath_period"), 3.2, float, 0.5, 20)
    br["ground"] = bool(adv.get("breath_ground", True))
    br["min_gap"] = _num(adv.get("breath_min_gap"), 1.0, float, 0, 30)

    # ---- 说话弹跳（Q 弹，独立开关）----
    sb = cfg["character"].setdefault("speech_bounce", {})
    sb["enabled"] = bool(adv.get("bounce_enabled", True))
    sb["amplitude_y"] = _num(adv.get("bounce_amp"), 6, float, 0, 2000) * factor
    sb["frequency"] = _num(adv.get("bounce_freq"), 1.0, float, 0.1, 120)
    sb["decay"] = _num(adv.get("bounce_decay"), 0.01, float, 0, 200)
    sb["squash"] = _num(adv.get("bounce_squash"), 0.02, float, -2, 2)
    sb["ground"] = bool(adv.get("bounce_ground", True))
    sb["lead"] = _num(adv.get("bounce_lead"), 0.06, float, 0, 2.0)
    sb["release"] = _num(adv.get("bounce_release"), 0.25, float, 0, 10.0)
    sb["bridge"] = _num(adv.get("bounce_bridge"), 0.4, float, 0, 10.0)
    sb["attack"] = _num(adv.get("bounce_attack"), 0.05, float, 0.005, 2.0)
    sb["mode"] = {"持续弹跳": "always"}.get(adv.get("bounce_mode"), "voiced")
    sb["squash_h"] = _num(adv.get("bounce_squash_h"), 0.016, float, -2, 2)

    sp = cfg["character"].setdefault("spin", {})
    sp["enabled"] = bool(adv.get("spin_enabled", False))
    sp["period"] = _num(adv.get("spin_period"), 3.0, float, 0.01, 1000.0)

    vv = cfg["timing"].setdefault("vowel_variant", {})
    vv["enabled"] = bool(adv.get("vowel_variant", False))
    vv["min_duration"] = _num(adv.get("variant_min_dur"), 0.8, float, 0.2, 5.0)
    vv["switch_at"] = _num(adv.get("variant_switch_at"), 60.0, float, 20, 90) / 100.0

    # ---- 红温：连续发声 → 横向拉伸 + 变红 + Q 弹回弹 ----
    ht = cfg["character"].setdefault("heat", {})
    ht["enabled"] = bool(ENABLE_HEAT_FEATURE and adv.get("heat_enabled", False))
    ht["min_duration"] = _num(adv.get("heat_min_dur"), 6.0, float, 0.5, 120.0)
    ht["gap"] = _num(adv.get("heat_gap"), 0.5, float, 0.0, 3.0)
    ht["lead"] = _num(adv.get("heat_lead"), 2.0, float, 0.1, 15.0)
    ht["hold"] = _num(adv.get("heat_hold"), 0.2, float, 0.0, 10.0)
    ht["stretch"] = _num(adv.get("heat_stretch"), 25.0, float, 0, 200) / 100.0
    ht["color_max"] = _num(adv.get("heat_color_max"), 70.0, float, 0, 100) / 100.0
    ht["release"] = _num(adv.get("heat_release"), 0.6, float, 0.1, 5.0)
    ht["overshoot"] = _num(adv.get("heat_overshoot"), 35.0, float, 0, 100) / 100.0
    for _k in ("breath", "bounce", "spin", "keyframe", "pulse"):
        # 呼吸默认让位，其余默认照常叠加
        ht[f"stack_{_k}"] = bool(adv.get(f"heat_stack_{_k}", _k != "breath"))

    kf = cfg["character"].setdefault("keyframe", {})
    kf["enabled"] = bool(adv.get("kf_enabled", False))
    kf["period"] = _num(adv.get("kf_period"), 2.0, float, 0.5, 10.0)
    kf["ease"] = adv.get("kf_ease") if adv.get("kf_ease") in (
        "linear", "ease_in_out", "ease_out") else "ease_in_out"
    kf["amp"] = _num(adv.get("kf_amp"), 100.0, float, 0, 200) / 100.0
    # 关键帧姿态（dx/dy 为当前画布坐标系像素，不随 factor 二次缩放）
    for k in ("a", "b"):
        pose = adv.get(f"kf_{k}")
        kf[k] = [float(x) for x in pose] if pose else None

    ap = cfg["character"].setdefault("audio_pulse", {})
    ap["enabled"] = bool(adv.get("pulse_enabled", False))
    ap["gain"] = _num(adv.get("pulse_gain"), 100.0, float, 0, 300) / 100.0
    ap["smooth_ms"] = _num(adv.get("pulse_smooth"), 150.0, float, 50, 500)
    ap["target"] = {"旋转速度": "spin_rate", "整体缩放": "scale"}.get(
        adv.get("pulse_target"), "bounce_amp")

    # ---- 口型 ----
    cfg["mouth"]["scale"] = _num(adv.get("mouth_scale"), 0.9, float, 0.1, 5)
    cfg["mouth"]["stretch_x"] = _num(adv.get("mouth_stretch_x"), 100.0, float, 10, 400) / 100.0
    cfg["mouth"]["stretch_y"] = _num(adv.get("mouth_stretch_y"), 100.0, float, 10, 400) / 100.0
    cfg["mouth"]["mirror"] = bool(adv.get("mouth_mirror", False))
    cfg["mouth"]["rotation"] = _num(adv.get("mouth_rotation"), 0.0, float, -180, 180)
    try:
        _sc = json.loads(adv.get("mouth_scales") or "{}")
        cfg["mouth"]["scales"] = {str(k): float(v) for k, v in _sc.items()} if isinstance(_sc, dict) else {}
    except Exception:
        cfg["mouth"]["scales"] = {}

    # ---- 眨眼 ----
    cfg["eyes"]["blink_random"] = bool(adv.get("blink_random", True))
    bmin = _num(adv.get("blink_min"), 2.0, float, 0.2, 30)
    bmax = _num(adv.get("blink_max"), 4.6, float, 0.2, 60)
    cfg["eyes"]["blink_min_interval"] = bmin
    cfg["eyes"]["blink_max_interval"] = max(bmin + 0.1, bmax)
    cfg["eyes"]["blink_duration"] = _num(adv.get("blink_dur"), 0.12, float, 0.02, 1.0)

    # ---- 口型时序 ----
    cfg["timing"]["consonant_lead"] = _num(adv.get("cons_lead"), 0.07, float, 0, 0.5)
    cfg["timing"]["glide_lead"] = _num(adv.get("glide_lead"), 0.09, float, 0, 0.5)
    cfg["timing"]["coda_closure"] = _num(adv.get("coda_close"), 0.10, float, 0, 0.5)
    cfg["timing"]["gap_threshold"] = _num(adv.get("gap_thresh"), 0.06, float, 0, 1)
    cfg["timing"]["min_segment"] = _num(adv.get("min_seg"), 0.025, float, 0, 0.2)
    cfg["timing"]["tail_seconds"] = _num(adv.get("tail"), 0.3, float, 0, 10)

    cfg["fps"] = _num(adv.get("fps"), 30, int, 1, 120)

    # ---- 视频编码器选项 ----
    cfg.setdefault("video", {})["mov_codec"] = adv.get("mov_codec") or "prores"
    # 渲染质量：fast（预缩放小图 + BILINEAR，快一个数量级）/ high（旧行为）
    cfg["video"]["render_quality"] = (
        "high" if str(adv.get("render_quality", "")).startswith("高质量") else "fast")


def build_config(spec: dict, anchor: tuple[float, float], language: str) -> dict:
    """根据窗口素材构建渲染配置。画布默认与立绘同尺寸。"""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["language"] = language
    adv = spec.get("advanced") or {}

    with Image.open(spec["character"]) as im:
        iw, ih = im.size
    factor = min(1.0, 2560 / max(iw, ih))
    if adv.get("quick"):
        # 快速预览：半尺寸，进一步提速
        factor *= 0.5
    W, H = round(iw * factor), round(ih * factor)
    cfg["canvas"]["width"] = W
    cfg["canvas"]["height"] = H

    cfg["character"]["path"] = spec["character"]

    mode = spec.get("mode", "overlay")
    cfg["mouth"]["mode"] = mode
    if isinstance(anchor, dict):     # sidecar 直接传进来时兼容
        anchor = (anchor["anchor_x"], anchor["anchor_y"])
    if mode != "swap" and not anchor:      # 没标定过：兜底到画布中心，避免崩溃
        anchor = (W / 2, H / 2)
    if mode == "swap":
        # 整图切换：closed = 基础立绘，其余为完整口型立绘
        shapes = {"closed": spec["character"]}
        shapes.update(spec.get("full_shapes") or {})
        cfg["mouth"]["shapes"] = shapes
        ce = spec.get("closed_eye_shapes")
        if ce:
            cfg["mouth"]["closed_eye_shapes"] = ce
        # 锚点不使用，给画布中心占位
        cfg["mouth"]["anchor_x"] = W / 2
        cfg["mouth"]["anchor_y"] = H / 2
    else:
        shapes = detect_mouth_folder(Path(spec["mouth"]))
        cfg["mouth"]["shapes"] = shapes
        cfg["mouth"]["anchor_x"] = round(anchor[0] * factor)
        cfg["mouth"]["anchor_y"] = round(anchor[1] * factor)

    # ---- 自定义口型（用户手动添加，名称任意，两种模式通用）----
    for name, path in (spec.get("custom_shapes") or {}).items():
        if name and Path(path).exists():
            cfg["mouth"]["shapes"][name] = path

    # 睁眼贴图只在需要时生效：
    # swap 模式如果已经有「闭眼立绘」（closed_eye_shapes），眨眼由整图切换完成，
    # 再叠一张闭眼贴图就会出现两张眼睛（多出来的"鬼眼"）。
    # 贴嘴模式的无嘴闭眼立绘：眨眼时整张替换（比贴一只眼睛自然）
    if spec.get("blink") and mode != "swap":
        cfg["character"]["blink_path"] = spec["blink"]

    use_eye_overlay = bool(spec.get("eyes")) and not (
        mode == "swap" and spec.get("closed_eye_shapes"))
    if use_eye_overlay:
        cfg["eyes"]["closed_path"] = spec["eyes"]
        cfg["eyes"]["scale"] = factor

    apply_advanced(cfg, adv, factor)
    return cfg


class _QueueWriter(io.TextIOBase):
    """把 print 输出按行转发到界面日志框（后台渲染线程里的 print 默认用户看不见）。"""

    def __init__(self, q: queue.Queue):
        super().__init__()
        self.q = q
        self.buf = ""

    def write(self, s):
        self.buf += s
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            if line.strip():
                self.q.put(("log", line))
        return len(s)

    def flush(self):
        if self.buf.strip():
            self.q.put(("log", self.buf))
            self.buf = ""


def run_pipeline(spec: dict, anchor, language, output: str, msg_q: queue.Queue,
                 cancel_event: threading.Event) -> None:
    """后台线程：解析 → G2P → 时间轴 → 渲染。"""

    def log(text):
        msg_q.put(("log", text))

    try:
        with contextlib.redirect_stdout(_QueueWriter(msg_q)):
            _run_pipeline_inner(spec, anchor, language, output, msg_q,
                                cancel_event, log)
    except Exception as exc:
        # 完整堆栈写进日志框（双击启动的 pythonw 没有控制台，否则会丢）
        msg_q.put(("log", "—— 错误详情（反馈问题时请复制这段）——"))
        for line in traceback.format_exc().rstrip().splitlines():
            msg_q.put(("log", line))
        msg_q.put(("error", f"{exc}"))


def prepare_timeline(spec, anchor, language, log=lambda s: None):
    """解析素材 → (cfg, syllables, timeline, duration)。主渲染与时间轴编辑器共用。"""
    cfg = build_config(spec, anchor, language)
    from lipsync.audio_env import attach_audio_envelope
    attach_audio_envelope(cfg, spec.get("audio"), log)

    if spec.get("midi"):
        ext = Path(spec["midi"]).suffix.lower()
        if ext in (".ust", ".ustx"):
            from lipsync.ust_parser import parse_sequence
            syllables = parse_sequence(spec["midi"])
            log(f"UST/USTX：{len(syllables)} 个音符")
        else:
            syllables = parse_midi(spec["midi"])
            log(f"MIDI：{len(syllables)} 个音符")
    elif spec.get("subtitle"):
        # 字幕文件（SRT/VTT/LRC）：时间轴直接来自字幕，跳过 ASR
        from lipsync.srt_parser import parse_subtitles
        syllables = parse_subtitles(spec["subtitle"])
        log(f"字幕：{len(syllables)} 条")
    else:
        from lipsync.audio_align import align_audio

        syllables = align_audio(spec["audio"], None, language)
        log(f"音频对齐：{len(syllables)} 个歌词单位")

    # ---- 时间校准：整体偏移 + 速度倍率 ----
    # 修两类错位：乐谱与音频的前奏不一致（偏移）、导入时速度丢失（倍率）。
    adv = spec.get("advanced") or {}
    offset = _num(adv.get("time_offset"), 0.0, float, -600, 600)
    scale = _num(adv.get("time_scale"), 100.0, float, 25, 400) / 100.0
    if offset or abs(scale - 1.0) > 1e-9:
        kept = []
        for sy in syllables:
            sy.start = sy.start * scale + offset
            sy.end = sy.end * scale + offset
            if sy.end > 0:          # 偏移到 0 之前的音节丢弃
                sy.start = max(0.0, sy.start)
                kept.append(sy)
        syllables = kept
        log(f"时间校准：偏移 {offset:+.3f}s，倍率 ×{scale:.3f}")

    phrased = []
    for sy in syllables:
        if sy.kind == "breath":
            phrased.append(PhrasedSyllable(sy, []))
        else:
            phrased.append(PhrasedSyllable(sy, text_to_morae(sy.text, language)))

    tail = cfg["timing"]["tail_seconds"]
    if spec.get("audio"):
        duration = get_media_duration(spec["audio"]) + tail
    else:
        duration = max(sy.end for sy in syllables) + tail

    timeline = build_timeline(phrased, duration, cfg)
    log(f"时间轴：{len(timeline.intervals)} 个口型片段，时长 {duration:.2f} 秒")

    # 应用帧级覆盖（来自时间轴编辑器的工程数据）
    if spec.get("overrides"):
        from lipsync.overrides import OverrideTable
        timeline = OverrideTable.from_json(spec["overrides"]).splice(
            timeline, cfg["fps"])
        log(f"已应用 {len(spec['overrides'])} 条帧覆盖")

    return cfg, syllables, timeline, duration


def suggest_breath_min_gap(timeline, bridge: float, lead: float,
                           release: float) -> float | None:
    """从当前时间轴的间隙分布，测算"呼吸最短停顿"的建议值。

    规则：乐句间停顿长度的第 70 百分位，限制在 0.5~3.0 秒；
    停顿不足两段时给不出建议（返回 None）。
    只统计相邻乐句之间的停顿，不含前奏/尾奏（它们总是长停顿，会带偏分布）。
    """
    from lipsync.renderer import _voiced_runs
    runs = _voiced_runs(timeline, bridge)
    lengths = []
    for i in range(1, len(runs)):
        gap = (runs[i][0] - lead) - (runs[i - 1][1] + release)
        if gap > 0.05:
            lengths.append(gap)
    if len(lengths) < 2:
        return None
    lengths.sort()
    p70 = lengths[min(len(lengths) - 1, int(len(lengths) * 0.7))]
    return round(min(3.0, max(0.5, p70)), 2)


def _run_pipeline_inner(spec, anchor, language, output, msg_q,
                        cancel_event, log) -> None:
    cfg, _syl, timeline, duration = prepare_timeline(
        spec, anchor, language, log=log)

    msg_q.put(("progress_det", None))   # 解析完成，进度条切回确定模式
    msg_q.put(("status", "正在渲染帧..."))
    msg_q.put(("progress", 0.0))

    def progress_cb(done, total):
        msg_q.put(("progress", done / total))

    render(
        cfg, timeline, output, duration,
        audio_path=spec.get("audio"),
        progress_cb=progress_cb,
        cancel_cb=cancel_event.is_set,
        gpu=bool((spec.get("advanced") or {}).get("gpu")),
    )
    if cancel_event.is_set():
        msg_q.put(("cancelled", None))
    else:
        msg_q.put(("done", output))


# ============================================================================
# 预览窗口
# ============================================================================


class PreviewWindow(tk.Toplevel):
    """成片 / 快速预览播放器：逐帧播放，支持进度拖动、循环、暂停、音频回放。"""

    MAX_W = 640
    PREVIEW_FPS = 20

    def __init__(self, master, media_path):
        super().__init__(master)
        self.title("预览：" + Path(media_path).name)
        self.resizable(False, False)
        self.media_path = str(media_path)
        self.tmp = Path(tempfile.mkdtemp(prefix="lipsync_preview_"))
        self.playing = False
        self.index = 0
        self._ready = False
        self._in_show = False
        self._after_id = None
        self._cache: dict[int, object] = {}
        self.wav: Path | None = None

        self._extract()
        self._build()
        self.update_idletasks()
        self.geometry(
            f"{self.winfo_reqwidth()}x{self.winfo_reqheight()}")
        self.resizable(False, False)
        self._ready = True
        self._show(0)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self._close)

    def _extract(self):
        """ffmpeg 抽低帧率小尺寸帧 + 单声道 wav。"""
        from lipsync.renderer import get_ffmpeg_exe

        exe = get_ffmpeg_exe()
        fdir = self.tmp / "f"
        fdir.mkdir()
        vf = (f"fps={self.PREVIEW_FPS},"
              f"scale='min({self.MAX_W},iw)':-2:flags=lanczos")
        proc = subprocess.run(
            [exe, "-y", "-i", self.media_path, "-vf", vf,
             str(fdir / "f_%04d.png")],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            **subprocess_quiet_kwargs())
        self.frames = sorted(fdir.glob("*.png"))
        if not self.frames:
            raise RuntimeError("预览抽帧失败：\n" + proc.stderr[-1500:])

        wav = self.tmp / "a.wav"
        subprocess.run(
            [exe, "-y", "-i", self.media_path, "-vn",
             "-ac", "1", "-ar", "22050", str(wav)],
            capture_output=True, **subprocess_quiet_kwargs())
        if wav.exists() and wav.stat().st_size > 200:
            self.wav = wav

        with Image.open(self.frames[0]) as im:
            self.fw, self.fh = im.size

    def _build(self):
        self.canvas = tk.Canvas(self, width=self.fw, height=self.fh,
                                bg="#000", highlightthickness=0)
        self.canvas.pack(padx=10, pady=10)

        ctrl = ttk.Frame(self, padding=(8, 0, 8, 8))
        ctrl.pack(fill="x")
        self.play_btn = ttk.Button(ctrl, text="▶ 播放", width=9,
                                   command=self.toggle)
        self.play_btn.grid(row=0, column=0, padx=(0, 8))
        # 构造期间滑块可能触发回调，统一用 _ready 挡掉
        self.slider = ttk.Scale(ctrl, from_=0, to=max(len(self.frames) - 1, 1),
                                command=self._seek)
        self.slider.grid(row=0, column=1, sticky="ew")
        ctrl.columnconfigure(1, weight=1)
        self.time_var = tk.StringVar()
        ttk.Label(ctrl, textvariable=self.time_var, width=16).grid(
            row=0, column=2, padx=8)
        self.loop_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(ctrl, text="循环", variable=self.loop_var).grid(
            row=0, column=3)

    # ---- 帧显示（带限长缓存）----

    def _photo_for(self, i: int):
        from PIL import ImageTk

        ph = self._cache.get(i)
        if ph is None:
            ph = ImageTk.PhotoImage(Image.open(self.frames[i]))
            self._cache[i] = ph
            if len(self._cache) > 40:
                keep = sorted(self._cache, key=lambda k: abs(k - i))[:30]
                for k in list(self._cache):
                    if k not in keep:
                        del self._cache[k]
        return ph

    def _show(self, i: int):
        # 重入保护：本 Tk 版本中 slider.set 会再触发 _seek→_show，
        # 若不挡住，递归中的 delete 会把刚创建的图像删掉
        if self._in_show:
            return
        self._in_show = True
        try:
            self.canvas.delete("f")
            self.canvas.create_image(0, 0, anchor="nw",
                                     image=self._photo_for(i), tags="f")
            if self._ready:
                self.slider.set(i)
            total = len(self.frames) / self.PREVIEW_FPS
            self.time_var.set(
                f"{i / self.PREVIEW_FPS:.1f}s / {total:.1f}s")
        except tk.TclError:
            pass
        finally:
            self._in_show = False

    # ---- 播放控制 ----

    def toggle(self):
        self.pause() if self.playing else self.play()

    def play(self):
        self.playing = True
        self.play_btn.configure(text="⏸ 暂停")
        if self.index >= len(self.frames) - 1:
            self.index = 0
        if self.wav and self.index == 0:
            self._start_sound()
        self._tick()

    def _tick(self):
        if not self.playing:
            return
        try:
            self._show(self.index)
            self.index += 1
            if self.index >= len(self.frames):
                if self.loop_var.get():
                    self.index = 0
                    if self.wav:
                        self._start_sound()
                else:
                    self.pause()
                    self.index = len(self.frames) - 1
                    self._show(self.index)
                    return
            self._after_id = self.after(
                int(1000 / self.PREVIEW_FPS), self._tick)
        except tk.TclError:
            self.playing = False

    def pause(self):
        self.playing = False
        self.play_btn.configure(text="▶ 播放")
        if self._after_id is not None:
            self.after_cancel(self._after_id)
            self._after_id = None
        self._stop_sound()

    def _seek(self, val):
        if not self._ready:
            return
        try:
            self.index = int(float(val))
            self._show(self.index)
        except (tk.TclError, ValueError):
            pass

    def _start_sound(self):
        try:
            import winsound

            winsound.PlaySound(
                str(self.wav),
                winsound.SND_FILENAME | winsound.SND_ASYNC)
        except Exception:
            pass

    def _stop_sound(self):
        try:
            import winsound

            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass

    def _close(self):
        self.pause()
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.destroy()


# ============================================================================
# 立绘实时合成预览窗口
# ============================================================================


def _scale_cfg_inplace(cfg: dict, p: float) -> None:
    """把渲染配置整体缩小 p 倍（实时预览用小画布，省 CPU）。"""
    cv = cfg["canvas"]
    cv["width"] = max(2, round(cv["width"] * p))
    cv["height"] = max(2, round(cv["height"] * p))
    ch = cfg["character"]
    ch["x"] *= p
    ch["y"] *= p
    ch["scale"] *= p
    m = cfg["mouth"]
    m["anchor_x"] *= p
    m["anchor_y"] *= p
    for k, v in (m.get("offsets") or {}).items():
        m["offsets"][k] = [v[0] * p, v[1] * p]
    e = cfg["eyes"]
    e["anchor_x"] *= p
    e["anchor_y"] *= p
    e["scale"] *= p
    sb = ch.get("speech_bounce")
    if sb:
        sb["amplitude_y"] = sb.get("amplitude_y", 8) * p
    kf = ch.get("keyframe")
    if kf:
        for k in ("a", "b", "_pose_override"):
            pose = kf.get(k)
            if pose:
                kf[k] = [pose[0] * p, pose[1] * p, pose[2], pose[3]]




# ============================================================================
# 效果预设（内置 + 用户自定义，存于 presets.user.json）
# ============================================================================

# 预设覆盖的键：动画与口型手感（不含 fps/背景/时间校准/格式等"工程性"参数）
PRESET_KEYS = [
    "mouth_scale", "mouth_stretch_x", "mouth_stretch_y", "mouth_mirror",
    "mouth_scales", "mouth_rotation", "char_scale",
    "breath_enabled", "breath", "breath_period", "breath_ground", "breath_min_gap",
    "bounce_enabled", "bounce_amp", "bounce_freq", "bounce_decay", "bounce_squash",
    "bounce_ground", "bounce_lead", "bounce_release", "bounce_bridge", "bounce_attack",
    "bounce_mode", "bounce_squash_h",
    "spin_enabled", "spin_period",
    "kf_enabled", "kf_period", "kf_ease", "kf_amp",
    "pulse_enabled", "pulse_target", "pulse_gain", "pulse_smooth",
    "vowel_variant", "variant_min_dur", "variant_switch_at",
    "heat_enabled", "heat_min_dur", "heat_gap", "heat_lead", "heat_hold",
    "heat_stretch", "heat_color_max", "heat_release", "heat_overshoot",
    "heat_stack_breath", "heat_stack_bounce", "heat_stack_spin",
    "heat_stack_kf", "heat_stack_pulse",
    "blink_min", "blink_max", "blink_dur", "blink_random",
]

BUILTIN_PRESETS = {
    # 用户实测最优的一组（唱歌场景）
    "唱歌弹跳通用参数（推荐）": {
        "mouth_scale": "0.9", "char_scale": "0.9",
        "breath_enabled": True, "breath": "0.006", "breath_period": "3.2",
        "breath_ground": True, "breath_min_gap": "1.0",
        "bounce_enabled": True, "bounce_amp": "6", "bounce_freq": "1",
        "bounce_decay": "0.01", "bounce_squash": "0.02", "bounce_ground": True,
        "bounce_lead": "0.06", "bounce_release": "0.25", "bounce_bridge": "0.4",
        "bounce_attack": "0.05",
        "blink_min": "2.0", "blink_max": "4.6", "blink_dur": "0.12",
        "blink_random": True,
    },
    "静态立绘（仅口型，无动画）": {
        "mouth_scale": "0.9", "char_scale": "0.9",
        "breath_enabled": False, "bounce_enabled": False,
        "blink_random": True, "blink_min": "2.0", "blink_max": "4.6",
        "blink_dur": "0.12",
    },
    "活力弹跳（更快更明显）": {
        "mouth_scale": "0.9", "char_scale": "0.9",
        "breath_enabled": True, "breath": "0.006", "breath_period": "3.2",
        "breath_ground": True, "breath_min_gap": "1.0",
        "bounce_enabled": True, "bounce_amp": "10", "bounce_freq": "1.6",
        "bounce_decay": "0.0", "bounce_squash": "0.03", "bounce_ground": False,
        "bounce_lead": "0.05", "bounce_release": "0.2", "bounce_bridge": "0.3",
        "bounce_attack": "0.04",
        "blink_min": "2.0", "blink_max": "4.6", "blink_dur": "0.12",
        "blink_random": True,
    },
    "轻柔氛围（只呼吸不弹跳）": {
        "mouth_scale": "0.9", "char_scale": "0.9",
        "breath_enabled": True, "breath": "0.009", "breath_period": "2.6",
        "breath_ground": True, "breath_min_gap": "0.8",
        "bounce_enabled": False,
        "blink_min": "2.0", "blink_max": "4.6", "blink_dur": "0.12",
        "blink_random": True,
    },
}

USER_PRESETS_PATH = Path("presets.user.json")


def load_user_presets() -> dict:
    try:
        data = json.loads(USER_PRESETS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): v for k, v in data.items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


def save_user_presets(presets: dict) -> None:
    USER_PRESETS_PATH.write_text(
        json.dumps(presets, ensure_ascii=False, indent=2), encoding="utf-8")


# ============================================================================
# 主窗口
# ============================================================================

# 扁平化配色
FLAT = {
    "bg": "#f4f5f7",          # 窗口底色
    "card": "#ffffff",        # 卡片 / 输入框
    "border": "#d9dce3",      # 细边框
    "text": "#24292f",
    "sub": "#6a737d",         # 次要文字
    "accent": "#3d6fe0",      # 主色
    "accent_hover": "#355fc4",
    "accent_active": "#2d50a8",
}


def _apply_flat_style(root) -> None:
    """应用扁平化浅色主题（clam 魔改）。"""
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    bg, card, border = FLAT["bg"], FLAT["card"], FLAT["border"]
    text, sub, accent = FLAT["text"], FLAT["sub"], FLAT["accent"]

    root.configure(bg=bg)
    font = ("Microsoft YaHei UI", 10)
    style.configure(".", background=bg, foreground=text, font=font,
                    bordercolor=border, focuscolor=border)
    style.configure("TFrame", background=bg)
    style.configure("TLabel", background=bg, foreground=text)
    style.configure("TCheckbutton", background=bg)
    style.map("TCheckbutton", background=[("active", bg)])
    style.configure("TRadiobutton", background=bg)

    style.configure("TLabelframe", background=bg, bordercolor=border,
                    relief="solid", borderwidth=1)
    style.configure("TLabelframe.Label", background=bg, foreground=sub,
                    font=("Microsoft YaHei UI", 9))

    # 扁平按钮：白底细边框，hover 变灰
    style.configure("TButton", background=card, foreground=text,
                    bordercolor=border, darkcolor=card, lightcolor=card,
                    focusthickness=0, padding=(12, 5))
    style.map("TButton",
              background=[("pressed", "#e2e6ec"), ("active", "#eceff3"),
                          ("disabled", "#f0f1f4")],
              foreground=[("disabled", "#a7adb5")])

    # 主按钮：实心主色
    style.configure("Accent.TButton", background=accent, foreground="#ffffff",
                    bordercolor=accent, darkcolor=accent, lightcolor=accent,
                    padding=(18, 7), font=("Microsoft YaHei UI", 12, "bold"))
    style.map("Accent.TButton",
              background=[("pressed", FLAT["accent_active"]),
                          ("active", FLAT["accent_hover"]),
                          ("disabled", "#b9c6ee")],
              bordercolor=[("pressed", FLAT["accent_active"]),
                           ("active", FLAT["accent_hover"])])

    style.configure("TEntry", fieldbackground=card, bordercolor=border,
                    lightcolor=border, darkcolor=border, padding=3)
    style.configure("TCombobox", fieldbackground=card, bordercolor=border,
                    lightcolor=border, darkcolor=border, padding=3)
    style.configure("Horizontal.TProgressbar", background=accent,
                    troughcolor="#e4e6ea", bordercolor=bg,
                    lightcolor=accent, darkcolor=accent, thickness=8)
    style.configure("TSeparator", background=border)
    style.configure("Horizontal.TScale", background=bg, troughcolor="#e4e6ea")


class App:
    def __init__(self, root):
        self.root = root
        try:
            _code_mt = time.strftime(
                "%m-%d %H:%M", time.localtime(Path(__file__).stat().st_mtime))
        except Exception:
            _code_mt = ""
        root.title(f"自动对口型动画生成器  ·  代码 {_code_mt}")

        self.spec = {
            "character": None, "mouth": None, "midi": None,
            "audio": None, "eyes": None, "subtitle": None, "blink": None,
            "mode": "overlay", "full_shapes": None, "closed_eye_shapes": None,
            "custom_shapes": None,
        }
        self.msg_q = queue.Queue()
        self.cancel_event = threading.Event()
        self.thread = None
        self.output_customized = False

        self.vars = {k: tk.StringVar(value="未选择") for k in
                     ("character", "mouth", "midi", "audio", "eyes", "subtitle")}
        self.custom_shapes_var = tk.StringVar(value="0 个")
        self.language = tk.StringVar(value="auto")
        self.format = tk.StringVar(value="MP4 视频 (.mp4)")
        self.output_var = tk.StringVar(value="开始前自动确定")
        self.status_var = tk.StringVar(value="准备就绪")

        # 高级参数（默认值与 DEFAULT_CONFIG 一致）
        self.adv_vars = {
            "fps": tk.StringVar(value="30"),
            "mouth_scale": tk.StringVar(value="0.9"),
            "mouth_stretch_x": tk.StringVar(value="100"),
            "mouth_stretch_y": tk.StringVar(value="100"),
            "mouth_mirror": tk.BooleanVar(value=False),
            "mouth_scales": tk.StringVar(value="{}"),
            "mouth_rotation": tk.StringVar(value="0"),
            "char_scale": tk.StringVar(value="0.9"),
            "char_dx": tk.StringVar(value="0"),
            "char_dy": tk.StringVar(value="0"),
            "bg_style": tk.StringVar(value="深色"),
            "tail": tk.StringVar(value="0.3"),
            "cons_lead": tk.StringVar(value="0.07"),
            "glide_lead": tk.StringVar(value="0.09"),
            "coda_close": tk.StringVar(value="0.10"),
            "gap_thresh": tk.StringVar(value="0.06"),
            "min_seg": tk.StringVar(value="0.025"),
            "blink_min": tk.StringVar(value="2.0"),
            "blink_max": tk.StringVar(value="4.6"),
            "blink_dur": tk.StringVar(value="0.12"),
            "blink_random": tk.BooleanVar(value=True),
            "ask_overwrite": tk.BooleanVar(value=True),
            "vowel_variant": tk.BooleanVar(value=False),
            "variant_min_dur": tk.StringVar(value="0.8"),
            "variant_switch_at": tk.StringVar(value="60"),
            "render_quality": tk.StringVar(value="标准（快，推荐）"),
            "heat_enabled": tk.BooleanVar(value=False),
            "heat_min_dur": tk.StringVar(value="6.0"),
            "heat_gap": tk.StringVar(value="0.5"),
            "heat_lead": tk.StringVar(value="2.0"),
            "heat_hold": tk.StringVar(value="0.2"),
            "heat_stretch": tk.StringVar(value="25"),
            "heat_color_max": tk.StringVar(value="70"),
            "heat_release": tk.StringVar(value="0.6"),
            "heat_overshoot": tk.StringVar(value="35"),
            "heat_stack_breath": tk.BooleanVar(value=False),
            "heat_stack_bounce": tk.BooleanVar(value=True),
            "heat_stack_spin": tk.BooleanVar(value=True),
            "heat_stack_kf": tk.BooleanVar(value=True),
            "heat_stack_pulse": tk.BooleanVar(value=True),
            "time_offset": tk.StringVar(value="0"),
            "time_scale": tk.StringVar(value="100"),
            "breath_enabled": tk.BooleanVar(value=True),
            "breath": tk.StringVar(value="0.006"),
            "breath_period": tk.StringVar(value="3.2"),
            "breath_ground": tk.BooleanVar(value=True),
            "bounce_enabled": tk.BooleanVar(value=True),
            "bounce_amp": tk.StringVar(value="6"),
            "bounce_freq": tk.StringVar(value="1"),
            "bounce_decay": tk.StringVar(value="0.01"),
            "bounce_squash": tk.StringVar(value="0.02"),
            "bounce_ground": tk.BooleanVar(value=True),
            "bounce_lead": tk.StringVar(value="0.06"),
            "bounce_release": tk.StringVar(value="0.25"),
            "bounce_bridge": tk.StringVar(value="0.4"),
            "bounce_attack": tk.StringVar(value="0.05"),
            "bounce_mode": tk.StringVar(value="有音符时弹跳"),
            "bounce_squash_h": tk.StringVar(value="0.016"),
            "spin_enabled": tk.BooleanVar(value=False),
            "spin_period": tk.StringVar(value="3.0"),
            "kf_enabled": tk.BooleanVar(value=False),
            "kf_period": tk.StringVar(value="2.0"),
            "kf_ease": tk.StringVar(value="ease_in_out"),
            "kf_amp": tk.StringVar(value="100"),
            "pulse_enabled": tk.BooleanVar(value=False),
            "pulse_target": tk.StringVar(value="弹跳幅度"),
            "pulse_gain": tk.StringVar(value="100"),
            "pulse_smooth": tk.StringVar(value="150"),
            "breath_min_gap": tk.StringVar(value="1.0"),
            "gpu": tk.BooleanVar(value=False),
        }
        self.preview_after = False
        self._preparing_editor = False
        self._param_debounce = None
        self._pending_settings_overrides = None
        self._pcm_cache = None
        self._pending_pcm_key = None
        self._suggestions: dict = {}
        self.kf_points: dict = {"a": None, "b": None}   # 双关键帧姿态 [dx,dy,sx,sy]
        self._prepare_pending = False

        self._build_ui()
        # 参数/语言一变 → 防抖重建内嵌时间轴预览
        for v in self.adv_vars.values():
            v.trace_add("write", self._on_params_changed)
        self.language.trace_add("write", self._on_params_changed)
        self._load_settings()
        # 按实际内容确定窗口大小，避免高级参数面板被裁切
        root.update_idletasks()
        _sw = root.winfo_screenwidth()
        _sh = root.winfo_screenheight()
        _w = min(root.winfo_reqwidth(), int(_sw * 0.92))
        _h = min(root.winfo_reqheight(), int(_sh * 0.88))
        root.geometry(f"{_w}x{_h}")
        # 最小尺寸固定成可用的下限，不跟着内容膨胀（内容由滚动条兜底）
        root.minsize(min(880, _w), min(560, _h))
        root.resizable(True, True)
        if _DND_AVAILABLE:
            root.drop_target_register(DND_FILES)
            root.dnd_bind("<<Drop>>", self._on_drop)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.after(120, self._poll_queue)

    # ---------------- UI 构建 ----------------

    def _build_ui(self):
        _apply_flat_style(self.root)
        sub = FLAT["sub"]
        accent = FLAT["accent"]

        top = ttk.Frame(self.root, padding=(16, 10, 16, 0))
        top.pack(fill="x")
        title_row = ttk.Frame(top)
        title_row.pack(fill="x")
        ttk.Label(
            title_row,
            text="自动对口型动画生成器",
            font=("Microsoft YaHei UI", 16, "bold"),
        ).pack(side="left")
        ttk.Button(title_row, text="① 选择整个项目文件夹（推荐）",
                   command=self._pick_project).pack(side="right")
        ttk.Label(
            top,
            text="整图切换：character.png + character_a/i/u/e/o.png；贴嘴模式：mouth/ 文件夹；也支持「miku睁眼张嘴a.png」式中文命名（详见 README）",
            foreground=sub,
        ).pack(anchor="w", pady=(2, 0))

        ttk.Separator(self.root).pack(fill="x", pady=6, padx=12)

        # ---- 左右分栏：左=素材与参数（可滚动），右=常驻时间轴面板 ----
        pw = tk.PanedWindow(self.root, orient="horizontal", sashwidth=5,
                            bd=0, bg="#e4e6ea")
        # 注意：这里先不 pack。底部按钮/进度/日志要先占位，
        # 否则 expand 的分栏会把它们挤成 1px（曾导致"导出按钮按不到"）。

        # 左栏滚动容器：窗口变矮/展开高级参数时内容可滚动，不被遮挡
        left_wrap = ttk.Frame(pw)
        left_canvas = tk.Canvas(left_wrap, highlightthickness=0, bd=0,
                                bg="#f4f5f7")
        left_scroll = ttk.Scrollbar(left_wrap, orient="vertical",
                                    command=left_canvas.yview)
        left_hscroll = ttk.Scrollbar(left_wrap, orient="horizontal",
                                     command=left_canvas.xview)
        left_canvas.configure(yscrollcommand=left_scroll.set,
                              xscrollcommand=left_hscroll.set)
        left_scroll.pack(side="right", fill="y")
        left_hscroll.pack(side="bottom", fill="x")
        left_canvas.pack(side="left", fill="both", expand=True)
        left = ttk.Frame(left_canvas)
        left_win = left_canvas.create_window((0, 0), window=left, anchor="nw")

        def _sync_scroll_region(_e=None):
            left_canvas.configure(scrollregion=left_canvas.bbox("all"))

        def _sync_inner_width(e):
            # 内容比视口宽时允许横向滚动（参数变长不会被截断）
            try:
                need = max(left.winfo_reqwidth(), e.width)
            except tk.TclError:
                need = e.width
            left_canvas.itemconfigure(left_win, width=need)

        left.bind("<Configure>", _sync_scroll_region)
        left_canvas.bind("<Configure>", _sync_inner_width)

        def _on_wheel(e):
            left_canvas.yview_scroll(int(-e.delta / 120), "units")

        # 滚轮只在左栏悬停时接管，不影响右栏/日志
        left_canvas.bind("<Enter>",
                         lambda e: left_canvas.bind_all("<MouseWheel>", _on_wheel))
        left_canvas.bind("<Leave>",
                         lambda e: left_canvas.unbind_all("<MouseWheel>"))

        right = ttk.Frame(pw, padding=(6, 0, 4, 0))
        pw.add(left_wrap, minsize=400, stretch="never")
        pw.add(right, minsize=360, stretch="always")

        files = ttk.LabelFrame(left, text="② 选择素材 / 直接把文件拖到窗口上",
                               padding=(8, 4))
        files.pack(fill="x", padx=4)

        # ---- 口型合成方式（明显的两段式切换）----
        self.mode_var = tk.StringVar(value=self.spec.get("mode", "overlay"))
        mode_box = ttk.LabelFrame(files, text="口型合成方式（可随时切换）",
                                   padding=(6, 4))
        mode_box.pack(fill="x", pady=(0, 6))
        mode_row = ttk.Frame(mode_box)
        mode_row.pack(fill="x")
        ttk.Radiobutton(
            mode_row, text="① 贴嘴模式（1 张立绘 + 小嘴图，最省素材）",
            value="overlay", variable=self.mode_var,
            style="Toolbutton", command=lambda: self._set_mode("overlay")
        ).pack(side="left", padx=(0, 8))
        ttk.Radiobutton(
            mode_row, text="② 整图切换（每个口型一张完整立绘）",
            value="swap", variable=self.mode_var,
            style="Toolbutton", command=lambda: self._set_mode("swap")
        ).pack(side="left")
        # 贴嘴模式的嘴部微调（只在贴嘴模式有意义）
        mouth_tune = ttk.Frame(mode_box)
        mouth_tune.pack(fill="x", pady=(4, 0))
        ttk.Label(mouth_tune, text="嘴部微调：").pack(side="left")
        for _k, _lab, _w in (("mouth_scale", "整体", 5),
                             ("mouth_stretch_x", "宽%", 4),
                             ("mouth_stretch_y", "高%", 4),
                             ("mouth_rotation", "旋转°", 4)):
            ttk.Label(mouth_tune, text=_lab).pack(side="left", padx=(6, 2))
            ttk.Entry(mouth_tune, textvariable=self.adv_vars[_k],
                      width=_w).pack(side="left")
        ttk.Checkbutton(mouth_tune, text="左右镜像",
                        variable=self.adv_vars["mouth_mirror"]).pack(side="left", padx=6)
        mouth_ops = ttk.Frame(mode_box)
        mouth_ops.pack(fill="x", pady=(3, 0))
        ttk.Button(mouth_ops, text="选中嘴巴（出现变换框）",
                   command=self._start_mouth_pick).pack(side="left", padx=(6, 0))
        ttk.Button(mouth_ops, text="逐口型大小...",
                   command=self._open_mouth_scales).pack(side="left", padx=(6, 0))
        ttk.Label(mode_box,
                  text="贴嘴模式下嘴会跟随呼吸/弹跳/转向一起动；镜像用于「嘴画在左脸、要贴到右脸」的情况。",
                  foreground=sub, font=("Microsoft YaHei UI", 8)
                  ).pack(anchor="w", pady=(2, 0))

        rows = [
            ("character", "人物立绘 character.png", self._pick_character),
            ("mouth", "口型素材（mouth/ 或 character_X.png）", self._pick_mouth),
            ("midi", "乐谱文件（MIDI / UST / USTX）", self._pick_midi),
            ("audio", "音频文件（会合成进 MP4 校验）", self._pick_audio),
            ("subtitle", "字幕/歌词文件 .srt/.vtt/.lrc（可选）", self._pick_subtitle),
        ]
        for key, label, cmd in rows:
            row = ttk.Frame(files)
            row.pack(fill="x", pady=1)
            ttk.Label(row, text=label, width=30, anchor="w").pack(side="left")
            ttk.Label(row, textvariable=self.vars[key], width=26, anchor="w",
                      foreground=accent).pack(side="left")
            ttk.Button(row, text="✕", width=3,
                       command=lambda k=key: self._clear_file(k)
                       ).pack(side="right", padx=(0, 4))
            ttk.Button(row, text="选择...", command=cmd).pack(side="right")

        ttk.Label(files, text="纯音频识别（无乐谱/字幕）需要 WhisperX 环境，"
                              "图形界面不提供；请提供乐谱或字幕文件（命令行仍可用 --audio）。",
                  foreground=sub, font=("Microsoft YaHei UI", 8)).pack(anchor="w", padx=2)

        # 自定义口型行
        crow = ttk.Frame(files)
        crow.pack(fill="x", pady=1)
        ttk.Label(crow, text="自定义口型（任意命名，可帧覆盖）",
                  width=30, anchor="w").pack(side="left")
        ttk.Label(crow, textvariable=self.custom_shapes_var, width=30,
                  anchor="w", foreground=accent).pack(side="left")
        ttk.Button(crow, text="管理...", command=self._manage_custom_shapes
                   ).pack(side="right")

        # ---- 效果预设（新手一键；进阶展开下方高级参数自调）----
        preset_row = ttk.LabelFrame(
            left, text="③ 效果预设（一键套用动画与口型手感）", padding=(8, 4))
        preset_row.pack(fill="x", padx=4, pady=(6, 0))
        self.preset_var = tk.StringVar(value="")
        self.preset_box = ttk.Combobox(preset_row, textvariable=self.preset_var,
                                       state="readonly", width=24)
        self.preset_box.pack(side="left")
        self.preset_box.bind("<<ComboboxSelected>>",
                             lambda e: self._apply_preset(self.preset_var.get()))
        ttk.Button(preset_row, text="存为预设",
                   command=self._save_preset).pack(side="left", padx=4)
        ttk.Button(preset_row, text="导入",
                   command=self._import_preset).pack(side="left")
        ttk.Button(preset_row, text="删除",
                   command=self._delete_preset).pack(side="left", padx=4)

        # ---- 高级参数折叠开关（默认收起，进阶点开）----
        self.adv_collapsed = tk.BooleanVar(value=True)
        self.adv_toggle_btn = ttk.Button(
            left, text="▸ 高级参数（点击展开，进阶用）",
            command=self._toggle_adv)
        self.adv_toggle_btn.pack(fill="x", padx=4, pady=(8, 0))

        # ---- 高级参数面板（分组：动画 / 口型时序 / 眨眼 / 渲染高级）----
        def adv_entry(parent, key, label, width=6):
            cell = ttk.Frame(parent)
            cell.pack(side="left", padx=(6, 2), pady=1)
            ttk.Label(cell, text=label).pack(side="left")
            ttk.Entry(cell, textvariable=self.adv_vars[key],
                      width=width).pack(side="left", padx=(3, 0))

        def adv_rows(parent, rows):
            for row in rows:
                line = ttk.Frame(parent)
                line.pack(fill="x")
                for key, label in row:
                    adv_entry(line, key, label)

        adv_container = ttk.Frame(left)

        # ===== 动画区 =====
        # ===== 动画区：每种效果一组，参数各自归类 =====
        def anim_group(title):
            g = ttk.LabelFrame(adv_container, text=title, padding=(8, 4))
            return g

        # ① 呼吸
        g_breath = anim_group("动画 · 呼吸")
        ttk.Checkbutton(
            g_breath, text="启用呼吸（轻微缩放）",
            variable=self.adv_vars["breath_enabled"]).pack(anchor="w", padx=6)
        ttk.Checkbutton(
            g_breath, text="呼吸时双脚固定（脚不动）",
            variable=self.adv_vars["breath_ground"]).pack(anchor="w", padx=6)
        adv_rows(g_breath, [[
            ("breath", "呼吸缩放幅度"), ("breath_period", "呼吸周期(秒)"),
            ("breath_min_gap", "呼吸最短停顿(秒)")]])
        self.breath_suggest_var = tk.StringVar(value="")
        self.breath_suggest_lbl = tk.Label(
            g_breath, textvariable=self.breath_suggest_var,
            foreground=FLAT["accent"], cursor="hand2",
            font=("Microsoft YaHei UI", 9))
        self.breath_suggest_lbl.pack(anchor="w", padx=6, pady=(2, 0))
        self.breath_suggest_lbl.bind(
            "<Button-1>", lambda e: self._apply_suggestion("breath_min_gap"))

        # ② 说话弹跳
        g_bounce = anim_group("动画 · 说话弹跳")
        ttk.Checkbutton(
            g_bounce, text="启用说话弹跳（发音时立绘 Q 弹）",
            variable=self.adv_vars["bounce_enabled"]).pack(anchor="w", padx=6)
        row_b = ttk.Frame(g_bounce)
        row_b.pack(fill="x")
        ttk.Label(row_b, text="模式：").pack(side="left", padx=(6, 0))
        ttk.Combobox(
            row_b, textvariable=self.adv_vars["bounce_mode"], state="readonly",
            width=10, values=["有音符时弹跳", "持续弹跳"]).pack(side="left")
        ttk.Checkbutton(
            row_b, text="弹跳时双脚固定（转为拉伸）",
            variable=self.adv_vars["bounce_ground"]).pack(side="left", padx=12)
        adv_rows(g_bounce, [
            [("bounce_amp", "弹跳幅度(像素)"), ("bounce_freq", "弹跳频率(Hz)"),
             ("bounce_decay", "长句收敛(0=全程弹)")],
            [("bounce_squash", "纵向挤压幅度"),
             ("bounce_squash_h", "横向挤压幅度(0=不动,负值同相)")],
            [("bounce_lead", "预弹跳提前量(秒)"), ("bounce_release", "弹跳余振(秒)"),
             ("bounce_bridge", "弹跳连贯间隙(秒)"), ("bounce_attack", "弹跳渐入(秒)")],
        ])
        self.freq_suggest_var = tk.StringVar(value="")
        self.freq_suggest_lbl = tk.Label(
            g_bounce, textvariable=self.freq_suggest_var,
            foreground=FLAT["accent"], cursor="hand2",
            font=("Microsoft YaHei UI", 9))
        self.freq_suggest_lbl.pack(anchor="w", padx=6, pady=(2, 0))
        self.freq_suggest_lbl.bind(
            "<Button-1>", lambda e: self._apply_suggestion("bounce_freq"))

        # ③ 陀螺转
        g_spin = anim_group("动画 · 陀螺转")
        ttk.Checkbutton(
            g_spin, text="启用陀螺转（绕垂直轴持续旋转，背面自动镜像）",
            variable=self.adv_vars["spin_enabled"]).pack(anchor="w", padx=6)
        adv_rows(g_spin, [[("spin_period", "陀螺转周期(秒)")]])

        # ④ 双关键帧
        g_kf = anim_group("动画 · 双关键帧")
        ttk.Checkbutton(
            g_kf, text="启用双关键帧动画（在右侧预览画面上拖立绘调姿态）",
            variable=self.adv_vars["kf_enabled"]).pack(anchor="w", padx=6)
        row_kf = ttk.Frame(g_kf)
        row_kf.pack(fill="x")
        ttk.Label(row_kf, text="缓动：").pack(side="left", padx=(6, 0))
        ttk.Combobox(
            row_kf, textvariable=self.adv_vars["kf_ease"], state="readonly",
            width=11, values=["linear", "ease_in_out", "ease_out"]
        ).pack(side="left", padx=(3, 8))
        ttk.Button(row_kf, text="设为A关键帧",
                   command=lambda: self._set_kf_point("a")).pack(side="left", padx=2)
        ttk.Button(row_kf, text="设为B关键帧",
                   command=lambda: self._set_kf_point("b")).pack(side="left", padx=2)
        ttk.Button(row_kf, text="清除关键帧",
                   command=self._clear_kf_points).pack(side="left", padx=2)
        adv_rows(g_kf, [[("kf_period", "关键帧周期(秒)"),
                         ("kf_amp", "关键帧幅度(%)")]])

        # ⑤ 音频响应
        g_pulse = anim_group("动画 · 音频响应")
        ttk.Checkbutton(
            g_pulse, text="启用音频响应（音量越大，目标动画越强；需选音频文件）",
            variable=self.adv_vars["pulse_enabled"]).pack(anchor="w", padx=6)
        row_p = ttk.Frame(g_pulse)
        row_p.pack(fill="x")
        ttk.Label(row_p, text="驱动目标：").pack(side="left", padx=(6, 0))
        ttk.Combobox(
            row_p, textvariable=self.adv_vars["pulse_target"], state="readonly",
            width=10, values=["弹跳幅度", "旋转速度", "整体缩放"]
        ).pack(side="left")
        adv_rows(g_pulse, [[("pulse_gain", "音频响应增益(%)"),
                            ("pulse_smooth", "平滑窗(毫秒)")]])

        # ⑥ 红温（连续发声 → 拉伸 + 变红 + Q 弹回弹）—— 默认隐藏
        g_heat = None
        if ENABLE_HEAT_FEATURE:
            g_heat = anim_group("动画 · 红温（连续发声久了会气红并横向拉伸）")

            ttk.Checkbutton(
                g_heat, text="启用红温",
                variable=self.adv_vars["heat_enabled"]).pack(anchor="w", padx=6)
            adv_rows(g_heat, [
                [("heat_min_dur", "长乐句最短时长(秒)"), ("heat_gap", "间断判定(秒)"),
                 ("heat_lead", "结尾前多少秒到最红")],
                [("heat_hold", "最红后保持(秒)"), ("heat_stretch", "最大横向拉伸(%)"),
                 ("heat_color_max", "红度上限(%)")],
                [("heat_release", "回弹时长(秒)"), ("heat_overshoot", "回弹过冲(%)")],
            ])
            self.heat_hint_var = tk.StringVar(value="")
            self.heat_hint_lbl = tk.Label(
                g_heat, textvariable=self.heat_hint_var,
                foreground=FLAT["accent"], cursor="hand2",
                font=("Microsoft YaHei UI", 9), justify="left", wraplength=560)
            self.heat_hint_lbl.pack(anchor="w", padx=6, pady=(2, 0))
            self.heat_hint_lbl.bind(
                "<Button-1>", lambda e: self._apply_heat_suggestion())
            ttk.Label(g_heat,
                      text="以下勾选=红温期间照常叠加；不勾=红温期间让位（呼吸默认让位，带 0.3 秒淡出）",
                      foreground=sub, font=("Microsoft YaHei UI", 8)).pack(anchor="w", padx=6)
            stack_row = ttk.Frame(g_heat)
            stack_row.pack(fill="x")
            for key, label in (("heat_stack_breath", "呼吸"),
                               ("heat_stack_bounce", "弹跳"),
                               ("heat_stack_spin", "陀螺转"),
                               ("heat_stack_kf", "关键帧"),
                               ("heat_stack_pulse", "音频响应")):
                ttk.Checkbutton(stack_row, text="叠加" + label,
                                variable=self.adv_vars[key]).pack(side="left", padx=4)

        # ===== 口型时序区 =====
        adv_time = ttk.LabelFrame(adv_container, text="口型时序区", padding=(8, 4))
        adv_rows(adv_time, [
            [("cons_lead", "声母短帧(秒)"), ("glide_lead", "滑音短帧(秒)"),
             ("coda_close", "韵尾收口(秒)"), ("gap_thresh", "间隙闭口阈值(秒)")],
            [("min_seg", "最短口型片段(秒)"),
             ("time_offset", "整体偏移(秒，负=提前)"),
             ("time_scale", "速度倍率(%)")],
        ])
        # 同元音变化：长音 / 相同元音连读时自动换用同元音的另一张图
        ttk.Checkbutton(
            adv_time, text="同元音变化（长音、相同元音连读时自动换口型）",
            variable=self.adv_vars["vowel_variant"]).pack(anchor="w", padx=6)
        vv_row = ttk.Frame(adv_time)
        vv_row.pack(fill="x")
        adv_entry(vv_row, "variant_min_dur", "长音阈值(秒)", width=5)
        adv_entry(vv_row, "variant_switch_at", "切换位置(%)", width=4)
        self.variant_hint_var = tk.StringVar(value="")
        ttk.Label(adv_time, textvariable=self.variant_hint_var,
                  foreground=sub, font=("Microsoft YaHei UI", 8),
                  wraplength=520, justify="left").pack(anchor="w", padx=6,
                                                       pady=(2, 2))

        # ===== 眨眼设置区 =====
        adv_blink = ttk.LabelFrame(adv_container, text="眨眼设置区", padding=(8, 4))
        adv_rows(adv_blink, [
            [("blink_min", "眨眼最小间隔(秒)"), ("blink_max", "眨眼最大间隔(秒)"),
             ("blink_dur", "眨眼时长(秒)")],
        ])
        ttk.Checkbutton(
            adv_blink,
            text="随机眨眼（开=每次渲染节奏都不同；关=按固定间隔，取最小/最大间隔的中间值）",
            variable=self.adv_vars["blink_random"]).pack(anchor="w", padx=6,
                                                        pady=(3, 0))

        # ===== 渲染高级区 =====
        adv_render = ttk.LabelFrame(adv_container, text="渲染高级区", padding=(8, 4))
        adv_rows(adv_render, [
            [("fps", "帧率 fps"), ("mouth_scale", "口型缩放"),
             ("char_scale", "立绘缩放"), ("tail", "结尾留白(秒)")],
            [("char_dx", "立绘水平偏移(px)"), ("char_dy", "立绘垂直偏移(px)")],
        ])
        rr = ttk.Frame(adv_render)
        rr.pack(fill="x", pady=(3, 0))
        ttk.Label(rr, text="歌词语言：").pack(side="left", padx=(6, 0))
        ttk.Combobox(
            rr, textvariable=self.language, state="readonly", width=7,
            values=["auto", "zh", "ja", "en"],
        ).pack(side="left", padx=(3, 12))
        ttk.Label(rr, text="输出格式：").pack(side="left")
        ttk.Combobox(
            rr, textvariable=self.format, state="readonly", width=26,
            values=list(FORMAT_OPTIONS.keys()),
        ).pack(side="left", padx=(3, 12))
        ttk.Label(rr, text="背景：").pack(side="left")
        ttk.Combobox(
            rr, textvariable=self.adv_vars["bg_style"],
            state="readonly", width=6,
            values=["深色", "浅色", "透明"],
        ).pack(side="left", padx=(3, 12))
        ttk.Label(rr, text="渲染质量：").pack(side="left")
        ttk.Combobox(
            rr, textvariable=self.adv_vars["render_quality"], state="readonly",
            width=18, values=["标准（快，推荐）", "高质量（慢 3 倍以上）"],
        ).pack(side="left", padx=(3, 0))
        ttk.Checkbutton(
            adv_render, text="GPU 渲染（实验性，仅 MP4；失败自动回退 CPU）",
            variable=self.adv_vars["gpu"]).pack(anchor="w", padx=6)
        ttk.Checkbutton(
            adv_render, text="输出文件已存在时先询问（关=自动改名，不覆盖）",
            variable=self.adv_vars["ask_overwrite"]).pack(anchor="w", padx=6)

        # 高级参数面板折叠管理（默认收起）
        panels = [g_breath, g_bounce, g_spin, g_kf, g_pulse]
        if g_heat is not None:
            panels.append(g_heat)
        panels += [adv_time, adv_blink, adv_render]
        for i, p in enumerate(panels):
            p.pack(fill="x", padx=2, pady=(4 if i == 0 else 2, 0))
        self.adv_panels = [adv_container]
        self._apply_adv_collapse()
        self._refresh_preset_list()

        # ---- 右栏：常驻时间轴面板（素材就绪后自动加载） ----
        from timeline_editor import TimelinePanel
        self.timeline_panel = TimelinePanel(right, self)
        self.timeline_panel.pack(fill="both", expand=True)

        # ---- 底部通栏：全部 side="bottom"（先 pack 的贴最底）----
        # 从下往上：日志 → 状态 → 进度 → 按钮 → 输出路径
        # 最后才 pack 左右分栏，它只吃剩余空间，不会挤掉这些控件
        self.log_box = tk.Text(
            self.root, height=5, width=92, state="disabled",
            font=("Consolas", 9), background="#fbfbfc",
            foreground="#3a3f45", relief="flat",
            highlightthickness=1, highlightbackground=FLAT["border"],
            highlightcolor=FLAT["border"])
        self.log_box.pack(side="bottom", padx=12, pady=(4, 10), fill="x")

        ttk.Label(self.root, textvariable=self.status_var,
                  padding=(14, 2)).pack(side="bottom", anchor="w")

        self.progress = ttk.Progressbar(self.root, maximum=1.0, value=0)
        self.progress.pack(side="bottom", fill="x", padx=12)

        action = ttk.Frame(self.root, padding=(14, 0, 14, 6))
        action.pack(side="bottom", fill="x")
        self.start_btn = ttk.Button(action, text="③ 开始生成", style="Accent.TButton",
                                    command=lambda: self._start(False))
        self.start_btn.pack(side="left")
        self.cancel_btn = ttk.Button(action, text="取消", state="disabled",
                                     command=self._cancel)
        self.cancel_btn.pack(side="left", padx=8)
        self.open_btn = ttk.Button(action, text="打开输出文件夹", state="disabled",
                                   command=self._open_output)
        self.open_btn.pack(side="right")
        self.preview_btn = ttk.Button(action, text="预览成片", state="disabled",
                                      command=self._preview_output)
        self.preview_btn.pack(side="right", padx=8)
        self.quick_btn = ttk.Button(action, text="快速预览（低画质）",
                                    command=lambda: self._start(True))
        self.quick_btn.pack(side="right")

        out_row = ttk.Frame(self.root, padding=(14, 6, 14, 4))
        out_row.pack(side="bottom", fill="x")
        ttk.Label(out_row, text="输出文件：").pack(side="left")
        ttk.Label(out_row, textvariable=self.output_var, width=52, anchor="w",
                  foreground=accent).pack(side="left")
        ttk.Button(out_row, text="另存为...", command=self._pick_output).pack(side="right")

        # 主体分栏：最后 pack，填充剩余空间
        pw.pack(fill="both", expand=True, padx=8)

    # ---------------- 设置持久化（记住上次的素材与参数） ----------------

    def _settings_snapshot(self) -> dict:
        snap = {
            "language": self.language.get(),
            "format": self.format.get(),
            "adv_collapsed": self.adv_collapsed.get(),
            "advanced": {k: v.get() for k, v in self.adv_vars.items()},
            "spec": {
                "character": self.spec.get("character"),
                "mouth": self.spec.get("mouth"),
                "midi": self.spec.get("midi"),
                "audio": self.spec.get("audio"),
                "subtitle": self.spec.get("subtitle"),
                "eyes": self.spec.get("eyes"),
                "blink": self.spec.get("blink"),
                "mode": self.spec.get("mode"),
                "full_shapes": self.spec.get("full_shapes"),
                "closed_eye_shapes": self.spec.get("closed_eye_shapes"),
                "custom_shapes": self.spec.get("custom_shapes"),
            },
            "keyframe": dict(self.kf_points),
        }
        panel = getattr(self, "timeline_panel", None)
        if panel is not None and panel.has_project():
            snap["overrides"] = panel.overrides.to_json()
        return snap

    def _save_settings(self):
        try:
            SETTINGS_PATH.write_text(
                json.dumps(self._settings_snapshot(),
                           ensure_ascii=False, indent=2),
                encoding="utf-8")
        except Exception:
            pass

    def _load_settings(self):
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except Exception:
            return
        try:
            # 高级参数
            for k, v in (data.get("advanced") or {}).items():
                if k in self.adv_vars:
                    try:
                        self.adv_vars[k].set(v)
                    except tk.TclError:
                        pass
            if data.get("language") in ("auto", "zh", "ja", "en"):
                self.language.set(data["language"])
            fmt = data.get("format")
            # 旧版本格式名兼容
            aliases = {
                "透明 MOV (.mov)": "透明 MOV·ProRes 高质量大体积 (.mov)",
                "透明 WebM (.webm)": "WebM (.webm，内置ffmpeg不支持其透明)",
            }
            fmt = aliases.get(fmt, fmt)
            if fmt in FORMAT_OPTIONS:
                self.format.set(fmt)

            # 素材路径（文件还在才恢复）
            spec = data.get("spec") or {}
            restored = []
            for k in ("character", "mouth", "midi", "audio", "eyes", "subtitle"):
                v = spec.get(k)
                if v and Path(v).exists():
                    self.spec[k] = v
                    restored.append(k)
            if spec.get("mode") in ("overlay", "swap"):
                self.spec["mode"] = spec["mode"]
            for k in ("full_shapes", "closed_eye_shapes"):
                mp = spec.get(k)
                if isinstance(mp, dict):
                    ok = {s: p for s, p in mp.items() if Path(p).exists()}
                    self.spec[k] = ok or None
            for k in restored:
                if not (k == "mouth" and self.spec.get("mode") == "swap"):
                    self.vars[k].set(Path(self.spec[k]).name)
            if isinstance(data.get("adv_collapsed"), bool):
                self.adv_collapsed.set(data["adv_collapsed"])
                self._apply_adv_collapse()
            if restored:
                self._refresh_mouth_status()
                self._auto_output()
                self._append_log("已恢复上次的素材与参数设置。")
            # 恢复自定义口型（过滤失效路径）
            cs = spec.get("custom_shapes")
            if isinstance(cs, dict):
                cs = {k: v for k, v in cs.items() if Path(v).exists()}
                self.spec["custom_shapes"] = cs or None
                self.custom_shapes_var.set(f"{len(cs)} 个" if cs else "0 个")
            # 恢复双关键帧姿态
            kf = data.get("keyframe")
            if isinstance(kf, dict):
                for k in ("a", "b"):
                    v = kf.get(k)
                    if isinstance(v, list) and len(v) == 4:
                        self.kf_points[k] = [float(x) for x in v]
            # 覆盖表：等素材自动加载完成后挂上
            ovs = data.get("overrides")
            if ovs:
                self._pending_settings_overrides = ovs
            self._maybe_prepare_embedded()
        except Exception:
            pass

    def _on_close(self):
        panel = getattr(self, "timeline_panel", None)
        if panel is not None:
            panel.shutdown()
        self._save_settings()
        self.root.destroy()

    # ---------------- 文件选择 ----------------

    # ---------------- 预设 ----------------

    def _all_presets(self) -> dict:
        allp = dict(BUILTIN_PRESETS)
        allp.update(load_user_presets())
        return allp

    def _refresh_preset_list(self):
        user = set(load_user_presets())
        names = list(BUILTIN_PRESETS) + sorted(user)
        self.preset_box.configure(values=names)
        cur = self.preset_var.get()
        if cur and cur not in names:
            self.preset_var.set("")

    def _apply_preset(self, name: str):
        preset = self._all_presets().get(name)
        if not preset:
            return
        for k in PRESET_KEYS:
            if k in preset and k in self.adv_vars:
                try:
                    self.adv_vars[k].set(preset[k])
                except tk.TclError:
                    pass
        self.status_var.set(f"已套用预设：{name}")
        self._append_log(f"已套用预设：{name}")
        self._save_settings()

    def _save_preset(self):
        name = simpledialog.askstring("存为预设", "预设名称：", parent=self.root)
        if not name or not name.strip():
            return
        name = name.strip()
        if name in BUILTIN_PRESETS:
            messagebox.showinfo("提示", "该名称是内置预设，请换个名字")
            return
        data = {}
        for k in PRESET_KEYS:
            if k in self.adv_vars:
                v = self.adv_vars[k].get()
                data[k] = v
        user = load_user_presets()
        user[name] = data
        save_user_presets(user)
        self._refresh_preset_list()
        self.preset_var.set(name)
        self.status_var.set(f"预设已保存：{name}")

    def _import_preset(self):
        p = filedialog.askopenfilename(
            title="导入预设文件",
            filetypes=[("预设 JSON", "*.json")])
        if not p:
            return
        try:
            data = json.loads(Path(p).read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("不是预设文件")
            # 兼容两种格式：{name: {...}} 或直接 {...参数...}
            user = load_user_presets()
            n = 0
            for name, vals in data.items():
                if isinstance(vals, dict):
                    user[str(name)] = {k: v for k, v in vals.items()
                                       if k in PRESET_KEYS}
                    n += 1
            if n == 0 and any(k in data for k in PRESET_KEYS):
                name = simpledialog.askstring(
                    "导入预设", "这个文件是一组参数，请给它起个名字：",
                    parent=self.root)
                if name and name.strip():
                    user[name.strip()] = {k: v for k, v in data.items()
                                          if k in PRESET_KEYS}
                    n = 1
            save_user_presets(user)
            self._refresh_preset_list()
            self.status_var.set(f"已导入 {n} 个预设")
        except Exception as exc:
            messagebox.showerror("导入失败", str(exc))

    def _delete_preset(self):
        name = self.preset_var.get()
        if not name:
            return
        if name in BUILTIN_PRESETS:
            messagebox.showinfo("提示", "内置预设不能删除")
            return
        user = load_user_presets()
        if name not in user:
            return
        if not messagebox.askyesno("删除预设", f"确定删除预设「{name}」？"):
            return
        user.pop(name)
        save_user_presets(user)
        self._refresh_preset_list()
        self.preset_var.set("")

    # ---------------- 高级参数折叠 ----------------

    def _toggle_adv(self):
        self.adv_collapsed.set(not self.adv_collapsed.get())
        self._apply_adv_collapse()
        self._save_settings()

    def _apply_adv_collapse(self):
        collapsed = self.adv_collapsed.get()
        for p in getattr(self, "adv_panels", []):
            if collapsed:
                p.pack_forget()
            else:
                p.pack(fill="x", padx=4, pady=(4, 0))
        self.adv_toggle_btn.configure(
            text="▾ 收起高级参数" if not collapsed
            else "▸ 高级参数（点击展开，进阶用）")

    # ---------------- 双关键帧 ----------------

    def _set_kf_point(self, which: str):
        pose = list(self.timeline_panel.kf_pose)
        self.kf_points[which] = pose
        self.status_var.set(
            f"已记录 {which.upper()} 关键帧：dx={pose[0]:.0f} dy={pose[1]:.0f} "
            f"sx={pose[2]:.2f} sy={pose[3]:.2f}")
        self._append_log(self.status_var.get())
        self._save_settings()
        self._maybe_prepare_embedded(force=True)

    def _clear_kf_points(self):
        self.kf_points = {"a": None, "b": None}
        self.timeline_panel.kf_pose = [0.0, 0.0, 1.0, 1.0]
        self.status_var.set("已清除 A/B 关键帧")
        self._save_settings()
        self._maybe_prepare_embedded(force=True)

    def _manage_custom_shapes(self):
        if not self.spec.get("character"):
            messagebox.showerror("缺少素材", "请先选择人物立绘。")
            return
        CustomShapesDialog(self.root, self)

    def _on_custom_shapes_changed(self):
        n = len(self.spec.get("custom_shapes") or {})
        self.custom_shapes_var.set(f"{n} 个" if n else "0 个")
        self._maybe_prepare_embedded(force=True)
        self._save_settings()

    def _clear_file(self, key):
        """取消选择某项素材，并按剩余素材刷新预览面板状态。"""
        if not self.spec.get(key):
            return
        self.spec[key] = None
        self.vars[key].set("未选择")
        self._append_log(f"已取消选择 [{key}]")
        if key == "mouth":
            self.spec["full_shapes"] = None
            self.spec["closed_eye_shapes"] = None
            self._refresh_mouth_status()
        self._auto_output()
        self._refresh_preview_state()
        self._save_settings()

    def _refresh_preview_state(self):
        """素材变化后，让右侧预览面板落到正确的状态。"""
        has_visual = self.spec.get("character") and self.spec.get("mouth")
        has_seq = (self.spec.get("midi") or self.spec.get("subtitle")
                   or (self.spec.get("audio") and whisperx_available()))
        if has_visual and has_seq:
            self._maybe_prepare_embedded(force=True)
        elif has_visual:
            self._load_demo_preview()
        else:
            self.timeline_panel.reset()

    def _set(self, key, path):
        self.spec[key] = path
        self.vars[key].set(Path(path).name if path else "未选择")
        if path:
            self._append_log(f"已选择 [{key}]: {path}")
        self._auto_output()
        self._maybe_prepare_embedded()

    def _apply_scanned(self, found: dict):
        """把扫描结果整体套用到当前工程。

        注意：**没有的素材要清空**，不能因为新文件夹里没有 eyes_closed.png
        就把上一个项目的闭眼图继续叠在脸上（曾导致"两张闭眼"的残留 bug）。
        """
        for k in ("character", "mouth", "midi", "audio", "eyes", "subtitle"):
            v = found.get(k)
            self.spec[k] = v
            if k == "mouth" and found.get("mode") == "swap":
                continue  # 口型行状态由 _refresh_mouth_status 统一显示
            self.vars[k].set(Path(v).name if v else "")
        self.spec["mode"] = found.get("mode", "overlay")
        self.spec["full_shapes"] = found.get("full_shapes")
        self.spec["closed_eye_shapes"] = found.get("closed_eye_shapes")
        self.spec["blink"] = found.get("blink")
        # 换项目：旧工程的帧覆盖与自定义口型不再适用，一并清掉
        self.spec["overrides"] = None
        self.spec["custom_shapes"] = None
        if hasattr(self, "custom_shapes_var"):
            self.custom_shapes_var.set("0 个")
        self._refresh_mouth_status()
        # 识别结果一览：导入出问题时一眼看出是哪一项没对上
        try:
            mouth_n = len(detect_mouth_folder(Path(found["mouth"]))) if found.get("mouth") else 0
            self._append_log(
                "识别结果：立绘={}｜眨眼={}｜嘴零件={}个｜模式={}".format(
                    Path(found["character"]).name if found.get("character") else "未识别",
                    Path(found["blink"]).name if found.get("blink") else "无",
                    mouth_n,
                    "贴嘴" if found.get("mode") == "overlay" else "整图切换"))
            if not found.get("character"):
                self._append_log(
                    "没认出立绘：请把无嘴睁眼图命名为 character.png，"
                    "或命名为「角色名无嘴睁眼.png」；闭眼图命名为 character_blink.png")
            # 嘴型分辨率差异太大时提醒（归一化会放大小图，可能糊）
            if found.get("mouth"):
                from lipsync.renderer import Assets as _A
                try:
                    _cfg = build_config(dict(found, advanced={}), None, "auto")
                    _a = _A(_cfg)
                    low = [f"{n}（放大 {k:.1f} 倍）"
                           for n, k in getattr(_a, "mouth_upscale", {}).items() if k > 1.8]
                    if low:
                        self._append_log(
                            "提示：这些嘴型分辨率偏小，放大后可能糊，建议重导出更大尺寸："
                            + "、".join(low))
                except Exception:
                    pass
        except Exception:
            pass

    def _pick_project(self):
        folder = filedialog.askdirectory(title="选择项目文件夹")
        if not folder:
            return
        found = scan_project_folder(Path(folder))
        self._apply_scanned(found)
        if found.get("mode") == "swap":
            for s, path in sorted((found.get("full_shapes") or {}).items()):
                self._append_log(f"识别口型 {s}：{Path(path).name}")
            if found.get("closed_eye_shapes"):
                self._append_log("识别到闭眼立绘，眨眼时自动切换")
        if found.get("mode") == "overlay" and found.get("mouth"):
            try:
                shapes = detect_mouth_folder(Path(found["mouth"]))
            except Exception:
                shapes = {}
            missing = [x for x in ("A", "I", "U", "E", "O", "closed")
                       if x not in shapes]
            if missing:
                self._append_log(
                    "贴嘴模式缺少嘴零件：" + "、".join(missing)
                    + "（缺 closed 时闭嘴会用无嘴立绘代替）")
        self._auto_output()
        missing = [k for k in ("character", "mouth", "midi") if not self.spec[k]]
        if missing:
            messagebox.showwarning(
                "部分素材未找到",
                "该文件夹中没有找到：" + "、".join(missing)
                + "\n请按 README 的命名规则放好文件。",
            )
        self._maybe_prepare_embedded()

    def _pick_character(self):
        p = filedialog.askopenfilename(
            title="选择人物立绘（任意命名，会自动识别同组的立绘/眨眼图/嘴零件）",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.webp")])
        if not p:
            return
        # 优先按"整套素材"识别（贴嘴包或整图切换包）
        if self._apply_visual_pack(scan_project_folder(Path(p).parent)):
            return
        # 否则退回旧的单张/中文分组逻辑
        g = group_from_file(p)
        if g and g.get("character"):
            self._apply_group(g)
        else:
            self._set("character", p)
        eyes = Path(p).parent / "eyes_closed.png"
        if eyes.exists():
            self._set("eyes", str(eyes))

    def _pick_mouth(self):
        folder = filedialog.askdirectory(title="选择口型素材文件夹（含 a/i/u/e/o/closed）")
        if folder:
            shapes = detect_mouth_folder(Path(folder))
            if len(shapes) < 6:
                missing = [s for s in ("A", "I", "U", "E", "O", "closed") if s not in shapes]
                messagebox.showwarning(
                    "口型不全",
                    f"文件夹中缺少：{', '.join(missing)}\n请补齐后再生成。")
            self._set("mouth", folder)

    def _pick_midi(self):
        p = filedialog.askopenfilename(
            title="选择乐谱/工程文件", filetypes=[("MIDI / UTAU 工程", "*.mid *.midi *.ust *.ustx")])
        if p:
            self._set("midi", p)

    def _pick_audio(self):
        p = filedialog.askopenfilename(
            title="选择音频文件",
            filetypes=[("音频", "*.wav *.mp3 *.m4a *.flac *.ogg *.aac")])
        if p:
            self._set("audio", p)

    def _pick_audio(self):
        p = filedialog.askopenfilename(
            title="选择音频文件",
            filetypes=[("音频", "*.wav *.mp3 *.m4a *.flac *.ogg *.aac")])
        if p:
            self._set("audio", p)

    def _pick_subtitle(self):
        p = filedialog.askopenfilename(
            title="选择字幕文件",
            filetypes=[("字幕/歌词", "*.srt *.vtt *.lrc")])
        if p:
            self._set("subtitle", p)

    def _pick_output(self):
        ext = FORMAT_OPTIONS[self.format.get()][0]
        p = filedialog.asksaveasfilename(
            title="输出到哪里", defaultextension=ext,
            filetypes=[(self.format.get(), "*" + ext)])
        if p:
            self.output_customized = True
            self.output_var.set(p)

    # ---------------- 拖放 ----------------

    def _apply_visual_pack(self, found: dict) -> bool:
        """把一组视觉素材（立绘/眨眼图/嘴零件/闭眼立绘）整体套用。

        只动视觉素材，不碰乐谱、音频、字幕——拖一张图进来不该把歌换掉。
        返回 False 表示这组素材不完整（缺立绘或缺口型）。
        """
        if not found.get("character"):
            return False
        if not (found.get("mouth") or found.get("full_shapes")):
            return False
        self.spec["mode"] = found.get("mode", "overlay")
        self.spec["character"] = found["character"]
        self.spec["blink"] = found.get("blink")
        self.spec["mouth"] = found.get("mouth")
        self.spec["full_shapes"] = found.get("full_shapes")
        self.spec["closed_eye_shapes"] = found.get("closed_eye_shapes")
        self.spec["eyes"] = found.get("eyes")
        self.vars["character"].set(Path(self.spec["character"]).name)
        self._refresh_mouth_status()
        try:
            n = (len(detect_mouth_folder(Path(self.spec["mouth"])))
                 if self.spec.get("mouth") else 0)
        except Exception:
            n = 0
        self._append_log(
            "已识别素材包：立绘={}｜眨眼={}｜嘴零件={}个｜模式={}".format(
                Path(self.spec["character"]).name,
                Path(self.spec["blink"]).name if self.spec.get("blink") else "无",
                n, "贴嘴" if self.spec["mode"] == "overlay" else "整图切换"))
        return True

    def _on_drop(self, event):
        for raw in parse_drop_paths(event.data):
            p = Path(raw)
            if p.is_dir():
                # 拖文件夹：先按"整套素材"识别（立绘 + 眨眼 + 嘴零件）
                found_dir = scan_project_folder(p)
                if self._apply_visual_pack(found_dir):
                    for _k in ("midi", "audio", "subtitle"):
                        if found_dir.get(_k):
                            self.spec[_k] = found_dir[_k]
                            self.vars[_k].set(Path(found_dir[_k]).name)
                elif detect_mouth_folder(p):
                    # 只有嘴图、没有立绘：当成纯口型文件夹
                    self.spec["mode"] = "overlay"
                    self.spec["full_shapes"] = None
                    self._set("mouth", str(p))
                else:
                    self._apply_scanned(found_dir)
                continue
            ext = p.suffix.lower()
            if ext in (".mid", ".midi", ".ust", ".ustx"):
                self._set("midi", str(p))
            elif ext in (".srt", ".vtt", ".lrc"):
                self._set("subtitle", str(p))
            elif ext in AUDIO_EXTS:
                self._set("audio", str(p))
            elif ext in IMAGE_EXTS:
                # 拖一张图：先看它所在文件夹是不是一整套素材
                if not self._apply_visual_pack(scan_project_folder(p.parent)):
                    g = group_from_file(p)
                    if g and g.get("character"):
                        self._apply_group(g)
                    elif p.name == "eyes_closed.png":
                        self._set("eyes", str(p))
                    elif p.name == "character.png" or not self.spec["character"]:
                        self._set("character", str(p))
        self._auto_output()
        self._maybe_prepare_embedded()

    def _set_mode(self, mode: str):
        """切换「贴嘴 / 整图切换」。缺素材时拒绝并说明原因。"""
        if mode == self.spec.get("mode"):
            return
        if mode == "swap":
            if not (self.spec.get("full_shapes") or {}):
                messagebox.showinfo(
                    "还不能切到「整图切换」",
                    "整图切换需要每个口型一张完整立绘（character_a.png 等）。\n\n"
                    "请先用上面「口型素材」那一行选择整套立绘，再切回来。")
                self.mode_var.set(self.spec.get("mode", "overlay"))
                return
            self.spec["mode"] = "swap"
            self._append_log("已切换：整图切换（每个口型一张完整立绘）")
        else:
            mouth = self.spec.get("mouth")
            shapes = detect_mouth_folder(Path(mouth)) if mouth else {}
            if not shapes:
                messagebox.showinfo(
                    "还不能切到「贴嘴模式」",
                    "贴嘴模式需要一个小嘴素材文件夹，里面放：\n"
                    "a.png / i.png / u.png / e.png / o.png / closed.png\n\n"
                    "请先用「口型素材」那一行选择这个文件夹，再切回来。")
                self.mode_var.set(self.spec.get("mode", "swap"))
                return
            self.spec["mode"] = "overlay"
            self.spec["full_shapes"] = None
            self._append_log(f"已切换：贴嘴模式（识别到 {len(shapes)} 个嘴型）")
        self.mode_var.set(self.spec["mode"])
        self._refresh_mouth_status()
        self._on_params_changed()

    def _on_mouth_picked(self, x: float, y: float):
        """面板拖动嘴巴松手后回调：x/y 是原图坐标，写入侧车文件。"""
        panel = getattr(self, "timeline_panel", None)
        if panel is not None:
            panel.end_mouth_pick()
        p = self.spec.get("character")
        if not (p and Path(p).exists()):
            self.status_var.set("嘴部位置已更新（未保存：缺少立绘路径）")
            return
        try:
            with Image.open(p) as im:
                size = list(im.size)
            sidecar_path(p).write_text(
                json.dumps({"anchor_x": x, "anchor_y": y, "image_size": size},
                           ensure_ascii=False, indent=2),
                encoding="utf-8")
            self._append_log(f"嘴部位置已保存：({x:.0f}, {y:.0f})")
            self.status_var.set("嘴部位置已保存，下次打开自动套用")
        except Exception as e:
            self._append_log(f"保存嘴部位置失败：{e}")

    def _open_mouth_scales(self):
        """逐口型缩放：每个嘴型单独填百分比（相对全局大小）。"""
        mouth = self.spec.get("mouth")
        if not mouth:
            messagebox.showinfo("缺少口型素材", "请先选择口型素材。")
            return
        shapes = detect_mouth_folder(Path(mouth))
        if not shapes:
            messagebox.showinfo("没有识别到口型", "这个文件夹里没找到 a/i/u/e/o/closed 这类嘴图。")
            return
        try:
            cur = json.loads(self.adv_vars["mouth_scales"].get() or "{}")
            if not isinstance(cur, dict):
                cur = {}
        except Exception:
            cur = {}

        win = tk.Toplevel(self.root)
        win.title("逐口型大小（100 = 原始大小）")
        win.transient(self.root)
        vals: dict[str, tk.StringVar] = {}
        ttk.Label(win, text="不同嘴图原本大小差很多时，在这里单独放大/缩小；"
                            "只影响该口型，不影响其它。",
                  foreground="#666", wraplength=420).pack(padx=12, pady=(10, 6), anchor="w")
        body = ttk.Frame(win)
        body.pack(padx=12, pady=4, fill="x")
        for i, (name, path) in enumerate(sorted(shapes.items())):
            row = ttk.Frame(body)
            row.pack(fill="x", pady=2)
            ttk.Label(row, text=f"{name}（{Path(path).name}）", width=26,
                      anchor="w").pack(side="left")
            var = tk.StringVar(value=str(int(float(cur.get(name, 1.0)) * 100)))
            vals[name] = var
            ttk.Entry(row, textvariable=var, width=8).pack(side="left")
            ttk.Label(row, text="%").pack(side="left")

        def _apply():
            out = {}
            for name, var in vals.items():
                try:
                    v = float(var.get()) / 100.0
                except ValueError:
                    v = 1.0
                if abs(v - 1.0) > 1e-9:
                    out[name] = round(v, 3)
            self.adv_vars["mouth_scales"].set(json.dumps(out, ensure_ascii=False))
            self._append_log("逐口型大小已更新：" + (
                "、".join(f"{k}×{v:.2f}" for k, v in out.items()) or "全部 100%"))
            win.destroy()
            self._on_params_changed()

        btns = ttk.Frame(win)
        btns.pack(padx=12, pady=(6, 12), fill="x")
        ttk.Button(btns, text="应用", command=_apply).pack(side="right", padx=4)
        ttk.Button(btns, text="取消", command=win.destroy).pack(side="right")

    def _start_mouth_pick(self):
        """贴嘴模式：直接在预览画面上拖动嘴巴（不弹窗）。"""
        if self.spec.get("mode") != "overlay":
            messagebox.showinfo("先切到贴嘴模式", "「拖嘴」只对贴嘴模式有意义。")
            return
        if not self.spec.get("character"):
            messagebox.showinfo("缺少立绘", "请先选择人物立绘。")
            return
        panel = getattr(self, "timeline_panel", None)
        if panel is None:
            return

        def _try_enter():
            if panel.has_project() and panel.select_mouth():
                self.status_var.set(
                    "框内拖动=移动 · 拖四角=缩放 · 拖顶部圆点=旋转 · 点空白处取消")
            else:
                self.status_var.set("预览还没准备好，等一秒再点一次")

        if panel.has_project():
            _try_enter()
        else:
            self.status_var.set("正在准备预览，稍后即可拖动嘴巴…")
            self._maybe_prepare_embedded()
            self.root.after(1800, _try_enter)

    def _refresh_mouth_status(self):
        if hasattr(self, "mode_var"):
            self.mode_var.set(self.spec.get("mode", "overlay"))
        self._update_variant_hint()
        if self.spec.get("mode") == "swap":
            shapes = list((self.spec.get("full_shapes") or {}))
            main = sum(1 for k in shapes if not k[-1].isdigit())
            alts = len(shapes) - main
            extra = "，含闭眼立绘" if self.spec.get("closed_eye_shapes") else ""
            alt_txt = f"，{alts} 张变体" if alts else ""
            self.vars["mouth"].set(f"整图切换（{main} 张口型立绘{alt_txt}{extra}）")
        elif self.spec["mouth"]:
            shapes = detect_mouth_folder(Path(self.spec["mouth"]))
            main = sum(1 for k in shapes if not k[-1].isdigit())
            alts = len(shapes) - main
            alt_txt = f"，{alts} 张变体" if alts else ""
            self.vars["mouth"].set(
                f"{Path(self.spec['mouth']).name}/（{main}/6 个口型{alt_txt}）")

    def _update_variant_hint(self):
        """提示当前素材里有几张同元音变体（有变体才会自动变化）。"""
        from lipsync.vowel_variant import VOWELS
        if self.spec.get("mode") == "swap":
            names = list((self.spec.get("full_shapes") or {}))
        elif self.spec.get("mouth"):
            names = list(detect_mouth_folder(Path(self.spec["mouth"])))
        else:
            names = []
        detail = []
        for v in VOWELS:
            n = sum(1 for k in names if k.startswith(v) and k != v and k[len(v):].isdigit())
            if n:
                detail.append(f"{v}×{n + 1}")
        if detail:
            msg = ("检测到同元音变体：" + "、".join(detail)
                   + "。开启后会在长音/连读处自动轮换；未列出的元音不变化。")
        else:
            msg = ("当前素材没有同元音变体图。想要这个效果，请再画一张同元音的图并命名为 "
                   "character_a2.png（贴嘴模式为 a2.png），a3、a4 依此类推。")
        try:
            self.variant_hint_var.set(msg)
        except Exception:
            pass

    # ---------------- 输出重名检测 ----------------

    @staticmethod
    def _file_in_use(p: Path) -> bool:
        """文件是否被其他程序独占（如剪映正在预览）。只探测，不写入。"""
        try:
            with open(p, "r+b"):
                return False
        except (PermissionError, OSError):
            return True

    @staticmethod
    def _unique_path(p: Path, limit: int = 99) -> Path | None:
        """依次尝试 xxx (2).ext、(3)…，全部占用返回 None。"""
        for i in range(2, limit + 1):
            cand = p.with_name(f"{p.stem} ({i}){p.suffix}")
            if not cand.exists():
                return cand
        return None

    def _resolve_output_conflict(self, out: str) -> str | None:
        """生成前检查输出路径冲突。返回最终路径；用户取消返回 None。"""
        p = Path(out)
        if not p.exists():
            return out

        # 被占用（剪映预览中等）：直接拦，避免渲到一半写不进去
        if self._file_in_use(p):
            messagebox.showerror(
                "文件被占用",
                f"{p.name} 正在被其他程序使用（可能是预览窗口或剪辑软件）。\n"
                f"请先关闭它再点开始。")
            return None

        st = p.stat()
        size_mb = st.st_size / 1024 ** 2
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
        extra = ""
        for other in (".mov", ".mp4", ".webm"):
            alt = p.with_suffix(other)
            if alt != p and alt.exists():
                extra = f"\n\n同目录还有另一格式的旧文件：{alt.name}"
                break

        if not self.adv_vars["ask_overwrite"].get():
            fixed = self._unique_path(p)
            if fixed is None:
                messagebox.showerror("无法自动改名", "同名文件过多，请手动指定输出路径。")
                return None
            self._append_log(f"输出文件已存在，自动改名为：{fixed.name}")
            return str(fixed)

        ans = messagebox.askyesnocancel(
            "输出文件已存在",
            f"{p}\n（{size_mb:.1f} MB，{when} 生成）{extra}\n\n"
            f"【是】覆盖它\n【否】换个名字保存（自动加编号）\n【取消】不生成")
        if ans is None:
            return None
        if ans:
            self._append_log(f"用户确认覆盖：{p.name}")
            return out
        fixed = self._unique_path(p)
        if fixed is None:
            messagebox.showerror("无法自动改名", "同名文件过多，请手动指定输出路径。")
            return None
        self._append_log(f"另存为：{fixed.name}")
        return str(fixed)

    # ---------------- 开始 / 取消 ----------------

    def _auto_output(self):
        if self.output_customized:
            return
        base = self.spec["midi"] or self.spec["audio"]
        if not base:
            return
        ext = FORMAT_OPTIONS[self.format.get()][0]
        out = str(Path(base).with_name(Path(base).stem + "_对口型" + ext))
        self.output_var.set(out)

    def _validate(self) -> bool:
        missing = []
        if not self.spec["character"]:
            missing.append("人物立绘")
        if not self.spec["mouth"]:
            missing.append("口型素材")
        if not self.spec["midi"] and not self.spec["subtitle"] and not self.spec["audio"]:
            missing.append("乐谱、字幕或音频（任一）")
        if missing:
            messagebox.showerror("缺少素材", "请先选择：" + "、".join(missing))
            return False

        # 纯音频（无乐谱/字幕）需要 WhisperX 环境；GUI 不装就明确拦截
        if not self.spec["midi"] and not self.spec["subtitle"]:
            if not whisperx_available():
                messagebox.showerror(
                    "纯音频路径不可用",
                    "没有乐谱/字幕时，音频对口型依赖 WhisperX（需要 Python 3.10~3.12 环境），"
                    "本机未安装。\n\n图形界面请选择乐谱（MIDI/UST）或字幕文件（SRT/VTT/LRC）；\n"
                    "纯音频识别仍可通过命令行使用：python -m lipsync --audio ...")
                return False

        if self.spec.get("mode") == "swap":
            variants = self.spec.get("full_shapes") or {}
            if not variants:
                messagebox.showerror(
                    "缺少口型立绘",
                    "整图切换模式需要 character_a.png 等口型立绘（至少 1 张）。")
                return False
            with Image.open(self.spec["character"]) as base:
                bs = base.size
                bad = []
                maps = [variants, self.spec.get("closed_eye_shapes") or {}]
                for mp in maps:
                    for shape, path in mp.items():
                        with Image.open(path) as v:
                            if v.size != bs:
                                bad.append(f"{shape}({v.size[0]}x{v.size[1]})")
            if bad:
                messagebox.showerror(
                    "尺寸不一致",
                    "以下口型立绘与 character.png 尺寸不同，整图切换要求完全同尺寸：\n"
                    + "、".join(bad) + f"\n基础立绘：{bs[0]}x{bs[1]}")
                return False
        else:
            shapes = detect_mouth_folder(Path(self.spec["mouth"]))
            if len(shapes) < 6:
                miss = [s for s in ("A", "I", "U", "E", "O", "closed") if s not in shapes]
                messagebox.showerror("口型不全", "口型文件夹缺少：" + "、".join(miss))
                return False

        if self.output_var.get() == "开始前自动确定":
            self._auto_output()
        return True

    def _collect_advanced(self, quick: bool) -> dict:
        d = {k: v.get() for k, v in self.adv_vars.items()}
        d["quick"] = quick
        d["kf_a"] = self.kf_points.get("a")
        d["kf_b"] = self.kf_points.get("b")
        return d

    def _ensure_anchor(self):
        """返回嘴巴锚点；贴嘴模式没标定时用画面中心（可在预览上拖嘴调整）。"""
        if self.spec.get("mode") == "swap":
            return None
        sc = load_sidecar(self.spec["character"])
        if sc:
            return (sc["anchor_x"], sc["anchor_y"])
        self._append_log("嘴还没标定：这次先用画面中心，可在预览上拖嘴调整（松手即保存）")
        return None

    def _start(self, quick: bool):
        if not self._validate():
            return
        anchor = self._ensure_anchor()
        if anchor is False:
            return

        # 透明格式（MOV/WebM）需要背景设为"透明"才有 Alpha 通道
        ext, mov_codec = FORMAT_OPTIONS[self.format.get()]
        if ext in (".mov", ".webm") and self.adv_vars["bg_style"].get() != "透明":
            self.adv_vars["bg_style"].set("透明")
            self._append_log("透明格式需要透明背景，已自动把背景切换为「透明」。")

        self.spec["advanced"] = self._collect_advanced(quick)
        self.spec["advanced"]["mov_codec"] = mov_codec or "prores"
        # 时间轴面板里的帧覆盖：渲染时自动带上
        panel = getattr(self, "timeline_panel", None)
        if panel is not None and panel.has_project() and len(panel.overrides):
            self.spec["overrides"] = panel.overrides.to_json()
        else:
            self.spec.pop("overrides", None)
        self._save_settings()   # 每次开始生成也顺手记一笔
        if quick:
            qdir = Path(tempfile.mkdtemp(prefix="lipsync_quick_"))
            out = str(qdir / "quick_preview.mp4")
            self.preview_after = True
            self.status_var.set("正在生成快速预览...")
        else:
            out = self.output_var.get()
            # 生成前检查同名文件，避免误覆盖
            resolved = self._resolve_output_conflict(out)
            if resolved is None:
                self.status_var.set("已取消生成（未覆盖任何文件）")
                return
            out = resolved
            self.output_var.set(out)
            self.preview_after = False
            self.status_var.set("正在生成...")

        self.progress.configure(value=0)
        # 解析阶段（MIDI→时间轴）可能耗时数秒：进度条先走不确定模式
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self.status_var.set("正在解析素材（MIDI/音频 → 时间轴）...")
        self.start_btn.configure(state="disabled")
        self.quick_btn.configure(state="disabled")
        self.preview_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.open_btn.configure(state="disabled")
        self.cancel_event.clear()

        self.thread = threading.Thread(
            target=run_pipeline,
            args=(self.spec, anchor, self.language.get(),
                  out, self.msg_q, self.cancel_event),
            daemon=True,
        )
        self.thread.start()

    def _preview_output(self):
        out = self.output_var.get()
        if out and Path(out).exists():
            PreviewWindow(self.root, out)

    def _load_demo_preview(self):
        """无乐谱时的演示模式：口型循环预览，弹跳/呼吸/眨眼实时生效。"""
        if not (self.spec.get("character") and self.spec.get("mouth")):
            return
        if self.spec.get("mode") == "swap" and not (self.spec.get("full_shapes")):
            return
        if self.spec.get("mode") == "swap":
            anchor = None
        else:
            _sc = load_sidecar(self.spec["character"])
            anchor = (_sc["anchor_x"], _sc["anchor_y"]) if _sc else None
            if anchor is None:
                # 没标过也先出预览（嘴在画面中央），拖一下即可
                self.status_var.set(
                    "贴嘴模式：嘴在画面中央 → 点「在预览上拖嘴/标定位置」拖到脸上")
        try:
            adv = {k: v.get() for k, v in self.adv_vars.items()}
            adv["quick"] = False
            spec = dict(self.spec)
            spec["advanced"] = adv
            cfg = build_config(spec, anchor, self.language.get())
            self.timeline_panel.load_demo(cfg)
            self.status_var.set("演示模式：右侧口型循环预览 · 选好乐谱后自动切换到时间轴")
        except Exception as exc:
            traceback.print_exc()
            self.status_var.set("预览加载失败：" + str(exc))

    def _maybe_prepare_embedded(self, force: bool = False):
        """素材就绪后自动加载右栏时间轴面板（后台线程，界面不卡）。

        force=True 用于参数变化重建（保留覆盖表与播放位置）。
        """
        if getattr(self, "_preparing_editor", False):
            # 正在准备时又来了新请求（如连续设 A/B 关键帧）：记下来，完成后补一次
            self._prepare_pending = True
            return
        if not (self.spec.get("character") and self.spec.get("mouth")):
            return
        # 无乐谱/字幕：若纯音频但无 WhisperX 环境 → 演示模式 + 明确提示
        if not (self.spec.get("midi") or self.spec.get("subtitle")):
            if self.spec.get("audio") and whisperx_available():
                pass  # 装了 WhisperX 的进阶环境：走音频对齐
            elif self.spec.get("audio"):
                self._load_demo_preview()
                self.status_var.set(
                    "纯音频自动识别需要 WhisperX 环境（图形界面不提供）；"
                    "请选择乐谱（MIDI/UST）或字幕文件（SRT/VTT/LRC）")
                return
            else:
                self._load_demo_preview()
                return
        if self.spec.get("mode") == "swap" and not (self.spec.get("full_shapes")):
            return
        # 锚点：整图切换不需要；贴嘴模式没有标定记录就提示用户先选乐谱或标定
        if self.spec.get("mode") == "swap":
            anchor = None
        else:
            _sc = load_sidecar(self.spec["character"])
            anchor = (_sc["anchor_x"], _sc["anchor_y"]) if _sc else None
            if anchor is None:
                # 没标过也先出预览：嘴默认在画面中央，用户拖一下就行
                self.status_var.set(
                    "贴嘴模式：嘴在画面中央 → 点「在预览上拖嘴/标定位置」拖到脸上")

        self._preparing_editor = True
        self.status_var.set("正在加载时间轴预览…")
        q: queue.Queue = queue.Queue()
        lang = self.language.get()          # tk 变量只能在主线程读
        spec_snap = dict(self.spec)
        # 预览也要带上当前高级参数（弹跳/呼吸/缩放/关键帧姿态等），
        # 否则预览里动画永远是关的；_collect_advanced 顺带带上 A/B 关键帧
        spec_snap["advanced"] = self._collect_advanced(False)

        # 音频解码缓存：只改参数时不重复解码（省一次 ffmpeg 调用）
        pcm_cache = getattr(self, "_pcm_cache", None)
        audio = spec_snap.get("audio")
        pcm_reuse = None
        need_decode = False
        if audio and Path(audio).exists():
            mtime = Path(audio).stat().st_mtime
            if pcm_cache and pcm_cache[0] == audio and pcm_cache[1] == mtime:
                pcm_reuse = pcm_cache[2]
            else:
                need_decode = True
                self._pending_pcm_key = (audio, mtime)

        def work():
            try:
                cfg, syllables, timeline, duration = prepare_timeline(
                    spec_snap, anchor, lang,
                    log=lambda s: q.put(("log", s)))
                pcm = pcm_reuse
                if need_decode and pcm is None:
                    tmp = Path(tempfile.mkdtemp(prefix="lipsync_tl_")) / "a.wav"
                    pcm = load_audio_pcm(audio, tmp)
                q.put(("ok", (cfg, syllables, timeline, duration, pcm)))
            except Exception as exc:
                traceback.print_exc()
                q.put(("err", str(exc)))

        threading.Thread(target=work, daemon=True).start()

        def poll():
            try:
                kind, payload = q.get_nowait()
            except queue.Empty:
                self.root.after(100, poll)
                return
            if kind == "log":
                self._append_log(payload)
                self.root.after(50, poll)
                return
            self._preparing_editor = False
            if kind == "err":
                self.status_var.set("时间轴预览加载失败")
                self._append_log("时间轴预览加载失败：" + payload)
                return
            cfg, syllables, timeline, duration, pcm = payload
            try:
                # 把新解码的音频存进缓存（供下次参数变化复用）
                key = getattr(self, "_pending_pcm_key", None)
                if key and pcm is not None:
                    self._pcm_cache = (key[0], key[1], pcm)
                self._pending_pcm_key = None
                self.timeline_panel.load(
                    cfg, syllables, timeline, duration, pcm,
                    keep_overrides=True, keep_time=True)
                self.timeline_panel.apply_pending_overrides()
                self._update_suggestions(timeline)
                # 首次加载时恢复上次记住的覆盖表
                if self._pending_settings_overrides is not None:
                    self.timeline_panel.overrides = OverrideTable.from_json(
                        self._pending_settings_overrides)
                    self._pending_settings_overrides = None
                    self.timeline_panel._sync_after_undo_redo()
                self.status_var.set("时间轴预览已就绪（拖动时间轴 / 逐帧步进 / 改口型）")
            except Exception as exc:
                traceback.print_exc()
            # 准备期间又积累了新请求（连续设关键帧等）：补跑一次
            if getattr(self, "_prepare_pending", False):
                self._prepare_pending = False
                self.root.after(10, lambda: self._maybe_prepare_embedded(force=True))
                self.status_var.set("时间轴预览加载失败")

        self.root.after(100, poll)

    def _update_suggestions(self, timeline):
        """乐谱加载后：测算参数建议值并显示（呼吸停顿 + 弹跳频率）。"""
        bridge = _num(self.adv_vars["bounce_bridge"].get(), 0.4, float, 0, 10)
        lead = _num(self.adv_vars["bounce_lead"].get(), 0.06, float, 0, 2)
        rel = _num(self.adv_vars["bounce_release"].get(), 0.25, float, 0, 10)
        v = suggest_breath_min_gap(timeline, bridge, lead, rel)
        if v is None:
            self.breath_suggest_var.set("")
            self._suggestions.pop("breath_min_gap", None)
        else:
            self._suggestions["breath_min_gap"] = v
            if self.adv_vars["breath_min_gap"].get().strip() == str(v):
                self.breath_suggest_var.set("")
            else:
                self.breath_suggest_var.set(
                    f"呼吸最短停顿：按这首歌的间隙分布，建议 {v}s（点这里应用）")

        # 弹跳频率：按 BPM 换算（每两拍弹一次）
        midi = self.spec.get("midi")
        bpm = None
        if midi and Path(midi).exists():
            from lipsync.ust_parser import read_sequence_tempo
            bpm = read_sequence_tempo(midi)
        if bpm:
            fv = round(min(4.0, max(0.5, bpm / 120.0)), 2)
            self._suggestions["bounce_freq"] = fv
            cur = self.adv_vars["bounce_freq"].get().strip()
            if cur != str(fv) and abs(_num(cur, 0, float) - fv) > 1e-9:
                self.freq_suggest_var.set(
                    f"弹跳频率：这首歌 {bpm:.0f} BPM，建议 {fv}Hz（点这里应用）")
            else:
                self.freq_suggest_var.set("")
        else:
            self.freq_suggest_var.set("")
            self._suggestions.pop("bounce_freq", None)

        if ENABLE_HEAT_FEATURE:
            self._update_heat_hint(timeline)

    def _update_heat_hint(self, timeline):
        """红温诊断：这首歌里识别出几个长乐句、结尾在哪，当前设置能不能触发。"""
        try:
            from lipsync.renderer import _heat_segments
            gap = _num(self.adv_vars["heat_gap"].get(), 0.5, float, 0.0, 3.0)
            need = _num(self.adv_vars["heat_min_dur"].get(), 6.0, float, 0.5, 120.0)
            segs = _heat_segments(timeline, gap)
        except Exception:
            self.heat_hint_var.set("")
            self._suggestions.pop("heat_min_dur", None)
            return
        if not segs:
            self.heat_hint_var.set("红温：这首歌没有可识别的发声段")
            self._suggestions.pop("heat_min_dur", None)
            return
        durs = sorted((b - a for a, b in segs), reverse=True)
        long_segs = [(a, b) for a, b in segs if b - a >= need]
        if long_segs:
            ends = "、".join(f"{b:.0f}s" for a, b in long_segs[:5])
            more = f"（前 5 个）" if len(long_segs) > 5 else ""
            self.heat_hint_var.set(
                f"红温：识别到 {len(long_segs)} 个长乐句（≥{need:g} 秒），"
                f"结尾在 {ends}{more} 附近，就在这些点前升温到最红")
            self._suggestions.pop("heat_min_dur", None)
        else:
            rec = max(1.0, round(durs[0] * 0.6, 0))
            self._suggestions["heat_min_dur"] = rec
            self.heat_hint_var.set(
                f"红温：最长发声段只有 {durs[0]:.0f} 秒，达不到 {need:g} 秒的门槛，"
                f"一个乐句都识别不出来（点这里把门槛降到 {rec:g} 秒）")

    def _apply_heat_suggestion(self):
        v = self._suggestions.get("heat_min_dur")
        if v is not None:
            self.adv_vars["heat_min_dur"].set(str(v))
            self._suggestions.pop("heat_min_dur", None)
            self.heat_hint_var.set(f"已把长乐句门槛改为 {v:g} 秒")

    def _apply_suggestion(self, key):
        v = self._suggestions.get(key)
        if v is not None:
            self.adv_vars[key].set(str(v))   # 触发防抖重建，建议标签随后自动消失
            self._suggestions.pop(key, None)
            if key == "breath_min_gap":
                self.breath_suggest_var.set("")
            elif key == "bounce_freq":
                self.freq_suggest_var.set("")

    def _on_params_changed(self, *_):
        """参数/语言变化 → 防抖重建预览（时间轴模式 0.8s，演示模式 0.5s）。"""
        panel = getattr(self, "timeline_panel", None)
        if not panel or not panel.has_project():
            return
        if self._param_debounce:
            try:
                self.root.after_cancel(self._param_debounce)
            except tk.TclError:
                pass
        if panel.demo_mode:
            self._param_debounce = self.root.after(500, self._load_demo_preview)
        else:
            self._param_debounce = self.root.after(
                800, lambda: self._maybe_prepare_embedded(force=True))

    def _cancel(self):
        self.cancel_event.set()
        self.status_var.set("正在取消...")

    def _open_output(self):
        out = Path(self.output_var.get())
        folder = out.parent
        try:
            os.startfile(str(folder))
        except Exception:
            messagebox.showinfo("输出文件夹", str(folder))

    # ---------------- 消息轮询 ----------------

    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.msg_q.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                elif kind == "progress":
                    self.progress.configure(value=payload)
                elif kind == "progress_det":
                    # 解析阶段结束：进度条从"转圈"切回确定进度
                    self.progress.stop()
                    self.progress.configure(mode="determinate", value=0)
                elif kind == "status":
                    self.status_var.set(payload)
                elif kind == "done":
                    self.progress.configure(value=1.0)
                    self.status_var.set("生成完成：" + payload)
                    self._append_log("完成：" + payload)
                    self._after_finish(running=False)
                    if self.preview_after:
                        try:
                            PreviewWindow(self.root, payload)
                        except Exception as exc:
                            messagebox.showerror("预览失败", str(exc))
                        self.preview_after = False
                    else:
                        messagebox.showinfo("完成", f"视频已生成：\n{payload}")
                elif kind == "cancelled":
                    self.status_var.set("已取消")
                    self._after_finish(running=False)
                elif kind == "error":
                    self.status_var.set("出错了")
                    self._after_finish(running=False)
                    messagebox.showerror(
                        "生成失败",
                        payload + "\n\n详细错误堆栈已显示在下方日志框，"
                                  "反馈问题时请复制日志内容。")
        except queue.Empty:
            pass
        try:
            self.root.after(120, self._poll_queue)
        except tk.TclError:
            pass

    def _after_finish(self, running):
        self.progress.stop()
        self.progress.configure(mode="determinate")
        idle = not running
        self.start_btn.configure(state="normal" if idle else "disabled")
        self.quick_btn.configure(state="normal" if idle else "disabled")
        self.cancel_btn.configure(state="disabled")
        self.open_btn.configure(state="normal" if idle else "disabled")
        out_ready = False
        try:
            out_ready = Path(self.output_var.get()).exists()
        except Exception:
            pass
        self.preview_btn.configure(
            state="normal" if idle and out_ready else "disabled")

    def _append_log(self, text):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", text + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")


def _log_uncaught(exc_type, exc, tb):
    """pythonw 没有控制台，未捕获异常写文件，方便排查。"""
    try:
        with open(Path(__file__).with_name("启动错误.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\n")
            traceback.print_exception(exc_type, exc, tb, file=f)
            f.write("\n")
    except Exception:
        pass
    sys.__excepthook__(exc_type, exc, tb)


def main():
    if _DND_AVAILABLE:
        root = TkinterDnD.Tk()
    else:
        root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    sys.excepthook = _log_uncaught
    main()
