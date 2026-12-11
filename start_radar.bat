@echo off
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
if exist "%LOCALAPPDATA%\Python\bin\python.exe" set "PATH=%LOCALAPPDATA%\Python\bin;%PATH%"

echo ========================================================
echo   Stock-Radar One-Click Sync and Monitor Launcher
echo ========================================================

echo [1/4] Running Security Audit and Unit Tests...
python security_audit.py --strict
if errorlevel 1 (
    echo [ERROR] Security audit failed! Upload blocked.
    pause
    exit /b 1
)
python -m unittest discover -s tests -b
if errorlevel 1 (
    echo [ERROR] Unit tests failed! Upload blocked.
    pause
    exit /b 1
)

echo.
echo [2/4] Syncing latest Futu holdings from Telegram / Remote...
python grok_bridge.py --poll-tg --poll-remote

echo.
echo [3/4] Syncing changed files to GitHub...
python grok_bridge.py --sync-repo --dispatch-if-changed

echo.
echo [4/4] Launching Monitor Windows (auto-closing stale windows and enabling dedup lock)...
taskkill /FI "WINDOWTITLE eq Stock-Radar Holdings Monitor*" /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Stock-Radar US Open Hunter*" /F >nul 2>&1
start "Stock-Radar Holdings Monitor" cmd /k "chcp 65001 >nul && python local_advisor.py --watch --interval 1800"
start "Stock-Radar US Open Hunter" cmd /k "chcp 65001 >nul && python us_open_hunter.py --loop --interval 120"
echo.
echo [OK] Sync complete and both monitor windows launched!
timeout /t 4 >nul
