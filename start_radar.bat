@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

set "PY_EXE=python"
if exist "%LOCALAPPDATA%\Python\bin\python.exe" (
    set "PY_EXE=%LOCALAPPDATA%\Python\bin\python.exe"
)

echo ========================================================
echo   Stock-Radar One-Click Sync ^& Monitor Launcher
echo ========================================================

echo [1/4] 執行私隱安全審查與單元測試防線 (Security ^& Unit Tests)...
"%PY_EXE%" security_audit.py --strict
if errorlevel 1 (
    echo [ERROR] 私隱安全審查未通過，已自動攔截上傳 GitHub！請檢查上面錯誤訊息。
    pause
    exit /b 1
)
"%PY_EXE%" -m unittest discover -s tests
if errorlevel 1 (
    echo [ERROR] 單元測試未通過，已自動攔截上傳 GitHub！請修復後再試。
    pause
    exit /b 1
)

echo.
echo [2/4] 檢查並同步最新富途持倉 (Telegram / Remote FUTU_SYNC)...
"%PY_EXE%" grok_bridge.py --poll-tg --poll-remote

echo.
echo [3/4] 自動比對並同步最新檔案上 GitHub（僅有檔案改動先觸發雲端 Action）...
"%PY_EXE%" grok_bridge.py --sync-repo --dispatch-if-changed

echo.
echo [4/4] 啟動雙黑框實時監控視窗（已內建跨視窗去重鎖，唔怕重複推播 TG）...
start "Stock-Radar Holdings Monitor" cmd /k "chcp 65001 >nul && "%PY_EXE%" local_advisor.py --watch --interval 1800"
start "Stock-Radar US Open Hunter" cmd /k "chcp 65001 >nul && "%PY_EXE%" us_open_hunter.py --loop --interval 120"
echo.
echo [OK] 同步完成並已啟動兩個監控視窗！（4秒後自動關閉本啟動頁）
timeout /t 4 >nul
