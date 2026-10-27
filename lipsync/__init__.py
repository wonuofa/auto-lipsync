"""自动对口型动画生成器（Auto Lip-Sync Animation Generator）。

输入 MIDI（或音频）+ 人物立绘 + 口型素材 + 歌词，
自动生成逐帧对口型动画（MP4 / GIF / 透明 WebM / PNG 帧序列）。

基本用法::

    python -m lipsync --config config.json --midi song.mid --audio song.wav -o out.mp4
"""

__version__ = "1.0.0"
