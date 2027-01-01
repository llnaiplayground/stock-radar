import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import daily_scanner as ds


def _make_item(
    ticker: str,
    name: str,
    close: float,
    score: float,
    res1: float,
    sup1: float,
    boll_mid: float,
    rr_ratio: float | None = None,
    rsi1: float = 55.0,
    rvol: float = 1.2,
    divergence: str = "無明顯背離",
    trend_ok: bool = True,
    rs_value: float = 15.0,
    vcp_tight: bool = False,
) -> dict:
    return {
        "ticker": ticker,
        "name": name,
        "close": close,
        "chg_pct": 1.2,
        "total_score": score,
        "prev_score": score,
        "fakeout_status": "量能常態",
        "boll_mid": boll_mid,
        "boll_low": round(boll_mid * 0.9, 2),
        "boll_up": round(boll_mid * 1.1, 2),
        "res1_price": res1,
        "res2_price": round(res1 * 1.05, 2),
        "sup1_price": sup1,
        "sup2_price": round(sup1 * 0.95, 2),
        "boll_tag": "穩企中軌",
        "macd_tag": "零軸上多頭",
        "kdj_tag": "金叉",
        "rsi1": rsi1,
        "rvol": rvol,
        "divergence": divergence,
        "trend_ok": trend_ok,
        "rs_value": rs_value,
        "vcp_tight": vcp_tight,
        "badge_text": "US趨勢+RS63 · RS +15.0%" if not ticker.endswith(".HK") else "HK中趨勢+RS20 · RS +10.0%",
        "rr_ratio": rr_ratio,
    }


