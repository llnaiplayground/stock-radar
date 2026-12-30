# 🛡️ Stock-Radar 系統 QA 協調・保安衛生 ＆ 開源投資新角度報告
- **檢查時間：** `2026-12-30 15:46 HKT`
- **整體健康度：** `⚠️ WARN`（公開倉庫靜態私隱審查：`PASS` / `0` Findings）

## 一、AI 工具跨系統溝通與協調 QA
- ⚠️ **三方持倉名單對賬 (Python ⇄ Digest ⇄ GitHub Raw)**：本機 ai_digest 差異(缺:['VNT']/多:[])
- ✅ **行情快取與 AI 摘要時效性**：港美日線快取處於有效期內（門檻 <= 32h）
- ✅ **Python ⇄ Grok 決策契約與策略紀律對齊**：即食位標籤、新聞一票否決、最低回報換馬、FUTU_SYNC 及停用港股短炒 TG 全數對齊
- ✅ **雲端 GitHub Actions 自動掃描健康度**：離線快速檢查模式（已略過雲端查詢）
- ✅ **本機 5 大橋樑金鑰與 Windows 背景排程**：5 項金鑰與 6 項排程全綠燈（富途最後同步：2026-12-30）
- ✅ **實戰帳本與策略表現追蹤**：帳本結構正常（記錄在案：持倉中 11 筆｜已結算 11 筆）

## 二、動態保安與憑證衛生巡檢
- ✅ **靜態 6 大安全維度掃描 (`security_audit.py`)**：0 項風險
- ✅ **GitHub Token 有效性與輪換衛生**：Token 有效（已啟用 20 日，下次建議輪換：40 日後）

## 三、🎯 Grok vs Antigravity (Gemini) 雙 AI 分期實戰 PK 成績表（零未來函數驗證）
> 📏 評分口徑：嚴格按交易日分期驗收（美首2H 5d｜美日線 21d｜港日線 35d，未到期不提早定案）；🛡️真避大雷僅計期內大跌（收市 ≤-5% 或盤中插穿 -7%），😐橫行悶股（-5%~+5%）誠實不充數。

- ⚖️ 同場公平 PK（自 2026-12-21 起同日比較）：
-   🟠 Grok（≥1交易日暫計）：BUY 9筆(待後續收市)｜VETO 32筆(待後續收市)
-   🟣 Antigravity（≥1交易日暫計）：BUY 10筆(待後續收市)｜VETO 17筆(待後續收市)
- **🟠 Grok 全期（2026-12-11..2026-12-30）**：累計 125 筆（滿5交易日 BUY 0/14 · VETO 0/93｜終審到期 0 筆） ｜ VETO尚待滿5交易日（未到期不亂判）
- **🟣 Antigravity 全期（2026-12-21..2026-12-30）**：累計 52 筆（滿5交易日 BUY 0/10 · VETO 0/17｜終審到期 0 筆） ｜ VETO尚待滿5交易日（未到期不亂判）
  - **Grok 期限進度**：終審尚未到期｜待滿期（港中線35d:15 / 美波段21d:62 / 短線5d:30）
  - **Antigravity 期限進度**：終審尚未到期｜待滿期（短線5d:11 / 港中線35d:7 / 美波段21d:8 / 中線35d:1）

## 四、🧠 每週個人買賣習慣與利弊體檢（純百分比・0 Token）
- **總評**：樣本 22 筆（私人 12 ／ AI 10，統計有效）｜止蝕覆蓋 100%｜私人均倉 7.3% vs AI 6.2%｜重點：私人注碼偏重
- **樣本成熟度**：統計有效（已累積 22 筆交易，可作紀律校準依據）
- ✅ **好習慣**：止蝕執行力滿分（100% 持倉皆設硬止蝕，徹底避開虧損拖成死貨的散戶通病）。
- ✅ **好習慣**：貼 20 日線低吸勝效佳（14 筆貼線股平均回報 +2.2%）。
- ✅ **好習慣**：私人自主選股嗅覺敏銳（12 筆有價交易正報酬率達 58%，善捕焦點強勢股）。
- ⚠️ **隱患提醒**：私人注碼偏重：均倉 7.3%（AI 6.2%），MRNA(1.08%) 單筆風險超 1.0% 紅線，連輸易傷元氣。
- ⚠️ **隱患提醒**：止蝕闊度兩極化（過緊(<2.5%): 6862.HK(-1.0%)；偏闊(>10%): MRNA(-14.0%)、0100.HK(-12.8%)、SHAZ(-12.1%)、GKOS(-11.4%)、BAH(-11.2%)）：過緊易被開市噪音震走，偏闊須嚴格減注。
- ⚠️ **隱患提醒**：同板塊隱形重疊過高：醫藥/醫療 合計佔總倉 27.1%（2269.HK(PERSONAL 6.2%) + GKOS(PERSONAL 7.8%) + MRNA(PERSONAL 7.7%)），忌兩邊重覆買同一主題。

