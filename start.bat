@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
  py -3 app.py %*
  exit /b
)
where python >nul 2>nul
if not errorlevel 1 (
  python app.py %*
  exit /b
)
echo Python 3.11+ not found. Install Python or run the packaged exe.
pause
exit /b 1
