# Stock-Radar 私人電腦 5 分鐘無縫遷移 ＆ 公司電腦安全離場指南

> 所有公開程式碼、策略規則（`GEMINI.md`、`GROK_SYSTEM_PROMPT.md`）、進度紀錄（`PROJECT_STATE.md`）與實戰帳本（`trades_ledger.csv`）已實時備份在 GitHub `llnaiplayground/stock-radar`；公司電腦上**真正屬於你個人的私密憑證與紀錄**只存放在 `%LOCALAPPDATA%\stock-radar\` 及 Windows 排程內的 6 項 `StockRadar_*` 任務。

---

## 第一部分：日後在私人電腦復活（任選方案 A 或方案 B）

### 方案 A（最高安全度・零舊檔交接｜推薦）
適合「公司電腦舊 Token 全部廢棄、私人電腦用全新憑證重新接駁」：
1. 在私人電腦安裝 **Python 3.14**，並從 GitHub 下載或 clone `llnaiplayground/stock-radar`。
2. 打開 CMD 進入專案根目錄並安裝依賴套件（`requests`、`pandas`、`yfinance`、`plotly`）：
   ```cmd
   cd /d "<你的私人電腦專案資料夾>"
   "%LOCALAPPDATA%\Python\bin\python.exe" -m pip install requests pandas yfinance plotly
   ```
3. 依次執行精靈輸入全新憑證並註冊背景排程：
   ```cmd
   "%LOCALAPPDATA%\Python\bin\python.exe" grok_bridge.py --setup
   "%LOCALAPPDATA%\Python\bin\python.exe" grok_bridge.py --setup-github
   "%LOCALAPPDATA%\Python\bin\python.exe" grok_bridge.py --setup-gist
   "%LOCALAPPDATA%\Python\bin\python.exe" grok_bridge.py --install-schedule
   "%LOCALAPPDATA%\Python\bin\python.exe" grok_bridge.py --status
   ```
   *(若沿用原有 Secret Gist `GIST_ID`，只需於 `%LOCALAPPDATA%\stock-radar\secrets.json` 填入原有 `GIST_ID` 與新簽發嘅 `GIST_PAT` 即可無縫接回過往 Grok 紀錄。)*

### 方案 B（零依賴認證加密包・一按即搬 5 分鐘原樣復活｜最簡單）
適合想將公司電腦內的 `secrets.json`、Telegram/Grok 去重狀態及歷來 `grok_decisions_history.jsonl` / `daily_review_history.jsonl` 全自動搬去私人電腦：
1. **在公司電腦一按打包**：
   - 直接雙擊桌面 **`Export_Stock_Radar_Backup.bat`**（或專案內 `export_backup.bat`）。
   - 視窗會彈出資料夾選擇框俾你揀 `stock_radar_backup.enc` 放邊（例如 USB 手指、自設雲端或桌面；按取消則放預設 `%LOCALAPPDATA%`）。
   - 輸入兩次自設密碼（最少 8 位），即透過 Python 原生 `PBKDF2 + HMAC-SHA256` 認證加密輸出純亂碼密文（0 外部套件依賴），完成後自動打開檔案總管指住該 `.enc` 檔。
2. **在私人電腦雙擊自動還原並裝好 6 項排程**：
   - 先在私人電腦安裝 **Python 3.14**，從 GitHub 下載 `llnaiplayground/stock-radar`（並將 `.enc` 加密檔帶到私人電腦）。
   - 雙擊專案資料夾內的 **`restore_on_new_pc.bat`**（即使單獨將佢放去私人電腦桌面亦得，佢會彈窗叫你揀返專案資料夾）：
     ① 自動彈窗叫你揀 **`stock_radar_backup.enc`** 檔案；
     ② 自動檢查並補裝所需 Python 套件（`requests` / `pandas` / `yfinance` / `plotly`）；
     ③ 輸入密碼即還原全部私密設定、自動註冊 **6 項 Windows 背景排程**，並自動喺新電腦桌面建立 **`Start_Stock_Radar.bat`**，最後顯示全綠燈檢查結果（**用完記得刪除過渡 `.enc` 檔**）。

---

## 第二部分：公司電腦徹底離場清理（桌面一按・必須輸入 `CONFIRM`）

確認私人電腦運作正常（或決定停用公司機）後：
1. **桌面一按安全清理**：直接雙擊桌面 **`Offboard_Stock_Radar_Cleanup.bat`**（或專案內 `offboard_cleanup.bat`）。
   - 腳本會先自動做 `--dry-run` 預覽列出所有將被清理的項目（不會刪任何嘢）；
   - **必須親手輸入全大寫 `CONFIRM`** 先會真正動手：停止背景監控視窗 ➔ 移除全部 6 條 `StockRadar_*` Windows 排程 ➔ 以隨機位元組及零覆寫並永久刪除 `%LOCALAPPDATA%\stock-radar\` 內所有憑證、狀態與歷史紀錄 ➔ 清走本機 `local_brief.txt`、`scan_cache.json` 及桌面 `Start_Stock_Radar.bat` / `Export_Stock_Radar_Backup.bat`。
2. **清除桌面／OneDrive 專案資料夾**：手動刪除桌面或 OneDrive 內的 `stock-radar-main` 資料夾（並清空 OneDrive 資源回收桶）。
3. **30 秒遠端吊銷舊 Token（終極斷絕後患）**：
   - 到 GitHub Settings ➔ Developer settings ➔ Personal access tokens **Revoke（吊銷）** 舊公司機用過的 `GITHUB_PAT` 與 `GIST_PAT`；
   - 如選用方案 A，即使公司 IT 系統曾留存任何歷史檔案快照，亦已 **100% 無法讀取你的 Gist 或存取你的倉庫**。
