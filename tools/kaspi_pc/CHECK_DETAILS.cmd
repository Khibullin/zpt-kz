@echo off
setlocal
set PYTHONUTF8=1
chcp 65001 >nul
"%LOCALAPPDATA%\KaspiMonitor107\venv\Scripts\python.exe" -u "%~dp0card_details.py"
echo.
pause
