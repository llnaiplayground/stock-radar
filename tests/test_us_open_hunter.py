import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import us_open_hunter as uoh

US_TZ = ZoneInfo("America/New_York")
HK_TZ = ZoneInfo("Asia/Hong_Kong")


class TestUsOpenHunter(unittest.TestCase):
    def test_is_us_first2h_session_handles_winter_and_summer_dst(self):
        # Winter EST (Dec): 09:30-11:30 ET == 22:30-00:30 HKT
        self.assertTrue(uoh.is_us_first2h_session(datetime(2026, 12, 9, 22, 30, tzinfo=HK_TZ)))
        self.assertTrue(uoh.is_us_first2h_session(datetime(2026, 12, 10, 0, 30, tzinfo=HK_TZ)))
        self.assertFalse(uoh.is_us_first2h_session(datetime(2026, 12, 9, 22, 29, tzinfo=HK_TZ)))
        self.assertFalse(uoh.is_us_first2h_session(datetime(2026, 12, 10, 0, 31, tzinfo=HK_TZ)))

        # Summer EDT (Jul): 09:30-11:30 ET == 21:30-23:30 HKT
        self.assertTrue(uoh.is_us_first2h_session(datetime(2026, 7, 8, 21, 30, tzinfo=HK_TZ)))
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
        self.assertIn("止蝕：Stop-Limit 觸發 $130.20 / 限價 $129.50 (-7%)", msg)
        self.assertIn("【嚴禁夜盤】", msg)
        self.assertIn("【必選盤前盤後+夜盤】", msg)

        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {"ok": True}
        with patch.object(uoh, "is_us_first2h_session", return_value=True), patch.object(
            uoh, "fetch_us_open_movers", return_value=picked
        ), patch.object(
            uoh, "fetch_upcoming_earnings_days", return_value=45
        ), patch("hk_intraday_radar.TELEGRAM_ENABLED", True), patch(
            "hk_intraday_radar.TELEGRAM_BOT_TOKEN", "dummy"
        ), patch(
            "hk_intraday_radar.TELEGRAM_CHAT_ID", "12345"
        ), patch(
            "hk_intraday_radar.requests.post", return_value=mock_resp
        ) as mock_post, patch.object(
            uoh.time, "sleep"
        ):
            uoh.run_local_loop(interval_seconds=60, max_daily=2, max_cycles=2)

        self.assertEqual(mock_post.call_count, 1)

    def test_fetch_us_open_movers_filters_out_otc_and_excess_vwap(self):
        fake_resp = MagicMock()
        fake_resp.json.return_value = {
            "data": [
                {"s": "OTC:TMTNF", "d": ["TMTNF", "Toromont OTC", 135.0, 3.8, 9.1, 15_000_000, 135.0, 9e9, "OTC"]},
                {"s": "NYSE:MANU", "d": ["MANU", "Manchester United", 24.26, 13.9, 12.79, 50_000_000, 23.79, 4e9, "NYSE"]},
                {"s": "NASDAQ:TOO_EXT", "d": ["TOO_EXT", "Too Extended", 50.0, 8.0, 5.0, 50_000_000, 47.0, 5e9, "NASDAQ"]},
            ]
        }
        with patch.object(uoh.requests, "post", return_value=fake_resp):
            rows = uoh.fetch_us_open_movers()

        self.assertEqual([r["Ticker"] for r in rows], ["MANU"])


if __name__ == "__main__":
    unittest.main()
