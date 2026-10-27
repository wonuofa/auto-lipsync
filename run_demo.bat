@echo off
chcp 65001 >nul
cd /d %~dp0

rem 如果演示素材还没生成，先生成
if not exist "demo\config.demo.json" (
    echo 正在生成演示素材...
    ".venv\Scripts\python.exe" tools_make_demo.py
)

echo.
echo ===== 日文演示（MIDI + 音频 → MP4）=====
".venv\Scripts\python.exe" -m lipsync ^
    --config demo/config.demo.json ^
    --midi demo/demo_jp.mid ^
    --audio demo/demo_jp.wav ^
    -o demo/out_jp.mp4

echo.
echo ===== 中文演示（MIDI → MP4）=====
".venv\Scripts\python.exe" -m lipsync ^
    --config demo/config.demo.json ^
    --midi demo/demo_zh.mid ^
    -o demo/out_zh.mp4

echo.
echo ===== 英文演示（MIDI → MP4）=====
".venv\Scripts\python.exe" -m lipsync ^
    --config demo/config.demo.json ^
    --midi demo/demo_en.mid ^
    -o demo/out_en.mp4

echo.
echo 全部完成，视频在 demo 目录下。
pause
