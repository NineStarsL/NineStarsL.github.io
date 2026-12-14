@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONDONTWRITEBYTECODE=1
where python >nul 2>nul
if not errorlevel 1 (
    python tools\post_manager\server.py
) else (
    py -3 tools\post_manager\server.py
)
if errorlevel 1 pause
