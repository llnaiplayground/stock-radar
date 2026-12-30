import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import us_open_hunter as uoh

US_TZ = ZoneInfo("America/New_York")
HK_TZ = ZoneInfo("Asia/Hong_Kong")


class TestUsOpenHunter(unittest.TestCase):
    def test_is_us_first2h_session_handles_winter_and_summer_dst(self):
        # Winter EST (Dec): 22:45-23:44 HKT active; >=23:45 HKT blocked by sleep cutoff unless respect_sleep_cutoff=False
        self.assertTrue(uoh.is_us_opening_settle_period(datetime(2026, 12, 9, 22, 35, tzinfo=HK_TZ)))
        self.assertFalse(uoh.is_us_first2h_session(datetime(2026, 12, 9, 22, 35, tzinfo=HK_TZ)))
        self.assertTrue(uoh.is_us_first2h_session(datetime(2026, 12, 9, 22, 45, tzinfo=HK_TZ)))
        self.assertTrue(uoh.is_us_first2h_session(datetime(2026, 12, 9, 23, 44, tzinfo=HK_TZ)))
        self.assertFalse(uoh.is_us_first2h_session(datetime(2026, 12, 9, 23, 45, tzinfo=HK_TZ)))
        self.assertFalse(uoh.is_us_first2h_session(datetime(2026, 12, 10, 0, 30, tzinfo=HK_TZ)))
        self.assertTrue(uoh.is_us_first2h_session(datetime(2026, 12, 10, 0, 30, tzinfo=HK_TZ), respect_sleep_cutoff=False))

        # Summer EDT (Jul): 09:45-11:30 ET == 21:45-23:30 HKT (all before 23:45 sleep cutoff)
        self.assertFalse(uoh.is_us_first2h_session(datetime(2026, 7, 8, 21, 35, tzinfo=HK_TZ)))
        self.assertTrue(uoh.is_us_first2h_session(datetime(2026, 7, 8, 21, 45, tzinfo=HK_TZ)))
        self.assertTrue(uoh.is_us_first2h_session(datetime(2026, 7, 8, 23, 30, tzinfo=HK_TZ)))
        self.assertFalse(uoh.is_us_first2h_session(datetime(2026, 7, 8, 23, 31, tzinfo=HK_TZ)))

        # Weekend
        self.assertFalse(uoh.is_us_first2h_session(datetime(2026, 12, 12, 23, 0, tzinfo=HK_TZ)))

    def test_filter_candidates_skips_near_earnings_and_caps_daily(self):
        cands = [
            {"Ticker": "ORCL", "Name": "Oracle", "Close": 180.0, "Chg_Pct": 4.2, "RVOL": 3.5, "VWAP_Diff_Pct": 1.5, "Signal_Tier": "Tier A", "Alloc": 0.10},
            {"Ticker": "NVDA", "Name": "NVIDIA", "Close": 140.0, "Chg_Pct": 3.1, "RVOL": 3.1, "VWAP_Diff_Pct": 1.1, "Signal_Tier": "Tier A", "Alloc": 0.10},
            {"Ticker": "AVGO", "Name": "Broadcom", "Close": 200.0, "Chg_Pct": 2.8, "RVOL": 2.8, "VWAP_Diff_Pct": 1.0, "Signal_Tier": "Tier B", "Alloc": 0.05},
            {"Ticker": "MSFT", "Name": "Microsoft", "Close": 420.0, "Chg_Pct": 2.4, "RVOL": 2.6, "VWAP_Diff_Pct": 0.8, "Signal_Tier": "Tier B", "Alloc": 0.05},
        ]
        er_map = {"ORCL": 1, "NVDA": 45, "AVGO": 20, "MSFT": 30}
        with patch.object(uoh, "fetch_upcoming_earnings_days", side_effect=lambda tk, now_dt=None: er_map[tk]):
            picked, skipped = uoh.filter_candidates_with_earnings(cands, check_earnings=True, max_pick=2)

        self.assertEqual([p["Ticker"] for p in picked], ["NVDA", "AVGO"])
        self.assertEqual(len(skipped), 1)
        self.assertIn("ORCL", skipped[0])

    def test_build_us_swing_telegram_message_and_loop_cap(self):
        picked = [{
            "Ticker": "NVDA",
            "Name": "NVIDIA",
            "Close": 140.0,
            "Chg_Pct": 3.2,
            "RVOL": 3.4,
            "VWAP_Diff_Pct": 1.2,
            "Signal_Tier": "Tier A",
            "Alloc": 0.10,
            "Earnings_Days": 45,
        }]
        dt_hk = datetime(2026, 12, 9, 22, 45, tzinfo=HK_TZ)
        msg = uoh.build_us_swing_telegram_message(picked, now_dt=dt_hk, equity_hkd=400_000.0)
        self.assertIn("5日短波段買入訊號（非即日平倉）", msg)
        self.assertIn("🏆 【Tier A 主力推介（10%倉｜強量比 2.5x–5.5x）】", msg)
        self.assertIn("🛡️ 富途 OCO 止損：$130.20 (-7%)｜止盈：$154.00 (+10%) ~ $161.00 (+15%)", msg)
        self.assertIn("【嚴禁夜盤】", msg)

        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {"ok": True}
        with patch.object(uoh, "is_us_premarket_radar_window", return_value=False), patch.object(
            uoh, "is_us_opening_settle_period", return_value=False
        ), patch.object(
            uoh, "is_us_first2h_session", return_value=True
        ), patch.object(
            uoh, "fetch_us_open_movers", return_value=picked
        ), patch.object(
            uoh, "fetch_upcoming_earnings_days", return_value=45
        ), patch.object(
            uoh, "verify_live_intraday_quote_yf", return_value=None
        ), patch("hk_intraday_radar.TELEGRAM_ENABLED", True), patch(
            "hk_intraday_radar.TELEGRAM_BOT_TOKEN", "dummy"
        ), patch(
            "hk_intraday_radar.TELEGRAM_CHAT_ID", "12345"
        ), patch(
            "hk_intraday_radar.requests.post", return_value=mock_resp
        ) as mock_post, patch.object(
            uoh, "write_and_sync_live_signals"
        ) as mock_sync, patch.object(
            uoh, "load_portfolio_state", return_value={"equity_hkd": 400_000.0}
        ), patch.object(
            uoh.time, "sleep"
        ):
            uoh.run_local_loop(interval_seconds=60, max_daily=2, max_cycles=2)

        self.assertEqual(mock_post.call_count, 1)
        self.assertEqual(mock_sync.call_count, 1)

    def test_fetch_us_open_movers_filters_out_otc_and_excess_vwap(self):
        fake_resp = MagicMock()
        fake_resp.json.return_value = {
            "data": [
                # OTC rejected
                {"s": "OTC:TMTNF", "d": ["TMTNF", "Toromont OTC", 135.0, 3.8, 2.8, 25_000_000, 134.5, 9e9, "OTC", 0.5, "Finance", "Brokers"]},
                # Standalone valid sweet-spot mover (Chg 4.1%, RVOL 3.2x, VWAP diff +0.5%)
                {"s": "NYSE:SOLO", "d": ["SOLO", "Solo Corp", 40.20, 4.1, 3.2, 30_000_000, 40.00, 4e9, "NYSE", 0.7, "Retail Trade", "Specialty"]},
                # Sector-resonant valid mover (Chg 3.5%, RVOL 2.6x, VWAP diff +0.8%, Semiconductors has 4 peers)
                {"s": "NASDAQ:CHIP", "d": ["CHIP", "Chip Leader", 100.80, 3.5, 2.6, 50_000_000, 100.00, 15e9, "NASDAQ", 0.6, "Electronic Technology", "Semiconductors"]},
                # Overheated >6.5% chg rejected
                {"s": "NASDAQ:OVER", "d": ["OVER", "Overheated", 50.0, 11.2, 3.0, 50_000_000, 49.6, 5e9, "NASDAQ", 0.8, "Finance", "Brokers"]},
                # Excess VWAP diff >1.8% rejected
                {"s": "NASDAQ:TOO_EXT", "d": ["TOO_EXT", "Too Extended", 50.0, 4.0, 3.0, 50_000_000, 48.0, 5e9, "NASDAQ", 0.8, "Finance", "Brokers"]},
            ]
        }
        breadth = ({"Electronic Technology": 12}, {"Semiconductors": 4, "Specialty": 1})
        with patch.object(uoh.requests, "post", return_value=fake_resp):
            rows_2a = uoh.fetch_us_open_movers(sector_breadth=breadth, hard_sector_only=False)
            rows_2b = uoh.fetch_us_open_movers(sector_breadth=breadth, hard_sector_only=True)

        # 2A ranks sector-resonant CHIP ahead of standalone SOLO (even though SOLO had slightly tighter VWAP), and keeps both
        self.assertEqual([r["Ticker"] for r in rows_2a], ["CHIP", "SOLO"])
        self.assertTrue(rows_2a[0]["Sector_Resonant"])
        self.assertFalse(rows_2a[1]["Sector_Resonant"])
        self.assertIn("行業資金共振", rows_2a[0]["Sector_Tag"])
        self.assertIn("個股獨立異動", rows_2a[1]["Sector_Tag"])

        # 2B hard-filters out standalone SOLO
        self.assertEqual([r["Ticker"] for r in rows_2b], ["CHIP"])

    def test_premarket_sector_flow_aggregation_and_message(self):
        self.assertTrue(uoh.is_us_premarket_radar_window(datetime(2026, 12, 9, 22, 10, tzinfo=HK_TZ)))
        self.assertFalse(uoh.is_us_premarket_radar_window(datetime(2026, 12, 9, 22, 31, tzinfo=HK_TZ)))

        fake_resp = MagicMock()
        fake_resp.json.return_value = {
            "data": [
                {"s": "NASDAQ:COIN", "d": ["COIN", "Coinbase", 110.0, 4.9, 400000, "Finance", "Brokers", "NASDAQ"]},
                {"s": "NASDAQ:MSTR", "d": ["MSTR", "Strategy", 70.0, 5.1, 900000, "Finance", "Brokers", "NASDAQ"]},
                {"s": "NYSE:NU", "d": ["NU", "Nu Holdings", 13.0, 4.8, 500000, "Finance", "Banks", "NYSE"]},
            ]
        }
        with patch.object(uoh.requests, "post", return_value=fake_resp):
            flow = uoh.fetch_us_premarket_sector_flow()
        msg = uoh.build_premarket_sector_telegram_message(flow, datetime(2026, 12, 9, 22, 10, tzinfo=HK_TZ))
        self.assertEqual(flow["total_up"], 3)
        self.assertIn("美股盤前板塊資金流向雷達", msg)
        self.assertIn("COIN(+4.9%)", msg)

    def test_cross_window_persistent_state_lock_prevents_duplicate_alerts(self):
        picked = [{
            "Ticker": "VRSK",
            "Name": "Verisk",
            "Close": 209.67,
            "Chg_Pct": 3.4,
            "RVOL": 3.1,
            "VWAP_Diff_Pct": 0.9,
            "Signal_Tier": "Tier A",
            "Alloc": 0.10,
            "Earnings_Days": 50,
        }]
        with tempfile.TemporaryDirectory() as tmpdir:
            st_path = os.path.join(tmpdir, "us_hunter_alert_state.json")
            with patch.object(uoh, "is_us_premarket_radar_window", return_value=False), patch.object(
                uoh, "is_us_opening_settle_period", return_value=False
            ), patch.object(
                uoh, "is_us_first2h_session", return_value=True
            ), patch.object(
                uoh, "fetch_us_open_movers", return_value=picked
            ), patch.object(
                uoh, "fetch_upcoming_earnings_days", return_value=50
            ), patch.object(
                uoh, "verify_live_intraday_quote_yf", return_value=None
            ), patch.object(
                uoh, "_post_telegram_message", return_value=True
            ) as mock_tg, patch.object(
                uoh, "write_and_sync_live_signals"
            ), patch.object(
                uoh, "load_portfolio_state", return_value={"equity_hkd": 400_000.0}
            ), patch.object(
                uoh.time, "sleep"
            ):
                # 視窗 1（例如背景排程）先推播 VRSK
                uoh.run_local_loop(interval_seconds=60, max_daily=3, max_cycles=1, state_path=st_path)
                # 視窗 2（例如桌面 start_stock_radar.bat 黑框）同日啟動掃描，必須讀鎖跳過重複推播
                uoh.run_local_loop(interval_seconds=60, max_daily=3, max_cycles=1, state_path=st_path)

            self.assertEqual(mock_tg.call_count, 1)

            with patch.object(uoh, "fetch_us_premarket_sector_flow", return_value={"total_up": 0, "top_industries": [], "top_sectors": []}), patch.object(
                uoh, "_post_telegram_message", return_value=True
            ) as mock_pre_tg:
                uoh.run_premarket_once(send_telegram=True, state_path=st_path)
                uoh.run_premarket_once(send_telegram=True, state_path=st_path)
            self.assertEqual(mock_pre_tg.call_count, 1)

    def test_tier_a_is_always_pinned_above_tier_b_and_grouped_with_headers(self):
        # 還原 2026-12-10 22:45 實戰場景：IAG (Tier B, VWAP +0.72%), MWH (Tier A, VWAP +0.96%), NOV (Tier B, VWAP +1.12%)
        mixed_picks = [
            {"Ticker": "IAG", "Name": "IAMGOLD", "Close": 18.73, "Chg_Pct": 2.74, "RVOL": 2.02, "VWAP_Diff_Pct": 0.72, "Signal_Tier": "Tier B", "Alloc": 0.05, "Sector_Resonant": True, "Earnings_Days": 69},
            {"Ticker": "MWH", "Name": "SOLV Energy Inc", "Close": 28.40, "Chg_Pct": 4.22, "RVOL": 4.22, "VWAP_Diff_Pct": 0.96, "Signal_Tier": "Tier A", "Alloc": 0.10, "Sector_Resonant": True, "Earnings_Days": 98},
            {"Ticker": "NOV", "Name": "NOV", "Close": 18.58, "Chg_Pct": 3.11, "RVOL": 2.48, "VWAP_Diff_Pct": 1.12, "Signal_Tier": "Tier B", "Alloc": 0.05, "Sector_Resonant": True, "Earnings_Days": 56},
        ]
        picked, _ = uoh.filter_candidates_with_earnings(mixed_picks, check_earnings=False, max_pick=3)
        self.assertEqual([p["Ticker"] for p in picked], ["MWH", "IAG", "NOV"])

        dt_hk = datetime(2026, 12, 10, 22, 45, tzinfo=HK_TZ)
        msg = uoh.build_us_swing_telegram_message(mixed_picks, now_dt=dt_hk, equity_hkd=400_000.0)
        idx_tier_a = msg.index("🏆 【Tier A 主力推介（10%倉｜強量比 2.5x–5.5x）】")
        idx_mwh = msg.index("1️⃣ MWH")
        idx_tier_b = msg.index("🥈 【Tier B 半注推介（5%倉｜溫和放量 2.0x–2.49x）】")
        idx_iag = msg.index("2️⃣ IAG")
        idx_nov = msg.index("3️⃣ NOV")
        self.assertLess(idx_tier_a, idx_mwh)
        self.assertLess(idx_mwh, idx_tier_b)
        self.assertLess(idx_tier_b, idx_iag)
        self.assertLess(idx_iag, idx_nov)

    def test_verify_live_quote_filters_out_stale_nyse_yesterday_close(self):
        # 還原 22:45:00 實戰痛點：IAG / NOV 在 TradingView 延遲源看似 +2.74% / +3.11%，即時真價其實係 -3.71% / -2.37%
        raw_cands = [
            {"Ticker": "IAG", "Name": "IAMGOLD", "Close": 18.73, "Chg_Pct": 2.74, "RVOL": 2.02, "VWAP_Diff_Pct": 0.72, "Signal_Tier": "Tier B", "Alloc": 0.05},
            {"Ticker": "MWH", "Name": "SOLV Energy", "Close": 28.40, "Chg_Pct": 4.22, "RVOL": 4.22, "VWAP_Diff_Pct": 0.96, "Signal_Tier": "Tier A", "Alloc": 0.10},
            {"Ticker": "NOV", "Name": "NOV", "Close": 18.58, "Chg_Pct": 3.11, "RVOL": 2.48, "VWAP_Diff_Pct": 1.12, "Signal_Tier": "Tier B", "Alloc": 0.05},
        ]
        live_map = {
            "IAG": {"ok": False, "reason": "即時真價 $18.04 (-3.71%) 未達升幅門檻（攔截延遲昨收假訊號）"},
            "MWH": {"ok": True, "close": 28.45, "vwap": 28.18, "vwap_diff_pct": 0.96, "chg_pct": 4.40},
            "NOV": {"ok": False, "reason": "即時真價 $18.14 (-2.37%) 未達升幅門檻（攔截延遲昨收假訊號）"},
        }
        dt_hk = datetime(2026, 12, 10, 22, 45, tzinfo=HK_TZ)
        with patch.object(uoh, "verify_live_intraday_quote_yf", side_effect=lambda tk, et_day="": live_map[tk]):
            picked, skipped = uoh.filter_candidates_with_earnings(
                raw_cands,
                check_earnings=False,
                now_dt=dt_hk,
                max_pick=3,
                verify_live_quote=True,
            )
        self.assertEqual([p["Ticker"] for p in picked], ["MWH"])
        self.assertEqual(picked[0]["Close"], 28.45)
        self.assertEqual(len(skipped), 2)
        self.assertTrue(any("IAG" in s for s in skipped))
        self.assertTrue(any("NOV" in s for s in skipped))

    def test_fetch_us_open_movers_filters_out_preferred_stocks_and_warrants(self):
        self.assertTrue(uoh.is_non_common_us_security("NYSE:HPE/PC", "HPE/PC", "Hewlett Packard Mandatory Convertible"))
        self.assertTrue(uoh.is_non_common_us_security("NYSE:BAC-PL", "BAC-PL", "Bank of America Preferred"))
        self.assertFalse(uoh.is_non_common_us_security("NASDAQ:MCHP", "MCHP", "Microchip Technology Incorporated"))
        self.assertFalse(uoh.is_non_common_us_security("NYSE:BRK.B", "BRK.B", "Berkshire Hathaway Inc."))

        fake_resp = MagicMock()
        fake_resp.json.return_value = {
            "data": [
                {
                    "s": "NYSE:HPE/PC",
                    "d": ["HPE/PC", "Hewlett Packard Mandatory Convertible Preferred", 55.0, 3.8, 3.5, 45_000_000, 54.6, 5_000_000_000, "NYSE", 3.2, "Electronic Technology", "Computer Processing Hardware"],
                },
                {
                    "s": "NASDAQ:MCHP",
                    "d": ["MCHP", "Microchip Technology", 62.0, 3.9, 3.86, 85_000_000, 61.5, 32_000_000_000, "NASDAQ", 3.1, "Electronic Technology", "Semiconductors"],
                },
            ]
        }
        fake_resp.raise_for_status = MagicMock()
        with patch.object(uoh.requests, "post", return_value=fake_resp):
            movers = uoh.fetch_us_open_movers(sector_breadth=({"Electronic Technology": 10}, {"Semiconductors": 5}))
        self.assertEqual([m["Ticker"] for m in movers], ["MCHP"])

    def test_us_swing_telegram_message_includes_estimated_fee_and_local_reminder(self):
        import json
        import os
        import tempfile

        picked = [{
            "Ticker": "FIGS", "Name": "FIGS Inc", "Close": 22.67, "Chg_Pct": 3.2,
            "RVOL": 3.1, "VWAP_Diff_Pct": 0.6, "Signal_Tier": "Tier A", "Alloc": 0.10,
            "Sector_Tag": "🔥 資金共振板塊", "Earnings_Days": 64,
        }]
        dt_hk = datetime(2026, 12, 23, 22, 50, tzinfo=uoh.HK_TZ)
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, "pnl_reports_store.json"), "w", encoding="utf-8") as f:
                json.dump({"monthly": {"2026-12": {"period_cash_fees_hkd": 1234.0}}}, f)
            msg = uoh.build_us_swing_telegram_message(picked, dt_hk, equity_hkd=400_000.0, reports_dir=tmpdir)
        self.assertTrue(msg.startswith(uoh.FREE_PYTHON_RADAR_BANNER))
        self.assertIn("估計來回費約 US$", msg)
        self.assertIn("費用紀律提醒", msg)
        self.assertIn("HK$1,234", msg)
        self.assertIn("僅限正規盤 (RTH)", msg)

    def test_us_holdings_premarket_alerts_flags_drop_and_sl_proximity(self):
        fake_resp = MagicMock()
        fake_resp.json.return_value = {
            "data": [
                {"s": "NYSE:COHR", "d": ["COHR", 257.40, 245.30, -4.70, 12000]},
                {"s": "NYSE:GEV", "d": ["GEV", 813.74, 810.00, -0.46, 5000]},
                {"s": "NASDAQ:MRNA", "d": ["MRNA", 250.86, 215.00, -2.50, 8000]},
            ]
        }
        fake_resp.raise_for_status = MagicMock()
        with patch.object(uoh.requests, "post", return_value=fake_resp):
            alerts = uoh.fetch_us_holdings_premarket_alerts(
                holdings_us=["COHR", "GEV", "MRNA", "2018.HK"],
                stop_map={"COHR": 245.0, "GEV": 760.15, "MRNA": 212.0},
            )
        tickers = [a["ticker"] for a in alerts]
        self.assertIn("COHR", tickers)   # both -4.7% and within +0.12% of SL $245
        self.assertIn("MRNA", tickers)   # within +1.4% of SL $212 even though -2.5% > -3.0%
        self.assertNotIn("GEV", tickers) # calm -0.46%, far from SL

        dt_hk = datetime(2026, 12, 28, 22, 0, tzinfo=uoh.HK_TZ)
        flow = {"total_up": 10, "total_down": 12, "hot_industries": [], "hot_sectors": [], "weak_sectors": []}
        msg_alert = uoh.build_premarket_sector_telegram_message(flow, dt_hk, holding_alerts=alerts)
        self.assertTrue(msg_alert.startswith(uoh.FREE_PYTHON_RADAR_BANNER))
        self.assertIn("現倉美股盤前急跌／逼近止蝕預警", msg_alert)
        self.assertIn("COHR：盤前 $245.30 (-4.7%", msg_alert)
        self.assertIn("MRNA：盤前 $215.00", msg_alert)

        msg_calm = uoh.build_premarket_sector_telegram_message(flow, dt_hk, holding_alerts=[])
        self.assertTrue(msg_calm.startswith(uoh.FREE_PYTHON_RADAR_BANNER))
        self.assertIn("現倉美股盤前平穩", msg_calm)


if __name__ == "__main__":
    unittest.main()
