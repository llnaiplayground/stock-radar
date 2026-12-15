import unittest

import numpy as np
import pandas as pd

from analyzer import (
    apply_market_dual_track_scoring,
    calculate_indicators,
    compute_reward_risk_ratio,
    compute_us_atr_risk_parity,
    estimate_atr14_pct_from_chart_bars,
    extract_recent_chart_bars,
    normalize_ticker_for_yf,
)


def _make_ohlcv(bars: int = 80, start_price: float = 100.0, step: float = 0.5) -> pd.DataFrame:
    dates = pd.bdate_range("2026-01-01", periods=bars)
    close = np.array([start_price + i * step for i in range(bars)], dtype=float)
    return pd.DataFrame(
        {
            "Open": close - 0.3,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(bars, 1_000_000.0),
        },
        index=dates,
    )


class TestAnalyzer(unittest.TestCase):
    def test_normalize_ticker_for_yf(self):
        self.assertEqual(normalize_ticker_for_yf("HKEX:700"), "0700.HK")
        self.assertEqual(normalize_ticker_for_yf("03988"), "3988.HK")
        self.assertEqual(normalize_ticker_for_yf("0700.HK"), "0700.HK")
        self.assertEqual(normalize_ticker_for_yf("BRK.B"), "BRK-B")
        self.assertEqual(normalize_ticker_for_yf("NASDAQ:NVDA"), "NVDA")

    def test_compute_reward_risk_ratio(self):
        self.assertEqual(compute_reward_risk_ratio(100.0, 120.0, 90.0), 2.0)
        self.assertEqual(compute_reward_risk_ratio(100.0, 95.0, 90.0), 0.0)
        self.assertEqual(compute_reward_risk_ratio(100.0, 120.0, 100.0), 0.0)
        self.assertEqual(compute_reward_risk_ratio(0.0, 120.0, 90.0), 0.0)

    def test_calculate_indicators_columns_and_values(self):
        df = _make_ohlcv(bars=60)
        out = calculate_indicators(df)
        expected_cols = {
            "BOLL_MID",
            "BOLL_UPPER",
            "BOLL_LOWER",
            "DIF",
            "DEA",
            "MACD_HIST",
            "K",
            "D",
            "J",
            "RSI1",
            "RSI2",
            "RSI3",
            "VOL_MA20",
        }
        self.assertTrue(expected_cols.issubset(out.columns))
        last = out.iloc[-1]
        self.assertGreater(last["BOLL_UPPER"], last["BOLL_MID"])
        self.assertGreater(last["BOLL_MID"], last["BOLL_LOWER"])
        self.assertTrue(0.0 <= last["RSI1"] <= 100.0)

    def test_apply_market_dual_track_scoring_hk_uncapped_and_bonus(self):
        base_res = {
            "market": "HK",
            "timeframe": "1d",
            "total_score": 8.2,
            "prev_score": 7.0,
            "close": 100.0,
            "boll_mid": 98.0,
            "res1_price": 115.0,
            "sup1_price": 95.0,
            "rvol": 1.2,
            "summary_comment": "【舊評語】測試內容",
        }
        res_nontrend = dict(base_res)
        apply_market_dual_track_scoring(res_nontrend, {"trend_ok": False, "rs_value": -2.5})
        self.assertEqual(res_nontrend["total_score"], 8.2)
        self.assertEqual(res_nontrend["raw_four_gate_score"], 8.2)
        self.assertEqual(res_nontrend["style_label"], "嚴格順勢精選")
        self.assertIn("未達中期趨勢", res_nontrend["summary_comment"])

        res_trend = dict(base_res)
        apply_market_dual_track_scoring(res_trend, {"trend_ok": True, "rs_value": 4.2})
        self.assertEqual(res_trend["total_score"], 8.7)
        self.assertEqual(res_trend["style_label"], "嚴格順勢精選")

    def test_apply_market_dual_track_scoring_us_bonus_and_non_1d_noop(self):
        res_us = {
            "market": "US",
            "timeframe": "1d",
            "total_score": 8.5,
            "prev_score": 8.0,
            "close": 100.0,
            "boll_mid": 99.0,
            "res1_price": 115.0,
            "sup1_price": 94.0,
            "rvol": 1.5,
            "summary_comment": "【舊評語】US 測試",
        }
        apply_market_dual_track_scoring(
            res_us,
            {"trend_ok": True, "rs_value": 6.0, "vcp_tight": True, "near_sma20": True},
        )
        self.assertEqual(res_us["total_score"], 9.5)

        res_weekly = {"market": "US", "timeframe": "1wk", "total_score": 7.0}
        apply_market_dual_track_scoring(res_weekly, {"trend_ok": True, "vcp_tight": True})
        self.assertEqual(res_weekly["total_score"], 7.0)

    def test_extract_recent_chart_bars_returns_45_ohlc_boll_rows(self):
        df = calculate_indicators(_make_ohlcv(bars=60))
        bars = extract_recent_chart_bars(df, max_bars=45)
        self.assertEqual(len(bars), 45)
        self.assertEqual(len(bars[-1]), 8)
        self.assertIsInstance(bars[-1][0], str)
        self.assertGreater(bars[-1][6], bars[-1][5])
        self.assertGreater(bars[-1][5], bars[-1][7])

    def test_hk_early_breakout_vs_overheated_leader_detection(self):
        # 1) MiniMax 起爆初段 (距20MA +4.8%, DIF>DEA 紅柱擴張, RVOL 1.8x, RS20 +12%, RSI6 67.7)
        early_res = {
            "market": "HK",
            "timeframe": "1d",
            "total_score": 4.5,
            "prev_score": 3.0,
            "close": 132.6,
            "boll_mid": 126.5,
            "res1_price": 152.0,
            "sup1_price": 126.5,
            "rvol": 1.8,
            "dif": -10.0,
            "dea": -14.0,
            "macd_hist": 8.0,
            "prev_macd_hist": 4.8,
            "rsi1": 67.7,
            "summary_comment": "【觀察】起爆測試",
        }
        apply_market_dual_track_scoring(early_res, {"trend_ok": False, "rs_value": 12.0})
        self.assertTrue(early_res["hk_early_breakout"])
        self.assertFalse(early_res["hk_overheated_leader"])
        self.assertIn("港股放量起爆初段", early_res["summary_comment"])

        # 2) 連升多日尾段過熱 (+51% 距20MA, RSI6 86.8) -> 標為 overheated_leader 嚴禁高追
        hot_res = dict(early_res, close=197.0, boll_mid=130.0, dif=5.5, dea=-6.9, rsi1=86.8)
        apply_market_dual_track_scoring(hot_res, {"trend_ok": True, "rs_value": 26.4})
        self.assertFalse(hot_res["hk_early_breakout"])
        self.assertTrue(hot_res["hk_overheated_leader"])

    def test_atr14_indicator_and_us_risk_parity_clamping(self):
        df = calculate_indicators(_make_ohlcv(bars=40, start_price=100.0, step=0.2))
        self.assertIn("ATR14", df.columns)
        self.assertIn("ATR14_PCT", df.columns)
        self.assertGreater(float(df["ATR14_PCT"].iloc[-1]), 0.0)

        bars = extract_recent_chart_bars(df, 20)
        est_atr = estimate_atr14_pct_from_chart_bars(bars)
        self.assertIsNotNone(est_atr)
        self.assertAlmostEqual(est_atr, float(df["ATR14_PCT"].iloc[-1]), delta=0.15)

        # 低波股 (ATR 1.5% -> 止蝕夾緊於 5.0%, 注碼係數 1.25x)
        low_rp = compute_us_atr_risk_parity(100.0, 1.5)
        self.assertEqual(low_rp["stop_pct"], 5.0)
        self.assertEqual(low_rp["stop_px"], 95.0)
        self.assertEqual(low_rp["size_mult"], 1.25)

        # 高波股 (ATR 6.0% -> 止蝕封頂 12.0%, 注碼縮至 0.58x)
        high_rp = compute_us_atr_risk_parity(100.0, 6.0)
        self.assertEqual(high_rp["stop_pct"], 12.0)
        self.assertEqual(high_rp["stop_px"], 88.0)
        self.assertEqual(high_rp["size_mult"], 0.58)
        self.assertAlmostEqual(high_rp["tp_pct"], 25.7, places=1)


if __name__ == "__main__":
    unittest.main()