## 五、🔭 GitHub 開源投資新角度精選（互補現有量價盲點）
> **精益求精原則**：以下開源專案僅作「新因子／新風控假設來源」，切勿未經回測直接套用實盤；睇中任何一項可交由 Antigravity 於本地 `backtest/` 做零未來函數實證。

### 1. 🕵️ 內部人與機構聰明錢：[`dgunning/edgartools`](https://github.com/dgunning/edgartools)（⭐ 3,043｜最近更新 `2026-12-25`）
- **專案簡介**：Read and analyze SEC EDGAR filings in Python. 10-K, 8-K, XBRL financials, Form 3/4/5, 13F, ADV — clean API, well-typed, MIT-licensed.
- **互補現有盲點**：於美股 VCP 突破前疊加 SEC Form 4 管理層真金白銀增持、13F 機構建倉或 8-K 公告訊號，過濾純技術假突破。
- **本機回測驗證方案**：可利用免 Key 官方 SEC EDGAR Form 4 內部人淨買入日期，疊加於 backtest/ 美股 RS63+VCP 訊號對比勝率與 PF 提升幅度。

### 2. ⚡ 期權異動與隱含波動率催化：[`Aurokrishnaa/black-scholes-option-dashboard-aurokrishnaa`](https://github.com/Aurokrishnaa/black-scholes-option-dashboard-aurokrishnaa)（⭐ 71｜最近更新 `2026-12-18`）
- **專案簡介**：A professional Black-Scholes Option Pricing & Risk Analysis Dashboard built by Aurokrishnaa R L using Python and Streamlit. Includes Greeks, P&L, Sensitivity Heatmaps and Implied V
- **互補現有盲點**：提取美股期權鏈隱含波動率偏度（IV Skew）與異常成交，輔助 22:45 開市首 2H 波段選股與財報前避險。
- **本機回測驗證方案**：可結合期權 Put/Call IV 偏度或成交量比，於本地 501 隻美股快取回測 5 日短波段期望值。

### 3. 🧭 大市波動率濾網與板塊輪動：[`tradermonty/claude-trading-skills`](https://github.com/tradermonty/claude-trading-skills)（⭐ 11,271｜最近更新 `2026-12-26`）
- **專案簡介**：Claude Code skills for equity investors and traders — market analysis, technical charting, economic calendars, screeners, and trading strategy development.
- **互補現有盲點**：細化 SPY / 02800.HK 偏弱時的防守開關（如 VIX 波動率計算器或行業領先輪動），減少震盪市無謂止蝕。
- **本機回測驗證方案**：可直接在 857 日跨市場回測框架加入 VIX 波動率政權濾網（Regime Filter），檢驗最大回撤能否進一步收窄。

### 4. 🛡️ 多因子驗證與動態倉位風控：[`varsity-tech-product/quandora-plugins`](https://github.com/varsity-tech-product/quandora-plugins)（⭐ 78｜最近更新 `2026-12-24`）
- **專案簡介**：Quandora plugin for AI agents: research global asset Factors, Strategies and Portfolios, run backtests, manage Simulations and analyze Live trading over MCP. Works with Codex, Clau
- **互補現有盲點**：引入因子有效性（IC / IR）衰減檢驗與組合風險配置，持續監察現有 RS63 / 四關因子有否退化並優化移動止賺。
- **本機回測驗證方案**：可於 dual_track_backtest.py 加入滾動因子 IC 檢驗與 ATR 動態移動止賺對比實證。
