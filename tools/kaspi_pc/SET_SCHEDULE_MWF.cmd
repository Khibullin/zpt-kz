@echo off
setlocal
set "KASPI_SCHEDULE_PYTHON=%LOCALAPPDATA%\KaspiMonitor107\venv\Scripts\python.exe"
if not exist "%KASPI_SCHEDULE_PYTHON%" (
  echo KaspiMonitor107 Python was not found. Run on the PC with the installed collector.
  pause
  exit /b 1
)
"%KASPI_SCHEDULE_PYTHON%" "%~dp0configure_schedule.py"
set "KASPI_SCHEDULE_EXIT=%ERRORLEVEL%"
pause
exit /b %KASPI_SCHEDULE_EXIT%
