@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
if exist "%LOCALAPPDATA%\Python\bin\python.exe" set "PATH=%LOCALAPPDATA%\Python\bin;%PATH%"

echo ========================================================
echo   Stock-Radar Personal PC One-Click Restore ^& Setup
echo ========================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.14 was not found on this PC!
    echo Please install Python 3.14 first, then double-click this script again.
    echo.
    pause
    exit /b 1
)

set "PROJ_DIR="
if exist "%~dp0migrate_tool.py" (
    set "PROJ_DIR=%~dp0."
) else (
    echo [1/3] Please select the downloaded Stock-Radar folder (contains migrate_tool.py^)...
    for /f "usebackq delims=" %%D in (`python -c "import tkinter as tk; from tkinter import filedialog; r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True); p = filedialog.askdirectory(title='請選擇已下載的 Stock-Radar 專案資料夾 (內含 migrate_tool.py)'); r.destroy(); print(p or '')"`) do set "PROJ_DIR=%%D"
)

if "%PROJ_DIR%"=="" (
    set /p "PROJ_DIR=Please paste the Stock-Radar project folder path (or press Enter to cancel): "
)

if "%PROJ_DIR%"=="" (
    echo [ABORT] No project folder selected.
    pause
    exit /b 1
)

if not exist "%PROJ_DIR%\migrate_tool.py" (
    echo [ERROR] migrate_tool.py was not found in: "%PROJ_DIR%"
    echo Please select the Stock-Radar root folder (e.g. stock-radar-main^).
    pause
    exit /b 1
)

cd /d "%PROJ_DIR%"
echo [OK] Project folder: "%CD%"
echo.
echo [2/3] Please select your stock_radar_backup.enc file and enter password...
python migrate_tool.py --import-gui
echo.
pause
