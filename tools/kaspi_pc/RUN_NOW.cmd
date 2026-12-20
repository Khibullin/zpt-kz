@echo off
setlocal
set PYTHONUTF8=1
chcp 65001 >nul
cd /d "%LOCALAPPDATA%\KaspiMonitor107"
"venv\Scripts\python.exe" agent.py
echo.
pause
