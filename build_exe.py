"""打包脚本：PyInstaller 打 gui.py 为单文件 exe。

用法：.venv/Scripts/python.exe build_exe.py
产物：dist/自动配口型.exe
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"


def main():
    # tkinterdnd2 的 tkdnd 二进制需要随包带上
    import tkinterdnd2
    tkdnd = Path(tkinterdnd2.__file__).parent / "tkdnd"

    import imageio_ffmpeg
    ff = Path(imageio_ffmpeg.get_ffmpeg_exe())

    args = [
        str(VENV_PY), "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile",                    # 单文件 exe
        "--windowed",                   # 无控制台黑窗
        "--name", "自动配口型",
        "--add-data", f"{tkdnd};tkinterdnd2/tkdnd",
        "--add-binary", f"{ff};imageio_ffmpeg/binaries",
        "--add-data", f"{ROOT / 'README.md'};.",
        "--add-data", f"{ROOT / 'config.example.json'};.",
        "--hidden-import", "tkinterdnd2",
        "--collect-data", "pypinyin",
        "--collect-data", "pykakasi",
        "--exclude-module", "torch",
        "--exclude-module", "whisperx",
        "--exclude-module", "moderngl",   # GPU 渲染在 exe 里不稳，让用户走 CPU
        str(ROOT / "gui.py"),
    ]
    print(" ".join(args))
    subprocess.run(args, check=True, cwd=ROOT)
    print("\n打包完成 → dist/自动配口型.exe")


if __name__ == "__main__":
    main()
