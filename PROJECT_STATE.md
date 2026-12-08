# Stock-Radar 專案最新狀態 (PROJECT_STATE) - Latest Update 2026-12-08 09:01 HKT

## 基本資訊
- **GitHub Repo:** `llnaiplayground/stock-radar`
- **最後更新:** `2026-12-08 09:01 HKT`（後續每次更新 `PROJECT_STATE.md` 均統一標註 `YYYY-MM-DD HH:MM HKT` 精確時間戳記）
- **本次更新摘要:**
  - 為 `hk_intraday_radar.py` 加入交易時段門禁（`is_intraday_market_session`：`09:30–15:15 HKT` 剔除 `12:00–13:00` 午休為盤中模式，其餘時段自動切換為「次日觀察模式」並阻擋非盤中誤導性 Telegram 推播）。
  - 更新 `.github/workflows/hk_intraday.yml`，在自動 commit 步驟一併納入 `backtest/results/hk_intraday_snapshots.csv`。
  - 依 2026-12-07 21:41 HKT 盤前成交與風控快照同步最新持倉名單（`TSLA`、`SNDK` 已清倉；新開倉 `BRK.B`；`00300.HK`、`02800.HK` 止蝕單已補回）。
- **執行環境習慣:** 全部腳本與回測均透過 GitHub Actions（`workflow_dispatch` 或 `cron` 排程）執行並自動寫回 repo，不使用本機 terminal 執行。

## 核心設計原則
- **前後端分層:**
  - 網頁前端保持無術語白話，僅顯示總分、策略分類、`🏆 跑贏大市` 中文徽章、量比懸停防騙線提示及「情況 A / B / C」倉位分配指南，方便無投資經驗朋友使用。
  - 完整 Trend / RS / VCP 標籤寫入 `ai_digest.txt` 與「📋 複製今日 AI 分析數據」按鈕供 Grok Bot 深度分析。
- **港股日線評分尺 (`HK_MidTrend_RS20`):**
  - 保留四關（BOLL／MACD／KDJ／RSI）基礎分。
  - 若 `Close <= SMA50` 或 `RS_20d <= 0`（跑輸 `2800.HK`），總分上限封頂 `6.5` 分。
  - 點評自動標註 `-8%` 硬止損參考價（`close * 0.92`）。
- **美股日線評分尺 (`US_Trend_RS_VCP`):**
  - 四關基礎分為主；若符合 Stage 2 + `RS_63d > 0`（跑贏 `SPY`）加 `+0.5` 分，若同時出現 VCP 波動收縮再加 `+0.5` 分（滿分 `10.0` 分封頂）。
  - 點評提示靠近 20 日線低吸或放量突破跟進。
- **港股盤中異動紀律 (`hk_intraday_radar.py`):**
  - **交易時段門禁:** 僅在港股有效盤中時段（`09:30–12:00` 及 `13:00–15:15 HKT`）發出即時買入點位與「15:45 HKT 前平倉不過夜」指令及 Telegram 推播；非盤中時段（午休、收市後或手動跑批）自動切換為「次日觀察模式」，提醒切勿以快照價市價追入。
  - **策略與風控:** 以「升勢初段捕捉爆升股 + 爭取扣費後約 10% 淨利（毛利約 10.35%）+ 最多 10% 投機倉分注（僅做 Tier A `10%` 與 Tier B `5%`，全面過濾 Tier C）+ 防洗盤止蝕 `6.5%–7.0%`（單筆硬上限 `-8.0%`）或跌穿 VWAP 結構即走 + 15:45 HKT 前全數平倉不過夜」為目標。
  - 60 日線（突破或企穩 60 日線）、量比及「外盤 > 內盤」列為買入前核對確認項，而非單一進場訊號。
- **盤中網格回測與實盤快照策略（2026-12-07）:**
  - `hk_intraday_radar.py` 每次掃描將候選快照（`Ticker`、`Datetime`、`Open`、`High`、`Low`、`Close`、`Volume`、`Prev_Close`、`RVOL`、`VWAP`、`Name`、`Chg_Pct`、`Turnover_HKD`、`VWAP_Diff_Pct`、`Signal_Tier`）寫入 `backtest/results/hk_intraday_snapshots.csv`，並由 `.github/workflows/hk_intraday.yml` 自動 commit 回倉庫。
  - `backtest/hk_intraday_grid_backtest.py` 支援 `daily_proxy` 與 `intraday_csv` 雙模式，預設讀取 `backtest/results/hk_intraday_snapshots.csv` 並保留 `rvol_window`（5 vs 10）與 `sma60_filter`（`none`／`above`／`breakout`）對比維度。

