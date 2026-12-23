# Stock-Radar 專案最新狀態 (PROJECT_STATE) - Latest Update 2026-12-23 09:41 HKT

## 基本資訊
- **GitHub Repo:** `llnaiplayground/stock-radar`
- **最後更新:** `2026-12-23 09:41 HKT`（後續每次更新 `PROJECT_STATE.md` 均統一標註 `YYYY-MM-DD HH:MM HKT` 精確時間戳記）
- **本次更新摘要:**
  - **教學頁 `guide.html` 升級：新增「0. 睇懂 3 種 `%` 分母與實銀換算」＋ 全部小數 `%` 配 `HK$` 實例 ＋「階段 6：Grok ＆ Antigravity 雙 AI 盲測 PK」里程碑（`guide.html`、`tests/test_news_vetting.py`）**：
    - 頂部新增 `id="pct-guide"` 三欄解碼卡，清晰區分「股價升跌／止蝕／目標 %（分母＝買入價）」「稅費 %（分母＝成交額）」及「倉位／風險／總回報／回撤 %（分母＝總本金）」，並用白話解釋「每單平均 `+0.64%`＝每注 `HK$10,000` 淨袋 `HK$64`（100 單 `HK$6,400`）」。
    - 第 6 節稅費實證表與 Hero KPI 全面補齊公開 `HK$10,000`／`HK$50,000`／`HK$100,000` 實銀換算（零個人金額／股數）。
    - 第 2 節新增 **階段 6 里程碑** 並同步更新第 4 節 STEP 3 架構卡，完整記錄 **雙軌試用 Grok ＆ Antigravity (Gemini) 盲測 PK ＋ 富途官方雲端 MCP 唯讀直連**。
    - 驗證：維持純靜態零 `<script>`、全套 **`135/135` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**。
  - **正式落地「方案 A：純本機離線 12 個月扣費戰報整合儀表板 `pnl_hub.html` ＋ `2026-01..12` 全年回補引擎 ＋ 啟用 AI 前後大對比」（`pnl_report.py`、`tests/test_pnl_report.py`、`tests/test_daily_scanner.py`）**：
    - **零上雲・100% 私密整合版面**：所有真實報表與快取一律鎖定於倉庫外 `%LOCALAPPDATA%\stock-radar\reports\`（`pnl_reports_store.json` ＋ 零外部 CDN 之 `pnl_hub.html` ＋ 桌面一鍵捷徑 `Stock_Radar_扣費戰報總覽.url`），公開倉庫零個人金額、股數或盈虧紀錄。
    - **3 大互動分頁＋3 張 HiDPI Canvas 趨勢圖**：① **12 個月趨勢 ＆ AI 前後對比**（以 `2026-12-09` 為界，並排統計啟用 AI 前後淨盈虧、勝率、PF、月均出手節奏、配對總費用與均持倉日數；含「每月淨額＋累計曲線」「總單數／平倉數 vs 實付費用雙軸圖」「港美淨額 vs 勝率%」，點擊月份直跳詳情）；② **每月報告**（含搜尋篩選 FIFO 明細與費用拆解）；③ **每週報告**（由近期起逢週六自動累加）。
    - **防斷線回補＋自動聯動**：`fetch_order_fees_cached()` 改為每 25 張單即時增量寫盤；`backfill_monthly_history()` 支援往前加拉 90 日 FIFO 種子分段回補並已完成 `2026-01..2026-12` 首次全量建庫快取；後續 `generate_pnl_report()` 及背景排程每次產生新週報／月報即自動更新同一個 `pnl_hub.html`。
    - **驗證**：修補 `tests/test_daily_scanner.py` 因實盤平倉 `DAL` 造成之 fixture 飄移，全套 **`135/135` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**。
  - **升級 Antigravity Telegram 行動卡：自動於本機換算精準股數／手數＋防孖展檢查 ＋ 富途實時板塊重疊把關（`gemini_advisor.py`、`futu_mcp_client.py`、`trade_ledger.py`、`tests/test_gemini_futu.py`）**：
    - **零私隱外洩本機算股數**：新增 `futu_mcp_client.fetch_local_buying_power()`（僅存本機 RAM，絕不上傳 Gist／Gemini／GitHub）與 `gemini_advisor.inject_local_order_sizing_into_reply()`；推播私密 Telegram 前自動將「買入 X% 倉｜Limit $價位」換算為 **實際美股股數／港股手數、投入金額、可用美元／港幣免孖展核對及觸止蝕最大虧損**，直接嵌入操作卡，免用戶自己計數。
    - **即時板塊重疊把關（`>22%` 主動減半）**：擴充 `trade_ledger._SECTOR_TICKER_MAP["醫藥/醫療"]`（補齊 `GKOS`/`MRNA`/`GILD`/`INSM`/`2268.HK` 等）；`futu_mcp_client.fetch_sanitized_portfolio_snapshot()` 即時按最新富途實倉聚合 `sector_exposure_pct`（純百分比零金額，連剛成交 5 分鐘嘅新倉都即時計入）；`build_cloud_advisor_prompt()` 強制要求買入後若同板塊超 `22%` 必須於建議中點明並主動減半注碼。
    - **驗證**：全套 **`134/134` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**。
  - **正式落地「方案 A：補齊 `ATR14 < 0.8%` 新近併購鎖價偵測（即場攔截 `INSM` Sanofi `$175` 現金收購雷）＋ 公開網頁新聞排雷名額擴至 Top 13（美股前 10 ＋ 港股前 3）」（`daily_scanner.py`、`local_advisor.py`、`radar_signals/news_vetting.py`、`radar_template.html`、`index.html`、`ai_digest.txt`、`tests/test_news_vetting.py`）**：
    - **實戰避雷升級**：核實 `INSM` 已獲 Sanofi 以每股 `US$175` 全現金收購（現價 `$170.12` 上方僅剩 `+2.87%` 鎖死），因跳空前波幅殘留 20 日布林帶而避開舊 `BOLL<3%` 門檻，惟其 14 日波幅已縮至 `ATR14 = 0.28%`。全線於 `daily_scanner.py`、`local_advisor.py`、`news_vetting.py` 補上 **`ATR14% < 0.8%`** 併購鎖價判定（實測 `scan_cache.json` 100% 精準命中 `INSM`/`PTC`/`BRZE`，對 `0941.HK (0.90%)`/`2800.HK (1.40%)` 及所有正常美股 0 誤殺），即時將 `INSM` 降落美股榜底並剔出 `ai_digest.txt` 第 3 區。
    - **新聞排雷覆蓋倍增**：將開市前單次合併 Gemini Search 排雷名額由「美 5＋港 3＝8 隻」擴大至 **「美 10＋港 3＝13 隻」**（自動跳過併購鎖價股，並新增 `BUYOUT` 紅牌 `🚨 排雷紅牌(收購鎖價)`），同步更新 `radar_template.html` 風險提示文案。
    - **驗證**：全套 **`132/132` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**。
  - **正式落地「方案 2：交易成本實證教學 ＋ 港股波段空間封頂 (`<=6.5`) ＋ 扣費後淨賺蝕比試算器 ＋ 美股 `<$10` 費貴黃牌」（`guide.html`、`daily_scanner.py`、`radar_template.html`、`index.html`、`ai_digest.txt`、`tests/test_news_vetting.py`）**：
    - **2 年零未來函數實證（扣足實質雙邊稅費：港股 `0.38%`／美股按股收費）**：
      - 港股同一批進場訊號（`N=1,503`）：短炒 `TP +8%`（20日）均淨賺僅 **`+0.21%` (PF 1.07)** vs 波段 `TP +15%`（35日）**`+0.44%` (PF 1.12)** vs 中長 `TP +24%`（50日配 E4 鎖利）**`+0.64%` (PF 1.17，短炒 3 倍)**。
      - 港股進場阻力空間：近阻窄空間 `Res1 < 5%` 近 6 個月盲測倒蝕 **`-1.79%` (PF 0.57)** vs `Res1 5%–10%` 盲測大賺 **`+2.63%` (勝率 62.5% / PF 1.91)**。
      - 美股不套用上軌封頂：最強引擎 `📈 RS線近頂`（2 年雙盲測 `+34.87%`）有 **89%（101/114 筆）** 於起飛當日緊貼上軌，保留美股原排序零誤殺。
    - **`guide.html`**：新增 **第 6 節「💰 交易成本與市場選擇鐵律」**（港股雙邊 `0.35%–0.40%` 稅費真相、美股 `<US$10` 按股收費陷阱、2 年實證表；嚴格公開百分比例子，零個人私隱金額）。
    - **`daily_scanner.py`**：新增 `_hk_effective_score_and_cap()`，港股日線原始評分 `>6.5` 且（`Res1 < 5%` 或 `60日最大空間 < 10%`）時展示與排序自動封頂 **`6.5/10 · 空間偏窄(原X)`**（不改動 `scan_cache.json` 原始分，保留 `週線 1W` 不封頂）；美股 `<US$10` 自動掛上 **`⚠️ <$10費貴`** 黃牌（零改動美股排序）。
    - **`radar_template.html`**：港股分頁新增稅費與「優先美股／港股切換週線 1W」提醒橫幅；右側試算器升級為 **扣費後淨賺蝕比**（港股扣 `0.38%`／美股按股估計），目標 `<10%` 及美股 `<$10` 自動亮黃牌，新增 **`+15% 波段`** / **`+24% 中長`** 一鍵目標掣。
    - **驗證**：已重建 `index.html`、`ai_digest.txt`；全套 **`131/131` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**。
  - **正式落地「方案 A：0-Token 富途雲端 MCP 真實每週／每月扣費賺蝕報告引擎」（`pnl_report.py`、`grok_bridge.py`、`tests/test_pnl_report.py`）**：
    - 純唯讀呼叫富途官方雲端 MCP（`account_fills_history` 分頁向前追溯 90 日、`account_order_fees` 逐張 `order_id` 快取真實逐項費用、`account_cash_logs` 提取股息／利息），零 AI Token、零落單權限。
    - 嚴格執行 **FIFO 先進先出配對** 並按成交股數比例分攤買賣單真實費用（絕不重複計算分批成交），精準拆解佣金、平台費、香港印花稅、交收費、交易及監管徵費、美股監管費，並對照 `trades_ledger.csv` 輸出 **港美市場** 與 **AI vs 私人操作** 扣費後淨利對比。
    - 雙重私密輸出（嚴守公開倉庫零私隱紅線）：私密 Telegram HTML 精簡簡報 ＋ 倉庫外 `%LOCALAPPDATA%\stock-radar\reports\pnl_*.html` / `.csv`（Excel UTF-8 BOM）；已接入既有每 30m `run_scheduled_tick()` 自動於 **逢週六 `>=09:10 HKT`** 發週報、**每月 1–5 號 `>=09:00 HKT`** 發上月月報（休眠後開機自動補跑）。
    - 驗證：全套 **`130/130` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**。
  - **正式落地公開網頁「方案 C：左清單『距阻力 1% ＋ 賺蝕比 R:R ＋ 美股 Call 牆』精簡空間膠囊 ＋ 一鍵『🎯 空間充足』篩選掣」（`daily_scanner.py`、`radar_template.html`、`index.html`、`tests/test_news_vetting.py`）**：
    - 每張港美日線／週線左清單卡自動計算並顯示對應空間標籤（緊貼排位主因與已審新聞之後、`RS` 與 `⚪ 未審新聞` 之前，絕不搶 `🚨 排雷紅牌` 第 1 格）：
      - 黃／紅警戒 **`🧱 近阻 +X% · 1:Y`**（或美股 **`🧱 近Call牆 +X% · 1:Y`**／`🧱 破上軌`）：距阻力 1 `< 3%` 或 `R:R < 1.5` 或 Call 牆 `< 2%`（`<1.5%` 或 `<0.8` 加重為紅底 `pill-warn`），未撳入詳情頁即知貼頂唔抵博。
      - 綠燈加分 **`🎯 空間 +X% · 1:Y`**：距阻力 1 `>= 5%` 且 `R:R >= 2.0`。
      - 灰色中性 **`阻力 +X% · 1:Y`**：距阻力 1 `>= 3%` 且 `R:R >= 1.5`。
    - 港美篩選列均新增一鍵掣 **`🎯 空間充足 (≥3%·1:1.5+)`**（`data-fval="SPACE_OK"` / `data-space-ok="1"`），一按即篩走貼頂股。零改動既有選股排名與回測邏輯。
    - 驗證：已從最新雲端 `scan_cache.json` 重建 `index.html`；全套 **`128/128` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**。
  - **統一港美股左側清單「5 格固定標記優先序（方案 1）」＋ 修正港股「2 分壓 8 分」標籤錯位（`daily_scanner.py`、`index.html`、`tests/test_news_vetting.py`）**：
    - 全站統一左➔右順序：**① 排雷紅牌（如有・永遠置最左）➔ ② 排位主因（美股 `🟢 貼20日線`／港股 `🔥 放量起爆初段` 或四關梯隊）➔ ③ 已審新聞（`✅ 新聞乾淨`／`⚠️ 須留意`）➔ ④ 輔助動能／量能／加權（美股 `RS ➔ 📈RS線近頂 ➔ 🕵️高層增持 ➔ 🔥VCP`；港股 `量比 ➔ 四關 X/10`）➔ ⑤ `⚪ 未審新聞`（統一退至最尾）**。
    - 明確區分港股標籤（保留 `data-style` 篩選器相容）：`>=8.0` 跑贏大市顯示 `🟢 順勢強股`、`>=8.0` 未跑贏大市（如 `0300.HK` / `0700.HK`）改標 **`🟡 轉勢反彈`**、`🔥 放量起爆初段` 置最左並把 `四關 X/10` 降為灰色輔助。
    - 驗證：已從最新雲端 `scan_cache.json`（含 `8` 隻已審快取）重建 `index.html`；全套 **`127/127` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**。
  - **補齊未審新聞「`⚪ 未審新聞`」左清單徽章 ＋ 排雷目標對齊網頁榜單首段（美股前 5／港股前 3，`daily_scanner.py`、`radar_signals/news_vetting.py`、`radar_template.html`、`tests/test_news_vetting.py`）**：
    - 首輪雲端實戰（`2026-12-22 11:37 HKT`）成功捉正 `KOD`（`SEC+GEMINI`：`🚨 排雷紅牌(配股)`，`400 萬股增發 $5.04 億破發`）、`YOU`（`⚠️ 須留意(減持)`）、`FIGS`/`GKOS`/`2018.HK`（`✅ 新聞乾淨`）。
    - 針對用戶發現未排雷之 `0300.HK`、`SN`、`INSM`、`KNSA`、`MRNA` 無明顯標記：① `daily_scanner.py` 為未附 `news_vetting` 之日線與自選股明確掛上 **`⚪ 未審新聞`**，並直接顯示精準徽章名稱（如 `🚨 排雷紅牌(配股)`／`⚠️ 須留意(減持)`）；② `news_vetting.py` 單次合併上限由 `6` 微調至 **`8` 隻**（美股前 `5`＋港股前 `3`），港股排序對齊網頁榜單確保 `#1 0300.HK` 優先納入；③ `radar_template.html` 風險提示同步更新。
    - 驗證：全套 **`127/127` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**。
  - **正式落地公開網頁「方案 B：開市前 Top 6 Gemini 聯網新聞排雷 ＋ 免費 SEC 官方配股保險 ＋ 紅黃綠新聞牌與自動降排」（`radar_signals/news_vetting.py`、`daily_scanner.py`、`radar_template.html`、`.github/workflows/update_radar.yml`、`tests/test_news_vetting.py`）**：
    - **第一層（`HK$0` 免費永久保險）**：重用 SEC EDGAR 官方 `company_tickers.json` + `submissions`，自動偵測美股近 `21` 日實質公開增發／配股申報（`424B5`/`424B4`/`424B1`/`424B3`，剔除債券），命中即強制貼上 `RED`「🚨 排雷紅牌(配股)」。
    - **第二層（省額防刷爆）**：每日僅於非 `--custom-tickers` 日線掃描合併最多 `6` 隻 Top 候選成 **單一 1 次** Gemini Google Search 請求（直扣 Google AI Studio `Cloud Prepay`，**0 Grok Token**），`6h` 快取隨 `scan_cache.json` 持久化防重複扣費。
    - **自動降排防誤導**：`RED` 紅牌標的（如 `KOD` 配股破發）自動降出 `Tier 4` 第 1 位與 `🎯即食優先`；左清單顯示 `🚨 排雷紅牌(勿買)` / `⚠️ 新聞須留意` / `✅ 新聞乾淨` 徽章，右詳情頁新增「📰 新聞排雷結論」卡（未入 Top 6 者顯示 `⚪ 尚未經 AI 新聞排雷`），頂部新增公開版風險提示條。
    - **驗證**：全套 **`127/127` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**。
  - **網頁「📜 展開已平倉交易紀錄」補齊股票名稱 ＋ 清除 `GKOS` 跨午夜重複開倉 Bug（`trade_ledger.py`、`trades_ledger.csv`、`grok_bridge.py`、`index.html`、`tests/`）**：
    - `trade_ledger.py` `_render_single_bucket_html()` 已平倉表格表頭改為 `<th>標的</th>`，每列同步顯示 **`代號` ＋ 灰色股票名稱**（如 `0100.HK MINIMAX-W`、`DUOL Duolingo`、`6862.HK 海底撈`、`SHAZ SharonAI Holdings`），與上方持有中表格完全統一。
    - 順手移除截圖發現之 `trades_ledger.csv` 重複紀錄 `T015`（`GKOS` 跨香港午夜多記 1 筆），並於 `grok_bridge.py` `parse_and_apply_futu_sync()` 放寬 `OPEN` 去重：兩日內同代號同價之 `OPEN` 紀錄視為同一筆，徹底根治美股跨午夜重複開倉問題。
    - 驗證：已重新生成 `index.html`（4 筆已平倉均顯示名稱、`GKOS` 僅餘 1 筆）；全套 **`122/122` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**。
  - **永久根治晨間早報「盲眼重複提示／模稜兩可文案／過期候選 `VNT`」三大漏洞（`local_advisor.py`、`tests/test_local_advisor.py`）**：
    - 新增 `_load_live_futu_orders_map()` 與 `_is_futu_oco_compliant()`：早報及背景巡檢直連富途雲端 MCP 實單核對（0 Token、嚴格脫敏），已按 `1B` 規則到位之持倉自動收摺至 `✅ 已到位免改（N 隻）`，**只有**「漏掛硬止蝕」或「浮盈達 `STEP_UP_L1/L2` 但富途現單未達標」才彈出果斷指令 `🔧 今日必須改單（現 X ➔ 改 Y ＋ 規則依據）`，同時消除重複打擾 Grok/Gemini。
    - 徹底移除 `evaluate_holdings_traffic_light()` 內模稜兩可字眼（「浮盈厚者可按需上移」），改為明確果斷文案（「免改單・守實原 OCO，未達 +10% 升階門檻勿提前收緊止蝕」）。
    - 新增 `_parse_digest_candidate_blocks()`：第 3 區候選池統一讀取最新權威 `ai_digest.txt`（附時間戳），杜絕本機過期 `scan_cache.json` 殘留淘汰股（如 `VNT`）。
    - 驗證：全套 **`121/121` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**，並已用實時富途快照完成預覽核實。
  - **全面升級 Antigravity 紫色 Telegram 手機易讀卡片排版（`gemini_advisor.py`、`hk_intraday_radar.py`、`tests/test_gemini_futu.py`）**：
    - `_post_telegram_message()` 新增可選 `parse_mode="HTML"` 與 HTTP 400 自動純文字降級補發防漏機制（100% 向下相容現有推播）。
    - `gemini_advisor.py` 雙層保障：① 強化雲端 Prompt 手機卡片模板（頂部一句 `🎯 結論`、3 大清晰範疇 `📊 一、大市 ＆ 倉位快覽` / `🔍 二、個股排雷分析` / `✅ 三、今日富途操作`，每隻股獨立開卡）；② 新增確定性後處理 `format_telegram_mobile_html()` 徹底消除原始 `###` / `**` / `` ` `` / `---` Markdown 雜訊，轉為真正粗體與等寬字、收短分隔線至 14 字元（`━━━━━━━━━━━━━━` 防手機折行），並強制於不同範疇、不同個股（`──────────────`）與長項目間留空行。
    - 驗證：全套 **`119/119` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**。
  - **正式落地「方案 A：0-Token 本機直讀富途官方雲端 MCP 收市／成交自動同步」，徹底取代 Grok `16:35` / `05:10` 抄數 Routine（`futu_mcp_client.py`、`grok_bridge.py`、`tests/test_gemini_futu.py`）**：
    - `futu_mcp_client.py` 新增 `fetch_today_fills()`（唯讀 `account_order_fills_today`，按加權均價脫敏不含股數／金額／戶口 ID）及 `build_futu_sync_block_from_mcp()`（產出標準 `[FUTU_SYNC_FOR_ANTIGRAVITY]` 區塊與排除浮動現金% 之 `structural_hash` 去重指紋）。
    - `grok_bridge.py` 新增 `sync_futu_from_mcp()` 與 `--sync-mcp`，並接入現有 30m `run_scheduled_tick()` 優先執行（順手每日自動續期 Refresh Token 防 14 日失效）；自動對照 Grok + Antigravity 近 3 日 `BUY/SWITCH` 決策區分 `AI` vs `PERSONAL`。用戶可即刻關閉 Grok `16:35` 與 `05:10` 兩個抄數 Routine，再省 ~15–20% 週額並提前為 `2027-01-15` 退訂鋪路。
  - **急修「30 分鐘紅燈重複觸發燒爆 Grok 額度（達週額 95%，84% 來自 Routines）」去重 Bug（`local_advisor.py`、`tests/test_local_advisor.py`）**：
    - **根因查證（`webhook_delivery.log` 2026-12-21）**：今日 `09:46–15:46` 共發出 `13` 次 Webhook，其中 **`11` 次**屬 `0293.HK`/`0300.HK` 同一紅燈因盤中評分 `4.5/10 ⇄ 5.0/10` 跳動令 `_ticker_red_sig` 雜湊改變而每 30 分鐘重複轟炸。
    - **修補方案**：新增 `_normalize_trigger_category()` 移除括號內浮動數字，並將紅燈去重改為「**單調分級鎖（`RED_BASE` ➔ `SEVERE_STOP`）**」（兼容舊版 hash 字串不補推）——每隻持倉每日一般紅燈最多推 `1` 次，僅於進一步跌至「距硬止蝕位 `<= 2%`」才允許升級再推 `1` 次，預計削減 **80–85% Routines Token 消耗**（同步保護 Grok 與免費 Gemini Prepay 額度）。
  - **正式啟動「方案 B：Grok vs Antigravity (Gemini) 盲測雙軌實戰 PK」＋ 修補富途 `FILLED_ALL` 已成交買單誤報 Bug ＋ 清晰紫色品牌區隔（`futu_mcp_client.py`、`gemini_advisor.py`、`grok_bridge.py`、`radar_excellence.py`、`tests/test_gemini_futu.py`）**：
    - **修補 `FILLED_ALL` Bug**：於 `futu_mcp_client.py` 新增 `_is_active_order_status()`，嚴格過濾富途 `account_orders_active` 夾帶之 `FILLED_ALL`、`CANCELLED_*`、`FAILED`、`DELETED` 等非有效掛單（徹底解決 `02269.HK` 已成交買單誤報問題）並保留 `order_status` 欄位供透明查核。
    - **修正 Grok Prompt 舊字眼誤導**：於 `grok_bridge.py` `build_grok_decision_prompt` 將「`轉弱下調OCO`」對齊至 `v3.7`（「`v3.7 已停用純技術轉弱下調`」），確保送給 Grok 的指示 100% 準確零矛盾，且兩邊輸入完全獨立盲測。
    - **鮮明來源識別＋自動 5 日 PK 成績表**：`gemini_advisor.py` 新增專屬紫色品牌標頭（`🟣🟣🟣【Antigravity AI 顧問建議】`／明確標註非 Grok App 回覆）、機器可讀 `[ANTIGRAVITY_DECISIONS]` 獨立分帳歸檔至倉庫外 `gemini_decisions_history.jsonl`，以及非阻塞背景雙推 Hook（嚴守 `00:00–05:29 HKT` 睡眠靜音期）；`radar_excellence.py` 同步升級 `🥊 Grok vs Antigravity 5日實戰 PK 成績表`（含週六 `09:05` TG 週報、報告檔與網頁 QA 面板）。
    - **驗證**：全套 **`115/115` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**。
  - **落地「方案 1：GitHub Actions（美國 IP）Gemini API ＋ 本機富途雲端 MCP 脫敏快照 ＋ 私人 Secret Gist 郵箱」（`futu_mcp_client.py`、`gemini_advisor.py`、`.github/workflows/gemini_advisor.yml`、`tests/test_gemini_futu.py`）**：
    - **關鍵突破（徹底繞過香港 IP 封鎖且不浪費 Prepay `HK$40`）**：確認 Gemini Prepay 額度綁定 `generativelanguage.googleapis.com`（`genai_dev`），於香港直連遭地域封鎖（`HTTP 400: User location is not supported`）；改由 **GitHub Actions 美國伺服器 (`ubuntu-latest`)** 執行 `gemini_advisor.py --cloud-run`，原汁原味食正 `HK$40` Prepay ＋ Google AI Ultra 每月免費額度，零 VPN 需求。
    - **富途官方雲端 MCP（`https://mcp.futunn.com/mcp`）已正式完成唯讀 OAuth 2.1 授權（免裝 OpenD，170 個免費工具，零 `trade:write` 落單權限）**：
      - 新增斷線自動重試一次（解決 `RemoteDisconnected`）與 `fetch_sanitized_portfolio_snapshot()`（嚴格脫敏：絕不含總資產金額、現金金額、股數、市值或戶口 ID，僅傳送百分比、現價/成本、止賺止蝕掛單狀態與最低回報非 ETF 標的）。
    - **私人 Secret Gist 雙向郵箱 + 最小權限工作流程**：新增 `gemini_request.json` / `gemini_reply.json` 與 `.github/workflows/gemini_advisor.yml`（`permissions: contents: read`），所有公開 Actions 日誌僅輸出非敏感遙測（`request_id / model / search_queries / tokens`）。
    - **安全清潔與驗證**：已移除舊版紀錄中之 Google Cloud 專案編號；全套 **`111/111` 單元測試通過**、`security_audit.py --strict` **`PASS`（0 Findings）**；現行 Grok Bot 完全未受影響繼續實盤運作。
    - **待用戶於 GitHub 網頁完成 1 分鐘最後設定**：更新 Repository Secret `GEMINI_API_KEY`（剛開通 Prepay 之 Key）並確認新增 `GIST_ID` 與 `GIST_PAT`（及視 `GITHUB_PAT` 有否 `Workflows: Write` 決定是否手動貼上 `.github/workflows/gemini_advisor.yml`），即可跑首次 `--cloud-test` 與 `--shadow-check` 實戰對照。
  - **啟動方案 A 第一階段（零干擾現有 Grok Bot）：新增 `futu_mcp_client.py` ＋ `gemini_advisor.py` ＋ `tests/test_gemini_futu.py`，完成金鑰安全落地與端點探測**：
    - **API 金鑰安全落地**：用戶提供之 `GEMINI_API_KEY`（`AQ.` Vertex AI Express 格式）已安全寫入倉庫外 `%LOCALAPPDATA%\stock-radar\secrets.json`（保留所有原有金鑰），預設 `GEMINI_ENDPOINT_TYPE="vertex_express"`、`GEMINI_MODEL="gemini-4-hydrogen"`，倉庫零洩漏。
    - **實測端點發現（香港地區關鍵差異）**：
      - Google AI Studio（`generativelanguage.googleapis.com`）封鎖香港 IP（`HTTP 400: User location is not supported`）且無免費配額（`HTTP 429`）；
      - Vertex AI Express（`aiplatform.googleapis.com`）**支援香港直連**並扣取 Google AI Ultra 每月 `US$40` 免費額度，目前僅因 Google Cloud 預設專案尚未點擊啟用 `aiplatform.googleapis.com` 而暫回 `HTTP 403`。
    - **富途官方雲端 MCP 端點核實（`https://mcp.futunn.com/mcp`）**：OAuth 2.1 中繼資料回傳 `HTTP 200`，確認支援 RFC 7591 動態客戶端註冊（`registration_endpoint`）、PKCE `S256`、`token_endpoint_auth_method="none"` 及唯讀權限 `quote:read trade:read`（免裝本機 OpenD）。
    - **新建零額外依賴模組**：
      - `futu_mcp_client.py`：支援一鍵瀏覽器 OAuth 2.1 (PKCE) 授權（Token 僅存倉庫外 `%LOCALAPPDATA%\stock-radar\futu_mcp_tokens.json`）、自動續期及 MCP Streamable HTTP（JSON/SSE）會話管理。
      - `gemini_advisor.py`：純 Python REST + Google Search Grounding 聯網排雷引擎（強制遮罩 `?key=...` / `AQ.*` / `AIza*` 絕不洩漏金鑰）。
      - `tests/test_gemini_futu.py`：新增 9 項離線單元測試（全套 `108/108` 通過）。
    - **現行 Grok Bot 狀態**：完全未改動 `grok_bridge.py` 推播邏輯，繼續正常實盤運作（`09:48` 已實戰執行 `v3.7` 紅燈覆核）；待用戶完成 2 個一次性點擊（啟用 `aiplatform.googleapis.com` ＋ 執行 `futu_mcp_client.py --auth`）即進入 2 週並行驗證。
  - **完成 J.P. Morgan《U.S. Equity Year Ahead — Stocks for 2027》全版 55 隻覆蓋對賬 ＋ 7 隻未覆蓋非標普中盤實業／增長股 2 年零未來函數回測，僅補入唯一滿分達標低波能源股 `SU`（Suncor Energy）至 `CUSTOM_US_WATCHLIST`（`daily_scanner.py`）**：
    - 全表 55 隻中 40 隻（`73%`）已由標普 500 掃描池及 `CUSTOM_US_WATCHLIST` 自動覆蓋；淨低 15 隻剔除前日已淘汰之 `AR`/`CE`、未盈利臨床期細價生科（`ORIC`/`PRAX`/`RLAY`/`TNGX`）及傳統金融（`PNFP`/`VIRT`）後，對其餘 7 隻（全確認為 JPM Overweight 長倉）進行 2 年零未來函數 `ATR 2.5x` 及現行 `1B`（`S3_StepUpOnly_L1_10pct`）雙軌回測：
    - **唯獨 `SU` 全面達標（已採納選項 A 納入觀察池）**：21 日基準 `11` 筆勝率 **`63.6%` / PF `2.07` / 均 `+2.48%` / 累積 `+26.5%`**；現行 `1B` **PF `3.23` / 均 `+5.18%` / 近 6 月 OOS `+20.4%`**；低波（`ATR 2.80%`）、高流動性（日均成交 `US$2.89 億`）且與 AI/算力零重疊（現時 `S2 = NO` 不會亂買）。
    - 依鐵律淘汰 `ARMK`（PF `1.42` / OOS `-5.47%`）、`GXO`（PF `0.89`）、`CECO`（1B PF `0.65` / OOS `-12.1%`）、`CAVA`（PF `0.00`）、`RRR`（PF `0.29` / OOS `-8.66%`），並略過高波且近 6 月 OOS 零觸發之 `NXT`（`ATR 5.03%` / `RS63 -8.4%`）。零改動核心策略參數與 `GROK_SYSTEM_PROMPT.md`。
    - **另記（AI 訂閱成本檢討拍板方案 A）**：用戶決定 `12/21` 續多最後 1 個月 Grok Premium（`HK$240`，停買加購）作零斷線過渡，下週內搭建「免費 Gemini API（Google AI Ultra 每月已包 `US$40` 免費額度）＋ 免費富途官方雲端 MCP（`https://mcp.futunn.com/mcp`，唯讀 OAuth）」並行試跑 2 週後，於 `2027-01-15` 正式取消 Grok 續訂（已設一次性 Telegram 提醒 `2026-12-21 09:30` 及 `2027-01-15 09:30`）。
  - **正式落地選項 `1B`（`S3_StepUpOnly_L1_10pct`：港美統一「只上調・停用純技術砍弱」＋ `STEP_UP_L1` 門檻由 `+8%` 調高至 `+10%` 鎖利 `+5%`）＋ `GROK_SYSTEM_PROMPT.md` 升級 `v3.7` 自動熱同步 ＋ `GEMINI.md` 永久寫入「白話實例對照表選方案規則」（`local_advisor.py`、`daily_review.py`、`grok_bridge.py`、`GROK_SYSTEM_PROMPT.md`、`GEMINI.md`、`tests/test_local_advisor.py`）**：
    - **201 筆美股 2 年 IS+OOS 獨立拆測實證（`SPY >= 50MA`、`ATR 2.5x` 初始止蝕）**：證實元兇為舊版「美股第 3 日跌穿 20MA／縮量即收緊止蝕至 `-4.8%` 快閃 (`US_STEP_DOWN_WEAK`)」（`D1_StepDownOnly_Day3` OOS 暴跌至 `PF 0.48 / -2.36% / DD -22.8%`，`L1_Live_E4` OOS `PF 0.67 / -1.44% / DD -21.5%`）。改採選項 **`1B`（`S3_StepUpOnly_L1_10pct`）** 後保留 `4.5%` 呼吸空間（vs `+8%` 僅 `2.8%`），2 年 **PF 升至 `1.50` / 均 `+2.35%` / 累積 `+92.6%` / 最大回撤壓縮至 `-14.4%`**，IS **PF `1.57` (`+2.63%`)**、OOS **PF `1.27` (`+1.36%` / DD `-12.0%`)** 雙雙完勝 `1A` (`S1`：`+54.7%` / OOS `PF 1.24`) 與舊版 `E4`，平均改單次數更降至 `0.48` 次／筆。
    - **實盤落地**：① `local_advisor.py` 移除 `US_STEP_DOWN_WEAK` 區塊並將 `STEP_UP_L1` 門檻由 `8.0%` 升至 `10.0%`（鎖利維持 `+5%` / 止賺 `+24%`）；② `daily_review.py` 與 `grok_bridge.py` 同步更新文案與 Prompt；③ `GROK_SYSTEM_PROMPT.md` 升至 **`v3.7`**（經 `--sync-repo` 自動發 Webhook 熱同步至 Grok，用戶無須再人手複製）；④ `GEMINI.md` 寫入「白話實例對照表選方案規則」（往後比較相近選項必須附一句核心分別＋`$100` 實例橫向表＋Pros & Cons）。
  - **完成雲端 CIO 提案：美股 `ATR Trailing Exit` vs 現行 `E4_FloorSL5` vs 純固定 `ATR 2.5x OCO` 2 年零未來函數 IS + OOS 實證回測（`backtest/results/us_atr_trailing_exit_20261220.csv`）＋ 清理本檔底部過期 `2026-12-15` 持倉快照（零改動實盤規則）**：
    - **樣本**：502 隻美股、2 年 `SPY >= 50MA` 每週 Top-3 `Stage 2 + RS63 + RS98 + 貼20MA` 共 **`201` 筆**零未來函數進場（IS 前 18 月 `156` 筆 ／ OOS 近 6 月 `45` 筆，T+1 開市買入，最長持有 45 日，雙邊扣費 `0.10%`）。
    - **明確拒絕改用 `ATR Trailing Exit`（`T1–T3` / `T5`）**：`T1_2.0x`（PF `1.22` / 均 `+0.71%` / OOS PF `0.45`）、`T2_2.5x`（`1.26` / `+0.86%` / OOS `0.38`）、`T3_3.0x`（`1.22` / `+0.71%` / OOS `0.30`）、`T5_Partial50_At11_Trail2.5`（`1.13` / `+0.44%` / OOS `0.44`）全數於 IS 與 OOS 跑輸現行 `L1_Live_E4_FloorSL5`（PF `1.37` / 均 `+1.21%` / OOS PF `0.67`），且人手改單次數反增（`1.60–1.81` vs `1.11`）；`T4_Hybrid_ATR2.5_Cap38` 僅打和 `E4_FloorSL5`（`+1.22%` vs `+1.21%`、OOS 同為 `0.67`），但多出 40% 人手改單（`1.56` vs `1.11`），不予採納。
    - **意外重大發現（供日後獨立拆解驗證，暫未改實盤）**：零人手改單之 **`B0_Fixed_ATR_OCO`（純固定 `2.5×ATR14` 止蝕 ／ `SL×15/7` 止賺，最多持 45 日）** 全面碾壓所有動態模式——2 年 **PF `1.49` / 均 `+2.59%` / 累積 `+107.1%` / 回撤 `-14.4%`**，近 6 月 OOS **PF `1.13`（均 `+0.80%` / DD `-13.6%`）** vs `L1_Live_E4_FloorSL5`（`+39.6%` / DD `-21.5%` / OOS PF `0.67` / `-1.44%`）。懷疑主因係 `L1` 與 `T1–T5` 共用之「`d_i >= 2` 跌穿 20MA 或縮量滯漲即下調止賺快閃 (`US_STEP_DOWN_WEAK`)」於震盪市過早砍走反彈贏家（平均持倉由 `19.1` 日壓縮至 `10.7` 日）；待用戶決定是否開專項獨立拆測「純固定 `B0` vs 只上調不砍弱 (`StepUp Only`)」。
    - **檔案衛生清理**：已移除底部過期 `2026-12-15` 之 9 隻舊持倉快照段落，統一指向動態唯一權威源。
  - **借鏡 `OpenByteInc/QuantDinger` 新增純 Python 零 Docker「1,000 次蒙特卡羅回撤壓力測試 ＋ 4 期滾動因子 IC 衰減體檢」（`backtest/monte_carlo_and_factor_health.py` -> `backtest/results/us_monte_carlo_20261219.csv` ＆ `us_factor_ic_health_20261219.csv`）＋ 完成 NY Fed 官方 740 日 SRF 流動性實證核查（零改動實盤規則）**：
    - **1,000 次蒙特卡羅壓力測試（現行美股 Live 系統 `N=116` 筆，6 格等權）**：1,000 次自助重抽樣（Bootstrap）顯示 **2 年正回報機率高達 `96.3%`**（連最差 5% 分位仍正數 `+3.71%`，中位數 `+48.92%`），95% 壓力最大回撤為 `-17.59%`（洗牌）至 `-21.89%`（重抽樣，含現行半注縮放實盤約 `-14%~-17%`），95% 最壞連輸為 `9` 筆——統計確認系統具穩健真實正期望值而非偶發好運。
    - **4 期半年滾動因子 IC 體檢（2,749 筆合資格美股事件）**：`LowATR`（低波幅／`ATR 2.5x` 配倉，全期 IC **`+0.096`**，近 6 月 OOS **`+0.155`**）與 **`📈 RS線近頂`（`RS98`）**（連續 3 期正超額 `H2 +0.10%` / `H3 +0.94%` / `H4 OOS +0.09%`）均維持健康無衰減；`RS63` 僅於高波震盪期呈短線均值回歸（由現行 `ATR 2.5x` 縮高波倉有效對沖）。
    - **NY Fed 官方 740 日 Repo/SRF（`2024-01~2026-12-18`）Fact-Check**：確認 `12-18` 單日 `$1.002B`（MBS `$1.001B`）屬實，但全量實證顯示細額 `$0.5B–$5B` SRF 事件（`7` 次）後 `SPY` `T+15` 反而平均升 **`+2.69%`**（僅跌 1 次），全體 `>= $1B`（`13` 次）`T+10` 平均 `+0.96%` 略勝基準；帖文舉例屬 `$30B–$102B` 級別（且 `2026-02-17` 時現行 `S2` 已處紅燈停買），故依反過擬合鐵律零改動主系統。
  - **修補網頁手機端「每 10 秒自動刷新並跳離『🧠 個人習慣與利弊體檢』分頁」死循環漏洞（`radar_template.html` -> `index.html`）**：
    - 查明根因：`DOMContentLoaded` 會為曾查過但不在 `#my-custom-tbody` 內之單股啟動 10 秒輪詢，而 `checkCloudDeploymentNow` 卻對整份 HTML 搜尋 `data-ticker="XXX"` 誤判主榜單相同代號已完成，觸發每 10 秒無限 `window.location.replace` 強制重載；加上 `switchShowcaseView` 未持久化子分頁，導致每次重載即彈回 `🤖 AI 建議實戰`。
    - 已全面修補：① 移除載入時被動背景輪詢；② `checkCloudDeploymentNow` 改用 `DOMParser` 僅檢查 `#my-custom-tbody` 並僅於用戶停留在 `CUSTOM` 分頁時才自動刷新（睇緊其他分頁只顯示完成橫幅不打斷閱讀）；③ `switchShowcaseView` 新增 `localStorage` 記憶子分頁（`AI / PERSONAL / COMPARE / HABITS`）；④ 加入 `overscroll-behavior-y: contain` 減少手機誤觸下拉刷新。
  - **徹底根治「TG 催改 OCO、Grok 冇反應」口徑矛盾（確立 Grok 唯一改單決策權 ＋ 禁止靜默報平安鐵律 ＋ 週六早報休市標註，`local_advisor.py`、`grok_bridge.py`、`GROK_SYSTEM_PROMPT.md` `v3.6`、`tests/`）**：
    - `local_advisor.py` 將 TG 動態 OCO 文案由「已通知出改單卡／建議即改」改為中性知會「`⏳ 待 Grok 核對富途現單，以 Grok 回覆為準（若富途已改妥可忽略）`」，避免本機在不知悉富途實盤掛單下誤催改單；同時於週六 `05:30` 早報自動改標為「`週六美股收市總結（週末休市・下週一開市前參考）`」。
    - `grok_bridge.py`（`build_grok_decision_prompt`）與 `GROK_SYSTEM_PROMPT.md` 升級至 **`v3.6`**（自動經 Webhook 熱同步上 Grok）：消除早報內「已有雙單無須改單」與「動態 OCO 上調」自相矛盾，明確要求只要早報含 `一階／二階上調OCO` 或 `轉弱下調OCO` 即須核對富途實盤並逐隻寫明「`✅ 已到位免改`」或出 5 行改單卡；並新增「**禁止靜默鐵律**」——凡收到非 `20:30` 預備之 Webhook（含週六）一律必覆明確結論報平安。
  - **完成 JPMorgan 2027「33 隻價值股清單」全量 2 年零未來函數 `ATR 2.5x` 篩查，僅補入唯一達標非標普能源煉油股 `DINO` 入 `CUSTOM_US_WATCHLIST`（`daily_scanner.py`）**：
    - 清單中 21 隻標普 500 股已由系統自動覆蓋（當中 `BIIB` 勝率 `100%` / `PF 99.0`、`CVS` `75%` / `PF 3.31`、`NUE` `75%` / `PF 2.62` 及原已在觀察池之 `MSFT`、`KLAC`、`AVGO` 表現較佳；`UAL`、`AXP`、`COF`、`PCAR`、`LOW`、`COR`、`AON`、`KDP`、`OMC` 均 `PF < 1.0` 屬慢牛／價值陷阱）；其餘 12 隻標普外中盤股撇除 5 隻傳統銀行／電訊後，7 隻非銀行股實測僅 **`DINO`（HF Sinclair，煉油能源：`7` 筆勝率 `42.9%` / `PF 1.64` / 均 `+2.52%` / 2 年 `+139.0%`）**達標，剔除 `AR`、`SLGN`、`TRU`、`FA`、`VC`、`CE`；已將 `DINO` 加入 `CUSTOM_US_WATCHLIST` 觀察池分散非 AI 能源曝險（零改動核心策略參數與 `GROK_SYSTEM_PROMPT.md`）。
  - **正式落地「合併倉位同板塊 `>22%` 隱形重疊軟提醒（`v3.5`）」＋ 7 季官方 SEC Form 4（1,306 宗公開增持／1,880 筆事件）複驗現行 `ATR 2.5x + RS98` 系統 ＋ 完成 66 筆 Grok 否決全案解剖（`trade_ledger.py`、`daily_scanner.py`、`GROK_SYSTEM_PROMPT.md`、`tests/`）**：
    - **選項 2（板塊重疊軟提醒，嚴禁硬禁買）**：`trade_ledger.py` 新增 `format_sector_overlap_digest_line`（純百分比彙整 AI + 私人持有中非 ETF 倉位），並接入 `daily_scanner.py` `ai_digest.txt` 頂部摘要；`GROK_SYSTEM_PROMPT.md` 升級至 **`v3.5`**（自動熱同步至 Grok）：凡單一主題合併曝險 `>22%` 時（如現時 AI/算力/半導體 `28.2%`），嚴禁單因重疊一票否決（尊重 2 年回測 `SectorCap_Max2` 倒蝕教訓），改為醒目提示優先分散非重疊板塊或同板塊改半注（`0.5%` 風險）。
    - **選項 1（SEC Form 4 官方 7 季 2024Q3–2026Q1 零未來函數 `FILING_DATE` 複驗）**：於 `SPY >= 50MA` 全市場 1,880 筆合資格美股 `Stage 2 + RS63 + 貼20MA` 事件中，近 60 日有高層公開增持 `Code P >= $25k`（`92` 筆）之 `ATR 2.5x` OCO 勝率達 **`56.5%` / PF `1.64` / 均 `+1.62%`**，全面壓倒無增持組（`1,788` 筆：`47.0%` / PF `1.22` / `+0.62%`）；實盤模擬 OOS（`2025-11 ~ 2026-03`）表現亦倍增（`+13.88%` vs `+6.80%`，PF `1.86` vs `1.72`）。因 `+5` / `+12` / `+20` 權重在 IS 呈非單調波動，依反過擬合鐵律保留現行已上線之 `daily_scanner.py` `+12.0` 權重不硬調魔術數字。
    - **Grok 66 筆實戰決策全案解剖 ＆ 美股首 2H「距 20MA 距離」2 年 872 筆零未來函數 IS + OOS 分層回測（用戶已拍板方案 A：維持現行 `<= +5%` 鐵律不變，零改動實盤規則與 Grok Prompt）**：
      - 61 筆否決中 `82%` 屬嚴守大市紅燈（`REGIME`，錯殺 `>=+5%` 僅 `8.5%`），5 筆 `BUY` 均賺 **`+6.97%`**（`SMCI +16.2%`、`GEV +13.0%`、`NXPI +10.4%`）；另 8 筆 `ORDERBOOK` 實為套用日線「距 20MA `>5%` 勿追」否決美股首 2H 股（`WDC +13.0%`、`CSCO +7.2%`、`AVGO +7.0%`、`ORCL +6.9%`）。
      - **502 股 2 年零未來函數 5 日 OCO（`-7% / +12%`）872 筆實證反轉直覺**：① **`SPY < 50MA` 紅燈期**：距 20MA `+5%~+8%`（`41` 筆，**PF `0.50` / `-1.44%` / 止蝕率 `31.7%`**）與 `+8%~+12%`（`27` 筆，**PF `0.65` / `-0.74%`**）全面大蝕——**上週紅燈期 Grok 擋走 `>5%` 係統計上完全正確**；② **全體近 6 月 OOS 盲測**：`Cap <= +5%` 表現最強（`118` 筆，**PF `1.33` / 均 `+0.61%`**），愈放寬上限 PF 愈跌（`<=8%` `1.23`、`<=12%` `1.15`、不設限 `1.07`）；③ 僅於 **`SPY >= 50MA` 順風期**，`+5%~+12%` 在 2 年（PF `1.21–1.22`）及近 6 月 OOS（`42` 筆，勝率 `50%–54%` / PF `1.11–1.12`）仍維持正期望值，而 **`> +12%` 在 OOS 崩潰至勝率 `36.4%` / PF `0.78`（`-0.73%`）**。用戶已拍板方案 A，維持現行 `<= +5%` 鐵律以保留最高 PF 與 OOS 質素。
  - **修補週六 QA 週報揭露之「三方持倉名單對賬」根因漏洞 ＋ 建立 Antigravity 每週六 `09:15 HKT` CIO 主動覆盤排程 ＋ 完成 `SPY < 50MA` 高量比（`RVOL >= 2.0x`）豁免 2 年 IS+OOS 回測驗證（`grok_bridge.py`、`daily_review.py`、`tests/test_grok_bridge.py`）**：
    - **同步與文案 3 大修補**：① 修正 `grok_bridge.py` 兩處 `trigger_github_workflow("update_radar.yml", mode="daily")`（無效輸入值）改為合法 `mode="full"`，確保日後 Gist／TG 同步持倉後能真正自動刷新雲端 `ai_digest.txt`；② 於 `sync_repo_to_github_api` 新增 `ai_digest.txt` 時間戳防呆保護（遠端雲端版本較新時禁止本機舊檔覆蓋並自動拉回本機對齊），同時於 `collect_syncable_repo_files` 撇除棄用之 `hk_intraday_ai.txt`；③ 同步更新 `daily_review.py` 浮盈 `>=+8%` 建議文案由舊版「成本+1%保本」對齊至 `v3.1+` 之「成本+5%鎖利防回吐」。
    - **Antigravity 主動 CIO 排程**：已建立 **`Stock-Radar Weekly CIO Review`** 自動化排程（逢星期六 `09:15 HKT`，承接 `09:05` `radar_excellence.py --weekly` 報告，主動檢視 QA 告警、Grok 勝率、個人習慣覆盤與每週回測揀題，待用戶於 Automations Dashboard 啟用）。
    - **`daily_review.md` 提案 #1（`SPY < 50MA` 紅燈期對 `RVOL >= 2.0x` 強量股豁免半注）502 隻美股 2 年零未來函數 IS + OOS 實證回測 — 明確拒絕、維持現行 `S2` 紅燈停買不變**：`R1_Red_RVOL2.0_Half` 額外觸發 `10` 筆紅燈交易，單獨勝率僅 **`30.0%` / PF `0.47`**，拖低全系統 PF（`1.67` ➔ `1.57`）、2 年回報（`+34.87%` ➔ `+32.66%`）、擴大回撤（`-12.00%` ➔ `-13.01%`）並削弱近 6 月 OOS（`+2.68%` ➔ `+2.08%`）；收緊至 `RS98`（`8` 筆，PF `0.62`）或 `RVOL >= 2.5x`（`6` 筆，PF `0.83`）同樣負期望值；加雙股共振（`R5`）僅 `6` 筆微利（PF `1.04`）且 OOS 零改善兼拉低總 PF（`1.64`）。此為繼反向 ETF、IBD FTD、`VIX < 10MA` 後第 4 次獨立反證——紅燈期留現金係系統最強護城河，零改動主策略與 `GROK_SYSTEM_PROMPT.md`。
  - **完成 Threads（`angustradertv`）「`SPY < 50MA` 期間以 `VIX < 10MA` 提前解鎖半注」502 隻美股 2 年零未來函數 IS + OOS 實證回測 — 明確拒絕、維持現行 `S2` 紅燈停買不變**：
    - 嚴格檢驗 `SPY < 50MA` 下靠 `VIX < SMA10(VIX)` 額外觸發之交易本身表現：`A_VixBelow10MA_Half`（`10` 筆，勝率僅 **`40.0%`** / **PF `0.43`**）及疊加 `RS98`（`10` 筆，PF 僅 **`0.73`**）均錄明顯負期望值，拉低全系統總 PF（`1.67` ➔ `1.59`）並擴大最大回撤（`-12.00%` ➔ `-12.89%`），近 6 月 OOS 盲測 0 改善（`+2.68%` 不變）；再加 `VIX < 22` 亦僅 4 筆（PF `1.08`，總 PF 跌至 `1.63`）。依大局勝率鐵律拒絕改動主系統參數，零改動程式碼與 `GROK_SYSTEM_PROMPT.md`。
  - **修補 12-17 美股首 2H 實戰復盤查出之兩大漏洞（過濾優先股免霸配額 ＋ 取消 Grok 自創 20% 現金硬底線改為 10% 緩衝，`us_open_hunter.py`、`GROK_SYSTEM_PROMPT.md` `v3.4`、`grok_bridge.py`、`tests/test_us_open_hunter.py`）**：
    - `us_open_hunter.py` 新增 `is_non_common_us_security` 攔截強制轉換優先股、權證等非普通股（如昨晚白白霸佔名額之 `HPE/PC`、`BAC-PL`），保留正常 `BRK.B`／`MCHP` 等普通股，避免提早耗盡每日 3 隻配額。
    - `GROK_SYSTEM_PROMPT.md` 升級至 **`v3.4`**（並同步 `grok_bridge.py` Webhook 指令與自動熱同步至 Grok）：明確取消 Grok 自創之「20% 現金硬底線」，只要買入後總現金仍保留 `>= 10%` 緩衝即可直接用現金買入排雷通過之 `Tier A` 強股（杜絕再誤殺如昨晚 `MCHP +7.25%` 之強板塊共振標的），不足 `10%` 緩衝才啟動沽最低回報弱股換馬；堅守不為單日空頭回補放寬 `+6.5%` 追高上限或買入仙股之大局鐵律。
  - **優化 Grok Bot 第三區手機操作卡分行排版（`v3.3`：股票編號置頂 ➔ 止蝕獨立一行 ➔ 止賺獨立一行 ➔ 條件一行 ➔ 理由獨立一行，並自動經 Webhook 熱同步上 Grok）＋ 永久寫入「自動化優先・零無謂搬運原則」至 `GEMINI.md`（`GROK_SYSTEM_PROMPT.md`、`grok_bridge.py`、`GEMINI.md`）**：
    - `GROK_SYSTEM_PROMPT.md` 升級至 `v3.3` 並同步調整 `grok_bridge.py` Webhook 指令模板：消除以往第三區操作卡冗長公司英文名與數字／理由擠成牆壁文字易看混之問題，改為固定 5 行清單卡（`📌 代號` / `• 止蝕` / `• 止賺` / `• 條件` / `• 理由`），並即場透過 `--sync-repo` 自動發送熱更新 Webhook 推給 Grok Bot 生效（免用戶人手複製）。
    - `GEMINI.md` 永久寫入「自動化優先・零無謂搬運原則」：除涉及安全憑證、個人私隱、富途真實落單或核心策略重大決定外，所有跨工具同步、規則更新與部署一律由系統自動完成。
  - **正式落地「Grok System Prompt 全自動熱同步引擎（`v3.2`）」，徹底解決手機無法手動改 Grok Prompt 痛點（`grok_bridge.py`、`GROK_SYSTEM_PROMPT.md`、`tests/test_grok_bridge.py`）**：
    - `GROK_SYSTEM_PROMPT.md` 升級至 **`v3.2`（最後一次電腦手動貼上）**：新增第 1.5 條與每日 `20:30 HKT` 閒時自動核對 `https://raw.githubusercontent.com/llnaiplayground/stock-radar/main/GROK_SYSTEM_PROMPT.md` 版本號並快取至 `/home/box/stock-desk/cache/latest_rules.md`；日常 `22:45` 實戰直讀本機快取（0 額外聯網延遲），凡規則升級均以最高版本為準。
    - `grok_bridge.py` 新增 `extract_grok_prompt_version`、`notify_grok_prompt_updated`（嚴守 `23:45–05:29 HKT` 睡眠靜音期）及 `--notify-prompt-update` 指令；日後每當 `--sync-repo` 上傳包含 `GROK_SYSTEM_PROMPT.md` 之變更，即自動推送輕量 Webhook 觸發 Grok 熱更新快取，從此零人手搬運 Prompt。
  - **正式升級動態 OCO 一階上調（`STEP_UP_L1`）止蝕底線由「保本 `+1%`」提升至「鎖利 `+5%`（`E4_FloorSL5`）」，並同步升級 `GROK_SYSTEM_PROMPT.md` 至 `v3.1`（`local_advisor.py`、`GROK_SYSTEM_PROMPT.md`、`tests/test_local_advisor.py`）**：
    - 針對實盤 `GEV`／`SMCI` 推高止賺後若回吐至 `+1%` 利潤落差過大之痛點，於 105 筆美股 2 年零未來函數數據實證對比 7 套方案：**`E4_FloorSL5`（浮盈 `>= +8%` 上調止賺至 `+24%` 同時將止蝕底線直接鎖死於 `+5.0%`）**全面勝出舊版 `+1%`（累積回報 `+2.45%` vs `+0.74%`、PF `1.08` vs `1.03`、最大回撤 `-9.01%` vs `-10.18%`、5 日快攻急升股均回報 `+11.84%` vs `+11.44%`）；另證實分批賣一半（`P50_At11`）最大回撤最低（`-8.17%`），已同步納入 `GROK_SYSTEM_PROMPT.md` `v3.1` 作為紅燈首 2H 短波段觸及 `+10%` 區之可選落袋方案。
  - **完成網安板塊 7 隻標的（`BUG`、`PANW`、`NET`、`FTNT`、`NTSK`、`RBRK`、`DDOG`）2 年零未來函數 `ATR 2.5x` 實證評測 ＋ 3 年 16 次大市反彈實測，僅納入通過驗證之 `BUG`、`NET` 入 `CUSTOM_US_WATCHLIST`（`daily_scanner.py`）**：
    - **反彈先導驗證（近 3 年 `SPY < 50MA` 後收復 `20MA` 共 `16` 次）**：`BUG` 首 10 日跑贏 `SPY/QQQ` 達 `11/16` 次（`69%`），惟拉長至 21 日回落至 `7/16` 次（`44%`），並非無腦必勝；且截至 `12-16` 大市仍處 `🔴 SPY 696.15 < 50MA`，全網安已偷步急升 `+19%–+63%` 遠離 `20MA`，維持紅燈不追高紀律。
    - **2 年零未來函數回測結論**：僅 **`BUG`**（`9` 筆勝率 **`66.7%` / PF `3.43` / 均 `+4.17%`**）及 **`NET`**（`13` 筆勝率 **`61.5%` / PF `1.89` / 均 `+3.66%`**）達標並加入 `CUSTOM_US_WATCHLIST` 觀察池（零改動核心策略參數與 `GROK_SYSTEM_PROMPT.md`）；剔除 2 年波段回測落後或未過關之 `PANW`（PF `0.91`）、`FTNT`（PF `0.69`）、`RBRK`（勝率 `28.6%` / PF `0.96`）、`DDOG`（未破 200EMA / `RS63 -12.3%`）及樣本不足兼嚴重虧損高波股 `NTSK`（淨利率 `-51.2%` / 2Y 回撤 `-70%`）。
  - **正式落地方案 A「0 Token 全自動每週個人買賣習慣與利弊體檢引擎」（`trade_ledger.py`、`radar_template.html`、`daily_scanner.py`、`radar_excellence.py`、`tests/test_trade_ledger.py`、`tests/test_radar_excellence.py`、`tests/test_daily_scanner.py`）**：
    - `trade_ledger.py` 新增 `analyze_personal_trading_habits`、`build_market_context_from_cache` 與 `_infer_trade_sector`：嚴格以純百分比／日數／筆數定期量化體檢 6 大維度——① 倉位與單筆風險%（`PERSONAL` vs `AI` 均倉及 `>1.0%` 紅線）、② 止蝕覆蓋率及過緊（`<2.5%`）／偏闊（`>10%`）兩極預警、③ 開倉日對比 20 日線高追（`>+10%`）vs 貼線低吸（`<=+5%`）實效、④ 大市 `Close < 50MA` 紅燈期私人逆勢出手統計、⑤ 已平倉盈虧比／持倉日數節奏 ＆ 逆 Grok `VETO` 對賭成績、⑥ 合併 `AI + PERSONAL` 持倉之同行業隱形重疊預警（`>15%` 黃燈 / `>22%` 紅燈）；並自動標註 `<20` 筆「早期觀察」防過擬合。
    - 網頁「📊 實戰成績」新增第 4 分頁 **`🧠 個人習慣與利弊體檢`**（`sc-btn-HABITS` / `sc-pane-HABITS`，預設首屏維持純淨 `🤖 AI 建議實戰`）；同步接入 `radar_excellence.py` 逢週六 `09:05 HKT` Telegram 精益求精週報（`🧠 【3. 每週個人買賣習慣與利弊覆盤】`，平日零滋擾）、`⚙️ 更多 ➔ 🔭 QA 雷達` 摘要卡及 `excellence_report.md` / `excellence_status.json`；完全不改動 `GROK_SYSTEM_PROMPT.md` 亦無新增排程；同時將 `test_hk_active_momentum_screen_and_early_breakout_digest` 與實盤動態持倉清單解耦。
  - **新增桌面一鍵全平台系統體檢腳本（`health_check.bat`、`Health_Check_Stock_Radar.bat`、`migrate_tool.py`、`tests/test_migrate_tool.py`）**：
    - 倉庫新增 `health_check.bat`（5 合 1 唯讀巡檢：`grok_bridge.py --status` 本機金鑰與 Gist 同步、`schtasks` 6 項排程狀態與 `Last Result`、`webhook_delivery.log` 最近 5 次 Grok 投遞紀錄、`security_audit.py --strict` 及 `radar_excellence.py --no-scout` 跨工具協調與雲端 Actions 檢查，0 LLM Token 且不會誤發 Telegram）。
    - 於桌面建立 `Health_Check_Stock_Radar.bat`（支援放於 `Desktop\` 或 `Desktop\Antigravity\` 雙路徑自動定位），並將其納入 `migrate_tool.py` `find_desktop_launchers` 離場清理名單與單元測試。
  - **正式落地選項 1（`Boost_RSLine98` 美股 `📈 RS線近頂` +15 排序加權）＋ 全面重構「零基礎新手入門・系統演變・8 大迷思」網頁教學（`radar_signals/trend_rs_vcp.py`、`daily_scanner.py`、`radar_template.html`、`guide.html`、`index.html`、`tests/test_daily_scanner.py`）**：
    - `radar_signals/trend_rs_vcp.py` 新增 `_calc_rs_line_near_high`（檢查美股相對 `SPY` 強弱線是否企穩近 63 日高位 `>= 98%`）並回傳 `rs_line_near_high`；`daily_scanner.py` `_us_investability_sort_key` 加入 `+15.0` 優先排序加權（不作硬過濾），並於網頁與 `ai_digest.txt` 標註 `📈 RS線近頂`／`📈RS線近63日頂(+15排前)`（無需改動 `GROK_SYSTEM_PROMPT.md`）。
    - 全面重寫 `guide.html` 並同步更新 `radar_template.html` 回測面板與 `📘 新手教學` 按鈕：專為無投資或編程背景之初學者設計，用生活比喻講明 8 大核心概念（體能均線、天氣燈號、按住水面網球 RS、彈弓 VCP、以損定量 ATR 配倉、富途 OCO、美股期權牆、零偷看未來盲測），配以 5 階段進化故事、8 大留存真功夫 vs 8 大親手淘汰迷思對照表、4 步協同流程圖與 4 步睇盤實戰守則（純靜態 HTML/CSS，無外部腳本或私隱數字）。
  - **完成 Grok Prompt 2（IBD 跟進日 FTD ＆ RS 線先創高 ＆ Qullamaggie 推力基地）2 年零未來函數 IS + OOS 雙盲測（`backtest/ftd_and_leader_patterns_backtest.py` -> `backtest/results/us_ftd_leader_strategies_20261216.csv` ＆ `us_ftd_leader_buckets_20261216.csv`）**：
    - **角度 A（`SPY < 50MA` 用 IBD 跟進日 FTD 提前半注）— 實證否定**：近 2 年嚴格零未來函數 `FTD >= 1.25%` 於 `50MA` 下方觸發 `0` 次；放寬至 `1.00%` 僅觸發 `1` 次（`2025-03-19` +1.09%），結果 **10 日內跌穿失敗 (`FAILED_WITHIN_10D`)**，維持 `SPY < 50MA` 停買留現金最安全。
    - **角度 B-1（Qullamaggie `+30%` 推力浪＋縮量緊縮基地）— 樣本外崩盤拒絕**：無約束分桶勝率僅 `39.53%`（PF **`0.84`**，`-0.74%/筆`）；強制過濾（`Filter_QullaBase20_Only`）2 年倒蝕 **`-9.14%`**，`Boost_QullaBase20` 雖樣本內 `+34.38%` 惟近 6 月 OOS 盲測暴跌至 **`-7.61%`**（典型過擬合陷阱）。
    - **角度 B-2（`Boost_RSLine98`：維持現行條件，僅對「個股相對 `SPY` 強弱線 `RS Line >= 98%` 63 日頂」優先排序）— IS 與 OOS 雙雙勝出！** 分桶顯示 `RS_Line >= 98%`（`175` 筆）勝率 **`49.14%` / PF `1.51` / `+1.47%`** 明顯勝過 `< 98%`（`45.77%` / `1.26` / `+0.99%`）；疊加落現行 `ATR 2.5x` 基準將 2 年累積回報由 `+28.84%` 拉升至 **`+34.87%`**（`Ret/DD 2.90` vs `2.50`）、IS **`+30.78%`** vs `+26.22%`、近 6 月 OOS 盲測 **`+2.68%`（回撤 `-9.76%`）** 雙贏現行基準 `+1.64%`（`-11.13%`）。（注意不可改為硬過濾 `Filter_RSLine98_Only`，否則漏走機會跌至 `+19.93%`。）已正式採納並落地於上項。
  - **完成 Grok Bonus A（港股北水 6 強核對）＆ Bonus B（美股醫療／國防抗周期 6 隻 2 年零未來函數回測），僅補入國防龍頭 `NOC` 至 `CUSTOM_US_WATCHLIST`（`daily_scanner.py`）**：
    - **港股北水 Bonus A**：點名之 6 隻中 `0700.HK`、`9988.HK`、`6869.HK`、`1211.HK`、`1810.HK` 早於 `CUSTOM_HK_WATCHLIST` 覆蓋；唯一未納入之 `1347.HK`（華虹）於 `12-03` 剛非公開增發稀釋股本 `9.86%`，依鐵律暫不強制納入觀察池。
    - **美股抗周期 Bonus B（2 年 `ATR 2.5x` 配倉實測）**：國防龍頭 **`NOC`** 表現穩健（`9` 筆勝率 **`55.6%` / `PF 1.49` / `ATR 2.27%`**），應客戶選擇納入 `CUSTOM_US_WATCHLIST` 補齊國防賽道拼圖；明確剔除唔啱 21 日動能波段之 `EW`（PF `0.05`）、`EMR`（PF `0.07`）、`ZBH`（PF `0.00`）、`MDT`（PF `0.43`），並略過門檻過高（`$946`）且 PF 較低（`1.26`）之 `PH`。零改動核心策略與 `GROK_SYSTEM_PROMPT.md`。
  - **完成 Grok Prompt 1「X 聰明錢 2027 潛力賽道」8 隻新美股 2 年零未來函數實證評測，僅將通過驗證 AI 高速互連 3 強納入 `CUSTOM_US_WATCHLIST`（`daily_scanner.py`）**：
    - 對比 AI 電力／高速互連／核電 3 大賽道：`TEL`（`20` 筆 **`85.0%` / PF `7.44` / 回撤 `-22.0%`**）、`APH`（`26` 筆 **`61.5%` / PF `2.26` / 回撤 `-28.2%`**）、`COHR`（`12` 筆 **`50.0%` / PF `1.91` / `+5.34%/筆`**）達標，其中 `TEL` 與 `APH` 為罕見低回撤高效趨勢王；採納加入 `CUSTOM_US_WATCHLIST`（共收 **`TEL`、`APH`、`COHR`**）。
    - 依鐵律剔除倒蝕或大幅落後標的：`ETN`（PF `0.05`）、`HUBB`（PF `0.68`）、`VST`（PF `0.49`）、`CEG`（PF `0.28`）、`PWR`（PF `1.27`，遠弱於已持倉之同業龍頭 `GEV` PF `3.14`，且 `GEV` 獲董事 `12-11` Form 4 Code P 買入 `$1.043M` 強化持倉信心）。零改動核心策略與 `GROK_SYSTEM_PROMPT.md`。
  - **完成玻璃基板產業 7 隻美股 2 年零未來函數實證評測（對比舊 `-7%` OCO vs 新 `ATR 2.5x` 配倉），僅將通過驗證 4 強納入 `CUSTOM_US_WATCHLIST`（`daily_scanner.py`）**：
    - 以過去 2 年 `SPY >= 50MA` 貼 20 日線 `Stage 2 + RS63 + RiskParity_ATRStop_2.5x` 實測玻璃基板美股鏈：`MKSI`（`9` 筆勝率 **`100.0%` / `PF 99.0` / `+18.41%`**）、`KLAC`（`12` 筆 **`66.7%` / `PF 4.58` / `+8.56%`**）、`AVGO`（`18` 筆 **`77.8%` / `PF 3.25` / `+5.20%`**）、`GLW`（`23` 筆 **`69.6%` / `PF 2.93` / `+5.59%`**）表現全面勝出；同時印證 `ATR` 動態配倉將 `GLW`、`KLAC`、`ONTO` 勝率顯著拉升。
    - 依鐵律剔除勝率過低／跑輸大市標的（`CAMT` 僅 `16.7%` / PF `0.13` / `-8.19%`、`INTC` 勝率 `50.0%` / PF `1.18` / `RS -40.8%`），並採納精選 4 強 **`MKSI`、`KLAC`、`GLW`、`AVGO`** 加入 `CUSTOM_US_WATCHLIST` 觀察池（現全處 `Stage 2 = False` 不亂買，待日後轉牛自動捕捉）；零改動策略參數與 `GROK_SYSTEM_PROMPT.md`。
  - **正式落地美股日線 `RiskParity_ATRStop_2.5x`（`2.5×ATR14` 動態止蝕 `[5%–12%]` ＋ 反比例以損定量配倉）＋ `SGOV` 停泊與禁止做空規則升級至 `GROK_SYSTEM_PROMPT.md` `v3.0`（`analyzer.py`、`daily_scanner.py`、`local_advisor.py`、`GROK_SYSTEM_PROMPT.md`、`tests/`）**：
    - `analyzer.py` 於 `calculate_indicators` 新增 `ATR14` / `ATR14_PCT`，並提供 `estimate_atr14_pct_from_chart_bars`（向下相容快取）與 `compute_us_atr_risk_parity`（止蝕 `2.5×ATR` 夾限 `[5%, 12%]`、初始止賺對稱 `stop_pct × 15/7`、注碼係數 `7.0 / stop_pct` 夾限 `[0.45x, 1.25x]`）。
    - `daily_scanner.py` 於 `ai_digest.txt` 第 3 / 5 區美股日線標註 `[ATR波動配倉] 14日波幅ATR | 建議OCO止蝕 | 初始止賺 | 注碼係數`（港股日線維持 `-8%` 硬上限不動），並將網頁美股 `def_stop` / `def_target` 連動對齊；`local_advisor.py` `compute_position_plan` 同步依動態止蝕自動縮放美股股數（單筆最大虧損額恆定兼守單股 `20%` 上限）。
    - `GROK_SYSTEM_PROMPT.md` 升級至 `v3.0`：第 4.2 條納入美股日線 `[ATR波動配倉]` 執行標準（保留 `Call 牆` 校準與首 2H `SL -7%` 分軌），第 5.1 條明文禁止紅燈買反向 ETF 做空、鼓勵閒置美元泊 `SGOV`，第 6.3 條將富途十檔賣盤牆由一票否決降級為 Limit 微調參考（避開做市商假牆）。
  - **完成 Blave Threads 啟發雙專項 2 年零未來函數＋樣本內(IS 前18月)／樣本外盲測(OOS 近6月)回測（`backtest/vol_sizing_and_hedge_backtest.py` -> `backtest/results/us_vol_sizing_hedge_strategies_20261215.csv` ＆ `us_vol_sizing_atr_buckets_20261215.csv`）**：
    - **假設 1「個股波動大就縮部位」實證結論**：
      - 單靠固定 `-7%` 止蝕下縮倉（`VolTarget_ATR2.5`、`VolCap_ATR3.5_Half`）無法解決高波股（`ATR >= 4.0%`，止蝕率 `55.36%`）被日常噪音掃出的問題，2 年總回報反而腰斬至 `+8.96%–+17.25%`（`Ret/DD` 跌至 `0.84–1.42`）。
      - 唯有採用 **`RiskParity_ATRStop_2.5x`（止蝕動態設於 `2.5 × ATR14` `[5%–12%]`、同時將注碼按 `7% / 止蝕%` `[0.45x–1.25x]` 反比例縮放）** 才能真正做到「止蝕放寬防洗盤，但單筆最大虧損額不變」：2 年全期累積 **`+28.84%`**、最大回撤壓縮至 **`-11.52%`**、`Ret/DD` 躍升至 **`2.50`**（vs 現行基準 `+22.04%` / `-15.82%` / `1.39`），勝率升至 **`51.64%`**（PF `1.66`）；且 **IS（前 18 月 `+26.22%` vs `+25.23%`）** 與 **OOS 盲測（近 6 月 `+1.64%` / `-11.13%` vs 基準 `-2.98%` / `-13.37%`）雙雙勝出**（用戶已拍板並於上項正式落地）。
    - **假設 2「`SPY < 50MA` 紅燈停買期間做空對沖 vs 留現金／`SGOV`」實證結論**：
      - **明確否定買 1x 反向標普 ETF (`SH`)**：`Hedge_SH_15pct_DeepWeak`（`22` 次，勝率 `40.91%`、PF `0.29`、淨拖累 **`-2.34%`**）及 `Hedge_SH_15pct_2Day50MA`（`13` 次，勝率 `30.77%`、PF `0.54`、淨拖累 `-0.99%`）在美股頻密 V 型反彈上穿 `50MA` 下兩頭捱打，總回報與回撤雙雙惡化（開 `30%` 更蝕 `-4.54%`）。
      - **`Cash_SGOV_4.5pct`（紅燈期純留現金泊 `SGOV` 短債 ETF）全面佔優**：IS（`+29.42%` / `-7.91%`）與 OOS（`-1.69%` / `-12.87%`）雙雙勝出純現金基準，2 年回報 **`+27.82%`**、最大回撤 `-15.19%`（`Ret/DD 1.83`）。
  - **完成 Threads「US GAMMA」實戰吸收方案 C：2 年零未來函數「連續止蝕斷路器 ＋ 同板塊上限」回測評測 ＆ 網頁美股 K 線圖期權 `Call/Put 牆` 視覺升級（`backtest/risk_circuit_breaker_backtest.py`、`radar_template.html`、`index.html`、`tests/test_daily_scanner.py`）**：
    - **回測結論（502 隻美股 2 年逐日零未來函數，`backtest/results/us_circuit_breaker_strategies_20261215.csv` ＆ `us_circuit_breaker_buckets_20261215.csv`，暫未改動主系統 `S2 + VIX22` 核心規則）**：
      - 現行 `Baseline_S2_VIX22`（`133` 筆）：勝率 `47.37%`、**PF `1.35`**、累積回報 **`+22.04%`**、最大回撤 `-15.82%`（回報/回撤比 `1.39`）。
      - **反直覺避坑發現 1（切忌設「連輸 2 筆停手」與「同板塊硬上限」）**：分桶顯示連輸 2 筆後下一單勝率反彈至 **`55.56%`（PF `2.25`、`+3.64%`）**，同板塊同時持有 `>=2` 隻強勢股亦達 **`56.67%`（PF `2.19`）**；強加 `CB_2Loss_Pause10d` 令回報暴跌至 `+4.61%`、`SectorCap_Max2` 更跌至 **`-1.77%`**（強勢動能系統靠同板塊共振領漲，不可硬踢走強板塊）。
      - **温和折衷觀察**：僅 `CB_3Loss_Half10d`（連輸 3 筆轉半注 10 日：`+19.23%`、回撤收窄至 `-12.93%`、比值 `1.49`）與 `CB_3Loss_Pause10d`（連輸 3 筆停開 10 日：`+16.59%`、回撤收窄至 `-10.71%`、比值 `1.55`）屬結構性穩健降回撤選項（以 `-2.8% 至 -5.4%` 回報換取低回撤）；單一組合 `Combo_SecCap2_CB3LossPause`（`+28.14%`）因拆開單獨板塊上限虧損，屬過擬合偶然路徑，不予採用。用戶已拍板維持現行 `S2 + VIX>=22` 規則不變（不加斷路器及同板塊上限），保留最高回報彈性。
    - **零風險網頁視覺升級（`radar_template.html` -> `index.html`）**：於美股右側 45 日 `<canvas>` K 線圖新增 `drawOptionWallLine` 繪製近價 `Call牆`（琥珀虛線）與 `Put牆`（藍虛線）及左上標籤，並加入圖例與座標智慧邊界保護（遠價期權牆不會壓扁 K 線），完全不改動任何選股排序或交易門檻。
  - **徹底解決港股日頭重複喚醒 Grok 核查紅燈持倉問題（終止殘留進程 ＋ 實作港美分時段喚醒 ＋ 逐隻股票每日去重鎖，`local_advisor.py`、`tests/test_local_advisor.py`、`tests/test_daily_scanner.py`）**：
    - 排查並終止了自 `12-11` 長開未關閉的兩個舊版 Python 監控進程（其記憶體停留於舊持倉 `COST` 與背景排程最新持倉 `GEV` 互寫 `holdings_alert_state.json`，導致每 30 分鐘重複觸發 Grok Webhook 14 次）。
    - 於 `local_advisor.py` 新增 `_is_ticker_in_active_grok_red_window`（港股紅燈僅於 `09:30–16:15 HKT` 喚醒 Grok、美股紅燈僅於 `21:30–23:45 HKT` 盤前與初段喚醒 Grok，杜絕港股日頭用美股昨收舊價反覆轟炸），並將紅燈去重改為 `red_grok_tickers` 逐隻股票每日去重鎖，且確保 Telegram 已通知過仍能於美股 `21:30` 開窗時補推未問過 Grok 的美股紅燈；同時將 `test_generate_ai_digest_filters_and_ranks_us_momentum_leaders` 與實盤動態持倉解耦。
  - **完成用戶 24 隻美股自選截圖 2 年零未來函數實證評測，新增 7 隻雷達盲區龍頭入 `CUSTOM_US_WATCHLIST` ＋ 修正盤前假低 IV 過濾（`daily_scanner.py`、`radar_signals/us_options.py`、`tests/`）**：
    - 2 年零未來函數 `-7% / +15%` OCO 回測實證用戶自選 24 隻潛力股池合計 **`106` 筆交易、勝率 `57.5%`、PF `1.53`、單筆平均 `+1.28%`**（顯著勝過全市場基準 `46.7%` / PF `1.10`）；其中 `RPRX`（`18` 筆勝率 `89%` / 回撤 `-12%`）、`KNSA`（2 年 `+412%` / `-22%`）表現最為突出。
    - 不改動任何核心買賣規則與 Grok 指令，僅將系統原本掃漏之 **`RPRX`、`KNSA`、`WAT`、`ROIV`、`WM`、`ANET`、`SHOP`** 納入 `CUSTOM_US_WATCHLIST`；同時將 `radar_signals/us_options.py` `_extract_atm_iv_pct` 有效下限由 `0.01`（1%）調高至 `0.05`（5%），徹底攔截 Yahoo 美股盤前 `0.015–0.03` 壞值導致誤顯示 `1W ±0.2%` 問題。
  - **完成新興 6 大賽道 17 隻代表股 2 年實證驗證，並僅將有實業收入龍頭納入固定觀察池（`daily_scanner.py`、`tests/test_daily_scanner.py`）**：
    - 以過去 2 年真實數據＋零未來函數 `-7% / +15%` OCO 回測拆解 6 大未來賽道（太空／量子／機械人／加密／基因編輯／核能）：未盈利高波概念股（`RKLB`、`ASTS`、`IONQ`、`QBTS`、`RGTI`、`BMNR`、`CRSP`、`OKLO`、`UUUU`、`9880.HK`）2 年最大回撤達 `-49% 至 -92%`，納入波段系統勝率 **`0.0%`（100% 被掃止蝕，平均 `-7.05%`）**，依鐵律**拒絕納入**；相對地有實業收入龍頭（`TSLA`、`COIN`、`CRCL`、`ILMN`、`LEU`、`GEV`）回測勝率達 **`57.1%` / PF `2.91`（平均 `+4.82%/筆`）**。
    - 不改任何核心評分、濾網或 Grok 指令，僅將 `GEV`、`ILMN`、`COIN` 加入 `CUSTOM_US_WATCHLIST` 及 `1810.HK`（小米）加入 `CUSTOM_HK_WATCHLIST` 觀察池（現全數處於弱勢未會亂叫買，待日後轉牛即自動捕捉）。
  - **正式落地 Option 1（`S2 + VIX >= 22 上限半注` 大市防洗盤開關 ＋ `GROK_SYSTEM_PROMPT.md` 升級 `v2.9` 納入 VIX22 半注與美股期權天花板／高波幅校準，`daily_scanner.py`、`GROK_SYSTEM_PROMPT.md`、`tests/test_daily_scanner.py`）**：
    - `daily_scanner.py` `_get_benchmark_close_map` 新增容錯讀取 `^VIX` 收市價，`_update_market_regime_cache` 實作 `S2_V4_CapHalfVix22` 規則：當 `SPY >= 20MA` 但 `VIX >= 22.0` 時自動標註 `🟡偏強但高波(...｜VIX X>=22 轉半注0.5%防洗盤)`，網頁頂部美股天氣徽章同步改用琥珀色警示 `weather-warn`，`ai_digest.txt` 第 3 區印出 `🟡 [S2+VIX高波半注指令]` 提示（2 年 502 股零未來函數回測證實總回報 `+21.70%` vs `+19.75%`、PF `1.77` vs `1.68`、最大回撤 `-10.33%` vs `-11.68%`）。
    - `GROK_SYSTEM_PROMPT.md` 升級至 `v2.9`：將第 5.1 節大市開關對齊 `S2 + VIX22` 規則，並在第 4.2 節新增「美股期權唯讀參考校準」——利用 `[期權唯讀參考]` 之近價 `Call牆` 微調首段 OCO 止賺落袋價（避免掛高於大戶阻力牆），以及對 `⚠️高波幅(1W±10%+)` 標的自動上限壓至半注（0.5% 風險）或審慎避險。
  - **同時完成選項 A（`^VIX / ^VIX3M` 期權隱含波動率政權 2 年零未來函數回測）＋ 選項 B（美股期權唯讀情報標籤與每日快照記錄，`backtest/vix_regime_backtest.py`、`radar_signals/us_options.py`、`daily_scanner.py`、`radar_template.html`）**：
    - **選項 A 回測結論（502 隻美股 2 年無前瞻，`backtest/results/us_vix_regime_buckets_20261213.csv` ＆ `us_vix_regime_sizing_20261213.csv`，暫未改動主系統 `S2` 待用戶拍板）**：
      - **分段實證**：順風區 `VIX/VIX3M < 0.90`（`145` 筆）OCO 勝率 `47.59%`、PF **`1.32`**（`+1.08%/筆`）；偏高警戒震盪區 `VIX 20~25`／`Ratio 0.90~1.00` OCO PF 跌至 **`0.67–0.71`**（最易被洗盤）；極端恐慌區 `VIX >= 25` 或 `Ratio >= 1.00` 雖 21 日持有 PF 高達 `4.06–4.63`（反彈急勁），但因負 Gamma 劇烈洗盤，`-7%/+15%` OCO PF 僅 `0.97–1.05`（且與 `SPY < 50MA` 高度重疊）。
      - **組合對比**：在現行 `S2`（`>=20MA` 滿倉 ｜ `20~50MA` 半注 ｜ `<50MA` 停買：`19.75%` 回報、PF `1.68`、最大回撤 `-11.68%`、回報/回撤比 `1.69`）之上疊加 **`S2_V4_CapHalfVix22`（凡 `VIX >= 22.0` 上限壓至半注 `<=0.5x`）**，表現全面提升至 **`+21.70%` 回報、PF `1.77`、最大回撤收窄至 `-10.33%`、回報/回撤比 `2.10`**；而反證組 `S2_V6_ContrarianCheck`（在 `<50MA` 恐慌接飛刀）令回撤惡化至 `-13.21%`、勝率跌至 `52.38%`。待用戶評估 Pros & Cons 後決定是否升級 `S2`。
    - **選項 B 嚴格唯讀上線**：新增 `radar_signals/us_options.py`，僅統計現價 **`±20%` 範圍內**且 **`OI >= 500`** 的近週/近月（`5–35 DTE`）期權鏈，過濾遠價 LEAPS 雜訊並攔截盤後無效 IV；在 `ai_digest.txt` 第 3/5 區與網頁 `radar_template.html` 右側詳情卡（`.options-intel-card`）展示「近價 Call Wall / Put Wall / 1 週預期波幅（ATM IV）」及 `🧱近Call牆`、`⚠️高波幅` 提示，**完全不干預選股排序與一票否決門檻**。
    - **同步啟動每日真實快照庫**：已於美股日線實時掃描寫入 `backtest/results/us_options_snapshots.csv` 首日 `22` 隻標的真實快照（含 `SPY`、美股現倉及領頭羊），供日後累積歷史作回測驗證（`SHAZ` 實測 1W 預期波幅達 `±22.3%` / `IV 158%`，已自動標示高波幅提示）。
  - **新增桌面一按式搬遷與離場快捷腳本＋原生 GUI 選取精靈（`migrate_tool.py`、`export_backup.bat`、`restore_on_new_pc.bat`、`offboard_cleanup.bat`、`MIGRATION_GUIDE.md`）**：
    - `migrate_tool.py` 新增原生 `tkinter` Windows 資料夾與 `.enc` 檔案挑選視窗（`--export --pick-dir` 與 `--import-gui`）、自動補裝私人電腦缺失套件（`ensure_runtime_packages`）及自動於新電腦桌面建立 `Start_Stock_Radar.bat`（`create_desktop_start_launcher`）；同步更新 `offboard_this_pc` 自動清除 OneDrive/標準桌面上的 `Start_Stock_Radar.bat` 及 `Export_Stock_Radar_Backup.bat`。
    - 已於公司機桌面建立 **`Export_Stock_Radar_Backup.bat`**（一按彈窗選存放位置加密打包 `.enc`）與 **`Offboard_Stock_Radar_Cleanup.bat`**（先預覽再強制輸入全大寫 `CONFIRM` 方永久清理）；倉庫內另備 **`restore_on_new_pc.bat`**（私人電腦雙擊即可選專案資料夾與 `.enc` 檔全自動還原並裝好 6 項排程）。
  - **確立「反個別觀點干擾大局」協作鐵律 ＋ 新增「私人電腦零依賴認證加密遷移 ＆ `CONFIRM` 鎖定公司機安全離場清理」工具組（`GEMINI.md`、`migrate_tool.py`、`MIGRATION_GUIDE.md`、`offboard_cleanup.bat`）**：
    - `GEMINI.md` 永久寫入守則：網上發掘之新策略／風向必先經 `backtest/` 零未來函數回測驗證，嚴禁因單一觀點或短期噪音更動核心參數而拉低整體勝率或 PF；重要決策與更新必同步寫入 `PROJECT_STATE.md`。
    - 新增 `migrate_tool.py`（`.gitignore` 同步封鎖 `*.enc` 防誤推）：支援 `--export` / `--import-file`（`PBKDF2-SHA256 + HMAC-SHA256` 零外部套件依賴認證加密打包與還原 `%LOCALAPPDATA%/stock-radar/` 憑證、資產狀態與歷史歸檔並自動註冊 6 項排程）及 `--offboard`（`--dry-run` 預覽＋必須親手輸入 `CONFIRM` 方覆寫刪除私密目錄、移除 6 項 Windows 排程與監控視窗，並印出遠端 Token 吊銷核對表）；配合收埋於倉庫內的 `offboard_cleanup.bat` 與 `MIGRATION_GUIDE.md`，避免桌面放置裸刪按鈕引致誤觸。
  - **落地方案 1：補齊美股「Cloud 9 低波大型避風港龍頭（`PG`、`MA`、`V`、`WMT`、`BRK-B`、`LLY`）」入 `CUSTOM_US_WATCHLIST` 固定必掃池（`daily_scanner.py`）**：
    - 實盤驗算 `2026-10-01` 至 `2026-12-11` 美股輪動數據：確認「Cloud 9」等權平均 **`+18.60%`** 大幅跑贏「Mag 7」**`-12.48%`**（差距 **`+31.08%`**，同期 `SPY -7.92%`）；並以 502 隻標普成份股 2 年零未來函數回測證實低 Beta 避風港濾網（`Beta<=0.75 + ATR<=2.3% + Stage2 + RS63 + VCP + 貼20MA`）於 `SPY 20~50MA` 回踩期勝率達 **`66.7%` / PF `2.01`**、於 `SPY < 50MA` 弱市仍守正期望值（PF `1.16`），惟於 `SPY >= 20MA` 牛市期僅 PF `1.04`（不宜死鎖避險股）。
    - 將 `PG`、`MA`、`V`、`WMT`、`BRK-B`、`LLY` 加入 `CUSTOM_US_WATCHLIST` 必掃名單，消除以往固定名單僅偏重科技股的盲區，同時維持現有 `S2` 大市風控紀律。
  - **正式落地「港美差異化動態 OCO 止賺上調／下調引擎」並直通 Grok 自動改單卡（`local_advisor.py`、`grok_bridge.py`、`GROK_SYSTEM_PROMPT.md` `v2.8`）**：
    - `local_advisor.py` 新增 `evaluate_dynamic_oco_signal` 對照 `trades_ledger.csv` 開倉成本逐輪巡檢：① **港美共通強勢階梯上調**：浮盈 `>=+8%` 企穩 20MA 觸發 `STEP_UP_L1`（止賺上調至 `+24%`、止損推至 `成本+1%` 保本鎖勝）；浮盈 `>=+18%` 企穩 20MA 觸發 `STEP_UP_L2`（止賺再上調至 `+38%`、止損鎖定 `>=+8%`）；② **港美分流轉弱下調**：美股持倉滿 `>=3` 日未達 `+8%` 若跌穿 20MA 或縮量陰線轉弱，觸發 `US_STEP_DOWN_WEAK`（下調止賺至 `max(成本+1.5%, 現價+2.5%)` 趁反彈脫身、止損收緊至 `-4.8%`）；港股則豁免普通技術陰線下調防被洗走，交由 Grok `20:30` 暗雷巡邏在查獲實質不利消息（配股／減持／盈警／行業逆風）時主動提出下調止賺。
    - 支援跨日階梯去重（`oco_grok_stages`），首次觸發新階梯時自動經 `grok_bridge.py` Webhook 通知 Grok 核對富途現有 OCO 掛單與最新新聞，直接輸出 `【👉 需修改富途 OCO 掛單：止賺舊價➔新價 ｜ 止損舊價➔新價】` 行動卡。
  - **落地方案 B「每日 `17:15 HKT` 閒時自動復盤・漏網大牛股四關死因解剖 ＋ Grok `20:30` 閒時查新聞題材與同板塊接力」雙劍合璧閉環（`daily_review.py`、`grok_bridge.py`、`daily_scanner.py`、`radar_template.html`、`local_advisor.py`、`GROK_SYSTEM_PROMPT.md` `v2.7`）**：
    - **漏網大牛股四關死因解剖（T-1 零未來函數，0 Token）**：新增 `daily_review.py` 並註冊 Windows 背景排程 `StockRadar_DailyReview_1715`（逢週一至五 `17:15 HKT` 靜默執行，0 日間 Telegram 騷擾），自動掃描當日港美高流動性大升股（港股 `>=+6%`、美股 `>=+8%`，剔除毫子仙股及 ETF），精準歸類至 `① 初篩池盲區（次新股/T-1冷清）`、`② 技術濾網攔截（偏離20MA延伸/越過首2H +6.5%上限）`、`③ 雷達已捉到但被大市紅燈或 Grok VETO 攔截`、`④ 純突發跳空事件（免自責・勿亂改濾網）`，並滾動統計近 10 日死因自動產出 `【🧪 待 Antigravity 回測賺錢提案】`。
    - **已做決定（`BUY / VETO` 與 `AI vs 私人持倉`）每日正反面歸因 ＋ Grok `20:30` 題材接力回收**：每日即時檢討近 10 日建議正反面效果並輸出 `daily_review.md` 上 GitHub Raw；`GROK_SYSTEM_PROMPT.md` 升級至 `v2.7`，由 Grok 於 `20:30 HKT` 閒時查明非跳空漏網牛股爆升催化劑與同板塊貼 20MA 未升接力龍頭，寫回 Secret Gist `macro_events.md`（`[MISSED_CATALYSTS]`），自動整合至網頁 `⚙️ 更多 ➔ 🧠 每日復盤與漏網牛股檢討` 面板及翌晨 `05:30` 早報。
  - **完成近 2 年零未來函數「富途 OCO 動態上調／下調止賺機制」港美雙市場實證回測（`backtest/dynamic_tp_backtest.py` -> `backtest/results/dynamic_tp_oco_20261211.csv`）**：
    - **美股 (`105` 筆 S2 貼 20MA 領頭羊，45 日窗口)**：**`E4` 雙向動態 OCO（浮盈 `>=+8%` 企穩 10MA 上調 TP `+12%➔+24%` 並推保本 `+1%`，`>=+18%` 再推 `+38%`；持倉滿 3 日跌穿 20MA 或縮量陰線即下調 TP 至 `+1.5%~+2.5%` 趁反彈脫身並收緊止損）** 全面勝出——勝率由固定 `+12%` OCO 的 `34.29%` 躍升至 **`47.62%`**，PF 由 `0.85` 翻正至 **`1.03`**（組合由 `-7.47%` 翻正至 **`+0.74%`**），最大單筆完整吃到 **`+37.95%`** 大牛升浪，回撤收窄至最低 **`-10.18%`**，平均持倉由 `14.6` 日縮短至 `9.3` 日。
    - **港股 (`41` 筆，已扣 `0.35%` 雙邊印花稅)**：發現港股多洗盤假破中軌，若因普通單日陰線過早技術性下調止賺（`E4`）反而被洗走（PF 降至 `0.76`）；港股採用 **`E2/E3` 寬目標／順勢階梯上調（`+20%` 或 `+12%➔+24%➔+38%`）** PF 達 **`1.05–1.22`**（最高單筆由固定 OCO 封頂 `+12.69%` 解放至 **`+37.65%`**），故港股**僅宜在 Grok 查獲實質基本面利空（配股／減持／盈警／行業逆風）時才主動下調止賺**。
  - **實戰驗收 Secret Gist 收市零人手同步閉環，並補齊「本機自動拉取 Gist 後直推 GitHub 刷新雲端網頁／摘要」最後一哩路（`grok_bridge.py`、`tests/test_daily_scanner.py`）**：
    - 確認今日 `16:35 HKT` 港股收市後，本機排程已從私人 Secret Gist `futu_sync.txt` 全自動同步新持倉 `00293.HK`（國泰航空，`14.45` / 止蝕 `13.48`，`PERSONAL`）與 `06862.HK`（海底撈，`9.92` / 止蝕 `9.82`，`PERSONAL`）及最新現金比率 `32.6%` 至 `daily_scanner.py`、`trades_ledger.csv`（`T004`、`T005`）與 `portfolio_state.json`。
    - 升級 `poll_remote_futu_sync_url` 與 `poll_telegram_for_futu_sync`：當本機從 Secret Gist 套用新持倉或成交後，即自動執行 `sync_repo_to_github_api` 並觸發雲端 `update_radar.yml (mode=daily)`，確保毋須開啟 Antigravity 或雙擊桌面 `.bat`，雲端網頁與 `ai_digest.txt` 第 5 區亦會自動更新；同時將 `test_holdings_synced_to_latest_portfolio` 改為動態格式斷言，避免自動增減持倉後卡住單元測試。
  - **加固「逆 Grok 一票否決（`VETO`）自主買入 ➔ 100% 自動歸入 `👤 私人自主決定 (PERSONAL)`」雙軌分帳防線（`grok_bridge.py`、`local_advisor.py`）**：
    - 實盤確認 `11:20 HKT` Grok 對 `6862.HK`（海底撈）之 `VETO` 評語已透過 Secret Gist `grok_decisions.jsonl` 自動歸檔入本機 `grok_decisions_history.jsonl`。
    - 調整 `run_scheduled_tick`、`--poll-remote` 及 `local_advisor.py --watch` 執行次序為**先拉取 `poll_remote_grok_decisions()` 決策歸檔、後拉取 `futu_sync.txt` 新成交**；並將 `infer_trade_decision_source` 內的 Grok `VETO` 守門員判定優先級提至雷達候選榜（`ai_digest.txt` / `live_signals.txt`）與策略代號（如 `HK_4GATE`）之前——確保凡逆 Grok 否決自主買入之股票（如 `6862.HK`），收市同步時 100% 歸入 `PERSONAL` 私人帳，同時保留 `grok_decisions_history.jsonl` 5 日後自動審計 Grok 否決是否過度保守錯殺。
  - **打通港股日頭（`10:00–15:30 HKT`）新上榜波段潛力股自動直推 Grok Bot 最後閉環（`grok_bridge.py`、`local_advisor.py`）**：
    - `grok_bridge.py` 新增 `poll_and_push_hk_daytime_picks` 並接入每 30 分鐘背景巡檢（`StockRadar_Watch_30m`）與 `local_advisor.py --watch`：逢港股交易日 `10:00–15:30 HKT`（避開 `09:30` 開盤半小時洗盤），自動比對雲端每小時重掃的 `ai_digest.txt` 第 4 區——一旦出現當日未推過的新上榜港股波段股（`>=8.0` 分或 `🔥港股放量起爆初段`，每日上限 2 隻、跨視窗原子狀態鎖 `hk_daytime_grok_state.json` 去重），即刻自動透過 Webhook 喚醒 Grok 查港交所配股新聞、核對每手股數與富途現金出波段建議，毋須再等翌晨 `05:30` 早報。
  - **補齊港股新經濟大成交起爆股盲區（以 MiniMax `0100.HK` 復盤＋2 年港股扣稅回測實證落地 `🔥 港股放量起爆初段` 雙軌通道與 `MACD` 上穿零軸修補，`daily_scanner.py`、`analyzer.py`、`local_advisor.py`、`GROK_SYSTEM_PROMPT.md` `v2.6`）**：
    - **打開港股初篩大門**：`daily_scanner.py` `screen_candidates_tv("HK")` 新增「港股大成交動能領頭羊」查詢（市值 `>=100億 HKD` ＋ 當日成交額 `>=1.5億 HKD` ＋ 近週升幅 `>=+4%`，不設 `RSI<=68` 死限），徹底突破舊版只排市值 Top 25 傳統銀行/公用巨無霸的盲點，令 `0100.HK`（MiniMax）等大成交焦點股 100% 進入掃描池。
    - **修補 `analyzer.py` MACD 上穿零軸漏洞 ＋ 2 年回測驗證 `🔥 港股放量起爆初段`**：補回 `DIF > 0 >= DEA 且 DIF > DEA` 給 `2.5` 分（`DIF上穿零軸轉強`）；並依據 87 隻港股 2 年零未來函數回測（已扣 `0.35%` 雙邊印花稅：距 20 日線 `0%~+12%` 放量起爆組 21 日勝率 **`54.1%`**、淨賺 **`+0.87%/筆`**、**PF `1.22`**，優於純四關 `>=8.0` 的 PF `0.99`；而偏離 `>+20%` 且 `RSI>80` 尾段高追組勝率僅 **`29.9%`**、重蝕 `-4.82%`、PF `0.44`），將 `hk_early_breakout` 直接納入網頁港股榜頂與 `ai_digest.txt` 第 4 區，而將已連升過熱焦點股（如偏離 `+51%` 的今日 `0100.HK`）置於港股榜觀察區並標示 `⏳ 連升過熱勿追` 防接火棒。
  - **優化持倉紅黃綠燈 Telegram 行動指引（選項 2：保留黃燈推播但明確標示「純知會・已有富途 OCO 免操作（未觸發 Grok）」vs「🔴 紅燈已自動轉交 Grok 審核」）並加入長開監控黑框持倉熱重載**：
    - `local_advisor.py` 紅黃綠燈快訊頂部新增 `📣 行動指引` 橫幅，每項 `🟡 黃燈` 統一改寫為 `【純知會・已有富途 OCO 免操作】...（未觸發 Grok）` 並徹底清除舊版「必選夜盤」字眼；唯獨 `🔴 紅燈警戒` 明確寫明 `🚨 【已自動通知 Grok 查新聞定去留，請睇 Grok 建議】`，一眼分清「純知會免郁」與「等 Grok 出行動卡」。
    - `local_advisor.py --watch` 與 `us_open_hunter.py --loop` 加入每輪 `importlib.reload(ds)` 硬碟持倉熱重載，且 `start_radar.bat` 啟動前自動關閉舊有重複監控視窗，徹底杜絕隔夜未關舊視窗繼續推播已平倉舊股（如 `VRSK`）。
  - **全面落地「Grok 閒時預製提速 ＋ 未來 7 日宏觀大事件雷達 ＋ 現倉 X 暗雷巡邏 ＋ 富途十檔盤口微調 ＋ 本機美股首 2H 1 秒真價二次核實」五大協同升級（`us_open_hunter.py`、`grok_bridge.py`、`local_advisor.py`、`daily_scanner.py`、`radar_template.html`、`GROK_SYSTEM_PROMPT.md` `v2.5`）**：
    - **攔截 TradingView 15 分鐘延遲昨收假訊號**：`us_open_hunter.py` 新增 `verify_live_intraday_quote_yf`，於推播前以 `yfinance` 5 分鐘正規盤即時 K 線二次核實真現價與真實當日 `VWAP`（耗時 `<1` 秒），徹底攔截 `09:45:00 ET` 臨界秒 NYSE 延遲昨收假升股（如 `IAG`、`NOV`），幫 Grok 省去逾半無謂查證時間。
    - **`20:30 HKT` 閒時靜默預製 `today_prep.md` ＋ 現倉 X 暗雷巡邏**：Grok 於每日開市前閒時靜默預查富途現金／最低回報股、`ai_digest.txt` 潛力股 30 日配股財報地雷及 7 隻持倉在 X／權威媒體的突發基本面暗雷（無事 100% 靜音，有權威證實黑天鵝即時報警）；令 `22:45` 實戰出卡只需直讀快取並看一眼富途 OpenD 十檔買賣盤牆微調 Limit 價，出卡速度壓縮至 ~20–30 秒。
    - **Secret Gist 擴展為三檔情報倉（新增 `macro_events.md`）**：每 30 分鐘自動同步 Grok 閒時整理的未來 7 日聯儲局議息／CPI／非農／重磅財報與政策日曆至本機 `macro_events.json`，聯動網頁頂部 `⚡ 今晚高波動預警` 徽章、`📅 未來7日市場大事件` 面板及 `05:30` 晨間早報。
  - **升級網頁「📊 實戰成績」為「🤖 AI 建議 vs 👤 私人決定 雙軌分帳與並排 PK 比較（方案 A）」（`trade_ledger.py`、`radar_template.html`、`grok_bridge.py`、`GROK_SYSTEM_PROMPT.md` `v2.4`）**：
    - `trades_ledger.csv` 與 `trade_ledger.py` 新增 `source`（`AI` / `PERSONAL`）分類欄位與 `trade_ledger.py tag --id T00X --source PERSONAL|AI` 快速改標指令；目前 `0165.HK`、`GMAB` 歸入 `🤖 AI 建議實戰`，自主買入之 `SHAZ` 歸入 `👤 私人自主決定`。
    - 網頁「📊 實戰成績」預設首屏**純淨只顯示 `🤖 AI 建議實戰` 股票與勝率**（不被私人自主買賣溝淡），頂部提供 `[🤖 AI 建議實戰]`、`[👤 私人自主決定]`、`[⚖️ AI vs 私人 PK 比較]` 三分頁一鍵切換，直接並排比較兩邊出手筆數、組合回報貢獻%、單筆均回報%與勝率%。
    - `grok_bridge.py` 新增 `infer_trade_decision_source` 全自動分流：收市同步新開倉時，自動交叉核對 Grok 標註、`grok_decisions_history.jsonl`、`ai_digest.txt` 第 1–4 區與 `live_signals.txt` 候選榜——凡跟隨雷達／Grok 推薦自動入 `AI` 帳，凡未上榜心水股或逆 AI 否決自買股自動入 `PERSONAL` 帳。
  - **落地「方案 1：私人 Secret Gist 雙檔同步（`futu_sync.txt` + 輕量滾動 `grok_decisions.jsonl`）➔ 本機永久歸檔 ＋ Grok 勝率與一票否決避雷率自動審計面板」，並同步新持倉 `SHAZ` 及升級 `GROK_SYSTEM_PROMPT.md`（`v2.3`）**：
    - `grok_bridge.py` 新增 `--setup-gist` 一鍵精靈（只需貼入僅勾選 `gist` 權限的 Token，自動透過 GitHub REST API 建立私人雙檔 Secret Gist、寫入本機 `secrets.json` 並印出 Grok 綁定指令）；每 30 分鐘背景巡檢（`StockRadar_Watch_30m`）透過 `GET /gists/<GIST_ID>` 免 CDN 快取即時拉取 `futu_sync.txt` 與 `grok_decisions.jsonl`，去重永久歸檔入本機 `%LOCALAPPDATA%/stock-radar/grok_decisions_history.jsonl`（雲端僅留最新 `<=20` 行防爆 Token）。
    - `radar_excellence.py` 新增 `evaluate_grok_decision_scorecard`（5 個交易日零未來函數驗證），自動計算 Grok `✅ 建議買入／換馬` 真實勝率、平均回報與 PF，以及 `❌ 一票否決` 嘅「真避雷率 vs 疑似過度保守錯殺牛股清單（`>= +5%`）」，同步嵌入網頁 `🔭 系統 QA ＆ 開源雷達` 面板、`excellence_report.md` 及每週六 `09:05` Telegram 週報。
    - 同步今早 `05:18 HKT` 富途成交：新增美股持倉 `SHAZ`（SharonAI Holdings，買入價 `$25.04`、止蝕 `$22.00`）至 `daily_scanner.py`（`MY_HOLDINGS_US` 共 4 隻）、`trades_ledger.csv`（`T003`）與本機 `portfolio_state.json`（`Cash_Ratio_Pct: 48.9%`）。
  - **優化美股開市首 2H 獵手（`us_open_hunter.py`）為「`🏆 Tier A (10%倉)` 強制置頂分組排版 ＋ 富途 OCO 參數對齊」，並修正 `grok_bridge.py` 先上傳 `live_signals.txt` 再觸發 Webhook 時序與黑盒投遞日誌**：
    - `us_open_hunter.py` 排序與 Telegram 卡片改為強制置頂 `🏆 【Tier A 主力推介（10%倉｜強量比 2.5x–5.5x）】`，再列 `🥈 【Tier B 半注推介（5%倉｜溫和放量 2.0x–2.49x）】`（並標明 `Tier C 弱量/追高已剔除`），徹底消除 `Tier B -> A -> B` 梅花間竹混排，同時將止蝕止賺文字統一對齊富途 OCO 二選一單（免除夜盤矛盾字眼）。
    - `grok_bridge.py` `write_and_sync_live_signals` 修正為**先上傳 `live_signals.txt` 至 GitHub API，成功後才 POST Grok Webhook**（補齊 `prompt` 欄位並於倉庫外 `%LOCALAPPDATA%/stock-radar/webhook_delivery.log` 寫入無密碼 HTTP 狀態＋`runUuid` 日誌），避免 Grok Webhook Routine 被喚醒瞬間讀到舊版 `live_signals.txt` 快取。
  - **落地 `v2.2` 四大實戰體驗升級（富途 App 原生 OCO 適配 ＋ 2 年回測驗證 `S2` 雙均線三級市況注碼與隱藏美股四關誤導分 ＋ 黑白分明「你需親手執行」落單卡）並同步移除已平倉 `VRSK`**：
    - **完成 2 年零未來函數「美股偏弱市況 × 四關評分」實證回測（`backtest/us_weak_regime_backtest.py` -> `backtest/results/us_weak_regime_buckets_20261210.csv` & `us_weak_regime_sizing_20261210.csv`）**：
      - 拆解 `SPY` 三級位置發現：`SPY < 20MA` 但**守穩 `50MA`（`20~50MA` 震盪回踩區，且無單日 `>=2%` 急瀉）**反而是買入貼 20 日線強勢股的黃金甜區（21 日勝率 **`70.00%`**、**PF `3.69`**、平均 **`+5.68%`**；OCO PF **`1.66`**，`+2.09%`），一旦一刀切罷買會白白錯失高勝率低吸機會；惟當 **`SPY < 50MA`（深度偏弱）** 或單日急挫 `<= -2.0%` 時，OCO PF 跌至 **`0.57`**（平均 `-1.63%`），確實應暫停日線新開倉保留現金。對比 4 套倉位方案（`S1`~`S4`），**`S2`（`>=20MA` 標準倉 1% ｜ `20~50MA` 半注 0.5% ｜ `<50MA` 停手留現金）** 以 **`+19.75%`** 總回報配 **`-11.68%`** 最低最大回撤（回報/回撤比 **`1.69`**，遠勝無腦全買 `S4` 的 `-16.95%` 回撤）勝出。
      - 同步證實美股四關低分（如 `FIGS` `2.5/10`）在大市偏弱時**絕非劣勢**：貼 20 日線領頭羊中，四關 `< 5.0` 分組的 21 日 PF 達 **`1.99`**（平均 `+3.06%`、OCO PF `1.09`），顯著跑贏四關 `>= 5.0` 分組（21 日 PF `1.28`、OCO PF `0.71`）。因此 `daily_scanner.py` 於 `ai_digest.txt` 第 3 區美股領頭羊正式隱藏四關總分，徹底杜絕 Grok 誤用四關低分否決優質回踩美股。
    - **`GROK_SYSTEM_PROMPT.md` 與 `grok_bridge.py` 升級至 `v2.2`**：
      - **識破富途 App 原生 OCO 限制**：列明富途 OCO 二選一條件單在唯讀 OpenD API 不會顯示 OCO 標籤、預設「觸發價 == 限價」且不支援美股夜盤；凡同一持倉已有同股數止賺＋止蝕雙單，一律視為「✅ 已妥善設定富途 OCO 保護，無須改單」，嚴禁再嘮叨要求下調 `0.5%` 限價或止賺補勾夜盤。
      - **黑白分明行動卡（`【今日你需親手執行的富途操作】`）**：已掛妥不變的現倉單與 `❌ 建議唔買` 的候選股嚴禁出卡覆述；有動作必標明 `【👉 需新落單買入】`、`【👉 需平倉／換馬沽出】` 或 `【👉 需修改掛單：舊價 X ➔ 新價 Y】`；無動作只寫一句 `🙌 今日無須在富途執行任何買賣或改單操作。`
    - **更新實盤持倉名單**：確認 `VRSK` 已平倉，`MY_HOLDINGS_US` 更新為 `["COST", "LLY", "GMAB"]`。
  - **補齊「只睇 Grok 免開 Telegram」最後閉環（選項 A：`🔴 紅燈警戒` 自動直推 Grok 查新聞定去留）**：`local_advisor.py` 每 30 分鐘持倉巡檢一旦偵測到任何持倉新轉為 `🔴 紅燈警戒`（破防守位／距止蝕 `<=2%`／破中軌轉弱），即自動觸發 `grok_bridge.py` 專屬「現倉紅燈緊急去留審核」Webhook（同日去重，普通 `🟡 黃燈` 不喚醒 Grok 以省 Token），由 Grok 即時核對富途止蝕單並查新聞判斷「即放 vs 守止蝕」。
  - **落地美股 SEC Form 4 高層真金增持即時徽章（`radar_signals/sec_form4.py`）、重構網頁與摘要「值得投資價值由高至低」統一排序（`daily_scanner.py`、`radar_template.html`），並同步升級 `GROK_SYSTEM_PROMPT.md`（v2.1）**：
    - 網頁左欄清單（`🇺🇸 美股潛力` 與 `🇭🇰 港股潛力`）徹底改按**實戰投資價值由高至低**排列：美股由頂至底依序為 `① 🟢 貼20日線(-1.5%~+5%)安全即食股` ➔ `② ⏳ 強勢延伸(>+5% 等回調)` ➔ `③ ⚪ 20日線下觀察` ➔ `④ ⚠️ 14日內財報雷區` ➔ `⑤ ⚠️ BOLL寬<3%疑似收購橫線鎖死(如 BRZE 沉底)`；同層內綜合 `RS63 + VCP(+5) + SEC Form 4 高層公開市場真金增持(+12, 🕵️ 高層增持)` 由高至低排序。
    - `GROK_SYSTEM_PROMPT.md` 升級至 `v2.1`：第 6.1 條明確區分「❌ 必否決：港美公司增發新股抽水（Secondary/ATM Offering）及港股大股東配售」與「⚪ 不否決：美股高層個人例行 Form 4 / 10b5-1 賣股」，並將 `🕵️ 高層增持` 列為同級即食股優先加分項。
  - **完成 2 年零未來函數美國 SEC EDGAR Form 4 內部高層買賣 × 美股 `Stage 2 + RS63 + VCP` 實證回測（`backtest/sec_form4_insider_backtest.py` -> `backtest/results/us_sec_form4_vcp_20261210.csv`）**：
    - 解析 `502` 隻美股 × `23` 個訊號日共 **`2,488` 份官方 SEC Form 4 XML**（嚴格以公開申報日 `filingDate <= 訊號日` 計，僅統計主動公開市場買入 `Code P` 與賣出 `Code S`）：
    - **核心發現 1（高層真金增持 `Code P >= $25k` 屬極強正面共振，惟樣本稀少佔 `2.6%`）**：1M 勝率 **`60.00%`**、**PF `3.40`**、單筆平均 **`+4.86%`**；3M 勝率 **`66.67%`**、**PF `4.96`**、單筆平均 **`+13.48%`**（遠超無交易中性組的 1M PF `1.23` / `+0.89%` 及 3M PF `1.35` / `+2.04%`），適合作為候選股正面加分徽章（而不宜將低 RS 股越級排過 Top 1–3 超級動能王）。
    - **核心發現 2（顛覆直覺避坑：美股強勢股切勿因高層例行 Form 4 賣股 `Code S` 而一票否決）**：一刀切剔除高層賣股會錯殺 10b5-1 常規賣股的美股大牛股，令 `Top 5` 1M 累積回報由基準 **`+307.91%`（PF `2.92`）** 暴跌至 **`+54.58%`（PF `1.57`）**，3M 更由 **`+202.03%`** 變為倒蝕 **`-9.24%`**；即使僅剔除 `>= $10M` 大額淨拋售亦令 `Top 5` 1M 回報降至 `+137.14%`（僅在分散 `Top 15` 組合將 1M 最大回撤由 `-20.14%` 收窄至 `-15.61%`）。故美股排雷應嚴格區分「公司增發抽水（Secondary Offering）」與「高層個人例行 Form 4 減持」。
  - **新增 `radar_excellence.py`「精益求精：AI 跨工具協調 QA ＋ 動態保安衛生 ＋ GitHub 開源投資新角度獵手」並整合入網頁右上角 `⚙️ 更多`（方案 2）**：
    - **支柱一（AI 協調 QA）**：自動核對本機 `daily_scanner.py`、`ai_digest.txt`、雲端 GitHub Raw、本機 `portfolio_state.json` 及 `trades_ledger.csv` 持倉與時效一致性；自動驗證 `GROK_SYSTEM_PROMPT.md` 與 Python 輸出標籤（`🎯即食優先`、`一票否決`、`最低回報`、`FUTU_SYNC`、停用港股短炒 TG）契約對齊；並檢查雲端 GitHub Actions 最新執行結果與本機 5 項排程／憑證健康度。
    - **支柱二（動態保安衛生）**：結合 `security_audit.py --strict` 零容忍靜態掃描、雲端公開 Raw 私隱抽檢、以及 `GITHUB_PAT` API 剩餘額度與 60 日輪換提醒（僅存 SHA-256 指紋，絕不存明文）。
    - **支柱三（開源投資新角度獵手，0 AI Token）**：經 GitHub Search REST API 自動挖掘「① 內部人與機構聰明錢（SEC Form 4 / 13F）、② 期權異動與財報催化（Options Flow / PEAD）、③ 大市波動率政權濾網與板塊輪動、④ 動態移動止賺與無未來函數回測」4 大互補維度高質專案（自動過濾幣圈賭博 Bot／死庫／電郵路徑），生成 `excellence_report.md`、`excellence_status.json` 及網頁 `🔭 系統 QA ＆ 開源雷達` 面板。
    - **自動化紀律**：平日「無事靜音、僅 FAIL 嚴重斷鏈時報警」；每週六 `09:05 HKT`（`StockRadar_Excellence_Sat0905` 及雲端 `update_radar.yml` 週六班次）自動刷新開源雷達並推送精簡 Telegram 週報。
  - **建立 `GROK_SYSTEM_PROMPT.md`（v2.0）權威指令檔並寫入 `GEMINI.md` 永久連動提醒規則**：將 Grok Bot 完整新版 System Prompt 納入版本追蹤，規定日後凡調整選股邏輯、摘要格式或風控換馬規則，Antigravity 必須同步更新 `GROK_SYSTEM_PROMPT.md` 並主動提醒用戶貼回 Grok。
  - **關閉雲端港股盤中短炒 Telegram 推播（`.github/workflows/hk_intraday.yml`）並升級 Grok 4 步決策與換馬指令（`grok_bridge.py`）**：
    - 雲端 `hk_intraday.yml` 硬設 `TELEGRAM_ENABLED: "false"`，徹底停止推送已證實負期望值之港股盤中即日短炒訊號（僅保留靜默收集快照 CSV）。
    - `grok_bridge.py` 新增 `build_grok_decision_prompt`，強制 Grok 於出建議前依序執行：① 讀取富途 OpenD 審視現有持倉回報率、止蝕掛單（防錯掛觸價市價）及真實可用現金；② 新聞公告（配股／供股／減持／財報／收購鎖價）與富途買賣盤口排雷，踩雷即直接判 `❌ 建議唔買（一票否決）` 並禁止輸出買入落單卡；③ 可用現金不足時，自動從現倉（撇除核心 ETF）找出目前**最低回報（或破位轉弱）**個股評估「🔄 先賣最低回報股、再換馬買入更優新股」；④ 採用三段式清晰結論排版。
  - **桌面 `start_stock_radar.bat`（連動 `start_radar.bat`）升級為「一鍵體檢 ➔ 同步富途 ➔ 自動推上 GitHub ➔ 雙黑框實時監控（方案 2）」**：
    - 雙擊桌面 `.bat` 即依序執行 `security_audit.py --strict`（0 Findings 零容忍防線）＋全套 `unittest`、拉取最新 `FUTU_SYNC`、透過 `grok_bridge.py --sync-repo --dispatch-if-changed` 自動將變更推上 GitHub（僅有檔案改動先觸發雲端 `Update Stock Radar`，無改動 1 秒跳過），最後開啟兩個可見監控黑框。
    - `us_open_hunter.py` 新增跨視窗本機原子檔案去重鎖（`%LOCALAPPDATA%/stock-radar/us_hunter_alert_state.json`），確保桌面可見黑框與 Windows 背景排程就算同時運行亦絕不重複發送相同 Telegram 訊號。
  - **優化 `ai_digest.txt` 與 `local_advisor.py` 美股選股位階優先序（完成 Backlog #1）**：
    - `daily_scanner.py` 生成第 3 區美股日線動能榜時，優先將「貼近 20 日線（`-2% ~ +5%`）＋無 14 日財報雷區＋非疑似併購鎖價（`BOLL 寬 >= 3%`）」之 `Trend+RS63+VCP` 領頭羊排最前並標註 `🎯即食優先`；第 1 區週線遠價單明確標註為長線觀察池，杜絕 Grok 將偏離中軌 `>10%` 遠價單當作今日主力即食建議；當大市偏弱且無貼近 20 日線安全標的時，自動寫入「現金留力，今日不勉強開倉」指令。
    - `local_advisor.py` 財報避險門檻統一對齊 `14` 日，並優先填滿貼近 20 日線標的；`start_radar.bat` 與 `grok_bridge.py` 移除硬編碼帳戶金額，全面改從 `%LOCALAPPDATA%/stock-radar/portfolio_state.json` 自動載入。
  - **落地本機 Windows 背景工作排程與 `grok_bridge.py` 全專案原子化 GitHub 同步**：
    - 新增 `--setup-github`、`--sync-repo` 及 `--dispatch-workflow`，支援免安裝 `git` CLI 透過 GitHub Git Data REST API 單次 Commit 同步全專案最新程式碼與模板（自動撇除 `local_brief.txt`、`scan_cache.json` 與 `backtest/data_cache`）並遠端觸發 `Update Stock Radar` workflow。
    - 新增 `--install-schedule` / `--scheduled-tick` 及 `us_open_hunter.py --until-cutoff`，已於本機 Windows 工作排程器註冊 4 項無黑框背景排程（`StockRadar_Morning_0530`、`StockRadar_Premarket_2200`、`StockRadar_USOpen_2245`、`StockRadar_Watch_30m`），嚴守 `00:00–05:29 HKT` 睡眠靜音。
  - **建立 Antigravity 專案規則檔 `GEMINI.md`**：支援將資料夾正式綁定為 Project（Active Workspace），永久保留協作鐵律、作息時間與策略架構。
  - **完成 3.5 年（857 個交易日）美股隔夜表現 ➔ 港股次日開市跳空 vs 盤中延續回測 (`backtest/results/us_to_hk_lead_lag_20261210.csv`)**：
    - 證實美股科技／晶片／生科大升對港股同業的影響 90%+ 於 `09:30` 開市跳空反映，`09:30` 開市後追入（`Open ➔ Close`）勝率僅 `37.5%–44.3%`（平均 `-0.13%` 至 `-0.35%`）；
    - 唯一具開市後盤中順勢延續力（`Open ➔ Close`）的板塊為 **石油能源（勝率 `60.4%`, `+0.32%`）** 與 **黃金有色金屬（勝率 `55.3%`, `+0.11%`）**（電動車輕微正面 `54.0%`）。已將此規律寫入 `05:30 HKT` 晨間早報。
  - **貼合作息排程（`00:00–05:29` 睡眠靜音 ＋ `05:30` 晨間早報）與手機隔行排版**（`us_open_hunter.py`、`local_advisor.py`）：
    - 美股晚間訊號於 `23:45 HKT` 截龍，每隻股票之間加入空行與分隔線並精簡公司名，每日上限擴至 `3` 隻（早報候選池擴至最多 `4` 隻）供 Grok 排雷與汰弱留強；`05:30 HKT` 自動發送晨間總結。
  - **新增 `grok_bridge.py` 零人手搬字自動化橋樑**：支援 `GROK_WEBHOOK_URL` 直推 Grok Bot Webhook Routine、免安裝 Git 經 GitHub REST API 自動上傳 `live_signals.txt` / `ai_digest.txt` / `index.html`，以及從 Telegram Bot 自動接收並套用 `[FUTU_SYNC_FOR_ANTIGRAVITY]` 更新持倉與 `trades_ledger.csv`。
  - **美股開市首 2H 獵手 (`us_open_hunter.py`) 升級為「時段折算量比 ＋ 方案 2A 盤前/盤中板塊資金流向核實」**（經 501 隻美股 60 日 15m 回測驗證 `backtest/results/us_sector_2a_vs_2b_20261209.csv`）：
    - 修正量比為 TradingView 原生同時間點量比 (`relative_volume_intraday|5`)，並加設開市首 15 分鐘洗盤保護（`09:45–11:30 ET`）及 `$15M` 成交額門檻。
    - 60 日 15m 拆解發現追高 `>6.5%` 或天量 `>5.5x` 或 `VWAP 乖離 >1.8%` 期望值皆為負，鎖定初段甜點區（升 `2%–6.5%`、`VWAP <=1.8%`、量比 `2.0–5.5x`）。
    - **方案 2A vs 2B 實證對比（每日上限 2 隻，同期 SPY `-6.34%`）：** 方案 2A（強板塊共振優先＋獨立強股補位）`88` 筆、勝率 `54.5%`、PF `1.14`、總回報 **`+1.87%`**（回撤 `-3.56%`）；方案 2B（硬過濾只買強板塊共振股）`65` 筆、勝率 **`56.9%`**、PF **`1.16`**、總回報 `+1.31%`（回撤 `-3.34%`）。預設採用總回報較高之 **2A**，並於 `09:00–09:29 ET`（冬令 `22:00 HKT`）自動推送「美股盤前板塊資金流向雷達」Telegram 簡報。
  - **網站介面全面重構為「方案 B：左清單・右固定詳情＋內建 45 日 K 線工作台」**（`radar_template.html`、`daily_scanner.py`、`analyzer.py`）：
    - 頂部徹底分開 `🇺🇸 美股潛力`（預設首屏，`Stage 2 + RS63 + VCP`）與 `🇭🇰 港股潛力`（四關轉勢不封頂），取消港美混排；將 `📊 實戰成績` 移至獨立主分頁；移除已證實負期望的網頁版「港股盤中 AI 雷達」文字框；7 粒雜亂功能掣統一收納進右上角 `⚙️ 更多`。
    - `analyzer.py` 新增 `extract_recent_chart_bars(df, 45)` 寫入近 45 根 K 線與 BOLL(20) 軌道，右側固定面板內建零外部依賴 HTML5 `<canvas>` 互動 K 線圖（同步標示止蝕紅虛線／目標綠虛線）、紅藍綠「止蝕—現價—目標」視覺進度尺及即時連動 R:R 試算器；手機螢幕（`<= 860px`）點選清單自動彈出全屏詳情頁附 `← 返回股票清單` 頂欄。
    - 前端自動識別並警示 `BOLL 寬度 < 3.0%` 之疑似收購鎖價橫線股（如 `BRZE`）。
- **執行環境習慣（方案 B 混合架構，2026-12-09 確認）:** 本機 Antigravity＋Python 負責「快速開發、離線單元測試、互動回測視覺化與策略調參」；GitHub Actions（`workflow_dispatch` 或 `cron` 排程）負責「24/7 自動盤前／盤中掃描、生成 `ai_digest.txt` / `index.html` 供手機與 Grok 存取、Telegram 推播及版本備份」。
- **協作決策準則:** 每次提出策略、濾網、評分尺或流程改動建議時，必須同時列出「好處（對勝率、風控、回撤或 Token 節省的幫助）」與「壞處／代價（例如可能漏掉部分潛力股、減少交易樣本或額外限制）」，由用戶權衡取捨後才執行。

## 核心設計原則
- **前後端分層:**
  - 網頁前端保持無術語白話，僅顯示總分、策略分類、`🏆 跑贏大市` 中文徽章、量比懸停防騙線提示及「情況 A / B / C」倉位分配指南，方便無投資經驗朋友使用。
  - 完整 Trend / RS / VCP 標籤寫入 `ai_digest.txt` 與「📋 複製今日 AI 分析數據」按鈕供 Grok Bot 深度分析。
- **港股日線評分尺 (`HK_MidTrend_RS20`):**
  - 保留四關（BOLL／MACD／KDJ／RSI）基礎分；不因未達中期趨勢而封頂 `6.5` 分（保留反彈控制注碼提醒），若符合 `Close > SMA50` + `RS_20d > 0` 則加 `+0.5` 分（滿分 `10.0` 分封頂）。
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
- **近 60 日真實 15 分鐘盤中 K 線驗證（2026-12-09 `hk_intraday_yf_15m_20261209_1526.csv`，240 / 245 隻港股，已計 0.35% 雙邊費用，`SL=-7% / TP=+10.35%`）：**
  - **窗口對比（Tier A+B `RVOL>=2.5, VWAP<=3.5%`, `SL/TP/15:45`）：** 方案 A（僅早市 `09:30–11:30`）`115` 筆、勝率 `33.9%`、每筆平均 `-0.44%`、組合 `-3.61%`；方案 B（早市＋`13:00–13:45`）`126` 筆、勝率 `34.1%`、每筆平均 `-0.41%`、組合 `-3.75%`；方案 C（至 `15:15`）`144` 筆、勝率 `34.0%`、每筆平均 `-0.37%`、組合 `-3.87%`。
  - **純 Tier A 與破 VWAP 測試：** 方案 B 下純 Tier A（`89` 筆）勝率 `34.8%`、每筆平均 `-0.44%`、組合 `-3.96%`（僅 `2` 筆觸及 `+10.35%`、`1` 筆止蝕、`86` 筆於 `15:45` 平倉）；若加上「破 VWAP 即走」，勝率降至 `25.4%`–`25.8%`，組合虧損擴大至 `-3.86%`–`-3.90%`。
  - **選項 2 參數微調與轉波段過夜全面驗證（`hk_intraday_yf_tune_15m_20261209_1725.csv`，2026-09-22 至 2026-12-09 共 55 個交易日、144 組測試）：**
    - **0 / 144 組錄得正回報（最高 Profit Factor 僅 `0.66`）**。
    - 下調即日止盈至 `+3%`–`+4%`（`SL 5%–7%`）僅把單筆平均虧損由 `-0.41%` 微幅縮至 **`-0.38%` 至 `-0.40%`**（PF `0.63–0.64`，組合 `-3.42%` 至 `-3.54%`），即未計 `0.35%` 雙邊成本前亦僅接近打和。
    - **強勢轉波段過夜表現更差：** 企穩 VWAP 過夜 1 日平均每筆 `-0.90%`（組合 `-6.07%`）、3 日 `-1.26%`（`-8.18%`）、5 日 `-1.31%`（`-8.48%`）；加上 `SMA60_Only` 或 `green_vwap_overnight` 仍無一組正數，反映港股中低價股（`$0.50–$15`）盤中急漲 `+3%–18%` 後追高普遍存在沖高回吐效應。
    - **定案建議：** 港股盤中追漲雷達不適合作為實盤買入系統，建議精力與資金集中回日線／週線雙引擎主軸（美股 `RS63+VCP`、港股不封頂四關轉勢）。
- **美股近 60 日真實 15 分鐘盤中 vs 波段驗證（2026-12-09 `backtest/us_intraday_backtest.py` -> `us_intraday_yf_15m_20261209_1744.csv`，`502 / 504` 隻美股、`2026-09-22` 至 `2026-12-08` 共 55 交易日，同期 `SPY` 下跌 `-6.34%`，雙邊費率 `0.05%`）：**
  - **純即日收市平倉 (`daytrade_close`)：** `0 / 72` 組錄得正回報（最佳 PF `0.88`，勝率 `49.8%–50.6%`，每筆平均 `-0.09%` 至 `-0.13%`），優於港股（因無印花稅），但仍未具正期望值。
  - **美股開市首兩小時切入（`First2H`: `09:30–11:30 ET` / 冬令 `22:30–00:30 HKT`）＋ 5 日波段持有（`always_swing`, `Trend_RS63=False`, `VWAP<=3.5%`, `Chg>=2%`）：** 共 `27 / 216` 組錄得 `PF >= 1.0`；其中 `RVOL>=2.0, SL -7%, TP +15%` 達 **`639` 筆、勝率 `56.5%`、PF `1.33`、單筆平均淨賺 `+0.81%`、累積 `+28.99%`（回撤 `-5.70%`）**；`RVOL>=2.5`（`414` 筆）亦達 PF `1.17–1.20`、單筆 `+0.46%`。與港股「留過夜越蝕越多」截然相反（惟開市首兩小時訊號每日平均約 5–11 隻，實盤需控制並發持倉數上限及過濾財報日）。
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
   - 內建交易時段門禁 `is_intraday_market_session`（預設方案 B：`09:30–11:30` 及 `13:00–13:45 HKT`，支援 `--window A/B/C` 切換；其餘時段自動切換為「次日觀察模式」並阻擋盤中 Telegram 推播）。
   - 自動偵測 Gemini 可用模型並具備聯網搜尋轉純量價分析 fallback，內建 60 日線（突破或企穩）／VWAP／「外盤 > 內盤」核對清單、**`6.5%–7.0%` 防洗盤止蝕基準**（單筆上限 `-8.0%`）及 **`+10.35%` 毛利止賺參考**。
   - 輸出 `hk_intraday_ai.txt` 並自動 append 盤中快照至 `backtest/results/hk_intraday_snapshots.csv`，由 workflow 一併 commit 回倉庫。
   - GitHub Actions 排程集中於早市 `09:40–11:10` HKT 及午市 `13:10–13:40` HKT 每 15 分鐘執行，僅在盤中時段出現「黃金機會」時透過 Telegram Bot 發送通知，並將 `[LAST_GOLDEN_ALERT_HASH: ...]` 持久化寫入 `hk_intraday_ai.txt` 實現跨班次去重。
5. **`radar_template.html`:**
   - 生成 `index.html` 的前端模板（方案 B 雙欄工作台：桌面左清單＋右固定詳情與 45 日 K 線圖；手機滿版清單＋點選彈出全屏詳情頁；已移除網頁版港股盤中文字框）。
   - 所有前端 UI 修改必須改 `radar_template.html`，避免直接修改會被 workflow 覆蓋的 `index.html`。
6. **`us_open_hunter.py`:**
   - 美股開市首兩小時（`09:30–11:30 ET`，冬令 `22:30–00:30 HKT`／夏令 `21:30–23:30 HKT`）5 日波段本機 Telegram 獵手。
   - 僅掃描 NYSE/NASDAQ（`$10+`、市值 `$20億+`、升幅 `+2%–+15%`、`RVOL >= 2.5x`、`VWAP` 乖離 `0%–3.5%`），自動剔除已持有股、核心 ETF 與未來 7 日內有財報之標的，每日限推播最強前 2 隻（附 `Limit GTC`、`Stop-Limit -7%`【嚴禁夜盤】與 `Limit +10%/+15%`【必選盤前盤後+夜盤】參數）。
7. **`security_audit.py` & `.github/workflows/update_radar.yml`:**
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

## 目前持倉清單（動態唯一權威源）
- **實盤持倉動態同步：** 不再於本文件硬寫死過期持倉快照（免與實盤脫節）；實時港美持倉一律以倉庫內 `daily_scanner.py`（`MY_HOLDINGS_US` / `MY_HOLDINGS_HK`）、`ai_digest.txt` 第 5 區、`trades_ledger.csv` 與 `excellence_status.json` 為唯一權威。

## 後續優先開發路線圖（P0 → P3，依「搵到合適投資機會＋降低 Grok Token 消耗」排序）

### P0：即時止血（同步持倉 ＋ 壓縮 Grok Token 消耗）— 已依 P1.5 修正完成（待本機覆測及上傳 GitHub）
1. **同步 `daily_scanner.py` 持倉名單：** 已更新 `MY_HOLDINGS_US` / `MY_HOLDINGS_HK`。
2. **Python 預先過濾與瘦身 `ai_digest.txt`：** 已於 `daily_scanner.py` 加入持倉及港股傳統高息銀行/公用股排除、按總分保留前 4 隻並附低吸價預計算（已移除會錯殺強勢突破股的 `R:R >= 1.5` 硬過濾），以及第 5 區持倉異常展開／正常壓縮。

### P1：驗證計分系統有效性（Effectiveness）— 已完成 P1.6 驗證並鎖定兩地雙引擎方向
1. **P1.6 核心實證結論（`backtest/results/dual_track_summary.md`）：**
   - **港股最佳主軸：** 「四關基礎分 ＋ 取消 `6.5` 封頂（達 `HK_MidTrend_RS20` 加 `+0.5`）」——1M `+85.48%`（超額 `+61.55%`）、3M `+64.52%`（勝率 `55.00%`）。
   - **美股最佳主軸：** 「純 `US_Trend_RS63` 按 `RS63`（＋ `VCP`）排名取龍頭 Top 10–15」——1M `+93.99% ~ +105.05%`（勝率 `65.22%`）、3M `+98.83% ~ +115.64%`（Top 15 + VCP 勝率達 `71.43%`）；四關指標在美股應降級為「持倉防守／回調低吸時機參考」，不再作為美股選股主要排序門檻。
   - **P1.7 已完成程式修改（待本機測試）：** 已於 `daily_scanner.py` 接入美股 `Perf.3M` 初篩及第 3 區 `Trend+RS63+VCP` 龍頭榜，與港股四關榜並行。
2. **盤中實盤快照回測：** 待 `backtest/results/hk_intraday_snapshots.csv` 累積足夠盤中實盤樣本後，執行 `backtest/hk_intraday_grid_backtest.py --mode intraday_csv` 覆核 `Grid_ID 198 / 1467 / 1332` 參數。

### P2：指標整合決策卡 ＋ 現有持倉主動監察（減少人手問 Bot）
1. **持倉紅黃綠燈主動預警（已完成落地）：** 已於 `local_advisor.py` 實作 `evaluate_holdings_traffic_light`、`refresh_holdings_only_cache`（3–5 秒極速更新現倉與大市）、`--telegram`（狀態變化去重推播至 Telegram）及 `--watch` 背景巡檢模式。
2. **多指標整合與財報雷區過濾：** 已於 `local_advisor.py` 及 `us_open_hunter.py` 接入 `yfinance` 財報排雷並優化 `radar_template.html` / `guide.html`。
3. **補齊測試保護網：** 持續擴充 `tests/` 離線單元測試（涵蓋 `daily_scanner`、`backtest`、`local_advisor`、`hk_intraday_radar`、`us_open_hunter`、`trade_ledger`、`security_audit`）。

### P3：外部工具分工定位（TradingView / Grok Bot / 本機開發）
1. **TradingView：** 現時 Python 已直連 TradingView Scanner API 做初篩；不建議為自動篩股額外付費接駁，建議僅把 TradingView 用作「下單前人眼睇圖確認 VCP 形態」及「關鍵價位即時 Price Alert 推播 Telegram」，補足 GitHub Actions 15 分鐘輪詢空檔。
2. **Grok Bot（極簡化定位）：** 僅保留作「讀取富途 OpenD 實盤現金/持倉/掛單與核對每手股數（Lot Size）」的最後執行關卡，所有技術分析與候選初篩一律交由 Python（GitHub Actions）＋ 本機 Antigravity 處理。

## 待辦事項（Backlog）
1. **盤中實盤快照覆核（待樣本累積）：**
   - 待 `backtest/results/hk_intraday_snapshots.csv` 累積足夠真實盤中快照後，執行 `backtest/hk_intraday_grid_backtest.py --mode intraday_csv` 覆核表現。
