"""逐帧合成与视频编码。

- Pillow 读取立绘 / 口型 / 闭眼 PNG（RGBA），按时间轴逐帧 alpha 合成；
- 动作：呼吸缩放（独立开关）+ 说话弹跳（口型、眼睛跟随面部一起动）；
- 编码：
  - .mp4 / .webm：通过 imageio-ffmpeg 自带的 ffmpeg 二进制（无需系统安装）；
  - .gif：Pillow 直接导出；
  - 目录：导出 PNG 帧序列。
"""

from __future__ import annotations

import os
import math
import random
import re
import subprocess
import sys
from bisect import bisect_right
from pathlib import Path

from PIL import Image

from .config import resolve_shape
from .timeline import Timeline


def subprocess_quiet_kwargs() -> dict:
    """Windows 下拉起 ffmpeg 等控制台程序时不弹出黑窗（避免闪窗与桌面堆耗尽）。"""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


# ============================================================================
# 素材加载
# ============================================================================


class Assets:
    """加载并缓存立绘、口型、闭眼素材；缩放结果也缓存（静止时逐帧零缩放）。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        char_path = cfg["character"]["path"]
        if not Path(char_path).exists():
            raise FileNotFoundError(f"找不到人物立绘: {char_path}")
        self.character = Image.open(char_path).convert("RGBA")

        # 贴嘴模式的无嘴闭眼立绘（可选）：眨眼时整张替换，比贴一只眼睛自然
        self.character_blink = None
        _bp = cfg["character"].get("blink_path") or ""
        if _bp and Path(_bp).exists():
            self.character_blink = Image.open(_bp).convert("RGBA")

        self.mouths: dict[str, Image.Image] = {}
        _mcfg = cfg.get("mouth") or {}
        _trim = bool(_mcfg.get("trim", True))
        for name, path in cfg["mouth"]["shapes"].items():
            if not Path(path).exists():
                raise FileNotFoundError(f"找不到口型素材 {name}: {path}")
            im = Image.open(path).convert("RGBA")
            if _trim:
                # 用 alpha 阈值判断内容边界：抗锯齿产生的 alpha=1~8 的像素不算内容
                _a = im.getchannel("A").point(lambda v: 255 if v > 8 else 0)
                bb = _a.getbbox()
                if bb and bb != (0, 0, im.width, im.height):
                    im = im.crop(bb)
            self.mouths[name] = im
        # 旋转：保留未旋转原图，按角度实时旋转（带缓存，拖动时可跟手）
        self.mouths_raw = dict(self.mouths)
        self._rot_cache: dict[tuple[str, float], tuple[Image.Image, float]] = {}

        # 参考尺寸：所有嘴型里最大的那条边（归一化用）
        self.mouth_ref = 1
        self.mouth_upscale: dict[str, float] = {}
        if self.mouths:
            self.mouth_ref = max(max(im.width, im.height)
                                 for im in self.mouths.values())
            if _mcfg.get("normalize", True):
                for _n, _im in self.mouths.items():
                    self.mouth_upscale[_n] = (self.mouth_ref
                                              / max(1, max(_im.width, _im.height)))

        # 整图切换模式可选的闭眼立绘 {口型: 完整立绘}
        self.closed_eye: dict[str, Image.Image] = {}
        for name, path in (cfg["mouth"].get("closed_eye_shapes") or {}).items():
            if Path(path).exists():
                self.closed_eye[name] = Image.open(path).convert("RGBA")

        eyes_cfg = cfg.get("eyes", {})
        self.eyes_closed = None
        if eyes_cfg.get("closed_path"):
            path = eyes_cfg["closed_path"]
            if Path(path).exists():
                self.eyes_closed = Image.open(path).convert("RGBA")

        self._rcache: dict[tuple[str, int, int, bool], Image.Image] = {}

        # ---- 预缩放与重采样策略 ----
        # 大图（如 4500×6000 立绘）每帧都从原图重采样代价极高；动画又让目标尺寸
        # 每帧变化、缓存几乎不命中。做法：加载后先精细缩到「画布 × 1.35」一次，
        # 之后每帧都从这张小图采样，成本下降一个数量级。
        cw = int(cfg["canvas"]["width"])
        ch = int(cfg["canvas"]["height"])
        self._pre_max_w = max(1, int(cw * 1.35))
        self._pre_max_h = max(1, int(ch * 1.35))
        quality = str((cfg.get("video") or {}).get("render_quality", "fast"))
        self.high_quality = quality == "high"
        # 高质量模式保持旧行为：不预缩放 + LANCZOS
        self._resample = Image.LANCZOS if self.high_quality else Image.BILINEAR
        self._pre_cache: dict[int, Image.Image] = {}

    def mouth_for(self, shape: str, rotation: float):
        """按角度取嘴图，返回 (图, 尺寸补偿)。角度不变时命中缓存，零成本。"""
        im = self.mouths_raw.get(shape)
        if im is None:
            return self.mouths.get(shape), 1.0
        rot = float(rotation or 0)
        if abs(rot) <= 0.01:
            return im, 1.0
        key = (shape, round(rot, 1))
        hit = self._rot_cache.get(key)
        if hit is not None:
            return hit
        base = max(im.width, im.height)
        rim = im.rotate(-rot, expand=True, resample=Image.BICUBIC)  # 顺时针为正
        after = max(rim.width, rim.height)
        fix = (base / after) if after else 1.0
        if len(self._rot_cache) > 60:
            self._rot_cache.clear()
        res = (rim, fix)
        self._rot_cache[key] = res
        return res

    def _prepared(self, img: Image.Image) -> Image.Image:
        """超过画布 1.35 倍的图先缩一次（LANCZOS），之后每帧都从这张图采样。"""
        w, h = img.size
        if self.high_quality or (w <= self._pre_max_w and h <= self._pre_max_h):
            return img
        hit = self._pre_cache.get(id(img))
        if hit is not None:
            return hit
        ratio = min(self._pre_max_w / w, self._pre_max_h / h)
        nw = max(1, round(w * ratio))
        nh = max(1, round(h * ratio))
        # 大比例缩小时先按整数倍 reduce（盒式平均，极快），再补一次精细缩放；
        # 4500×6000 → 1296×1728 这种场景比一步 LANCZOS 快 3-5 倍
        step = int(min(w / max(nw, 1), h / max(nh, 1)))
        base = img.reduce(step) if step >= 2 else img
        small = base.resize((nw, nh), Image.BICUBIC)
        self._pre_cache[id(img)] = small
        return small

    def resized(self, key: str, img: Image.Image, sx: float, sy: float,
                flip: bool = False) -> Image.Image:
        """按 (素材, 目标尺寸, 是否镜像) 缓存缩放结果，渲染循环里避免每帧重复 LANCZOS。"""
        w = max(1, round(img.width * sx))
        h = max(1, round(img.height * sy))
        return self.resized_px(key, img, w, h, flip)

    def resized_px(self, key: str, img: Image.Image, w: int, h: int,
                   flip: bool = False) -> Image.Image:
        """按目标像素尺寸缓存缩放结果；flip=True 时返回左右镜像（独立缓存槽）。"""
        k = (key, w, h, flip)
        out = self._rcache.get(k)
        if out is None:
            src = self._prepared(img)
            if (w, h) == src.size:
                out = src
            elif (w, h) == img.size:
                out = img
            else:
                out = src.resize((w, h), self._resample)
            if flip:
                out = out.transpose(Image.FLIP_LEFT_RIGHT)
            if len(self._rcache) > 96:
                self._rcache.clear()
            self._rcache[k] = out
        return out


# ============================================================================
# 工具函数
# ============================================================================


def get_ffmpeg_exe() -> str:
    """获取 imageio-ffmpeg 自带的 ffmpeg 可执行文件路径。"""
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError as exc:
        raise ImportError("编码视频需要 imageio-ffmpeg，请先 pip install imageio-ffmpeg") from exc


def get_media_duration(path: str | Path) -> float:
    """用 ffmpeg 读取音/视频时长（秒）。"""
    exe = get_ffmpeg_exe()
    proc = subprocess.run(
        [exe, "-i", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **subprocess_quiet_kwargs(),
    )
    match = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", proc.stderr)
    if not match:
        raise RuntimeError(f"无法读取媒体时长: {path}")
    h, m, s = match.groups()
    return int(h) * 3600 + int(m) * 60 + float(s)


def _resize(img: Image.Image, scale: float) -> Image.Image:
    return _resize2(img, scale, scale)


def _resize2(img: Image.Image, sx: float, sy: float) -> Image.Image:
    """非等比缩放（挤压拉伸用）。"""
    if abs(sx - 1.0) < 1e-6 and abs(sy - 1.0) < 1e-6:
        return img
    w = max(1, round(img.width * sx))
    h = max(1, round(img.height * sy))
    return img.resize((w, h), Image.LANCZOS)


def _center_paste(base: Image.Image, overlay: Image.Image, cx: float, cy: float) -> None:
    x = int(round(cx - overlay.width / 2))
    y = int(round(cy - overlay.height / 2))
    base.alpha_composite(overlay, (x, y))


def _breath_transform(cfg: dict, t: float) -> float:
    """呼吸缩放：返回缩放系数（1.0 = 无呼吸）。

    量化到 0.002 缩放档，避免微缩放造成的"抽动"。
    """
    br = cfg["character"].get("breath") or {}
    if not br.get("enabled"):
        return 1.0
    period = max(float(br.get("period", 3.2)), 0.1)
    amp = float(br.get("scale", 0.006))
    raw = amp * math.sin(2 * math.pi * t / period)
    return 1.0 + round(raw / 0.002) * 0.002


def _blink_windows(cfg: dict, duration: float) -> list[tuple[float, float]]:
    """生成眨眼时间窗口，覆盖整段视频（说话和不说话时都会眨眼）。

    blink_random=True：随机间隔，且每次渲染种子不同（不会"固定时间眨眼"）；
    blink_random=False：固定间隔（取最小/最大间隔的中间值），每次渲染一致。
    """
    eyes = cfg.get("eyes", {})
    mouth = cfg.get("mouth", {})
    have_overlay = bool(eyes.get("closed_path")) or bool(
        (cfg.get("character") or {}).get("blink_path"))
    have_swap = (
        mouth.get("mode", "overlay") == "swap"
        and bool(mouth.get("closed_eye_shapes"))
    )
    if not (have_overlay or have_swap):
        return []
    lo = eyes.get("blink_min_interval", 2.0)
    hi = eyes.get("blink_max_interval", 4.6)
    hold = eyes.get("blink_duration", 0.12)

    windows: list[tuple[float, float]] = []
    if eyes.get("blink_random", True):
        rng = random.Random()  # 不加种子：每次渲染都不一样
        t = rng.uniform(lo, hi)
        while t < duration:
            windows.append((t, t + hold))
            t += rng.uniform(lo, hi)
    else:
        period = max(0.2, (lo + hi) / 2)
        t = period
        while t < duration:
            windows.append((t, t + hold))
            t += period
    return windows


def _is_blinking(windows: list[tuple[float, float]], t: float) -> bool:
    return any(a <= t < b for a, b in windows)


# ============================================================================
# 说话弹跳（Q 弹）：每次张嘴发音触发一次阻尼弹簧
# ============================================================================


def _voiced_runs(timeline: Timeline, bridge: float = 0.0) -> list[tuple[float, float]]:
    """连续发音段（相邻的非默认口型片段合并）：[(start, end), ...]。

    bridge：间隙桥接秒数——间隙 ≤ bridge 的两段视为同一段（弹跳不中断）。
    """
    default = timeline.default_shape
    runs: list[tuple[float, float]] = []
    for start, end, shape in timeline.intervals:
        if shape == default:
            continue
        if runs and start <= runs[-1][1] + max(bridge, 1e-6):
            runs[-1] = (runs[-1][0], end)
        else:
            runs.append((start, end))
    return runs


def _voiced_runs_cached(timeline: Timeline, bridge: float = 0.0) -> list[tuple[float, float]]:
    key = ("_voiced_runs", round(bridge, 4))
    cached = getattr(timeline, "_voiced_runs_cache", None)
    if cached and cached[0] == key:
        return cached[1]
    runs = _voiced_runs(timeline, bridge)
    try:
        timeline._voiced_runs_cache = (key, runs)
    except Exception:
        pass
    return runs


def _in_long_idle(runs: list[tuple[float, float]], t: float, min_gap: float,
                  lead: float = 0.0, tail: float = 0.0) -> bool:
    """t 是否落在"足够长的空闲区"里（空闲长度 ≥ min_gap，已扣除预弹/余振占用）。

    用于呼吸的生效门槛：短暂停里插入呼吸会产生"卡顿感"，只在长停顿里呼吸。
    最后一个发音段之后（尾奏）视为长空闲。
    """
    prev_end = 0.0
    for start, end in runs:
        if t < start - lead:
            idle_start, idle_end = prev_end + tail, start - lead
            return idle_start <= t < idle_end and (idle_end - idle_start) >= min_gap
        prev_end = end
    return t >= prev_end + tail


def _in_voiced_run(runs: list[tuple[float, float]], t: float,
                   lead: float = 0.0, tail: float = 0.0) -> bool:
    """t 是否落在某段发音区间内（lead：起点提前量；tail：余振延长量）。"""
    if not runs:
        return False
    starts = [r[0] - lead for r in runs]
    i = bisect_right(starts, t) - 1
    if i < 0:
        return False
    return runs[i][0] - lead <= t < runs[i][1] + tail


def _speech_bounce(cfg: dict, t: float, runs: list[tuple[float, float]]) -> tuple[float, float]:
    """说话弹跳：只要在发音，立绘就持续上下 Q 弹（平滑 bob + 纵向挤压）。

    返回 (dy, sy, sx_f)：dy 为负 = 向上；sy 为纵向缩放系数；sx_f 为横向缩放系数。
    - amplitude_y：弹跳幅度（像素）
    - frequency：弹跳频率（Hz）
    - decay：长句收敛速度（0 = 全程弹；越大越早停下）
    - squash：纵向挤压幅度（0 关闭）
    - squash_h：横向挤压幅度（独立参数，与纵向完全解耦；正值 = 纵向压扁时横向变宽，
      负值 = 同相伸缩；0 = 横向不动）
    - lead：预弹跳（秒）——每段发音前提早启动，开口瞬间已经在动，避免"迟钝感"
    - release：余振（秒）——段落唱完后按原频率继续弹、幅度平滑衰减到 0，
      像弹簧停振一样自然收尾，而不是硬切断
    段落开头带短渐入；余振段相位与发音段连续，不产生跳变。
    """
    sb = cfg["character"].get("speech_bounce") or {}
    if not sb.get("enabled") or not runs:
        return 0.0, 1.0, 1.0
    amp = float(sb.get("amplitude_y", 6))
    # 音频响应（target=弹跳幅度）：越大声弹得越高
    ap = cfg["character"].get("audio_pulse") or {}
    if ap.get("enabled") and ap.get("target", "bounce_amp") == "bounce_amp":
        m = _audio_pulse_mult(cfg, t)
        if m is not None:
            amp *= m
    freq = max(0.5, float(sb.get("frequency", 1.0)))
    decay = max(0.0, float(sb.get("decay", 0.01)))
    squash = float(sb.get("squash", 0.02))
    squash_h = float(sb.get("squash_h", 0.016))
    lead = max(0.0, float(sb.get("lead", 0.06)))
    release = max(0.0, float(sb.get("release", 0.25)))
    attack = max(0.005, float(sb.get("attack", 0.05)))
    if amp <= 0 and squash <= 0 and squash_h == 0:
        return 0.0, 1.0, 1.0

    # 区间起点整体提前 lead：开口时弹跳已在进行中
    starts = [r[0] - lead for r in runs]
    i = bisect_right(starts, t) - 1
    if i < 0:
        return 0.0, 1.0, 1.0
    start, end = runs[i]
    start -= lead

    attack_t = attack
    if t < end:
        # 发音段内：渐入包络（时长由 attack 参数控制）+ 可选长句收敛
        x = t - start
        env = min(1.0, x / attack_t)
        if decay > 0:
            env *= math.exp(-decay * x)
    elif t < end + release and release > 0:
        # 余振段：相位延续，幅度按 (1-u)² 平滑衰减，末端精确归零
        u = (t - end) / release
        env = (1.0 - u) ** 2
        if decay > 0:
            env *= math.exp(-decay * (end - start))
        x = t - start
    else:
        return 0.0, 1.0, 1.0

    bob = 0.5 - 0.5 * math.cos(2.0 * math.pi * freq * x)  # 0→1→0 平滑起伏
    dy = -abs(amp) * bob * env
    osc = math.sin(2.0 * math.pi * freq * x) * env
    sy = 1.0 + squash * osc
    sx_f = 1.0 - squash_h * osc   # 横向独立幅度；正值反向（压扁→变宽），负值同相
    return dy, sy, sx_f


# ============================================================================
# 陀螺转（伪 3D 绕 Y 轴持续旋转）
# ============================================================================

# 缩放类动画优先级表（高 → 低）。呼吸只在没有任何更高优先级缩放动画时生效。
# 以后加新的缩放动画只需往这张表里插一行。
_SCALE_ANIM_PRIORITY: tuple[tuple[str, str], ...] = (
    ("keyframe", "双关键帧自定义动画（A/B 姿态补间）"),
    ("audio_pulse", "音频响应缩放（RMS 包络驱动）"),
    ("spin", "陀螺转：绕 Y 轴持续旋转，水平宽度周期性压缩"),
)


def _scale_anim_active(char_cfg: dict) -> bool:
    """是否有任何高优先级缩放动画开启（优先级见 _SCALE_ANIM_PRIORITY）。"""
    for key, _desc in _SCALE_ANIM_PRIORITY:
        if bool((char_cfg.get(key) or {}).get("enabled")):
            return True
    return False


def _spin_transform(cfg: dict, t: float) -> tuple[float, bool]:
    """陀螺转：返回 (sx 系数, 是否镜像)。

    θ(t) = 2π·t/period（t 单调累加，连续循环，不按周期重置）
    sx = max(|cosθ|, 0.08)   # 0.08 纸片厚度下限，防最窄瞬间消失
    flip = cosθ < 0          # 转过半圈后左右镜像
    """
    sp = cfg["character"].get("spin") or {}
    if not sp.get("enabled"):
        return 1.0, False
    period = max(0.01, float(sp.get("period", 3.0)))   # 仅防除零，不设实际上下限
    ap = cfg["character"].get("audio_pulse") or {}
    if ap.get("enabled") and ap.get("target") == "spin_rate" and ap.get("_env"):
        theta = _spin_phase_audio(cfg, t, period)   # 音量驱动转速（预积分相位，连续）
    else:
        theta = 2.0 * math.pi * t / period
    c = math.cos(theta)
    return max(abs(c), 0.08), c < 0


def _spin_phase_audio(cfg: dict, t: float, period: float) -> float:
    """音量驱动转速时的连续相位：θ(t) = 2π ∫ f(t)dt，f = 基准 × 音量倍率。

    频率随时间变化时直接算 2π·t/period 会产生相位跳变（画面抽搐），
    改为按包络预积分（结果缓存，period 变化时重算）。
    """
    ap = cfg["character"]["audio_pulse"]
    env = ap["_env"]
    hop = ap.get("_hop", 0.01)
    mean = ap.get("_mean", 0.0)
    gain = float(ap.get("gain", 1.0))
    cache = ap.get("_phase_cache")
    if not cache or abs(cache[0] - period) > 1e-9:
        cum = [0.0]
        acc = 0.0
        step = hop / period
        for v in env:
            acc += step * max(0.05, 1.0 + (v - mean) * gain)
            cum.append(acc)
        cache = (period, cum)
        ap["_phase_cache"] = cache
    cum = cache[1]
    x = max(0.0, t / hop)
    idx = min(len(cum) - 2, int(x)) if len(cum) > 1 else 0
    frac = x - idx
    turns = cum[idx] + (cum[idx + 1] - cum[idx]) * frac
    return 2.0 * math.pi * turns


# ============================================================================
# 双关键帧自定义动画（A/B 姿态循环补间）
# ============================================================================

_KF_EASE = {
    "linear": lambda u: u,
    "ease_in_out": lambda u: u * u * (3.0 - 2.0 * u),
    "ease_out": lambda u: 1.0 - (1.0 - u) ** 2,
}


def _keyframe_transform(cfg: dict, t: float) -> tuple[float, float, float, float]:
    """双关键帧动画：返回 (dx, dy, sx_f, sy_f)。

    A/B 两个姿态 (dx,dy,sx,sy) 之间按周期做 A→B→A 循环补间：
    - period：一个循环的秒数；
    - ease：linear / ease_in_out / ease_out；
    - amp：幅度 0~2（1=完整 A→B，0.5=半程）；
    - 只设 A 时，B 视为初始姿态（A→初始 往返）。
    预览拖柄正在调整时用 _pose_override（直接套用当前姿态，不参与补间）。
    """
    kf = cfg["character"].get("keyframe") or {}
    if not kf.get("enabled"):
        return 0.0, 0.0, 1.0, 1.0
    pose = kf.get("_pose_override")
    if pose is not None:
        dx, dy, sx, sy = pose
        return dx, dy, sx, sy
    a = kf.get("a")
    if not a:
        return 0.0, 0.0, 1.0, 1.0
    b = kf.get("b") or [0.0, 0.0, 1.0, 1.0]
    period = max(0.2, float(kf.get("period", 2.0)))
    ease = _KF_EASE.get(kf.get("ease", "ease_in_out"), _KF_EASE["ease_in_out"])
    amp = max(0.0, float(kf.get("amp", 1.0)))

    p = (t / period) % 1.0
    u = p * 2.0 if p < 0.5 else 2.0 - 2.0 * p   # 三角波：A→B→A
    u = ease(u)

    dx = (a[0] + (b[0] - a[0]) * u) * amp
    dy = (a[1] + (b[1] - a[1]) * u) * amp
    sx = 1.0 + ((a[2] + (b[2] - a[2]) * u) - 1.0) * amp
    sy = 1.0 + ((a[3] + (b[3] - a[3]) * u) - 1.0) * amp
    return dx, dy, sx, sy


def _audio_pulse_value(cfg: dict, t: float) -> float | None:
    """音频包络在 t 时刻的偏离量（v - mean，约 -0.5~+0.5）。未就绪返回 None。"""
    ap = cfg["character"].get("audio_pulse") or {}
    env = ap.get("_env")
    if not ap.get("enabled") or not env:
        return None
    hop = ap.get("_hop", 0.01)
    idx = min(len(env) - 1, max(0, int(t / hop)))
    return env[idx] - ap.get("_mean", 0.0)


def _audio_pulse_factor(cfg: dict, t: float) -> float:
    """音频响应 → 整体缩放系数（target="scale" 时使用；1.0 基线 ± 幅度）。"""
    ap = cfg["character"].get("audio_pulse") or {}
    if not ap.get("enabled") or ap.get("target", "bounce_amp") != "scale":
        return 1.0
    v = _audio_pulse_value(cfg, t)
    if v is None:
        return 1.0
    return 1.0 + v * float(ap.get("gain", 1.0))


def _audio_pulse_mult(cfg: dict, t: float) -> float | None:
    """音频响应 → 动画参数倍率（越大声越大/越快）。未启用或未就绪返回 None。"""
    ap = cfg["character"].get("audio_pulse") or {}
    if not ap.get("enabled"):
        return None
    v = _audio_pulse_value(cfg, t)
    if v is None:
        return None
    return max(0.05, 1.0 + v * float(ap.get("gain", 1.0)))


# ============================================================================
# 红温：连续发声 → 横向拉伸 + 变红；结束后 Q 弹回弹
# ============================================================================


def _heat_segments(timeline, gap: float) -> list[tuple[float, float]]:
    """把时间轴里的「连续发声」聚合成段（闭口段只要间隔 ≤ gap 就不打断）。"""
    cached = getattr(timeline, "_heat_cache", None)
    if cached and cached[0] == gap:
        return cached[1]
    segs: list[tuple[float, float]] = []
    start = end = None
    for a, b, shape in timeline.intervals:
        if shape == "closed":
            continue
        if start is None:
            start = a
        elif a - end > max(0.0, gap):
            segs.append((start, end))
            start = a
        end = b
    if start is not None:
        segs.append((start, end))
    try:
        timeline._heat_cache = (gap, segs)
    except Exception:
        pass
    return segs


def _heat_state(cfg: dict, timeline, t: float) -> tuple[float, float]:
    """返回 (横向拉伸量, 颜色强度 0~1)。

    语义：识别「长乐句」（连续发声合并后 ≥ min_duration），在乐句结尾前 lead 秒
    开始升温，**到结尾时刻达到最红**，保持 hold 秒后 Q 弹回弹。
    不按"开头计时"，所以句子内部的小停顿不会造成反复闪红。
    """
    h = cfg["character"].get("heat") or {}
    if not h.get("enabled"):
        return 0.0, 0.0
    segs = _heat_segments(timeline, float(h.get("gap", 0.5)))
    if not segs:
        return 0.0, 0.0

    min_d = max(0.2, float(h.get("min_duration", 6.0)))
    lead = max(0.05, float(h.get("lead", 2.0)))
    hold = max(0.0, float(h.get("hold", 0.2)))
    stretch = max(0.0, float(h.get("stretch", 0.25)))
    cmax = min(1.0, max(0.0, float(h.get("color_max", 0.7))))
    release = max(0.05, float(h.get("release", 0.6)))
    over = min(1.0, max(0.0, float(h.get("overshoot", 0.35))))

    rebound = None
    for s, e in segs:
        if e - s < min_d:          # 不是长乐句，不参与
            continue
        start_t = max(s, e - lead)  # 升温起点（乐句太短就从句首开始）
        if t < start_t:
            continue
        if t < e:                   # 升温：到结尾刚好最红
            k = (t - start_t) / max(1e-6, e - start_t)
            k = min(1.0, max(0.0, k))
            return stretch * k, cmax * k
        if t < e + hold:            # 最红保持
            return stretch, cmax
        if t < e + hold + release:  # Q 弹回弹
            dt = t - e - hold
            tau = release * (0.12 + over * 1.1)
            freq = (0.5 + over * 1.6) / (2.0 * release)
            osc = math.exp(-dt / tau) * math.cos(2.0 * math.pi * freq * dt)
            cand = (stretch * osc, cmax * max(0.0, 1.0 - dt / release))
            # 多个乐句重叠时取摆幅最大的那个，避免互相打断
            if rebound is None or abs(cand[0]) > abs(rebound[0]):
                rebound = cand
    return rebound or (0.0, 0.0)


def _heat_weight(cfg: dict, timeline, t: float, fade: float = 0.3) -> float:
    """红温让位强度 0~1（升温期渐入、回弹结束渐出）。"""
    h = cfg["character"].get("heat") or {}
    if not h.get("enabled"):
        return 0.0
    segs = _heat_segments(timeline, float(h.get("gap", 0.5)))
    if not segs:
        return 0.0
    min_d = max(0.2, float(h.get("min_duration", 6.0)))
    lead = max(0.05, float(h.get("lead", 2.0)))
    hold = max(0.0, float(h.get("hold", 0.2)))
    for s, e in segs:
        if e - s < min_d:
            continue
        start_t = max(s, e - lead)
        end_t = e + hold
        if start_t <= t < start_t + fade:
            return min(1.0, (t - start_t) / fade)
        if start_t + fade <= t < end_t:
            return 1.0
        if end_t <= t < end_t + fade:
            return max(0.0, 1.0 - (t - end_t) / fade)
    return 0.0


def tint_rgba(img: Image.Image, k: float,
              color: tuple[int, int, int] = (255, 48, 32)) -> Image.Image:
    """把图像往红色混合 k（0~1），alpha 保持不变（避免透明边缘发红边）。"""
    if k <= 0.002:
        return img
    layer = Image.new("RGBA", img.size, (color[0], color[1], color[2], 0))
    layer.putalpha(img.getchannel("A"))
    return Image.blend(img, layer, min(1.0, k))


# ============================================================================
# 单帧合成
# ============================================================================

# 合成方案中的一个图层：(缓存键, 源图, 中心x, 中心y, 目标宽, 目标高, 是否左右镜像)
Sprite = tuple[str, Image.Image, float, float, int, int, bool]


def plan_frame(
    assets: Assets,
    cfg: dict,
    timeline: Timeline,
    t: float,
    blinks: list[tuple[float, float]],
) -> tuple[tuple[int, int, int, int] | None, list[Sprite]]:
    """计算 t 时刻一帧的合成方案：背景色 + 自下而上的图层列表。

    CPU（Pillow）和 GPU（OpenGL）两个后端共用同一份方案，保证画面一致。
    """
    canvas_cfg = cfg["canvas"]
    bg = tuple(canvas_cfg["background"]) if canvas_cfg.get("background") else None

    char_cfg = cfg["character"]

    # 呼吸缩放（独立开关；默认关闭）
    br_cfg0 = char_cfg.get("breath") or {}
    breath = _breath_transform(cfg, t)
    # 说话弹跳（Q 弹）：发音期间持续弹动；bridge 把短间隙桥接成连续段
    sb_cfg0 = char_cfg.get("speech_bounce") or {}
    bounce_enabled = bool(sb_cfg0.get("enabled"))
    bounce_mode = sb_cfg0.get("mode", "voiced")
    if bounce_enabled and bounce_mode == "always":
        # 持续弹跳：整段时长视为一个发音段（呼吸按优先级被全程压制）
        end_t = timeline.intervals[-1][1] if timeline.intervals else 0.0
        runs = [(0.0, end_t + 1.0)]
    else:
        bridge = float(sb_cfg0.get("bridge", 0.4)) if bounce_enabled else 0.0
        runs = _voiced_runs_cached(timeline, bridge)
    bdy, bsy, bsx = _speech_bounce(cfg, t, runs)
    # 陀螺转：绕 Y 轴旋转（sx 压缩 + 过半圈镜像）
    spin_sx, spin_flip = _spin_transform(cfg, t)
    # 双关键帧：A/B 姿态补间（dx/dy/sx/sy 四通道）
    kf_dx, kf_dy, kf_sx, kf_sy = _keyframe_transform(cfg, t)
    # 音频响应缩放：RMS 包络 → 整体缩放
    pulse = _audio_pulse_factor(cfg, t)

    # 动画优先级（见 _SCALE_ANIM_PRIORITY）：
    # 1. 陀螺转等高优先级缩放动画开启 → 呼吸在 sx/sy 两个通道完全不生效
    #    （呼吸的 ±0.5% 微缩叠在连续旋转压缩上只会抖，无意义）；
    # 2. 否则沿用旧规则：弹跳生效区间压制呼吸；弹跳区之外呼吸还要过 min_gap 门槛。
    if breath != 1.0:
        if _scale_anim_active(char_cfg):
            breath = 1.0
        else:
            if sb_cfg0.get("enabled"):
                lead_v = float(sb_cfg0.get("lead", 0.06))
                tail_v = float(sb_cfg0.get("release", 0.25))
            else:
                lead_v = tail_v = 0.0
            if sb_cfg0.get("enabled") and _in_voiced_run(runs, t, lead_v, tail_v):
                breath = 1.0
            elif br_cfg0.get("enabled"):
                min_gap = float(br_cfg0.get("min_gap", 1.0))
                if min_gap > 0 and not _in_long_idle(runs, t, min_gap,
                                                     lead_v, tail_v):
                    breath = 1.0

    cx = char_cfg["x"]
    cy = char_cfg["y"]
    s_base = char_cfg.get("scale", 1.0)  # 不含呼吸的基础缩放

    # ---- 红温：拉伸量 / 让位权重 ----
    heat_cfg = char_cfg.get("heat") or {}
    heat_sx, heat_color = _heat_state(cfg, timeline, t)
    hw = _heat_weight(cfg, timeline, t) if heat_cfg.get("enabled") else 0.0

    def _hold(value: float, stack_key: str, neutral: float) -> float:
        """红温让位：未勾选叠加时，把该动画量往中性值拉回。"""
        if hw <= 0 or heat_cfg.get(stack_key, True):
            return value
        return neutral + (value - neutral) * (1.0 - hw)

    breath = _hold(breath, "stack_breath", 1.0)
    bdy = _hold(bdy, "stack_bounce", 0.0)
    bsy = _hold(bsy, "stack_bounce", 1.0)
    bsx = _hold(bsx, "stack_bounce", 1.0)
    spin_sx = _hold(spin_sx, "stack_spin", 1.0)
    kf_dx = _hold(kf_dx, "stack_keyframe", 0.0)
    kf_dy = _hold(kf_dy, "stack_keyframe", 0.0)
    kf_sx = _hold(kf_sx, "stack_keyframe", 1.0)
    kf_sy = _hold(kf_sy, "stack_keyframe", 1.0)
    pulse = _hold(pulse, "stack_pulse", 1.0)

    s = s_base * breath

    # 双脚固定：弹跳（ground）或呼吸（breath.ground）任一开，缩放就以脚底为锚点
    sb_cfg = char_cfg.get("speech_bounce") or {}
    br_cfg = char_cfg.get("breath") or {}
    bounce_ground = bool(sb_cfg.get("ground")) and bool(sb_cfg.get("enabled"))
    breath_ground = bool(br_cfg.get("ground")) and bool(br_cfg.get("enabled"))
    ground = bounce_ground or breath_ground
    char_h = assets.character.height
    h0 = char_h * s                      # 未挤压时立绘在画布上的高度
    if bounce_ground:
        bsy += (-bdy) / max(h0, 1.0)     # 向上弹 → 向上拉长
        bdy = 0.0

    # 通道归属（正交叠加，互不覆盖）：
    #   弹跳 → dy/sy(bsy)/sx(bsx)；陀螺转 → sx(spin_sx)/flip；
    #   双关键帧 → dx/dy/sx/sy(kf_*)；音频响应 → 整体缩放(pulse)；呼吸 → s（最低权重）
    #   红温 → sx 额外乘 (1+heat_sx)，颜色通道单独处理
    sx = s * bsx * spin_sx * kf_sx * pulse * (1.0 + heat_sx)
    sy = s * bsy * kf_sy * pulse
    dy = bdy + kf_dy
    cx = cx + kf_dx

    # 脚底基准线：固定地面时用"无呼吸"的基础缩放计算，保证呼吸时脚也不动
    bottom = cy + char_h * (s_base if ground else s) / 2.0
    layout_bottom = cy + char_h / 2.0    # 脚底在"未缩放布局"里的 y 坐标

    # 面部特征点跟随立绘变换：默认以立绘中心为基准；固定地面时以脚底为基准。
    # 陀螺转镜像时，嘴/眼的水平位置绕 cx 同步翻转，不许脱节。
    xdir = -1.0 if spin_flip else 1.0
    if ground:
        def face_point(ax: float, ay: float) -> tuple[float, float]:
            rx = cx + (ax - cx) * sx * xdir
            ry = bottom + dy + (ay - layout_bottom) * sy
            return rx, ry
    else:
        def face_point(ax: float, ay: float) -> tuple[float, float]:
            rx = cx + (ax - cx) * sx * xdir
            ry = (ay - cy) * sy + cy + dy
            return rx, ry

    def sprite(key: str, img: Image.Image, wscale: float, hscale: float,
               px: float, py: float, flip: bool = False) -> Sprite:
        w = max(1, round(img.width * wscale))
        h = max(1, round(img.height * hscale))
        return (key, img, px, py, w, h, flip)

    sprites: list[Sprite] = []

    # ---- 口型 / 立绘 ----
    mouth_cfg = cfg["mouth"]
    raw_shape = timeline.shape_at(t)
    shape = resolve_shape(raw_shape, cfg)

    if mouth_cfg.get("mode", "overlay") == "swap":
        # 整图切换：直接使用该口型对应的完整立绘（闭口 = 基础立绘）
        body = assets.mouths.get(shape) or assets.character
        bkey = f"swap:{shape}"
        # 眨眼：优先切同口型的闭眼立绘，没有就用闭眼闭嘴立绘
        if assets.closed_eye and _is_blinking(blinks, t):
            ce = assets.closed_eye.get(shape) or assets.closed_eye.get("closed")
            if ce is not None:
                body = ce
                bkey = f"swapce:{shape}"
        body_h = max(1, round(body.height * sy))
        if ground:
            sprites.append(sprite(bkey, body, sx, sy, cx,
                                  bottom + dy - body_h / 2, spin_flip))
        else:
            sprites.append(sprite(bkey, body, sx, sy, cx, cy + dy, spin_flip))
    else:
        # 贴嘴模式：无嘴基础立绘（眨眼换成无嘴闭眼立绘）+ 嘴巴零件
        blink_art = (assets.character_blink is not None
                     and _is_blinking(blinks, t))
        body = assets.character_blink if blink_art else assets.character
        bkey = "charblink" if blink_art else "char"
        char_img_h = max(1, round(body.height * sy))
        if ground:
            sprites.append(sprite(bkey, body, sx, sy, cx,
                                  bottom + dy - char_img_h / 2, spin_flip))
        else:
            sprites.append(sprite(bkey, body, sx, sy, cx, cy + dy,
                                  spin_flip))

        # 闭嘴状态：如果没有专门的 closed 嘴图，就直接用立绘（无嘴）本身
        if shape == "closed" and "closed" not in assets.mouths:
            return bg, sprites

        base_scale = float(mouth_cfg.get("scale", 1.0))
        stx = float(mouth_cfg.get("stretch_x", 1.0))
        sty = float(mouth_cfg.get("stretch_y", 1.0))
        msx = base_scale * stx * sx
        msy = base_scale * sty * sy
        if (mouth_cfg.get("normalize", False) and getattr(assets, "mouth_ref", 0)):
            _img = assets.mouths[shape]
            _k = assets.mouth_ref / max(1, max(_img.width, _img.height))
            msx *= _k
            msy *= _k
        # 旋转（实时）：取旋转后的图 + 尺寸补偿，保证只转不变大
        _rot = float(mouth_cfg.get("rotation", 0) or 0)
        _mimg, _rfix = assets.mouth_for(shape, _rot)
        if _rfix != 1.0:
            msx *= _rfix
            msy *= _rfix
        # 逐口型缩放（用户自己调）：{"A": 1.2, "closed": 3.0}
        _per = (mouth_cfg.get("scales") or {}).get(shape)
        if _per:
            try:
                _pv = float(_per)
                msx *= _pv
                msy *= _pv
            except (TypeError, ValueError):
                pass
        _drag = mouth_cfg.get("_drag")
        if _drag:      # 拖动调位置期间：直接跟鼠标，不做动作变换
            mx, my = float(_drag[0]), float(_drag[1])
        else:
            mx, my = face_point(mouth_cfg["anchor_x"], mouth_cfg["anchor_y"])
        offset = mouth_cfg.get("offsets", {}).get(shape, [0, 0])
        # 嘴可以单独镜像：和整体转向（spin_flip）叠加时用异或
        mouth_flip = bool(spin_flip) ^ bool(mouth_cfg.get("mirror", False))
        # key 带角度：缓存（CPU 缩放 / GPU 纹理）才能区分不同角度
        _mkey = f"mouth:{shape}" if abs(_rot) <= 0.01 else f"mouth:{shape}@{round(_rot, 1)}"
        sprites.append(sprite(_mkey, _mimg, msx, msy,
                              mx + offset[0] * sx * xdir, my + offset[1] * sy,
                              mouth_flip))

    # ---- 眨眼 ----
    # 已有「闭眼立绘」时，眨眼完全由整图切换完成，不能再叠一张闭眼贴图
    # （否则脸上会出现两套眼睛：一套是整图，一套是贴图）
    has_closed_eye_art = bool((cfg.get("mouth") or {}).get("closed_eye_shapes"))
    has_blink_art = assets.character_blink is not None
    if (assets.eyes_closed is not None and not has_closed_eye_art
            and not has_blink_art and _is_blinking(blinks, t)):
        eyes_cfg = cfg["eyes"]
        ex, ey = face_point(eyes_cfg["anchor_x"], eyes_cfg["anchor_y"])
        sprites.append(sprite("eyes", assets.eyes_closed,
                              eyes_cfg.get("scale", 1.0) * sx,
                              eyes_cfg.get("scale", 1.0) * sy, ex, ey,
                              spin_flip))

    return bg, sprites


def compose_frame(
    assets: Assets,
    cfg: dict,
    timeline: Timeline,
    t: float,
    blinks: list[tuple[float, float]],
) -> Image.Image:
    """CPU 后端：按 plan_frame 的方案用 Pillow 合成一帧（RGBA）。"""
    canvas_cfg = cfg["canvas"]
    bg, sprites = plan_frame(assets, cfg, timeline, t, blinks)
    size = (canvas_cfg["width"], canvas_cfg["height"])
    _, heat_k = _heat_state(cfg, timeline, t)
    if heat_k <= 0.002:
        frame = Image.new("RGBA", size, bg or (0, 0, 0, 0))
        for key, img, px, py, w, h, flip in sprites:
            spr = assets.resized_px(key, img, w, h, flip)
            frame.alpha_composite(spr, (int(round(px - w / 2)), int(round(py - h / 2))))
        return frame
    # 红温：人物单独一层 → 染色 → 贴背景（背景不跟着泛红）
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    for key, img, px, py, w, h, flip in sprites:
        spr = assets.resized_px(key, img, w, h, flip)
        layer.alpha_composite(spr, (int(round(px - w / 2)), int(round(py - h / 2))))
    heat_cfg = cfg["character"].get("heat") or {}
    color = tuple(heat_cfg.get("color") or (255, 48, 32))
    layer = tint_rgba(layer, heat_k, color)
    frame = Image.new("RGBA", size, bg or (0, 0, 0, 0))
    frame.alpha_composite(layer)
    return frame


# ============================================================================
# 渲染主流程
# ============================================================================


def estimate_output_bytes(cfg: dict, duration: float, ext: str,
                          mov_codec: str = "prores") -> float:
    """粗估输出体积（字节），用于开渲前检查磁盘空间。

    经验系数（每像素每帧字节数）：ProRes 4444 ≈ 1.2、qtrle ≈ 0.8、
    H.264/webm ≈ 0.15。只求量级正确，偏保守。
    """
    w = cfg["canvas"]["width"]
    h = cfg["canvas"]["height"]
    fps = cfg.get("fps", 30)
    frames = max(1.0, duration * fps)
    if ext == ".mov":
        per_px = 1.2 if mov_codec != "qtrle" else 0.8
    else:
        per_px = 0.15
    return w * h * frames * per_px


def check_disk_space(output_path: str | Path, need_bytes: float) -> str | None:
    """输出盘剩余空间不足时返回提示文本（含建议），够则返回 None。"""
    import shutil

    p = Path(output_path).resolve()
    probe = p.parent
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        free = shutil.disk_usage(str(probe)).free
    except Exception:
        return None
    # 留 800MB 余量给临时文件与系统
    if free >= need_bytes + 800 * 1024 * 1024:
        return None
    gb = lambda n: n / (1024 ** 3)
    return (
        f"磁盘空间不足：输出盘 {probe.drive} 剩余 {gb(free):.2f} GB，"
        f"本次预计需要约 {gb(need_bytes):.1f} GB。\n"
        f"解决办法（任选）：\n"
        f"  1) 把输出路径改到空间更大的磁盘；\n"
        f"  2) 改用「透明 MOV·RLE」（体积约为 ProRes 的 1/3~1/5）；\n"
        f"  3) 改用 MP4（体积最小，但不带透明通道）；\n"
        f"  4) 清理磁盘后重试。")


def render(
    cfg: dict,
    timeline: Timeline,
    output_path: str | Path,
    duration: float,
    audio_path: str | Path | None = None,
    progress_cb=None,
    cancel_cb=None,
    gpu: bool = False,
) -> None:
    """渲染整条时间轴到文件。

    输出格式由 output_path 扩展名决定：.mp4 / .webm / .gif；
    若 output_path 是目录，则导出 PNG 帧序列。

    progress_cb: 可选回调 progress_cb(已完成帧数, 总帧数)。
    cancel_cb: 可选回调，返回 True 时中止渲染。
    gpu: True 时 mp4 走 GPU 管线（OpenGL 合成 + 显卡硬编），失败自动回退 CPU。
    """
    output_path = Path(output_path)
    ext = output_path.suffix.lower()

    if gpu and ext == ".mp4":
        try:
            from .gpu_renderer import render_gpu
            render_gpu(cfg, timeline, output_path, duration,
                       audio_path=audio_path, progress_cb=progress_cb,
                       cancel_cb=cancel_cb)
            return
        except Exception as exc:
            print(f"[GPU] 不可用，回退 CPU 渲染：{exc}")
    fps = cfg["fps"]
    assets = Assets(cfg)
    blinks = _blink_windows(cfg, duration)
    total_frames = max(1, int(round(duration * fps)))

    def _frame(i: int) -> Image.Image:
        return compose_frame(assets, cfg, timeline, i / fps, blinks)

    if cancel_cb and cancel_cb():
        raise RuntimeError("用户取消了渲染。")

    is_dir = output_path.is_dir() or ext == ""

    # ---- GIF：内存收集后 Pillow 导出 ----
    if ext == ".gif":
        output_path.parent.mkdir(parents=True, exist_ok=True)
        frames_p = []
        bg = cfg["canvas"].get("background")
        for i in range(total_frames):
            t = i / fps
            fr = compose_frame(assets, cfg, timeline, t, blinks)
            if not bg:
                base = Image.new("RGBA", fr.size, (255, 255, 255, 255))
                base.alpha_composite(fr)
                fr = base
            frames_p.append(fr.convert("P", palette=Image.ADAPTIVE))
            if progress_cb:
                progress_cb(i + 1, total_frames)
            if cancel_cb and cancel_cb():
                raise RuntimeError("用户取消了渲染。")
        frames_p[0].save(
            output_path,
            save_all=True,
            append_images=frames_p[1:],
            duration=int(round(1000 / fps)),
            loop=0,
            optimize=True,
        )
        print(f"[完成] GIF 已导出: {output_path}（{total_frames} 帧）")
        return

    # ---- PNG 帧序列 ----
    if is_dir:
        output_path.mkdir(parents=True, exist_ok=True)
        for i in range(total_frames):
            t = i / fps
            fr = compose_frame(assets, cfg, timeline, t, blinks)
            fr.save(output_path / f"frame_{i + 1:06d}.png")
            if progress_cb:
                progress_cb(i + 1, total_frames)
            if cancel_cb and cancel_cb():
                raise RuntimeError("用户取消了渲染。")
        print(f"[完成] 帧序列已导出: {output_path}（{total_frames} 帧）")
        return

    # ---- mp4 / webm / mov：帧数据走管道直推 ffmpeg（不写临时 PNG）----
    if ext not in (".mp4", ".webm", ".mov"):
        raise ValueError(
            f"不支持的输出格式: {ext}（可选 .mp4 / .webm / .mov / .gif / 帧序列目录）")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    # 开渲前检查输出盘剩余空间（避免渲到一半 ffmpeg 报 No space left）
    _codec = (cfg.get("video") or {}).get("mov_codec", "prores")
    _need = estimate_output_bytes(cfg, duration, ext, _codec)
    _warn = check_disk_space(output_path, _need)
    if _warn:
        raise RuntimeError(_warn)
    W = cfg["canvas"]["width"]
    H = cfg["canvas"]["height"]
    exe = get_ffmpeg_exe()

    cmd = [
        exe, "-y",
        "-nostats", "-loglevel", "error",   # 压低 stderr 输出，防止管道堵塞
        "-f", "rawvideo", "-pix_fmt", "rgba",
        "-s", f"{W}x{H}", "-framerate", str(fps),
        "-i", "pipe:0",
    ]
    if audio_path:
        cmd += ["-i", str(audio_path)]
    # 显式锁定流映射：视频永远来自管道画面，音频只取音频流
    # （防止带封面图的 mp3 等文件让 ffmpeg 选错视频流）
    cmd += ["-map", "0:v:0"]
    if audio_path:
        cmd += ["-map", "1:a?"]
    if ext == ".mp4":
        cmd += [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p",
            "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-r", str(fps),
        ]
        if audio_path:
            cmd += ["-c:a", "aac", "-b:a", "192k"]
    elif ext == ".mov":
        mov_codec = (cfg.get("video") or {}).get("mov_codec", "prores")
        if mov_codec == "qtrle":
            # QuickTime 动画 RLE：2D 立绘动画（大面积纯色+长时间静止）压缩率极高，
            # 编码快、体积远小于 ProRes，剪映/PR/AE 可用
            cmd += [
                "-c:v", "qtrle", "-pix_fmt", "argb",
                "-r", str(fps),
            ]
        else:
            # 透明 MOV：ProRes 4444 携带 Alpha 通道（兼容性最好，但体积大）
            cmd += [
                "-c:v", "prores_ks", "-profile:v", "4444",
                "-pix_fmt", "yuva444p10le",
                "-r", str(fps),
            ]
        if audio_path:
            cmd += ["-c:a", "aac", "-b:a", "192k"]
    else:  # webm（VP9 保留透明通道）
        cmd += [
            "-c:v", "libvpx-vp9",
            # 提速：row-mt 多线程 + cpu-used 4（默认 0 是最慢档）
            "-deadline", "good", "-cpu-used", "4", "-row-mt", "1",
            "-crf", "30", "-b:v", "1M",
            "-pix_fmt", "yuva420p",
            # 关键：auto-alt-ref 开着会静默丢弃 Alpha 通道！
            "-auto-alt-ref", "0",
            "-r", str(fps),
        ]
        if audio_path:
            cmd += ["-c:a", "libopus", "-b:a", "160k"]
    # 注意：不要加 -shortest。我们的视频时长 = max(音频, 歌词) + 结尾留白，
    # -shortest 会在音频结束时提前退出（写帧直接 Broken pipe），并吃掉结尾留白。
    cmd += [str(output_path)]

    # mp4 不支持透明：缺背景时压到黑底；mov/webm 保留透明
    flatten_bg = None
    if ext == ".mp4" and not cfg["canvas"].get("background"):
        flatten_bg = (0, 0, 0, 255)

    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        **subprocess_quiet_kwargs(),
    )
    rc = 1
    try:
        for i in range(total_frames):
            t = i / fps
            fr = compose_frame(assets, cfg, timeline, t, blinks)
            if flatten_bg:
                base = Image.new("RGBA", fr.size, flatten_bg)
                base.alpha_composite(fr)
                fr = base
            try:
                proc.stdin.write(fr.tobytes())
            except (BrokenPipeError, OSError) as werr:
                # ffmpeg 中途退出（管道已关）：排空 stderr 拿真实原因再抛
                detail = proc.stderr.read().decode("utf-8", errors="replace")
                raise RuntimeError(
                    f"ffmpeg 在渲染第 {i + 1} 帧时退出（{werr}）。\n"
                    f"ffmpeg 报错：\n{detail[-2000:] or '（无输出）'}\n"
                    f"提示：若使用的是 RLE 透明 MOV，可改选 ProRes 试试。")
            if progress_cb:
                progress_cb(i + 1, total_frames)
            if (i + 1) % 30 == 0 or i + 1 == total_frames:
                print(f"  渲染帧 {i + 1}/{total_frames}")
            if cancel_cb and cancel_cb():
                proc.kill()
                raise RuntimeError("用户取消了渲染。")
        proc.stdin.close()
        err = proc.stderr.read()
        rc = proc.wait()
    except BaseException:
        try:
            proc.kill()
        except Exception:
            pass
        raise

    if rc != 0:
        raise RuntimeError(f"ffmpeg 编码失败:\n{err[-3000:]}")

    print(f"[完成] 视频已导出: {output_path}（{total_frames} 帧，{duration:.2f} 秒）")
