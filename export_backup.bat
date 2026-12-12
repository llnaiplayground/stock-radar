@echo off
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
if exist "%LOCALAPPDATA%\Python\bin\python.exe" set "PATH=%LOCALAPPDATA%\Python\bin;%PATH%"

echo ========================================================
echo   Stock-Radar One-Click Encrypted Backup Export
echo ========================================================
echo.
echo [INFO] Opening folder picker to choose where to save stock_radar_backup.enc...
echo        (Press Cancel to use default %%LOCALAPPDATA%%\stock_radar_backup.enc)
echo.
python migrate_tool.py --export --pick-dir
echo.
pause
