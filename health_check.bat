@echo off
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
if exist "%LOCALAPPDATA%\Python\bin\python.exe" set "PATH=%LOCALAPPDATA%\Python\bin;%PATH%"

echo ========================================================
echo   Stock-Radar One-Click Full Platform Health Check
echo ========================================================
echo.
echo [1/5] Local Bridge Keys ^& Secret Gist Sync Status...
python grok_bridge.py --status

echo.
echo [2/5] Windows Scheduled Tasks (All 6 should be Ready / Last Result 0)...
powershell -NoProfile -Command "schtasks /query /fo CSV /v | ConvertFrom-Csv | Where-Object { $_.TaskName -like '*StockRadar*' } | Select-Object TaskName, Status, 'Last Run Time', 'Next Run Time', 'Last Result' | Format-Table -AutoSize"

echo.
echo [3/5] Recent 5 Grok Webhook Deliveries (Should be HTTP 200)...
python -c "import os; p=os.path.join(os.environ['LOCALAPPDATA'],'stock-radar','webhook_delivery.log'); print('\n'.join(open(p,encoding='utf-8').read().splitlines()[-5:]) if os.path.exists(p) else '[WARN] No webhook_delivery.log found yet.')"

echo.
echo [4/5] Strict Privacy ^& Security Audit (0 Findings = PASS)...
python security_audit.py --strict

echo.
echo [5/5] Cross-Tool QA ^& Live GitHub Actions Health Check...
python radar_excellence.py --no-scout

echo.
echo ========================================================
echo   Check complete! All Green / PASS / HTTP 200 / Result 0 = Healthy.
echo ========================================================
pause
