@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

set "PY_EXE=python"
if exist "%LOCALAPPDATA%\Python\bin\python.exe" (
    set "PY_EXE=%LOCALAPPDATA%\Python\bin\python.exe"
)

echo ========================================================
echo   Stock-Radar One-Click Launcher (Zero Grok Token)
echo ========================================================
echo [1/2] Starting Holdings Traffic-Light & 05:30 Morning Monitor (every 30m)...
start "Stock-Radar Holdings Monitor" cmd /k "chcp 65001 >nul && "%PY_EXE%" local_advisor.py --watch --interval 1800"
echo [2/2] Starting US Open First-2H 5D Swing Hunter (every 2m)...
start "Stock-Radar US Open Hunter" cmd /k "chcp 65001 >nul && "%PY_EXE%" us_open_hunter.py --loop --interval 120"
echo.
echo [OK] Both monitor windows launched! Portfolio balance auto-loaded from %%LOCALAPPDATA%%\stock-radar\portfolio_state.json.
timeout /t 4 >nul
