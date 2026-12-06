# Stock-Radar 專案最新狀態 (PROJECT_STATE)

- **GitHub Repo**: `llnaiplayground/stock-radar`
- **最後更新**: 2026-12-06
- **核心設計原則**:
  - **前後端分層**: 網頁前端保持無術語白話（只顯示總分、策略分類、`🏆 跑贏大市` 中文徽章及具體操作條件，方便無投資經驗朋友使用）；完整 `Trend / RS / VCP` 標籤寫入 `ai_digest.txt` 與「📋 複製今日 AI 分析數據」按鈕供 Grok Bot 深度分析。
  - **港股日線評分尺 (`HK_MidTrend_RS20`)**: 保留四關（BOLL/MACD/KDJ/RSI）基礎分；若 `Close <= SMA50` 或 `RS_20d <= 0`（跑輸 `2800.HK`），總分上限封頂 `6.5` 分；點評自動標註 `-8%` 硬止損參考價（`close * 0.92`）。
  - **美股日線評分尺 (`US_Trend_RS_VCP`)**: 四關基礎分為主；若符合 `Stage 2 + RS_63d > 0`（跑贏 `SPY`）加 `+0.5` 分，若同時出現 `VCP 波動收縮` 再加 `+0.5` 分（滿分 `10.0` 分封頂）；點評提示靠近 20 日線低吸或放量突破跟進。

## 檔案職責地圖
1. `daily_scanner.py`: 主掃描流程、基準指數抓取（`SPY` 251 根 + `02800.HK` 多重後備）、美股 `1y` 日線補抓（滿足 `min_bars = 225`）、`index.html` 生成、`ai_digest.txt` 輸出、AES-256-GCM 加密持倉同步。
2. `analyzer.py`: 四關 10 分制引擎、`evaluate_stock`（回傳完整 `df`）、`apply_market_dual_track_scoring`（港美股各自計分尺與白話點評）。
3. `radar_signals/trend_rs_vcp.py`: 獨立計算 `trend_ok`、`rs_value`、`vcp_tight`、`near_sma20` 與 `badge_text`。
4. `security_audit.py` & `.github/workflows/update_radar.yml`: 倉庫安全檢查與 GitHub Actions 自動化排程。

## 目前持倉清單 (`daily_scanner.py`)
- **美股 (`MY_HOLDINGS_US`)**: `["RGTI", "SNDK", "ZS", "ARQQ", "TMDX", "TEM", "PINS", "LLY", "TSLA", "SPCX"]`
- **港股 (`MY_HOLDINGS_HK`)**: `["02800.HK", "01810.HK", "00300.HK", "01888.HK", "00293.HK", "06181.HK"]`

## 待辦 / 下一步
- 手動觸發一次 `weekly` 掃描，更新第 1、2 區週線快取時間戳。
- 檢視雙軌評分跑通後嘅最新 `ai_digest.txt` 並配合 Grok Bot 執行持倉風險檢視。
