Stock-Radar 專案最新狀態 (PROJECT_STATE) - Latest Update 20261207 1630
- GitHub Repo: llnaiplayground/stock-radar
- 最後更新: 2026-12-07 (擴充港股中小型網格回測、加入方向 C 分級倉位對比，並對齊升勢初段捕捉與約 10% 淨利目標)
- 執行環境習慣: 全部腳本與回測均透過 GitHub Actions（workflow_dispatch 或 cron 排程）執行並自動寫回 repo，不使用本機 terminal 執行。
- 核心設計原則:
  - 前後端分層: 網頁前端保持無術語白話（僅顯示總分、策略分類、🏆 跑贏大市 中文徽章、量比懸停防騙線提示及「情況 A / B / C」倉位分配指南，方便無投資經驗朋友使用）；完整 Trend / RS / VCP 標籤寫入 ai_digest.txt 與「📋 複製今日 AI 分析數據」按鈕供 Grok Bot 深度分析。
  - 港股日線評分尺 (HK_MidTrend_RS20): 保留四關（BOLL/MACD/KDJ/RSI）基礎分；若 Close <= SMA50 或 RS_20d <= 0（跑輸 2800.HK），總分上限封頂 6.5 分；點評自動標註 -8% 硬止損參考價（close * 0.92）。
  - 美股日線評分尺 (US_Trend_RS_VCP): 四關基礎分為主；若符合 Stage 2 + RS_63d > 0（跑贏 SPY）加 +0.5 分，若同時出現 VCP 波動收縮 再加 +0.5 分（滿分 10.0 分封頂）；點評提示靠近 20 日線低吸或放量突破跟進。
  - 港股盤中異動紀律 (hk_intraday_radar.py): 僅用最多 10% 投機倉分注操作，跌穿 VWAP 或止蝕位即走，15:45 HKT 前全數平倉不過夜；參數調整以歷史回測驗證勝率與盈虧比為先。
  - 策略對齊與回測進展 (2026-12-07):
    - 目標對齊: 捕捉港股當日升勢初段爆升機會（如 0100.HK 或 MiniMax 類動能），協助判斷是否值得搏約 10% 淨盈利（假設約 0.35% 交易成本，單筆毛利約需 10.35%）。
    - 倉位方向: 傾向方向 C 分級投機倉位（tiered 相較 flat_10pct 明顯改善回撤控制與獲利因子），惟總投機倉仍嚴守最多 10% 上限。
    - 輔助指標定位: 60 日線突破、5 日量比 1.5 倍及外盤大於內盤列為輔助確認條件，不作獨立初段入場準則。
    - 網格回測紀錄: 已擴充 $0.50 至 $15.00 港股標的與參數網格（含 min_rvol 掃描），並檢視 hk_intraday_grid_proxy_20261207_1517.csv（648 組）及 hk_intraday_grid_proxy_20261207_1545.csv（1,296 筆 tiered 與 flat_10pct 對比），確認日線代理數據噪音仍高，需進一步驗證分鐘級或更長週期樣本。
檔案職責地圖
1. daily_scanner.py (v5.5.0): 主掃描流程、基準指數抓取（SPY 251 根 + 02800.HK 多重後備）、美股 1y 日線補抓（滿足 min_bars = 225）、index.html 生成（含 🏆 跑贏大市 徽章、量比防騙線提示與「情況 A/B/C」指南）、ai_digest.txt 輸出、AES-256-GCM 加密持倉同步。
2. analyzer.py: 四關 10 分制引擎、evaluate_stock（回傳完整 df）、apply_market_dual_track_scoring（港美股各自計分尺與白話點評）。
3. radar_signals/trend_rs_vcp.py: 獨立計算 trend_ok、rs_value、vcp_tight、near_sma20 與 badge_text。
4. hk_intraday_radar.py & .github/workflows/hk_intraday.yml: 港股盤中異動掃描器（TradingView Scanner 篩選價格 $0.50–$15.00、升幅 +3% 至 +18%、量比 >= 2.5x、成交額 >= 1,500萬 HKD、現價 >= VWAP 及 VWAP 乖離上限），自動偵測 Gemini 可用模型並具備聯網搜尋轉純量價分析 fallback，輸出 hk_intraday_ai.txt；GitHub Actions 排程集中於早市 09:40–11:10 HKT 及午市 13:10–13:40 HKT 每 15 分鐘執行，僅在出現「黃金機會」時透過 Telegram Bot 發送通知，並將 [LAST_GOLDEN_ALERT_HASH: ...] 持久化寫入 hk_intraday_ai.txt 實現跨班次去重，同時 workflow 具備 `git pull --rebase --autostash` 與 3 次 push 重試防撞機制。
5. radar_template.html: 生成 index.html 的前端模板，內建「港股盤中 AI 雷達」區塊（讀取 hk_intraday_ai.txt?t=... 防快取、高亮「黃金機會」、支援手動及每 60 秒自動刷新）。所有前端 UI 修改必須改 radar_template.html，避免直接修改會被 workflow 覆蓋的 index.html。
6. security_audit.py & .github/workflows/update_radar.yml: 倉庫安全檢查與主線日／週線 GitHub Actions 自動化排程。
7. backtest/ & .github/workflows/hk_intraday_backtest.yml: 策略回測腳本目錄，包含 `backtest/vcp_rs_backtest.py` 及 `backtest/hk_intraday_grid_backtest.py`（港股盤中參數網格回測，支援 `daily_proxy` 與 `intraday_csv` 模式，並已加入 `tiered` 與 `flat_10pct` 分級倉位對比），透過 `.github/workflows/hk_intraday_backtest.yml` 手動觸發執行並輸出 CSV 至 `backtest/results/`。
Grok Bot 交易執行顧問對齊規則
- 數據源: 唯讀富途 OpenD API + ai_digest.txt Raw URL（嚴禁讀取 index.html）。
- 選股過濾: 從 ai_digest.txt 達標名單中，先排除「已持有倉位（除非符合浮盈加碼條件）」及「傳統高息／內銀／公用股」，再強制選出最優 1–2 隻（全數不符則明確輸出今日無新增開倉標的）。
- 分級風險與止損:
  - 標準主攻倉（1% 風險／約 4,000 港元）：高分 + 跑贏大市標籤（US趨勢+RS63 或 HK中趨勢+RS20）。
  - 半注波段倉（0.5% 風險／約 2,000 港元）：日線高分但無跑贏大市標籤，或高波幅小型股。
  - 港股單筆止蝕上限 -8%，買入前必須核實港交所標準每手股數（Lot Size）並向下取整。
- 富途下單紀律: 全部使用 Limit / Stop-Limit + GTC；美股止蝕嚴禁勾選夜盤，美股止賺必須勾選盤前盤後 + 夜盤；常規輸出限 550 字以內。
目前持倉清單 (daily_scanner.py)
- 美股 (MY_HOLDINGS_US): ["RGTI", "SNDK", "ZS", "ARQQ", "TMDX", "TEM", "PINS", "LLY", "TSLA", "SPCX"]
- 港股 (MY_HOLDINGS_HK): ["02800.HK", "01810.HK", "00300.HK", "01888.HK", "00293.HK", "06181.HK"]
