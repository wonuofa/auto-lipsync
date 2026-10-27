"""预览用音频播放器：样本级时钟，支持拖动定位。

- 音频先由 ffmpeg 解码成 16bit wav，再用 numpy 装进内存（4 分钟约 40MB，单声道）；
- 播放用 sounddevice 的回调式输出流，位置 = 样本游标 / 采样率，画面跟着音频时钟走；
- sounddevice / numpy 任一缺失，或解码失败：降级为 SilentClock（纯计时器，无声但画面照常）。
"""

from __future__ import annotations

import subprocess
import time
import wave
from pathlib import Path

from .renderer import get_ffmpeg_exe, subprocess_quiet_kwargs


def load_audio_pcm(path: str | Path, tmp_wav: Path) -> tuple["object", int] | None:
    """用 ffmpeg 把任意音频解码成 16bit 单声道 wav，读成 numpy int16 数组。"""
    try:
        import numpy as np
    except ImportError:
        return None
    exe = get_ffmpeg_exe()
    proc = subprocess.run(
        [exe, "-y", "-nostats", "-loglevel", "error", "-i", str(path),
         "-vn", "-ac", "1", "-ar", "44100", "-f", "wav", str(tmp_wav)],
        capture_output=True, **subprocess_quiet_kwargs())
    if proc.returncode != 0 or not tmp_wav.exists():
        return None
    try:
        with wave.open(str(tmp_wav), "rb") as w:
            frames = w.readframes(w.getnframes())
            sr = w.getframerate()
        return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0, sr
    except Exception:
        return None


class AudioPlayer:
    """回调式播放器：position() 返回精确到样本的播放位置（秒）。"""

    def __init__(self, data, samplerate: int):
        import sounddevice as sd

        self.data = data
        self.sr = samplerate
        self.cursor = 0
        self._sd = sd
        self._stream = sd.OutputStream(
            samplerate=samplerate, channels=1, dtype="float32",
            callback=self._callback, blocksize=2048)
        self.playing = False

    def _callback(self, outdata, frames, _time, _status):
        cur = self.cursor
        end = cur + frames
        chunk = self.data[cur:end]
        n = len(chunk)
        outdata[:n, 0] = chunk
        if n < frames:
            outdata[n:, 0] = 0.0
        self.cursor = min(end, len(self.data))

    def play(self):
        if not self.playing:
            self._stream.start()
            self.playing = True

    def pause(self):
        if self.playing:
            self._stream.stop()
            self.playing = False

    def seek(self, t: float):
        self.cursor = max(0, min(int(t * self.sr), len(self.data) - 1))

    def position(self) -> float:
        return self.cursor / self.sr

    @property
    def duration(self) -> float:
        return len(self.data) / self.sr

    @property
    def at_end(self) -> bool:
        return self.cursor >= len(self.data) - 1

    def close(self):
        try:
            self._stream.stop()
            self._stream.close()
        except Exception:
            pass


class SilentClock:
    """无声降级时钟：与 AudioPlayer 同接口，用系统时间计时。"""

    def __init__(self, duration: float):
        self._dur = duration
        self._t0 = None
        self._base = 0.0
        self.playing = False

    def play(self):
        if not self.playing:
            self._t0 = time.perf_counter()
            self.playing = True

    def pause(self):
        if self.playing:
            self._base = self.position()
            self.playing = False

    def seek(self, t: float):
        self._base = max(0.0, min(t, self._dur))
        if self.playing:
            self._t0 = time.perf_counter()

    def position(self) -> float:
        if self.playing and self._t0 is not None:
            return min(self._dur, self._base + time.perf_counter() - self._t0)
        return self._base

    @property
    def duration(self) -> float:
        return self._dur

    @property
    def at_end(self) -> bool:
        return self.position() >= self._dur

    def close(self):
        pass
