import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import hk_intraday_radar as hir

HK_TZ = ZoneInfo("Asia/Hong_Kong")


class TestHkIntradayRadar(unittest.TestCase):
    def test_is_intraday_market_session(self):
        # Default Option B: 09:30-11:30 & 13:00-13:45 HKT
        self.assertTrue(hir.is_intraday_market_session(datetime(2026, 12, 9, 9, 30, tzinfo=HK_TZ)))
        self.assertTrue(hir.is_intraday_market_session(datetime(2026, 12, 9, 11, 30, tzinfo=HK_TZ)))
        self.assertTrue(hir.is_intraday_market_session(datetime(2026, 12, 9, 13, 0, tzinfo=HK_TZ)))
        self.assertTrue(hir.is_intraday_market_session(datetime(2026, 12, 9, 13, 45, tzinfo=HK_TZ)))

        # Outside Option B cutoff (11:31, 13:46, 14:36, lunch, weekend)
        self.assertFalse(hir.is_intraday_market_session(datetime(2026, 12, 9, 9, 29, tzinfo=HK_TZ)))
        self.assertFalse(hir.is_intraday_market_session(datetime(2026, 12, 9, 11, 31, tzinfo=HK_TZ)))
        self.assertFalse(hir.is_intraday_market_session(datetime(2026, 12, 9, 12, 30, tzinfo=HK_TZ)))
        self.assertFalse(hir.is_intraday_market_session(datetime(2026, 12, 9, 13, 46, tzinfo=HK_TZ)))
        self.assertFalse(hir.is_intraday_market_session(datetime(2026, 12, 9, 14, 36, tzinfo=HK_TZ)))
        self.assertFalse(hir.is_intraday_market_session(datetime(2026, 12, 12, 10, 0, tzinfo=HK_TZ)))

        # Explicit Option A (morning only) and Option C (full session up to 15:15)
        self.assertFalse(hir.is_intraday_market_session(datetime(2026, 12, 9, 13, 15, tzinfo=HK_TZ), window_mode="A"))
        self.assertTrue(hir.is_intraday_market_session(datetime(2026, 12, 9, 15, 15, tzinfo=HK_TZ), window_mode="C"))

    def test_classify_signal_tier(self):
        tier_a, _ = hir.classify_signal_tier(3.2, 2.0)
        tier_b, _ = hir.classify_signal_tier(2.2, 3.5)
        tier_c_vwap, _ = hir.classify_signal_tier(3.5, 3.6)
        tier_c_rvol, _ = hir.classify_signal_tier(1.8, 1.0)

        self.assertEqual(tier_a, "Tier A")
        self.assertEqual(tier_b, "Tier B")
        self.assertEqual(tier_c_vwap, "Tier C")
        self.assertEqual(tier_c_rvol, "Tier C")

    def test_send_telegram_alert_blocked_outside_session(self):
        with patch.object(hir.requests, "post") as mock_post, patch.dict(
            os.environ, {"LAST_GOLDEN_ALERT_HASH": ""}, clear=False
        ):
            sent, _ = hir.send_telegram_alert_if_golden(
                "黃金機會：0700.HK 放量突破",
                ["0700.HK"],
                "2026-12-09 12:30 HKT",
                is_intraday=False,
            )
            self.assertFalse(sent)
            mock_post.assert_not_called()

    def test_send_telegram_alert_sends_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_txt = os.path.join(tmpdir, "hk_intraday_ai.txt")
            mock_resp = MagicMock(status_code=200)
            mock_resp.json.return_value = {"ok": True}

            with patch.object(hir, "OUTPUT_TXT_PATH", tmp_txt), patch.object(
                hir, "TELEGRAM_ENABLED", True
            ), patch.object(hir, "TELEGRAM_BOT_TOKEN", "dummy-token"), patch.object(
                hir, "TELEGRAM_CHAT_ID", "123456"
            ), patch.object(
                hir, "GITHUB_ENV_PATH", ""
            ), patch.object(
                hir.requests, "post", return_value=mock_resp
            ) as mock_post, patch.dict(
                os.environ, {"LAST_GOLDEN_ALERT_HASH": ""}, clear=False
            ):
                summary = "黃金機會：0700.HK 放量突破"
                sent1, hash1 = hir.send_telegram_alert_if_golden(
                    summary, ["0700.HK"], "2026-12-09 10:15 HKT", is_intraday=True
                )
                sent2, hash2 = hir.send_telegram_alert_if_golden(
                    summary, ["0700.HK"], "2026-12-09 10:30 HKT", is_intraday=True
                )

                self.assertTrue(sent1)
                self.assertFalse(sent2)
                self.assertEqual(hash1, hash2)
                self.assertEqual(mock_post.call_count, 1)

    def test_fast_breakout_alert_puts_daytrade_banner_at_top_and_computes_sizing(self):
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {"ok": True}
        snaps = [
            {
                "Ticker": "0165.HK",
                "Name": "China Everbright Limited",
                "Close": 4.42,
                "Chg_Pct": 6.89,
                "RVOL": 2.51,
                "VWAP_Diff_Pct": 2.59,
                "Signal_Tier": "Tier B",
            },
            {
                "Ticker": "0700.HK",
                "Name": "騰訊控股",
                "Close": 400.0,
                "Chg_Pct": 4.0,
                "RVOL": 3.5,
                "VWAP_Diff_Pct": 1.2,
                "Signal_Tier": "Tier A",
            },
        ]
        dt_late = datetime(2026, 12, 9, 14, 42, tzinfo=HK_TZ)
        with patch.object(hir, "TELEGRAM_ENABLED", True), patch.object(
            hir, "TELEGRAM_BOT_TOKEN", "dummy"
        ), patch.object(hir, "TELEGRAM_CHAT_ID", "12345"), patch.object(
            hir.requests, "post", return_value=mock_resp
        ) as mock_post:
            ok = hir.send_fast_breakout_telegram_alert(snaps, "2026-12-09 14:42 HKT", equity_hkd=400_000.0, now_dt=dt_late)

        self.assertTrue(ok)
        sent_text = mock_post.call_args.kwargs["json"]["text"]
        self.assertTrue(sent_text.startswith("【⚠️ 即日短炒｜必須今日 15:45 HKT 前平倉不過夜】"))
        self.assertIn("距 15:45 平倉僅餘 63 分鐘", sent_text)
        self.assertIn("尾市餘時不足90分鐘", sent_text)
        self.assertIn("HK$20,000", sent_text)
        self.assertIn("建議買入：1 手（共 100 股，約 HK$40,000）", sent_text)

    def test_run_local_loop_alerts_once_per_ticker_per_day(self):
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {"ok": True}
        snap = [{
            "Ticker": "0700.HK",
            "Name": "騰訊控股",
            "Close": 400.0,
            "Chg_Pct": 4.5,
            "RVOL": 3.2,
            "VWAP_Diff_Pct": 1.8,
            "Signal_Tier": "Tier A",
        }]
        with patch.object(hir, "is_intraday_market_session", return_value=True), patch.object(
            hir, "fetch_hk_movers", return_value=(["0700.HK"], snap, 1, 0)
        ), patch.object(hir, "append_intraday_snapshots"), patch.object(
            hir, "TELEGRAM_ENABLED", True
        ), patch.object(hir, "TELEGRAM_BOT_TOKEN", "dummy"), patch.object(
            hir, "TELEGRAM_CHAT_ID", "12345"
        ), patch.object(hir.requests, "post", return_value=mock_resp) as mock_post, patch.object(
            hir.time, "sleep"
        ):
            hir.run_local_loop(interval_seconds=60, use_gemini=False, max_cycles=2)

        self.assertEqual(mock_post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
