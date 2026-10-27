@echo off
rem ============================================================
rem  Auto Lip-Sync GUI launcher (double-click to start)
rem ============================================================
cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "gui.py"
) else if exist ".venv\Scripts\python.exe" (
    start "" ".venv\Scripts\python.exe" "gui.py"
) else (
    echo.
    echo   [ERROR] Virtual environment not found: .venv
    echo   Please install first:
    echo     python -m venv .venv
    echo     .venv\Scripts\python.exe -m pip install -r requirements.txt
    echo.
    pause
)
