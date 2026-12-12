@echo off
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
if exist "%LOCALAPPDATA%\Python\bin\python.exe" set "PATH=%LOCALAPPDATA%\Python\bin;%PATH%"

echo ========================================================
echo   Stock-Radar Safe Offboard Cleanup (CONFIRM Required)
echo ========================================================
echo.
python migrate_tool.py --offboard --dry-run
echo.
python migrate_tool.py --offboard
echo.
pause
