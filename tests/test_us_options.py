# -*- coding: utf-8 -*-
import os
import tempfile
import unittest
from datetime import date, datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pandas as pd

from radar_signals.us_options import (
    append_options_snapshots,
    compute_options_intel_from_chain,
    fetch_us_options_intel,
    format_options_brief_tag,
    format_options_intel_summary,
    select_swing_expiry,
)


class TestUsOptionsIntel(unittest.TestCase):
    def test_select_swing_expiry_prefers_5_to_35_dte(self):
        ref = date(2026, 12, 13)
        exp, dte = select_swing_expiry(["2026-12-14", "2026-12-18", "2026-12-26", "2027-01-15"], ref)
        self.assertEqual(exp, "2026-12-26")
        self.assertEqual(dte, 13)

        # 若無 5~35 DTE，退而求其次選 DTE >= 2 最近者
        exp_fb, dte_fb = select_swing_expiry(["2026-12-14", "2026-12-16", "2027-02-19"], ref)
        self.assertEqual(exp_fb, "2026-12-16")
        self.assertEqual(dte_fb, 3)

        self.assertEqual(select_swing_expiry([], ref), (None, None))
        self.assertEqual(select_swing_expiry(["2026-12-13", "2026-12-14"], ref), (None, None))

    def test_compute_options_intel_filters_far_strikes_and_low_oi(self):
        # spot=1050 時，遠價 Call $1570 及 Put $510 必須被 ±20% 過濾；OI < 500 亦要被過濾
        calls_df = pd.DataFrame([
            {"strike": 1060.0, "openInterest": 300, "impliedVolatility": 0.28},   # 近 ATM 但 OI<500
            {"strike": 1100.0, "openInterest": 1200, "impliedVolatility": 0.27},  # +4.8% (有效 Call Wall)
            {"strike": 1570.0, "openInterest": 9000, "impliedVolatility": 0.40},  # 超出 +20%，應被過濾
        ])
        puts_df = pd.DataFrame([
            {"strike": 510.0, "openInterest": 15000, "impliedVolatility": 0.65},  # 超出 -20%，應被過濾
            {"strike": 980.0, "openInterest": 1800, "impliedVolatility": 0.29},   # -6.7% (有效 Put Wall)
            {"strike": 1040.0, "openInterest": 250, "impliedVolatility": 0.28},   # 近 ATM 但 OI<500
        ])

        opt = compute_options_intel_from_chain(1050.0, calls_df, puts_df, "2026-12-26", dte_days=13)
        self.assertEqual(opt["call_wall"], 1100.0)
        self.assertEqual(opt["call_wall_oi"], 1200)
        self.assertAlmostEqual(opt["call_wall_pct"], 4.8, places=1)
        self.assertEqual(opt["put_wall"], 980.0)
        self.assertEqual(opt["put_wall_oi"], 1800)
        self.assertAlmostEqual(opt["put_wall_pct"], -6.7, places=1)
        self.assertEqual(opt["atm_iv_pct"], 28.0)
        self.assertEqual(opt["expected_move_1w_pct"], 3.9)
        self.assertEqual(opt["cw_tight_tag"], "")
        self.assertEqual(opt["iv_risk_tag"], "")

        summary = format_options_intel_summary(opt)
        self.assertIn("Call牆$1100(+4.8%,OI1k)", summary)
        self.assertIn("Put牆$980(-6.7%,OI2k)", summary)
        self.assertIn("1W預期±3.9%(IV28%)", summary)

    def test_compute_options_intel_flags_tight_call_wall_and_high_iv(self):
        calls_df = pd.DataFrame([
            {"strike": 25.0, "openInterest": 1200, "impliedVolatility": 1.55},
            {"strike": 25.5, "openInterest": 5200, "impliedVolatility": 1.50},
        ])
        puts_df = pd.DataFrame([
            {"strike": 25.0, "openInterest": 900, "impliedVolatility": 1.57},
        ])
        opt = compute_options_intel_from_chain(25.0, calls_df, puts_df, "2026-12-18", dte_days=5)
        self.assertIn("🧱近Call牆(+2.0%)", opt["cw_tight_tag"])
        self.assertIn("⚠️高波幅", opt["iv_risk_tag"])
        self.assertGreaterEqual(opt["expected_move_1w_pct"], 20.0)
        brief = format_options_brief_tag(opt)
        self.assertIn("Call牆$25.5(+2.0%)", brief)
        self.assertIn("⚠️高IV", brief)

    def test_compute_options_intel_filters_premarket_low_iv_artifacts(self):
        calls_df = pd.DataFrame([{"strike": 100.0, "openInterest": 2000, "impliedVolatility": 0.02}])
        puts_df = pd.DataFrame([{"strike": 100.0, "openInterest": 1800, "impliedVolatility": 0.015}])
        opt = compute_options_intel_from_chain(100.0, calls_df, puts_df, "2026-12-24", dte_days=10)
        self.assertIsNone(opt["atm_iv_pct"])
        self.assertIsNone(opt["expected_move_1w_pct"])

    def test_append_snapshots_dedups_and_fetch_skips_hk(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            snap_csv = os.path.join(tmpdir, "us_options_snapshots.csv")
            cache_json = os.path.join(tmpdir, "cache.json")
            calls_df = pd.DataFrame([{"strike": 95.0, "openInterest": 8000, "impliedVolatility": 0.48}])
            puts_df = pd.DataFrame([{"strike": 80.0, "openInterest": 4000, "impliedVolatility": 0.50}])
            mock_ticker = MagicMock()
            mock_ticker.options = ["2026-12-26"]
            mock_ticker.option_chain.return_value = MagicMock(calls=calls_df, puts=puts_df)

            now_hk = datetime(2026, 12, 13, 23, 15, tzinfo=ZoneInfo("Asia/Hong_Kong"))
            with patch("radar_signals.us_options.yf.Ticker", return_value=mock_ticker) as mock_yf:
                res = fetch_us_options_intel(
                    ["0300.HK", "DAL", "02800.HK"],
                    spot_map={"DAL": 85.5},
                    cache_path=cache_json,
                    snapshot_csv_path=snap_csv,
                    now_dt=now_hk,
                    record_snapshot=True,
                )

            self.assertEqual(mock_yf.call_count, 1)
            self.assertIn("DAL", res)
            self.assertNotIn("0300.HK", res)

            # 同日同股重寫一次應保持僅 1 行數據（連表頭共 2 行）
            append_options_snapshots(res, csv_path=snap_csv, date_hkt="2026-12-13")
            with open(snap_csv, "r", encoding="utf-8") as f:
                lines = [ln.strip() for ln in f.readlines() if ln.strip()]
            self.assertEqual(len(lines), 2)
            self.assertIn("2026-12-13,DAL,85.5,2026-12-26", lines[1])


if __name__ == "__main__":
    unittest.main()