## 港股盤中網格回測核心發現（2026-12-07 Daily Proxy 7,128 組）
- **數據來源與樣本結構:** `backtest/results/hk_intraday_grid_proxy_20261207_1706.csv`（`tiered` 與 `flat_10pct` 各 3,564 組；其中 `max_chg_pct = 15.0` 與 `20.0` 結果完全一致）。
- **倉位分層 (`tiered`) 顯著優於滿倉 (`flat_10pct`):**
  - `tiered` 平均 PF `0.439`、平均累積報酬 `-1.26%`、平均最大回撤 `-1.27%`；優於 `flat_10pct` 的 PF `0.377`、累積報酬 `-2.64%`、最大回撤 `-2.51%`（虧損與回撤減半）。
  - **Tier C（低量能／高乖離追高單）為主要虧損來源:** 高 Tier C 佔比（`>= 50%`）組別平均交易 `25.28` 筆，勝率僅 `12.71%`、PF `0.197`、平均累積報酬 `-2.90%`；純 Tier A 組別平均 PF 達 `0.744`、平均最大回撤僅 `-0.22%`。實盤已落地過濾 Tier C 訊號不開倉，僅執行 Tier A（`10%` 倉：`RVOL >= 3.0` 且 `VWAP 乖離 <= 3.5%`）與 Tier B（`5%` 倉：`RVOL >= 2.0` 且 `VWAP 乖離 <= 3.5%`）。
- **關鍵參數穩健區間（平台效應）:**
  - **VWAP 乖離上限 (`max_vwap_diff_pct = 3.5%`):** 為全表決定性分水嶺，放寬至 `6.0%` 或 `8.0%` 後勝率與 PF 斷崖式下跌。
  - **止損與止盈配比 (`stop_loss_pct = 7.0%` × `take_profit_pct = 10.35%`):** `3.5%` 與 `5.0%` 止損過窄易被盤中震盪洗出（平均勝率僅約 `15.5%`）；放寬至 `7.0%`（仍低於港股 `-8%` 單筆硬止蝕上限）後平均勝率翻倍至 `31.92%`，搭配 `10.35%` 毛利止盈（扣費約 `10%` 淨利）成為全表唯一平均 `PF > 1.0`（`1.060`）的穩定區間。
  - **SMA60 濾網 (`sma60_filter`):** `breakout` + `VWAP 乖離 <= 3.5%` 勝率（`60.49%`）與 PF（`0.965`）最高但樣本稀少（平均 `2.43` 筆）；`above` + `VWAP 乖離 <= 3.5%` 兼顧樣本量與穩定度；`none` 且不限乖離易過度交易導致負期望。
- **穩健候選基準組（`Trades >= 8` 且 Tier C = 0 或極低）:**
  - `Grid_ID 198`（`min_chg=2.0%`, `min_rvol=2.0x`, `rvol_window=5`, `sma60=above`, `vwap<=3.5%`, `SL=7.0%`, `TP=10.35%`）：10 筆交易（3A / 7B / 0C），勝率 `30.0%`，PF `1.04`，累積報酬 `+0.06%`，最大回撤 `-0.76%`。
  - `Grid_ID 1467 / 1548`（`min_chg=3.0%`, `min_rvol=2.0x`, `rvol_window=5/10`, `sma60=none`, `vwap<=3.5%`, `SL=7.0%`, `TP=10.35%`）：11 筆交易（2A / 9B / 0C），勝率 `36.4%`，PF `1.03`，累積報酬 `+0.05%`，最大回撤 `-0.60%`。
  - `Grid_ID 1332`（`min_chg=3.0%`, `min_rvol=1.5x`, `rvol_window=5`, `sma60=above`, `vwap<=3.5%`, `SL=7.0%`, `TP=10.35%`）：8 筆交易（2A / 5B / 1C），勝率 `37.5%`，PF `1.21`，累積報酬 `+0.23%`，最大回撤 `-0.60%`。
- **後續驗證待辦:** 待 `backtest/results/hk_intraday_snapshots.csv` 累積足夠真實盤中快照後，以 `--mode intraday_csv` 覆核上述候選參數在真實盤中成交價下的表現。

## 檔案職責地圖
1. **`daily_scanner.py` (v5.5.0):**
   - 主掃描流程、基準指數抓取（`SPY` 251 根 + `02800.HK` 多重後備）、美股 1y 日線補抓（滿足 `min_bars = 225`）。
   - `index.html` 生成（含 `🏆 跑贏大市` 徽章、量比防騙線提示與「情況 A/B/C」指南）、`ai_digest.txt` 輸出、AES-256-GCM 加密持倉同步。
2. **`analyzer.py`:**
   - 四關 10 分制引擎、`evaluate_stock`（回傳完整 `df`）、`apply_market_dual_track_scoring`（港美股各自計分尺與白話點評）。
3. **`radar_signals/trend_rs_vcp.py`:**
   - 獨立計算 `trend_ok`、`rs_value`、`vcp_tight`、`near_sma20` 與 `badge_text`。
