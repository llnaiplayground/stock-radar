import unittest

import numpy as np
import pandas as pd

from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp


def _make_uptrend_df(bars: int, start: float, step: float, volume: float) -> pd.DataFrame:
    dates = pd.bdate_range("2025-01-01", periods=bars)
    close = np.array([start + i * step for i in range(bars)], dtype=float)
    return pd.DataFrame(
        {
            "High": close + 0.5,
            "Low": close - 0.5,
            "Close": close,
            "Volume": np.full(bars, volume, dtype=float),
        },
        index=dates,
    )


class TestTrendRsVcp(unittest.TestCase):
    def test_insufficient_bars_returns_empty_signal(self):
        df = _make_uptrend_df(bars=40, start=50.0, step=0.2, volume=2_000_000.0)
        sig = evaluate_trend_rs_vcp(df, market="HK")
        self.assertFalse(sig["trend_ok"])
        self.assertIsNone(sig["rs_value"])
        self.assertEqual(sig["rule_code"], "HK_MidTrend_RS20")

    def test_invalid_market_raises(self):
        df = _make_uptrend_df(bars=70, start=50.0, step=0.2, volume=2_000_000.0)
        with self.assertRaises(ValueError):
            evaluate_trend_rs_vcp(df, market="JP")  # type: ignore[arg-type]

    def test_us_stage2_outperforming_benchmark(self):
        bars = 250
        stock_df = _make_uptrend_df(bars=bars, start=50.0, step=0.4, volume=1_000_000.0)
        bench_dates = stock_df.index
        bench_close = pd.Series(np.full(bars, 400.0), index=bench_dates)

        sig = evaluate_trend_rs_vcp(stock_df, benchmark_close=bench_close, market="US")
        self.assertTrue(sig["trend_ok"])
        self.assertIsNotNone(sig["rs_value"])
        self.assertGreater(sig["rs_value"], 0.0)
        self.assertIn("US趨勢+RS63", sig["tags"])

    def test_hk_midtrend_outperforming_benchmark(self):
        bars = 80
        stock_df = _make_uptrend_df(bars=bars, start=10.0, step=0.1, volume=5_000_000.0)
        bench_close = pd.Series(np.full(bars, 20.0), index=stock_df.index)

        sig = evaluate_trend_rs_vcp(stock_df, benchmark_close=bench_close, market="HK")
        self.assertTrue(sig["trend_ok"])
        self.assertIsNotNone(sig["rs_value"])
        self.assertGreater(sig["rs_value"], 0.0)
        self.assertIn("HK中趨勢+RS20", sig["tags"])


if __name__ == "__main__":
    unittest.main()
