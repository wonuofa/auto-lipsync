"""音频 RMS 包络：供"音频响应缩放"动画使用。

- 优先用 imageio-ffmpeg 自带的 ffmpeg 解码（支持 wav/mp3/m4a 等全部格式）；
- ffmpeg 不可用时退回纯 Python（wave 模块读 PCM wav），不引入 numpy 硬依赖；
- 输出：10ms 一跳的 RMS 序列，经移动平均平滑，并按峰值归一化（0~1）。
"""

from __future__ import annotations

import math
import subprocess
from array import array
from pathlib import Path

_HOP = 0.01          # 包络时间分辨率（10ms）
_SR = 16000          # 解码采样率（包络不需要高保真）

_CACHE: dict[tuple, tuple[list[float], float]] = {}


def load_envelope(audio_path: str | Path, smooth_ms: float = 150.0
                  ) -> tuple[list[float], float] | None:
    """返回 (归一化平滑 RMS 包络, hop 秒)。失败返回 None。"""
    p = Path(audio_path)
    key = (str(p), p.stat().st_mtime if p.exists() else 0, float(smooth_ms))
    if key in _CACHE:
        return _CACHE[key]
    result = _load_envelope_uncached(p, smooth_ms)
    if result is not None:
        _CACHE.clear()
        _CACHE[key] = result
    return result


def _load_envelope_uncached(audio_path: Path, smooth_ms: float
                            ) -> tuple[list[float], float] | None:
    samples = _decode_ffmpeg(audio_path)


def _decode_ffmpeg(audio_path: str | Path) -> array | None:
    """ffmpeg 解码为 16k 单声道 float32。失败返回 None。"""
    try:
        from .renderer import get_ffmpeg_exe, subprocess_quiet_kwargs

        cmd = [
            get_ffmpeg_exe(), "-v", "error", "-i", str(audio_path),
            "-ac", "1", "-ar", str(_SR), "-f", "f32le", "pipe:1",
        ]
        out = subprocess.run(
            cmd, capture_output=True, **subprocess_quiet_kwargs(),
        ).stdout
        if not out:
            return None
        return array("f", out)
    except Exception:
        return None


def _decode_wave(audio_path: str | Path) -> array | None:
    """纯 Python 兜底：wave 模块读 PCM wav，转 16k 单声道 float。"""
    import audioop
    import wave

    try:
        with wave.open(str(audio_path), "rb") as w:
            raw = w.readframes(w.getnframes())
            sw = w.getsampwidth()
            if sw == 2:
                pass
            elif sw == 4:
                raw = audioop.lin2lin(raw, 4, 2)
            else:
                raw = audioop.lin2lin(raw, sw, 2)
            if w.getnchannels() > 1:
                raw = audioop.tomono(raw, 2, 0.5, 0.5)
            raw, _ = audioop.ratecv(raw, 2, 1, w.getframerate(), _SR, None)
            data = array("h", raw)
            return array("f", (s / 32768.0 for s in data))
    except Exception:
        return None


def load_envelope(audio_path: str | Path, smooth_ms: float = 150.0
                  ) -> tuple[list[float], float] | None:
    """返回 (归一化平滑 RMS 包络, hop 秒)。失败返回 None。"""
    samples = _decode_ffmpeg(audio_path)
    if samples is None:
        samples = _decode_wave(audio_path)
    if samples is None or not samples:
        return None

    hop_n = max(1, int(_SR * _HOP))
    env: list[float] = []
    for i in range(0, len(samples) - hop_n + 1, hop_n):
        seg = samples[i:i + hop_n]
        env.append(math.sqrt(sum(x * x for x in seg) / hop_n))

    # 移动平均平滑
    win = max(1, int((smooth_ms / 1000.0) / _HOP))
    if win > 1 and len(env) > win:
        smoothed = []
        acc = sum(env[:win])
        smoothed.extend([acc / win] * (win // 2))
        for i in range(len(env) - win):
            smoothed.append(acc / win)
            acc += env[i + win] - env[i]
        smoothed.extend([acc / win] * (len(env) - len(smoothed)))
        env = smoothed

    peak = max(env) if env else 0.0
    if peak <= 1e-8:
        return None
    env = [v / peak for v in env]
    return env, _HOP


def attach_audio_envelope(cfg: dict, audio_path: str | Path | None,
                          log=lambda s: None) -> None:
    """把包络预算结果挂到 cfg 上（供 plan_frame 的 _audio_pulse_factor 读取）。

    动画未开启或没有音频时不做任何事；开启但没音频/解码失败时记日志并自动禁用。
    """
    ap = cfg["character"].get("audio_pulse") or {}
    if not ap.get("enabled"):
        return
    if not audio_path or not Path(audio_path).exists():
        log("音频响应缩放：未选择音频文件，已自动禁用")
        ap["enabled"] = False
        return
    result = load_envelope(audio_path, float(ap.get("smooth_ms", 150)))
    if result is None:
        log("音频响应缩放：音频解码失败，已自动禁用")
        ap["enabled"] = False
        return
    env, hop = result
    ap["_env"] = env
    ap["_hop"] = hop
    ap["_mean"] = sum(env) / len(env)
    log(f"音频响应缩放：包络就绪（{len(env)} 帧，平滑 {ap.get('smooth_ms', 150)}ms）")