4. **`hk_intraday_radar.py` & `.github/workflows/hk_intraday.yml`:**
   - 港股盤中異動掃描器（TradingView Scanner 篩選價格 `$0.50–$15.00`、升幅 `+3%` 至 `+18%`、量比 `>= 2.5x`、成交額 `>= 1,500萬` HKD、現價 `>= VWAP` 及乖離上限 **`3.5%`**，內建 `classify_signal_tier` 僅保留 **Tier A** `10%` 投機倉上限與 **Tier B** `5%` 半注，直接排除 Tier C 追高訊號）。
   - 內建交易時段門禁 `is_intraday_market_session`（`09:30–12:00` 與 `13:00–15:15 HKT` 為盤中模式；其餘時段自動切換為「次日觀察模式」並阻擋盤中 Telegram 推播）。
   - 自動偵測 Gemini 可用模型並具備聯網搜尋轉純量價分析 fallback，內建 60 日線（突破或企穩）／VWAP／「外盤 > 內盤」核對清單、**`6.5%–7.0%` 防洗盤止蝕基準**（單筆上限 `-8.0%`）及 **`+10.35%` 毛利止賺參考**。
   - 輸出 `hk_intraday_ai.txt` 並自動 append 盤中快照至 `backtest/results/hk_intraday_snapshots.csv`，由 workflow 一併 commit 回倉庫。
   - GitHub Actions 排程集中於早市 `09:40–11:10` HKT 及午市 `13:10–13:40` HKT 每 15 分鐘執行，僅在盤中時段出現「黃金機會」時透過 Telegram Bot 發送通知，並將 `[LAST_GOLDEN_ALERT_HASH: ...]` 持久化寫入 `hk_intraday_ai.txt` 實現跨班次去重。
5. **`radar_template.html`:**
   - 生成 `index.html` 的前端模板，內建「港股盤中 AI 雷達」區塊（讀取 `hk_intraday_ai.txt?t=...` 防快取、高亮「黃金機會」、支援手動及每 60 秒自動刷新）。
   - 所有前端 UI 修改必須改 `radar_template.html`，避免直接修改會被 workflow 覆蓋的 `index.html`。
6. **`security_audit.py` & `.github/workflows/update_radar.yml`:**
   - 倉庫安全檢查與主線日／週線 GitHub Actions 自動化排程。
7. **`backtest/` & `.github/workflows/hk_intraday_backtest.yml`:**
   - 策略回測腳本目錄，包含 `backtest/vcp_rs_backtest.py` 及 `backtest/hk_intraday_grid_backtest.py`（港股盤中參數網格回測，支援 `daily_proxy` 與 `intraday_csv` 模式，預設讀取 `backtest/results/hk_intraday_snapshots.csv` 並具備欄位標準化與單日單點快照結算處理）。
   - 透過 `.github/workflows/hk_intraday_backtest.yml` 手動觸發執行並安全寫回 CSV 至 `backtest/results/`。

## Grok Bot 交易執行顧問對齊規則
- **數據源:** 唯讀富途 OpenD API + `ai_digest.txt` Raw URL（嚴禁讀取 `index.html`）。
- **選股過濾:** 從 `ai_digest.txt` 達標名單中，先排除「已持有倉位（除非符合浮盈加碼條件）」及「傳統高息／內銀／公用股」，再強制選出最優 1–2 隻（全數不符則明確輸出今日無新增開倉標的）。
- **分級風險與止損:**
  - 標準主攻倉（1% 風險／約 4,000 港元）：高分 + 跑贏大市標籤（`US趨勢+RS63` 或 `HK中趨勢+RS20`）。
  - 半注波段倉（0.5% 風險／約 2,000 港元）：日線高分但無跑贏大市標籤，或高波幅小型股。
  - 港股單筆止蝕上限 `-8%`，買入前必須核實港交所標準每手股數（Lot Size）並向下取整。
- **富途下單紀律:**
  - 全部使用 `Limit`／`Stop-Limit` + `GTC`。
  - 美股止蝕嚴禁勾選夜盤，美股止賺必須勾選盤前盤後 + 夜盤。
  - 常規輸出限 550 字以內。

## 目前持倉清單（Synced at 2026-12-07 21:41 HKT）
- **美股 (`MY_HOLDINGS_US`):** `["BRK.B", "DUOL", "LLY", "NTSK", "TEM", "ZS"]`
- **港股 (`MY_HOLDINGS_HK`):** `["00300.HK", "02800.HK"]`
- **風控與掛單備註:**
  - 總資產 `393,828.85 HKD`，現金 `223,249.58 HKD`（`56.69%`），高於 `20%` 地板；`TSLA`、`SNDK` 已於 2026-12-07 盤前清倉。
  - `BRK.B`（7 股＠584.81）：已掛觸價限價止蝕 `579.33 / 579.33`（含延長時段）及止賺 `593.72`（GTC）。
  - `00300.HK`（300 股，止蝕 `96.80`）與 `02800.HK`（1,500 股，止蝕 `21.60`）止蝕單已補回。