class TestDailyScannerDigest(unittest.TestCase):
    def test_holdings_synced_to_latest_portfolio(self):
        self.assertGreaterEqual(len(ds.MY_HOLDINGS_US), 1)
        self.assertGreaterEqual(len(ds.MY_HOLDINGS_HK), 1)
        for tk in ds.MY_HOLDINGS_US:
            self.assertEqual(tk, tk.upper().strip())
            self.assertFalse(tk.endswith(".HK"))
        for tk in ds.MY_HOLDINGS_HK:
            self.assertTrue(tk.endswith(".HK"))
        for refuge_tk in (
            "PG", "MA", "V", "WMT", "BRK-B", "LLY", "GEV", "ILMN", "COIN",
            "RPRX", "KNSA", "WAT", "ROIV", "WM", "ANET", "SHOP",
        ):
            self.assertIn(refuge_tk, ds.CUSTOM_US_WATCHLIST)
        self.assertIn("1810.HK", ds.CUSTOM_HK_WATCHLIST)

    def test_screen_candidates_tv_fetches_us_momentum_leaders_for_1d(self):
        mcap_resp = MagicMock()
        mcap_resp.json.return_value = {"data": [{"s": "NASDAQ:AAPL", "d": ["AAPL", "Apple Inc."]}]}
        rs_resp = MagicMock()
        rs_resp.json.return_value = {"data": [{"s": "NASDAQ:APP", "d": ["APP", "AppLovin"]}]}

        with patch.object(ds.requests, "post", side_effect=[mcap_resp, rs_resp]) as mock_post, patch.object(
            ds, "resolve_stock_name", side_effect=lambda sym, **kw: kw.get("raw_name") or sym
        ):
            out = ds.screen_candidates_tv("US", name_cache={}, timeframe="1d")

        self.assertEqual(mock_post.call_count, 2)
        base_sent = mock_post.call_args_list[0].kwargs["json"]
        rs_sent = mock_post.call_args_list[1].kwargs["json"]
        self.assertEqual(base_sent["range"], [0, 35])
        rsi_filter = [f for f in base_sent["filter"] if f.get("left") == "RSI"][0]
        self.assertEqual(rsi_filter["right"], [35, 75])
        self.assertEqual(rs_sent["range"], [0, 35])
        tickers = [t for t, _ in out]
        self.assertIn("AAPL", tickers)
        self.assertIn("APP", tickers)

    def test_generate_ai_digest_filters_and_ranks_us_momentum_leaders(self):
        cache_data = {
            "market_regime": {
                "US": "SPY 720.00 [偏強(企穩20日線) +1.2%]",
                "HK": "02800.HK 22.80 [偏弱(跌穿20日線) -1.0%]",
            },
            "WEEKLY_US": {"updated_at": "2026-12-09 09:00 HKT", "all_items": []},
            "WEEKLY_HK": {
                "updated_at": "2026-12-09 09:00 HKT",
                "all_items": [
                    _make_item("0939.HK", "建設銀行", 10.0, 9.0, 11.0, 9.5, 9.6, rr_ratio=2.0),
                    _make_item("0300.HK", "美的集團", 100.0, 9.5, 115.0, 94.0, 97.0, rr_ratio=2.5),
                    _make_item("0700.HK", "騰訊控股", 400.0, 9.0, 460.0, 380.0, 395.0, rr_ratio=3.0),
                    _make_item("9988.HK", "阿里巴巴-W", 100.0, 8.5, 102.0, 92.0, 96.0, rr_ratio=0.3),
                ],
            },
            "US": {
                "updated_at": "2026-12-09 09:00 HKT",
                "all_items": [
                    # 非Trend股就算四關9.0亦不應排在動能領頭羊前面
                    _make_item("IBM", "IBM", 200.0, 9.0, 220.0, 190.0, 195.0, trend_ok=False, rs_value=-3.0),
                    # RS=35 無VCP (rank=35)
                    _make_item("NVDA", "NVIDIA", 110.0, 7.5, 125.0, 104.0, 100.0, trend_ok=True, rs_value=35.0, vcp_tight=False),
                    # RS=32 + VCP (+5 => rank=37) 應排第1
                    _make_item("APP", "AppLovin", 120.0, 7.0, 135.0, 112.0, 118.0, trend_ok=True, rs_value=32.0, vcp_tight=True),
                    # 現有持倉不應出現在新開倉候選
                    _make_item("COST", "Costco", 105.0, 8.5, 120.0, 98.0, 100.0, trend_ok=True, rs_value=40.0, vcp_tight=True),
                ],
            },
            "HK": {
                "updated_at": "2026-12-09 09:00 HKT",
                "all_items": [
                    _make_item("6078.HK", "海吉亞醫療", 20.0, 6.0, 23.0, 18.5, 21.0, rr_ratio=2.0),
                ],
            },
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "ai_digest.txt")
            fake_hd = {
                "COST": {"entry_date": "2026-11-24", "held_trading_days": 21, "market": "US", "time_review_21d": True},
                "6078.HK": {"entry_date": "2026-11-01", "held_trading_days": 38, "market": "HK", "time_review_21d": False},
            }
            with patch.object(ds, "AI_DIGEST_PATH", out_path), patch.object(
                ds, "MY_HOLDINGS_US", ["COST"]
            ), patch.object(ds, "MY_HOLDINGS_HK", ["0300.HK", "6078.HK"]), patch(
                "trade_ledger.get_open_holding_days_map", return_value=fake_hd
            ):
                ds.generate_ai_digest(cache_data)
            with open(out_path, "r", encoding="utf-8") as f:
                text = f.read()

        # 第2區：排除傳統內銀股及已持有股，保留低 R:R 強勢突破股
        sec2 = text.split("[2. 港股週線長線強勢精選", 1)[1].split("[3. 美股日線動能領頭羊精選", 1)[0]
        self.assertNotIn("0939.HK", sec2)
        self.assertNotIn("0300.HK", sec2)
        self.assertIn("0700.HK", sec2)
        self.assertIn("9988.HK(阿里巴巴-W)", sec2)

        # 第3區：按 RS63+VCP 排序 (APP 在 NVDA 前)，含預埋低吸價且排除 COST 與非Trend IBM
        sec3 = text.split("[3. 美股日線動能領頭羊精選", 1)[1].split("[4. 港股日線順勢精選", 1)[0]
        self.assertIn("1. APP(AppLovin)", sec3)
        self.assertIn("2. NVDA(NVIDIA)", sec3)
        self.assertIn("預埋低吸:101.0", sec3)
        self.assertNotIn("COST(Costco)", sec3)
        self.assertNotIn("IBM(IBM)", sec3)

        # 第5區持倉：健康股壓縮為1行、異常股展開並附觸發原因；美股非 ETF 顯示持倉日數及 21 日評估標籤，港股豁免 21 日標籤但附港轉美/達標空間評估
        sec5 = text.split("[5. 我的現有持倉技術防守位", 1)[1]
        self.assertIn("COST(Costco)", sec5)
        self.assertIn("[✅趨勢正常]", sec5)
        self.assertIn("持倉:21交易日 [⏰滿21交易日到期評估]", sec5)
        self.assertIn("6078.HK(海吉亞醫療)", sec5)
        self.assertIn("⚠️需巡檢:", sec5)
        self.assertIn("跌穿中軌", sec5)
        self.assertNotIn("持倉:38交易日", sec5)

    def test_generate_html_report_splits_us_rs_and_hk_four_gates(self):
        cache_data = {
            "market_regime": {"US": "SPY 724 [偏弱]", "HK": "02800.HK 22.56 [偏弱]"},
            "US": {
                "updated_at": "2026-12-09 12:00 HKT",
                "all_items": [
                    {
                        **_make_item("BRZE", "Braze", 46.64, 5.0, 46.76, 46.50, 46.50, trend_ok=True, rs_value=101.6, vcp_tight=True),
                        "boll_score": 1.0, "macd_score": 1.5, "kdj_score": 1.5, "rsi_score": 1.0, "rsi_tag": "偏強",
                        "dif": 0.5, "dea": 0.4, "k": 60, "d": 55, "j": 70,
                        "boll_up": 46.76, "boll_low": 46.24,
                        "style_label": "觀察名單", "style_badge": "badge-watch",
                        "summary_comment": "測試評語", "res1_label": "上軌", "sup1_label": "中軌",
                        "res1_pct": 0.3, "res2_pct": 0.4, "sup1_pct": -0.3, "sup2_pct": -2.2,
                    }
                ],
            },
            "HK": {
                "updated_at": "2026-12-09 12:00 HKT",
                "all_items": [
                    {
                        **_make_item("0700.HK", "騰訊控股", 400.0, 8.5, 440.0, 390.0, 390.0, trend_ok=True, rs_value=12.0),
                        "boll_score": 2.0, "macd_score": 2.5, "kdj_score": 2.5, "rsi_score": 1.5, "rsi_tag": "偏強",
                        "dif": 2.0, "dea": 1.5, "k": 55, "d": 50, "j": 65,
                        "boll_up": 440.0, "boll_low": 370.0,
                        "style_label": "嚴格順勢精選", "style_badge": "badge-strict",
                        "summary_comment": "港股評語", "res1_label": "上軌", "sup1_label": "中軌",
                        "res1_pct": 10.0, "res2_pct": 15.0, "sup1_pct": -2.5, "sup2_pct": -5.0,
                    }
                ],
            },
            "WEEKLY_HK": {"all_items": []},
            "WEEKLY_US": {"all_items": []},
            "CUSTOM": {},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            out_html = os.path.join(tmpdir, "index.html")
            with patch.object(ds, "OUTPUT_HTML_PATH", out_html), patch.object(
                ds, "load_trades", return_value=[]
            ):
                ds.generate_html_report(cache_data, {"overall_status": "PASS", "total_findings": 0, "checks": []})
            with open(out_html, "r", encoding="utf-8") as f:
                html_text = f.read()

        # BRZE 即使只有 5.0 分亦應出現在公開美股區，使用美股趨勢引擎、橫線鎖死警告及方案 B 雙欄 K 線架構
        self.assertIn("BRZE", html_text)
        self.assertIn("🇺🇸 美股趨勢引擎｜RS +101.6%", html_text)
        self.assertIn("橫線鎖死(疑收購)", html_text)
        self.assertIn("workstation-grid", html_text)
        self.assertIn("detail-kline-canvas", html_text)
        self.assertIn("tab-btn-US", html_text)
        self.assertIn("tab-btn-HK", html_text)
        self.assertIn("guide.html", html_text)
        self.assertNotIn("hk_intraday_ai.txt", html_text)
        self.assertNotIn("慎防撞頂", html_text)

    def test_generate_ai_digest_prioritizes_near_sma20_and_skips_14d_earnings_and_flatline(self):
        brze_flat = {
            **_make_item("BRZE", "Braze", 46.64, 5.0, 46.76, 46.50, 46.50, trend_ok=True, rs_value=101.6, vcp_tight=True),
            "boll_up": 46.76,
            "boll_low": 46.24,
        }
        ntsk_extended = _make_item("NTSK", "Netskope", 37.21, 5.5, 37.67, 26.99, 26.99, trend_ok=True, rs_value=162.3, vcp_tight=False)
        earn_risky = {
            **_make_item("AVGO", "Broadcom", 204.0, 8.0, 225.0, 196.0, 200.0, trend_ok=True, rs_value=88.0, vcp_tight=True),
            "earnings_days": 6,
        }
        pcor_buyable = {
            **_make_item("PCOR", "Procore", 79.29, 7.5, 82.21, 76.82, 76.82, trend_ok=True, rs_value=51.5, vcp_tight=True),
            "earnings_days": 45,
        }

        cache_data = {
            "market_regime": {"US": "SPY 724.00 [偏弱(跌穿20日線) -1.0%]", "HK": "02800.HK 22.64 [偏弱]"},
            "WEEKLY_US": {"updated_at": "2026-12-10 09:00 HKT", "all_items": []},
            "WEEKLY_HK": {"updated_at": "2026-12-10 09:00 HKT", "all_items": []},
            "US": {"updated_at": "2026-12-10 09:00 HKT", "all_items": [ntsk_extended, brze_flat, earn_risky, pcor_buyable]},
            "HK": {"updated_at": "2026-12-10 09:00 HKT", "all_items": []},
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "ai_digest.txt")
            with patch.object(ds, "AI_DIGEST_PATH", out_path), patch.object(
                ds, "MY_HOLDINGS_US", ["COST"]
            ), patch.object(ds, "MY_HOLDINGS_HK", ["0300.HK", "6078.HK"]):
                ds.generate_ai_digest(cache_data)
            with open(out_path, "r", encoding="utf-8") as f:
                text = f.read()

        self.assertIn("Grok選股位階優先序:", text)
        sec3 = text.split("[3. 美股日線動能領頭羊精選", 1)[1].split("[4. 港股日線順勢精選", 1)[0]
        # PCOR 貼近 20 日線 (+3.2%<=5%)、無 14 日財報雷區且非併購鎖價，必須排第 1
        self.assertIn("1. PCOR(Procore)", sec3)
        self.assertIn("🎯即食優先・動能領頭羊", sec3)
        self.assertIn("✅貼近20日線(+3.2%<=5%)優先部署", sec3)
        # NTSK (+37.9% 遠價)、AVGO (6日財報雷區)、BRZE (併購橫線) 全部排在 PCOR 後面
        self.assertIn("2. NTSK(Netskope)", sec3)
        self.assertIn("3. AVGO(Broadcom)", sec3)
        self.assertIn("⚠️距財報僅6日(14日雷區避開)", sec3)
        self.assertIn("4. BRZE(Braze)", sec3)

    def test_generate_ai_digest_advises_cash_when_weak_market_has_no_near_sma20_picks(self):
        ntsk_extended = _make_item("NTSK", "Netskope", 37.21, 5.5, 37.67, 26.99, 26.99, trend_ok=True, rs_value=162.3)
        cache_data = {
            "market_regime": {"US": "SPY 724.00 [偏弱(跌穿20日線) -1.0%]", "HK": "02800.HK 22.64 [偏弱]"},
            "WEEKLY_US": {"all_items": []},
            "WEEKLY_HK": {"all_items": []},
            "US": {"all_items": [ntsk_extended]},
            "HK": {"all_items": []},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "ai_digest.txt")
            with patch.object(ds, "AI_DIGEST_PATH", out_path), patch.object(
                ds, "MY_HOLDINGS_US", ["COST"]
            ), patch.object(ds, "MY_HOLDINGS_HK", ["0300.HK", "6078.HK"]):
                ds.generate_ai_digest(cache_data)
            with open(out_path, "r", encoding="utf-8") as f:
                text = f.read()

        sec3 = text.split("[3. 美股日線動能領頭羊精選", 1)[1].split("[4. 港股日線順勢精選", 1)[0]
        self.assertIn("現金留力，今日不勉強開倉", sec3)

    def test_generate_html_report_orders_us_list_from_most_investable_to_least(self):
        brze_flat = {
            **_make_item("BRZE", "Braze", 46.64, 5.0, 46.76, 46.50, 46.50, trend_ok=True, rs_value=101.6, vcp_tight=True),
            "boll_up": 46.76, "boll_low": 46.24,
        }
        ntsk_ext = _make_item("NTSK", "Netskope", 37.21, 5.5, 37.67, 26.99, 26.99, trend_ok=True, rs_value=162.3, vcp_tight=False)
        avgo_earn = {
            **_make_item("AVGO", "Broadcom", 204.0, 8.0, 225.0, 196.0, 200.0, trend_ok=True, rs_value=88.0, vcp_tight=True),
            "earnings_days": 5,
        }
        pcor_near = _make_item("PCOR", "Procore", 79.29, 7.5, 82.21, 76.82, 76.82, trend_ok=True, rs_value=55.0, vcp_tight=True)
        vnt_insider = {
            **_make_item("VNT", "Vontier", 45.58, 7.5, 47.0, 44.56, 44.56, trend_ok=True, rs_value=49.0, vcp_tight=True),
            "insider_buy_usd_60d": 150_000.0,
        }

        cache_data = {
            "market_regime": {"US": "SPY 724 [偏弱]", "HK": "02800.HK 22.56 [偏弱]"},
            "US": {"updated_at": "2026-12-10 16:00 HKT", "all_items": [brze_flat, ntsk_ext, avgo_earn, pcor_near, vnt_insider]},
            "HK": {"updated_at": "2026-12-10 16:00 HKT", "all_items": []},
            "WEEKLY_HK": {"all_items": []},
            "WEEKLY_US": {"all_items": []},
            "CUSTOM": {},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            out_html = os.path.join(tmpdir, "index.html")
            with patch.object(ds, "OUTPUT_HTML_PATH", out_html), patch.object(ds, "load_trades", return_value=[]):
                ds.generate_html_report(cache_data, {"overall_status": "PASS", "total_findings": 0, "checks": []})
            with open(out_html, "r", encoding="utf-8") as f:
                html_text = f.read()

        # 順序必須由最值得投資至最不值得投資：Form 4 已降級為純參考徽章 (+0.0 不改排序)，故 PCOR(貼20MA => 55+5=60) 必須排在 VNT(貼20MA+高層增持徽章 => 49+5=54) 之前，其次 NTSK(偏高延伸) -> AVGO(5日財報雷區) -> BRZE(橫線收購鎖死)
        p_pcor = html_text.index('id="detail-PCOR"')
        p_vnt = html_text.index('id="detail-VNT"')
        p_ntsk = html_text.index('id="detail-NTSK"')
        p_avgo = html_text.index('id="detail-AVGO"')
        p_brze = html_text.index('id="detail-BRZE"')
        self.assertLess(p_pcor, p_vnt)
        self.assertLess(p_vnt, p_ntsk)
        self.assertLess(p_ntsk, p_avgo)
        self.assertLess(p_avgo, p_brze)
        self.assertIn("🕵️ 高層增持 $150k", html_text)
        self.assertIn("⚠️ 財報5日", html_text)

    def test_s2_three_tier_regime_and_hidden_four_gates_in_us_section3(self):
        import pandas as pd

        cache_data = {}
        # 1) 20~50MA 黃金回踩區 (SMA50<105<SMA20，且單日跌幅 -0.5% > -2.0%)
        s_pullback = pd.Series([96.0] * 30 + [110.0] * 18 + [105.5, 105.0])
        # 2) <50MA 深度偏弱區 (SMA50=105, SMA20=100, Last=90)
        s_deep_weak = pd.Series([110.0] * 30 + [101.0] * 19 + [90.0])
        ds._update_market_regime_cache(cache_data, {"US": s_pullback, "HK": s_deep_weak})
        self.assertIn("🟡震盪回踩", cache_data["market_regime"]["US"])
        self.assertIn("半注0.5%低吸", cache_data["market_regime"]["US"])
        self.assertIn("🔴深度偏弱", cache_data["market_regime"]["HK"])

        figs_low_gate = _make_item("FIGS", "FIGS Inc", 21.8, 2.5, 23.6, 21.74, 21.74, trend_ok=True, rs_value=69.4, vcp_tight=False)
        cache_digest = {
            "market_regime": cache_data["market_regime"],
            "WEEKLY_US": {"all_items": []},
            "WEEKLY_HK": {"all_items": []},
            "US": {"all_items": [figs_low_gate]},
            "HK": {"all_items": []},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "ai_digest.txt")
            with patch.object(ds, "AI_DIGEST_PATH", out_path), patch.object(
                ds, "MY_HOLDINGS_HK", []
            ), patch.object(ds, "MY_HOLDINGS_US", []):
                ds.generate_ai_digest(cache_digest)
            with open(out_path, "r", encoding="utf-8") as f:
                txt = f.read()

        sec3 = txt.split("[3. 美股日線動能領頭羊精選", 1)[1].split("[4. 港股日線順勢精選", 1)[0]
        self.assertIn("半注(0.5%風險)試倉買入", sec3)
        self.assertIn("1. FIGS(FIGS Inc)", sec3)
        # 確保美股第 3 區不再印出會誤導 Grok 的四關總分 (2.5/10)
        self.assertNotIn("總分:2.5/10", sec3)
        self.assertNotIn("四關:", sec3)

    def test_hk_active_momentum_screen_and_early_breakout_digest(self):
        mcap_resp = MagicMock()
        mcap_resp.json.return_value = {"data": [{"s": "HKEX:700", "d": ["700", "騰訊控股"]}]}
        mom_resp = MagicMock()
        mom_resp.json.return_value = {"data": [{"s": "HKEX:100", "d": ["100", "MiniMax Group, Inc"]}]}

        with patch.object(ds.requests, "post", side_effect=[mcap_resp, mom_resp]) as mock_post, patch.object(
            ds, "resolve_stock_name", side_effect=lambda sym, **kw: kw.get("raw_name") or sym
        ):
            out = ds.screen_candidates_tv("HK", name_cache={}, timeframe="1d")
        self.assertEqual(mock_post.call_count, 2)
        hk_syms = [t for t, _ in out]
        self.assertIn("0100.HK", hk_syms)

        hk_brk_item = _make_item("0100.HK", "MiniMax", 132.6, 4.5, 152.0, 126.5, 126.5, trend_ok=False, rs_value=12.5)
        hk_brk_item["hk_early_breakout"] = True
        cache_digest = {
            "market_regime": {"US": "SPY 720 [🟢偏強]", "HK": "02800.HK 22.8 [🟢偏強]"},
            "WEEKLY_US": {"all_items": []},
            "WEEKLY_HK": {"all_items": []},
            "US": {"all_items": []},
            "HK": {"all_items": [hk_brk_item]},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "ai_digest.txt")
            with patch.object(ds, "AI_DIGEST_PATH", out_path), patch.object(
                ds, "MY_HOLDINGS_HK", []
            ), patch.object(ds, "MY_HOLDINGS_US", []):
                ds.generate_ai_digest(cache_digest)
            with open(out_path, "r", encoding="utf-8") as f:
                txt = f.read()
        self.assertIn("0100.HK(MiniMax)", txt)
        self.assertIn("🔥港股放量起爆初段", txt)

    def test_us_options_readonly_intel_in_digest_html_and_sort_invariant(self):
        pcor = _make_item("PCOR", "Procore", 79.29, 7.5, 82.21, 76.82, 76.82, trend_ok=True, rs_value=51.5, vcp_tight=True)
        dal = _make_item("DAL", "Delta Air Lines", 85.58, 7.0, 92.0, 81.0, 84.0, trend_ok=True, rs_value=30.0, vcp_tight=False)
        dal["options_intel"] = {
            "expiry": "2026-12-18",
            "call_wall": 95.0,
            "call_wall_oi": 145912,
            "call_wall_pct": 11.0,
            "put_wall": 80.0,
            "put_wall_oi": 14885,
            "put_wall_pct": -6.5,
            "atm_iv_pct": 49.1,
            "expected_move_1w_pct": 6.9,
            "near_pc_oi_ratio": 0.20,
            "cw_tight_tag": "",
            "iv_risk_tag": "",
        }
        dal["options_summary"] = "期權(12-18): Call牆$95(+11.0%,OI146k) | Put牆$80(-6.5%,OI15k) | 1W預期±6.9%(IV49%)"
        pcor_with_opt = dict(pcor)
        pcor_with_opt["options_intel"] = dal["options_intel"]
        pcor_with_opt["options_summary"] = dal["options_summary"]

        # 期權資訊只作唯讀參考，絕不改動美股排序鍵
        self.assertEqual(ds._us_investability_sort_key(pcor), ds._us_investability_sort_key(pcor_with_opt))
        self.assertGreater(ds._us_investability_sort_key(pcor_with_opt), ds._us_investability_sort_key(dal))

        cache_data = {
            "market_regime": {"US": "SPY 705.29 [🟢偏強]", "HK": "02800.HK 22.8 [🟢偏強]"},
            "WEEKLY_US": {"all_items": []},
            "WEEKLY_HK": {"all_items": []},
            "US": {"updated_at": "2026-12-13 23:10 HKT", "all_items": [dal, pcor_with_opt]},
            "HK": {"all_items": []},
            "CUSTOM": {},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            digest_p = os.path.join(tmpdir, "ai_digest.txt")
            html_p = os.path.join(tmpdir, "index.html")
            with patch.object(ds, "AI_DIGEST_PATH", digest_p), patch.object(
                ds, "OUTPUT_HTML_PATH", html_p
            ), patch.object(ds, "MY_HOLDINGS_US", ["DAL"]), patch.object(ds, "load_trades", return_value=[]):
                ds.generate_ai_digest(cache_data)
                ds.generate_html_report(cache_data, {"overall_status": "PASS", "total_findings": 0, "checks": []})
            with open(digest_p, "r", encoding="utf-8") as f:
                digest_txt = f.read()
            with open(html_p, "r", encoding="utf-8") as f:
                html_txt = f.read()

        self.assertIn("[期權唯讀參考] 期權(12-18): Call牆$95(+11.0%,OI146k)", digest_txt)
        sec5 = digest_txt.split("[5. 我的現有持倉技術防守位", 1)[1]
        self.assertIn("DAL(Delta Air Lines)", sec5)
        self.assertIn("期權:Call牆$95(+11.0%)", sec5)
        self.assertIn("options-intel-card", html_txt)

    def test_s2_vix22_cap_half_regime_and_digest_directive(self):
        import pandas as pd

        s_bull = pd.Series([100.0] * 30 + [105.0] * 19 + [112.0])
        s_deep_weak = pd.Series([110.0] * 30 + [101.0] * 19 + [90.0])

        # 1) 企穩20日線 + VIX < 22 -> 正常綠燈標準倉 1%
        c_calm = {}
        ds._update_market_regime_cache(c_calm, {"US": s_bull, "HK": s_bull, "VIX": 17.5})
        self.assertIn("🟢偏強", c_calm["market_regime"]["US"])
        self.assertIn("VIX 17.5", c_calm["market_regime"]["US"])
        self.assertIn("標準倉1%", c_calm["market_regime"]["US"])

        # 2) 企穩20日線 + VIX >= 22 -> 黃燈高波半注 0.5%
        c_vix22 = {}
        ds._update_market_regime_cache(c_vix22, {"US": s_bull, "HK": s_deep_weak, "VIX": 23.4})
        self.assertEqual(c_vix22["market_regime"]["US_VIX"], 23.4)
        self.assertIn("🟡偏強但高波", c_vix22["market_regime"]["US"])
        self.assertIn("VIX 23.4>=22 轉半注0.5%", c_vix22["market_regime"]["US"])

        pcor = _make_item("PCOR", "Procore", 79.29, 7.5, 82.21, 76.82, 76.82, trend_ok=True, rs_value=51.5, vcp_tight=True)
        cache_full = {
            "market_regime": c_vix22["market_regime"],
            "WEEKLY_US": {"all_items": []},
            "WEEKLY_HK": {"all_items": []},
            "US": {"updated_at": "2026-12-14 08:25 HKT", "all_items": [pcor]},
            "HK": {"all_items": []},
            "CUSTOM": {},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            digest_p = os.path.join(tmpdir, "ai_digest.txt")
            html_p = os.path.join(tmpdir, "index.html")
            with patch.object(ds, "AI_DIGEST_PATH", digest_p), patch.object(
                ds, "OUTPUT_HTML_PATH", html_p
            ), patch.object(ds, "MY_HOLDINGS_US", ["DAL"]), patch.object(ds, "load_trades", return_value=[]):
                ds.generate_ai_digest(cache_full)
                ds.generate_html_report(cache_full, {"overall_status": "PASS", "total_findings": 0, "checks": []})
            with open(digest_p, "r", encoding="utf-8") as f:
                d_txt = f.read()
            with open(html_p, "r", encoding="utf-8") as f:
                h_txt = f.read()

        sec3 = d_txt.split("[3. 美股日線動能領頭羊精選", 1)[1].split("[4. 港股日線順勢精選", 1)[0]
        self.assertIn("S2+VIX高波半注指令", sec3)
        self.assertIn("半注(0.5%風險)買入", sec3)
        self.assertIn('class="weather-pill weather-warn">🇺🇸 SPY 112.00 [🟡偏強但高波', h_txt)

        # 3) 跌穿50日線 + VIX >= 22 -> 維持🔴深度偏弱留現金
        c_deep = {}
        ds._update_market_regime_cache(c_deep, {"US": s_deep_weak, "HK": s_deep_weak, "VIX": 23.4})
        self.assertIn("🔴深度偏弱", c_deep["market_regime"]["US"])
        self.assertIn("VIX 23.4", c_deep["market_regime"]["US"])
        self.assertIn("暫停日線新倉留現金", c_deep["market_regime"]["US"])

        # 4) 方案 A：反彈重上 20MA 但仍低於 50MA（20MA <= SPY < 50MA，如 2026-12-23）-> 必須亮 🟡反彈未復50MA（半注 0.5%），嚴禁誤亮 🟢偏強
        s_bounce_below50 = pd.Series([755.0] * 30 + [715.0] * 19 + [732.0])
        c_bounce = {}
        ds._update_market_regime_cache(c_bounce, {"US": s_bounce_below50, "HK": s_bounce_below50, "VIX": 15.8})
        self.assertIn("🟡反彈未復50MA", c_bounce["market_regime"]["US"])
        self.assertIn("半注0.5%試倉", c_bounce["market_regime"]["US"])
        self.assertNotIn("🟢偏強", c_bounce["market_regime"]["US"])
        self.assertNotIn("跌穿50日線", c_bounce["market_regime"]["US"])
        cache_bounce = {
            "market_regime": c_bounce["market_regime"],
            "WEEKLY_US": {"all_items": []},
            "WEEKLY_HK": {"all_items": []},
            "US": {"updated_at": "2026-12-24 07:20 HKT", "all_items": [pcor]},
            "HK": {"all_items": []},
            "CUSTOM": {},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            digest_b = os.path.join(tmpdir, "ai_digest.txt")
            html_b = os.path.join(tmpdir, "index.html")
            with patch.object(ds, "AI_DIGEST_PATH", digest_b), patch.object(
                ds, "OUTPUT_HTML_PATH", html_b
            ), patch.object(ds, "MY_HOLDINGS_US", ["DAL"]), patch.object(ds, "load_trades", return_value=[]):
                ds.generate_ai_digest(cache_bounce)
                ds.generate_html_report(cache_bounce, {"overall_status": "PASS", "total_findings": 0, "checks": []})
            with open(digest_b, "r", encoding="utf-8") as f:
                d_b = f.read()
            with open(html_b, "r", encoding="utf-8") as f:
                h_b = f.read()
        sec3_b = d_b.split("[3. 美股日線動能領頭羊精選", 1)[1].split("[4. 港股日線順勢精選", 1)[0]
        self.assertIn("S2反彈試倉指令", sec3_b)
        self.assertIn("半注(0.5%風險)試倉", sec3_b)
        self.assertIn('class="weather-pill weather-warn">🇺🇸 SPY 732.00 [🟡反彈未復50MA', h_b)

        # 5) 即使企穩 20/50MA，但單日急挫 <= -2.0% -> 必須亮 🔴深度偏弱
        s_crash_high = pd.Series([100.0] * 30 + [110.0] * 18 + [115.0, 112.0])
        c_crash = {}
        ds._update_market_regime_cache(c_crash, {"US": s_crash_high, "HK": s_crash_high, "VIX": 18.0})
        self.assertIn("🔴深度偏弱(單日急挫", c_crash["market_regime"]["US"])

    def test_radar_template_contains_kline_option_wall_overlay(self):
        pcor = _make_item("PCOR", "Procore", 79.29, 7.5, 82.21, 76.82, 76.82, trend_ok=True, rs_value=51.5, vcp_tight=True)
        pcor["options_intel"] = {
            "expiry": "2026-12-18",
            "call_wall": 85.0,
            "call_wall_oi": 12000,
            "call_wall_pct": 7.2,
            "put_wall": 75.0,
            "put_wall_oi": 8500,
            "put_wall_pct": -5.4,
            "atm_iv_pct": 38.0,
            "expected_move_1w_pct": 5.3,
            "near_pc_oi_ratio": 0.45,
            "cw_tight_tag": "",
            "iv_risk_tag": "",
        }
        pcor["options_summary"] = "期權(12-18): Call牆$85(+7.2%,OI12k) | Put牆$75(-5.4%,OI8.5k) | 1W預期±5.3%(IV38%)"
        cache_data = {
            "market_regime": {"US": "SPY 705.29 [🟢偏強]", "HK": "02800.HK 22.8 [🟢偏強]"},
            "WEEKLY_US": {"all_items": []},
            "WEEKLY_HK": {"all_items": []},
            "US": {"updated_at": "2026-12-15 14:00 HKT", "all_items": [pcor]},
            "HK": {"all_items": []},
            "CUSTOM": {},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            html_p = os.path.join(tmpdir, "index.html")
            with patch.object(ds, "OUTPUT_HTML_PATH", html_p), patch.object(ds, "load_trades", return_value=[]):
                ds.generate_html_report(cache_data, {"overall_status": "PASS", "total_findings": 0, "checks": []})
            with open(html_p, "r", encoding="utf-8") as f:
                html_txt = f.read()

        self.assertIn("drawOptionWallLine", html_txt)
        self.assertIn("┅ Call牆", html_txt)
        self.assertIn("┅ Put牆", html_txt)

    def test_us_daily_atr_risk_parity_in_digest_and_html_payload(self):
        us_item = _make_item("WAT", "Waters", 100.0, 5.0, 110.0, 96.0, 96.0, trend_ok=True, rs_value=32.0, vcp_tight=True)
        # 測試從 chart_bars 自動推算 ATR14% (~4.0% -> 2.5x = 10.0% 止蝕 / 0.70x 注碼)
        us_item["chart_bars"] = [
            [f"2026-11-{i + 1:02d}", 100.0, 102.0, 98.0, 100.0, 99.0, 105.0, 95.0]
            for i in range(20)
        ]
        hk_item = _make_item("0300.HK", "Midea", 100.0, 8.2, 112.0, 95.0, 95.0, trend_ok=True, rs_value=14.0)
        hk_item["market"] = "HK"
        hk_item["atr14_pct"] = 4.0

        cache_data = {
            "market_regime": {"US": "SPY 695 [🔴深度偏弱]", "HK": "02800.HK 22.8 [🟢偏強]"},
            "WEEKLY_US": {"all_items": []},
            "WEEKLY_HK": {"all_items": []},
            "US": {"updated_at": "2026-12-15 19:10 HKT", "all_items": [us_item]},
            "HK": {"updated_at": "2026-12-15 19:10 HKT", "all_items": [hk_item]},
            "CUSTOM": {},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            digest_p = os.path.join(tmpdir, "ai_digest.txt")
            html_p = os.path.join(tmpdir, "index.html")
            with patch.object(ds, "AI_DIGEST_PATH", digest_p), patch.object(
                ds, "OUTPUT_HTML_PATH", html_p
            ), patch.object(ds, "MY_HOLDINGS_US", ["DAL"]), patch.object(ds, "load_trades", return_value=[]):
                ds.generate_ai_digest(cache_data)
                ds.generate_html_report(cache_data, {"overall_status": "PASS", "total_findings": 0, "checks": []})
            with open(digest_p, "r", encoding="utf-8") as f:
                digest_txt = f.read()
            with open(html_p, "r", encoding="utf-8") as f:
                html_txt = f.read()

        self.assertIn("[ATR波動配倉] 14日波幅ATR:4.0% | 建議OCO止蝕:90.0 (-10.0%) | 初始止賺:121.4 (+21.4%) | 注碼係數:0.7x", digest_txt)
        self.assertIn("SGOV", digest_txt)
        sec4 = digest_txt.split("[4. 港股日線順勢精選", 1)[1].split("[5. 我的現有持倉技術防守位", 1)[0]
        self.assertNotIn("[ATR波動配倉]", sec4)

        import base64
        import json
        import re
        m = re.search(r'data-ticker="WAT"[^>]*data-ai-b64="([^"]+)"', html_txt)
        self.assertIsNotNone(m)
        payload = json.loads(base64.b64decode(m.group(1)).decode("utf-8"))
        self.assertEqual(payload["def_stop"], 90.0)
        self.assertEqual(payload["def_target"], 121.4)

    def test_rs_line_near_high_priority_and_beginner_guide_integrity(self):
        import numpy as np
        import pandas as pd
        from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp

        dates = pd.bdate_range("2025-11-01", periods=240)
        bench = pd.Series(np.linspace(100.0, 120.0, 240), index=dates)
        strong_c = pd.Series(np.linspace(50.0, 95.0, 240), index=dates)
        df_strong = pd.DataFrame(
            {"Open": strong_c - 0.2, "High": strong_c + 0.5, "Low": strong_c - 0.5, "Close": strong_c, "Volume": np.full(240, 2_000_000.0)},
            index=dates,
        )
        sig_strong = evaluate_trend_rs_vcp(df_strong, bench, "US")
        self.assertTrue(sig_strong["trend_ok"])
        self.assertTrue(sig_strong["rs_line_near_high"])
        self.assertIn("RS線近頂", sig_strong["tags"])

        # 尾段跑輸大市令 RS 線回落 -> False
        lag_c = strong_c.copy()
        lag_c.iloc[-25:] = np.linspace(95.0, 82.0, 25)
        df_lag = pd.DataFrame(
            {"Open": lag_c - 0.2, "High": lag_c + 0.5, "Low": lag_c - 0.5, "Close": lag_c, "Volume": np.full(240, 2_000_000.0)},
            index=dates,
        )
        sig_lag = evaluate_trend_rs_vcp(df_lag, bench, "US")
        self.assertFalse(sig_lag["rs_line_near_high"])

        # +15 排序加權：RS +25 但 RS線近頂 > RS +32 但未近頂
        a = _make_item("AAA", "LeaderA", 100.0, 5.0, 110.0, 96.0, 96.0, trend_ok=True, rs_value=25.0)
        a["rs_line_near_high"] = True
        b = _make_item("BBB", "RunnerB", 100.0, 5.0, 110.0, 96.0, 96.0, trend_ok=True, rs_value=32.0)
        b["rs_line_near_high"] = False
        self.assertGreater(ds._us_investability_sort_key(a), ds._us_investability_sort_key(b))

        cache_data = {
            "market_regime": {"US": "SPY 720 [🟢偏強]", "HK": "02800.HK 22.8 [🟢偏強]"},
            "WEEKLY_US": {"all_items": []},
            "WEEKLY_HK": {"all_items": []},
            "US": {"updated_at": "2026-12-16 10:15 HKT", "all_items": [b, a]},
            "HK": {"all_items": []},
            "CUSTOM": {},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            digest_p = os.path.join(tmpdir, "ai_digest.txt")
            html_p = os.path.join(tmpdir, "index.html")
            with patch.object(ds, "AI_DIGEST_PATH", digest_p), patch.object(
                ds, "OUTPUT_HTML_PATH", html_p
            ), patch.object(ds, "MY_HOLDINGS_US", ["DAL"]), patch.object(ds, "load_trades", return_value=[]):
                ds.generate_ai_digest(cache_data)
                ds.generate_html_report(cache_data, {"overall_status": "PASS", "total_findings": 0, "checks": []})
            with open(digest_p, "r", encoding="utf-8") as f:
                digest_txt = f.read()
            with open(html_p, "r", encoding="utf-8") as f:
                html_txt = f.read()

        self.assertIn("📈RS線近63日頂(+15排前)", digest_txt)
        self.assertIn("📈 RS線近頂", html_txt)
        self.assertIn("📘 新手教學", html_txt)

        guide_path = os.path.join(ds.PROJECT_DIR, "guide.html")
        self.assertTrue(os.path.exists(guide_path))
        with open(guide_path, "r", encoding="utf-8") as f:
            g_txt = f.read()
        self.assertIn("零基礎白話詞典", g_txt)
        self.assertIn("系統演變故事", g_txt)
        self.assertIn("親手淘汰嘅 8 大迷思", g_txt)
        self.assertNotIn("<script", g_txt.lower())

    def test_generate_ai_digest_includes_sector_overlap_soft_warning(self):
        cache_data = {
            "market_regime": {"US": "SPY 720 [🟢偏強]", "HK": "02800.HK 22.0 [🔴深度偏弱]"},
            "WEEKLY_US": {"all_items": []},
            "WEEKLY_HK": {"all_items": []},
            "US": {"updated_at": "2026-12-19 09:43 HKT", "all_items": []},
            "HK": {"all_items": []},
            "CUSTOM": {},
        }
        sample_warning = "合併倉位板塊重疊提醒: ⚠️ AI/算力/半導體 合計 28.2%（嚴禁單因重疊一票否決強勢動能股）"
        with tempfile.TemporaryDirectory() as tmpdir:
            digest_p = os.path.join(tmpdir, "ai_digest.txt")
            with patch.object(ds, "AI_DIGEST_PATH", digest_p), patch(
                "trade_ledger.format_sector_overlap_digest_line", return_value=sample_warning
            ):
                ds.generate_ai_digest(cache_data)
            with open(digest_p, "r", encoding="utf-8") as f:
                digest_txt = f.read()
        self.assertIn("合併倉位板塊重疊提醒: ⚠️ AI/算力/半導體 合計 28.2%", digest_txt)

    def test_public_digest_isolates_owner_holdings_and_guide_ai_prompt_integrity(self):
        held_leader = {
            **_make_item("VNT", "Vontier", 44.58, 7.0, 47.12, 44.21, 41.04, trend_ok=True, rs_value=47.52, vcp_tight=True),
            "boll_mid": 44.21,
            "boll_up": 47.12,
            "boll_low": 41.31,
            "atr14_pct": 2.73,
        }
        cache_data = {
            "market_regime": {"US": "SPY 736 [🟡反彈未復50MA]", "HK": "02800.HK 22.9 [🟡反彈未復50MA]"},
            "WEEKLY_US": {"updated_at": "2026-12-26 14:50 HKT", "all_items": []},
            "WEEKLY_HK": {"updated_at": "2026-12-26 14:50 HKT", "all_items": []},
            "US": {"updated_at": "2026-12-31 08:10 HKT", "all_items": [held_leader]},
            "HK": {"updated_at": "2026-12-31 12:10 HKT", "all_items": []},
            "CUSTOM": {},
        }
        sample_warning = "合併倉位板塊重疊提醒: ⚠️ 醫藥/醫療 合計 28.4%"
        with tempfile.TemporaryDirectory() as tmpdir:
            digest_p = os.path.join(tmpdir, "ai_digest.txt")
            pub_p = os.path.join(tmpdir, "public_digest.txt")
            with patch.object(ds, "AI_DIGEST_PATH", digest_p), patch.object(
                ds, "MY_HOLDINGS_US", ["VNT"]
            ), patch.object(ds, "MY_HOLDINGS_HK", ["2018.HK"]), patch(
                "trade_ledger.format_sector_overlap_digest_line", return_value=sample_warning
            ):
                ds.generate_ai_digest(cache_data)
            with open(digest_p, "r", encoding="utf-8") as f:
                ai_txt = f.read()
            with open(pub_p, "r", encoding="utf-8") as f:
                pub_txt = f.read()

        # Private ai_digest excludes owner's held ticker from Section 3 and includes Section 5 + overlap warning
        self.assertIn("[5. 我的現有持倉技術防守位", ai_txt)
        self.assertIn("合併倉位板塊重疊提醒", ai_txt)
        # Public digest strictly isolates personal holdings & sector overlap, and does NOT hide held leaders from Section 3
        self.assertIn("STOCK-RADAR PUBLIC DIGEST", pub_txt)
        self.assertNotIn("[5. 我的現有持倉", pub_txt)
        self.assertNotIn("合併倉位板塊重疊提醒", pub_txt)
        self.assertNotIn("2018.HK", pub_txt)
        self.assertNotIn("Grok", pub_txt)
        self.assertIn("VNT(Vontier)", pub_txt)

        # PUBLIC_AI_PROMPT.md & guide.html#ai-prompt integrity (zero <script> tags!)
        prompt_path = os.path.join(ds.PROJECT_DIR, "PUBLIC_AI_PROMPT.md")
        self.assertTrue(os.path.exists(prompt_path))
        with open(prompt_path, "r", encoding="utf-8") as f:
            p_txt = f.read()
        self.assertIn("public_digest.txt", p_txt)
        self.assertNotIn("ai_digest.txt", p_txt)

        with open(os.path.join(ds.PROJECT_DIR, "guide.html"), "r", encoding="utf-8") as f:
            g_txt = f.read()
        self.assertIn('id="ai-prompt"', g_txt)
        self.assertIn("PUBLIC_AI_PROMPT.md", g_txt)
        self.assertIn("public_digest.txt", g_txt)
        self.assertNotIn("<script", g_txt.lower())

    def test_hk_investability_sort_ranks_sufficient_space_above_capped_narrow_space(self):
        early_brk = {
            **_make_item("2228.HK", "XtalPi", 5.44, 3.5, 5.40, 4.87, 4.87, trend_ok=False, rs_value=14.9),
            "hk_early_breakout": True,
            "rvol": 1.71,
            "res1_pct": 0.5,
            "res2_pct": 53.3,
        }
        space_ok_pullback = {
            **_make_item("2018.HK", "AAC Tech", 35.12, 6.5, 36.93, 34.71, 34.71, trend_ok=False, rs_value=11.03),
            "hk_early_breakout": False,
            "rvol": 0.53,
            "res1_pct": 5.2,
            "res2_pct": 14.3,
        }
        narrow_capped_high_vol = {
            **_make_item("0728.HK", "China Telecom", 6.00, 7.0, 6.08, 5.92, 5.92, trend_ok=False, rs_value=0.5),
            "hk_early_breakout": False,
            "rvol": 1.35,
            "res1_pct": 1.3,
            "res2_pct": 8.1,
        }
        ranked = sorted(
            [narrow_capped_high_vol, space_ok_pullback, early_brk],
            key=ds._hk_investability_sort_key,
            reverse=True,
        )
        self.assertEqual([x["ticker"] for x in ranked], ["2228.HK", "2018.HK", "0728.HK"])

    def test_hk_extreme_crash_or_volatile_guard_blocks_2723_style_falling_knife(self):
        crash_2723 = {
            **_make_item("2723.HK", "DeepZero", 45.0, 5.5, 64.21, 30.79, 30.79, trend_ok=True, rs_value=117.83),
            "chg_pct": 10.08,
            "atr14_pct": 30.97,
            "res1_pct": 42.7,
            "rr_ratio": 5.34,
            "hk_overheated_leader": True,
            "chart_bars": [
                ["2026-12-23", 58.0, 84.75, 53.6, 67.45, 28.0, 60.0, -4.0],
                ["2026-12-24", 71.55, 71.55, 71.55, 71.55, 28.7, 61.4, -4.0],
                ["2026-12-28", 75.5, 82.0, 39.0, 40.88, 29.7, 62.6, -3.2],
                ["2026-12-29", 40.88, 45.0, 39.0, 45.0, 30.8, 64.2, -2.6],
            ],
        }
        healthy_2018 = {
            **_make_item("2018.HK", "瑞聲科技", 35.12, 6.5, 36.93, 34.71, 34.71, trend_ok=True, rs_value=11.03),
            "chg_pct": -1.5,
            "atr14_pct": 3.8,
            "res1_pct": 5.2,
            "rr_ratio": 2.1,
            "chart_bars": [
                ["2026-12-23", 35.5, 36.4, 35.0, 36.1, 34.5, 36.8, 32.2],
                ["2026-12-24", 36.0, 36.8, 35.5, 36.5, 34.6, 36.9, 32.3],
                ["2026-12-28", 36.2, 36.5, 34.8, 35.65, 34.65, 36.9, 32.4],
                ["2026-12-29", 35.5, 35.8, 34.9, 35.12, 34.71, 36.93, 32.49],
            ],
        }

        flagged, reason = ds._is_hk_extreme_crash_or_volatile(crash_2723)
        self.assertTrue(flagged)
        self.assertIn("ATR14 31.0%", reason)
        self.assertIn("距5日高", reason)
        self.assertIn("近2日曾插", reason)

        ok_flag, ok_reason = ds._is_hk_extreme_crash_or_volatile(healthy_2018)
        self.assertFalse(ok_flag)
        self.assertEqual(ok_reason, "")

        # Row rendering must strip flattering pills and show red crash warning
        row_html, _ = ds._render_single_row_and_card("1", crash_2723, "HK", {}, source_tag="日線 1D")
        pills = row_html[row_html.index("sli-bottom"):]
        self.assertIn("🚨 妖股急插/高波勿接", pills)
        self.assertNotIn("🎯 空間", pills)
        self.assertNotIn("🏆 跑贏大市", pills)
        self.assertIn('data-space-ok="0"', row_html)
        self.assertIn('data-style="觀察名單"', row_html)

        # Sorting demotes crash knife to bottom
        ranked = sorted([crash_2723, healthy_2018], key=ds._hk_investability_sort_key, reverse=True)
        self.assertEqual([x["ticker"] for x in ranked], ["2018.HK", "2723.HK"])

        # Excluded from public HK leaderboard (visible rows) and ai_digest Section 4
        cache_data = {
            "market_regime": {"US": "SPY 738 [🟢偏強]", "HK": "02800.HK 22.8 [🟡反彈未復50MA]"},
            "US": {"updated_at": "2026-12-29 12:00 HKT", "all_items": []},
            "HK": {"updated_at": "2026-12-29 12:00 HKT", "all_items": [crash_2723, healthy_2018]},
            "WEEKLY_US": {"all_items": []},
            "WEEKLY_HK": {"all_items": []},
            "CUSTOM": {},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            out_html = os.path.join(tmpdir, "index.html")
            out_dig = os.path.join(tmpdir, "ai_digest.txt")
            with patch.object(ds, "OUTPUT_HTML_PATH", out_html), patch.object(
                ds, "AI_DIGEST_PATH", out_dig
            ), patch.object(ds, "load_trades", return_value=[]):
                ds.generate_html_report(cache_data, {"overall_status": "PASS", "total_findings": 0, "checks": []})
                ds.generate_ai_digest(cache_data)
            with open(out_html, encoding="utf-8") as f_h:
                html_txt = f_h.read()
            with open(out_dig, encoding="utf-8") as f_d:
                dig_txt = f_d.read()
        # 2723.HK is completely removed from visible public HK leaderboard, moved only to hidden lowscore pool
        self.assertIn('id="detail-2018-HK"', html_txt)
        self.assertNotIn('id="detail-2723-HK"', html_txt)
        self.assertIn('id="low-hk-detail-2723-HK"', html_txt)
        sec4 = dig_txt.split("[4. 港股日線順勢精選", 1)[1].split("[5. 我的現有持倉", 1)[0]
        self.assertNotIn("2723.HK", sec4)

    def test_drop_hk_preopen_auction_bar_before_0930_hkt(self):
        import pandas as pd
        from datetime import datetime
        from zoneinfo import ZoneInfo
        import analyzer as az

        dates = pd.bdate_range("2026-11-01", "2026-12-29")
        df = pd.DataFrame(
            {"Open": 40.0, "High": 45.0, "Low": 39.0, "Close": 41.0, "Volume": 1000000},
            index=dates,
        )
        df.iloc[-1, df.columns.get_loc("Close")] = 45.0  # fake 09:17 pre-open auction stub

        hk_tz = ZoneInfo("Asia/Hong_Kong")
        pre_open = datetime(2026, 12, 29, 9, 17, tzinfo=hk_tz)
        trimmed = az._drop_hk_preopen_auction_bar(df, market="HK", now_hk=pre_open)
        self.assertEqual(len(trimmed), len(df) - 1)
        self.assertEqual(trimmed.index[-1].strftime("%Y-%m-%d"), "2026-12-28")

        # After 09:30 HKT open, keep live bar
        after_open = datetime(2026, 12, 29, 9, 35, tzinfo=hk_tz)
        kept = az._drop_hk_preopen_auction_bar(df, market="HK", now_hk=after_open)
        self.assertEqual(len(kept), len(df))

        # US market unaffected by HK pre-open rule
        us_kept = az._drop_hk_preopen_auction_bar(df, market="US", now_hk=pre_open)
        self.assertEqual(len(us_kept), len(df))

    def test_us_10ma_wave2_isolated_reference_never_displaces_sma20_rank(self):
        # Qualifying wave-2 strong leader: RS63=+45%, rs_line_near_high, dist_20MA=+8%, dist_10MA=+1.5%, SMA10>SMA20
        wave2_star = {
            **_make_item("RBRK", "Rubrik", 108.0, 5.0, 120.0, 96.0, 100.0, trend_ok=True, rs_value=45.0),
            "rs_line_near_high": True,
            "sma10": 106.4,
            "boll_up": 112.0,
            "boll_low": 88.0,
            "atr14_pct": 3.5,
        }
        # Qualifying via chart_bars fallback (no explicit sma10)
        bars = [{"c": 106.4} for _ in range(10)]
        wave2_fallback = {
            **_make_item("APP", "AppLovin", 108.0, 5.0, 120.0, 96.0, 100.0, trend_ok=True, rs_value=32.0),
            "rs_line_near_high": True,
            "chart_bars": bars,
            "boll_up": 112.0,
            "boll_low": 88.0,
        }
        # Disqualified cases: low RS (<25%), already near 20MA (<=5%), too far from 10MA (>3%)
        low_rs = {**wave2_star, "ticker": "LOWRS", "rs_value": 18.0}
        near_20 = {**wave2_star, "ticker": "NEAR20", "close": 103.0, "sma10": 102.0}
        far_10 = {**wave2_star, "ticker": "FAR10", "close": 110.0, "sma10": 105.0}
        # Standard 20MA leader with lower RS must STILL outrank wave2_star in main list!
        primary_20 = {
            **_make_item("VNT", "Vontier", 102.0, 5.0, 118.0, 95.0, 100.0, trend_ok=True, rs_value=20.0),
            "rs_line_near_high": False,
            "boll_up": 110.0,
            "boll_low": 90.0,
        }

        self.assertTrue(ds.evaluate_us_10ma_wave2(wave2_star)["qualified"])
        self.assertTrue(ds.evaluate_us_10ma_wave2(wave2_fallback)["qualified"])
        self.assertFalse(ds.evaluate_us_10ma_wave2(low_rs)["qualified"])
        self.assertFalse(ds.evaluate_us_10ma_wave2(near_20)["qualified"])
        self.assertFalse(ds.evaluate_us_10ma_wave2(far_10)["qualified"])

        # Anti-crowding invariant: 20MA leader strictly outranks 10MA wave-2 leader
        ranked = sorted([wave2_star, primary_20], key=ds._us_investability_sort_key, reverse=True)
        self.assertEqual(ranked[0]["ticker"], "VNT")
        self.assertEqual(ranked[1]["ticker"], "RBRK")

        cache_data = {
            "market_regime": {"US": "SPY 740 [🟢偏強]", "HK": "02800.HK 23.0 [🟢偏強]"},
            "WEEKLY_US": {"updated_at": "2027-01-01 16:00 HKT", "all_items": []},
            "WEEKLY_HK": {"updated_at": "2027-01-01 16:00 HKT", "all_items": []},
            "US": {"updated_at": "2027-01-01 16:00 HKT", "all_items": [primary_20, wave2_star, low_rs]},
            "HK": {"updated_at": "2027-01-01 16:00 HKT", "all_items": []},
            "CUSTOM": {},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            dig_p = os.path.join(tmpdir, "ai_digest.txt")
            pub_p = os.path.join(tmpdir, "public_digest.txt")
            with patch.object(ds, "AI_DIGEST_PATH", dig_p), patch.object(ds, "MY_HOLDINGS_US", []), patch.object(ds, "MY_HOLDINGS_HK", []):
                ds.generate_ai_digest(cache_data)
            ai_txt = open(dig_p, encoding="utf-8").read()
            pub_txt = open(pub_p, encoding="utf-8").read()
            for txt in (ai_txt, pub_txt):
                self.assertIn("🔥 【獨立參考區｜美股 10MA 強龍頭二波", txt)
                self.assertIn("RBRK(Rubrik)", txt)
                self.assertNotIn("LOWRS(", txt.split("🔥 【獨立參考區", 1)[1])

        tpl = open(os.path.join(ds.PROJECT_DIR, "radar_template.html"), encoding="utf-8").read()
        self.assertIn("US_10MA_WAVE2", tpl)
        self.assertIn("data-wave2-10ma", tpl)


if __name__ == "__main__":
    unittest.main()
