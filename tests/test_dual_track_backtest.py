import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from backtest import dual_track_backtest as dtb


def _make_sample_frame(bars: int = 240, step: float = 0.25) -> pd.DataFrame:
    dates = pd.bdate_range("2025-01-01", periods=bars)
    close = np.array([50.0 + i * step for i in range(bars)], dtype=float)
    df = pd.DataFrame(
        {
            "Open": close - 0.2,
            "High": close + 0.6,
            "Low": close - 0.6,
            "Close": close,
            "Volume": np.full(bars, 2_000_000.0),
        },
        index=dates,
    )
    df["BOLL_MID"] = df["Close"].rolling(20).mean()
    std = df["Close"].rolling(20).std(ddof=0)
    df["BOLL_UPPER"] = df["BOLL_MID"] + 2.0 * std
    df["BOLL_LOWER"] = df["BOLL_MID"] - 2.0 * std
    df["ATR14"] = 2.0
    df["SWING_HIGH_60"] = df["High"].rolling(60, min_periods=20).max()
    df["dollar_adv20"] = (df["Close"] * df["Volume"]).rolling(20).mean()
    return df


class TestDualTrackBacktest(unittest.TestCase):
    def test_compute_dual_track_score_hk_uncapped_default_and_us(self):
        self.assertEqual(dtb.compute_dual_track_score(8.5, {"trend_ok": False}, "HK"), 8.5)
        self.assertEqual(dtb.compute_dual_track_score(8.5, {"trend_ok": True}, "HK"), 9.0)
        self.assertEqual(dtb.compute_dual_track_score(8.5, {"trend_ok": True, "vcp_tight": False}, "US"), 9.0)
        self.assertEqual(dtb.compute_dual_track_score(9.5, {"trend_ok": True, "vcp_tight": True}, "US"), 10.0)

    def test_compute_snapshot_rr_and_stop(self):
        df = _make_sample_frame(bars=80, step=0.0)
        df.iloc[-1, df.columns.get_loc("Close")] = 100.0
        df.iloc[-1, df.columns.get_loc("BOLL_MID")] = 98.0
        df.iloc[-1, df.columns.get_loc("BOLL_UPPER")] = 101.0
        df.iloc[-1, df.columns.get_loc("BOLL_LOWER")] = 90.0
        df.iloc[-1, df.columns.get_loc("SWING_HIGH_60")] = 110.0
        df.iloc[-1, df.columns.get_loc("ATR14")] = 2.0

        rr_boll, rr_res2, stop_atr = dtb.compute_snapshot_rr_and_stop(df, "US")
        self.assertEqual(rr_boll, 0.5)
        self.assertEqual(rr_res2, 5.0)
        self.assertEqual(stop_atr, 1.0)

    def test_evaluate_signal_date_ranks_rs_top10_and_vcp_top15(self):
        frame = _make_sample_frame(bars=240, step=0.25)
        ts = frame.index[-1]
        bench = pd.Series(np.full(len(frame), 100.0), index=frame.index)

        tickers = [f"T{i:02d}" for i in range(12)]
        frames = {t: frame for t in tickers}

        # T00..T11 have rs_value 10..21; T00 also has vcp_tight=True (10+5=15)
        def fake_trend_rs(df, benchmark_close, market):
            # Identify ticker via call count or patch side_effect sequentially
            return next(sig_iter)

        sigs = [
            {"trend_ok": True, "rs_value": 10.0 + i, "vcp_tight": (i == 0)}
            for i in range(12)
        ]
        sig_iter = iter(sigs)

        with patch.object(dtb.sb, "eligible_at", return_value=True), patch.object(
            dtb.sb, "score_at", return_value=8.5
        ), patch.object(dtb, "evaluate_trend_rs_vcp", side_effect=fake_trend_rs):
            res = dtb.evaluate_signal_date(frames, bench, ts, "US", 5_000_000.0, {})

        # Top 10 by raw RS: T02..T11 (excludes T00=10, T01=11)
        self.assertEqual(len(res["rs_top10"]), 10)
        self.assertNotIn("T00", res["rs_top10"])
        self.assertNotIn("T01", res["rs_top10"])
        self.assertIn("T11", res["rs_top10"])
        self.assertEqual(len(res["rs_top15_vcp"]), 12)
        self.assertEqual(res["dual_updated"], sorted(tickers))


if __name__ == "__main__":
    unittest.main()
