@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

echo ========================================================
echo   Stock-Radar One-Click Launcher (Zero Grok Token)
echo ========================================================
echo [1/2] Starting Holdings Traffic-Light Monitor (every 30m)...
start "Stock-Radar Holdings Monitor" cmd /k "chcp 65001 >nul && python local_advisor.py --watch --interval 1800 --equity 400000 --cash 220000"
echo [2/2] Starting US Open First-2H 5D Swing Hunter (every 2m)...
start "Stock-Radar US Open Hunter" cmd /k "chcp 65001 >nul && python us_open_hunter.py --loop --interval 120 --equity 400000"
echo.
echo [OK] Both monitor windows launched! Press Ctrl+C in a window to stop.
timeout /t 4 >nul
