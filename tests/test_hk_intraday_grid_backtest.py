import unittest

import pandas as pd

from backtest.hk_intraday_grid_backtest import (
    prepare_yf_intraday_features,
    simulate_yf_intraday_comparison,
    simulate_yf_intraday_tuning,
)


class TestHkIntradayGridBacktest(unittest.TestCase):
    def _build_synthetic_15m_bars(self) -> pd.DataFrame:
        # 6 prior quiet days (to satisfy 10-day rolling min_periods=5 same-clock baseline)
        # Day 7: morning Tier A breakout (10:15 hits TP +10.35% later), plus Day 8 afternoon 13:15 Tier A breakout
        rows = []
        dates = pd.bdate_range("2026-11-10", periods=8)
        slots = ["09:30", "10:15", "11:15", "13:15", "14:30", "15:45"]
        for d_idx, d in enumerate(dates):
            ds = d.strftime("%Y-%m-%d")
            for s in slots:
                px = 5.0
                high = 5.05
                low = 4.95
                vol = 500_000.0
                if d_idx == 6:
                    # Morning Tier A breakout at 10:15 (+5% chg vs prev_close 5.0 -> 5.25, huge vol)
                    if s == "09:30":
                        px, high, low, vol = 5.02, 5.05, 4.98, 500_000.0
                    elif s == "10:15":
                        px, high, low, vol = 5.25, 5.30, 5.15, 5_000_000.0
                    elif s == "11:15":
                        px, high, low, vol = 5.85, 5.90, 5.24, 2_000_000.0
                    else:
                        px, high, low, vol = 5.80, 5.88, 5.70, 500_000.0
                elif d_idx == 7:
                    # Afternoon 13:15 Tier A breakout (should trigger Window B & C, not Window A)
                    if s in ("09:30", "10:15", "11:15"):
                        px, high, low, vol = 5.80, 5.82, 5.75, 400_000.0
                    elif s == "13:15":
                        px, high, low, vol = 6.08, 6.10, 5.95, 8_000_000.0
                    elif s == "14:30":
                        px, high, low, vol = 6.00, 6.05, 5.95, 1_000_000.0
                    elif s == "15:45":
                        px, high, low, vol = 6.05, 6.08, 6.00, 1_000_000.0

                rows.append({
                    "Datetime": pd.Timestamp(f"{ds} {s}:00", tz="Asia/Hong_Kong"),
                    "Open": px,
                    "High": high,
                    "Low": low,
                    "Close": px,
                    "Volume": vol,
                })
        df = pd.DataFrame(rows).set_index("Datetime")
        return df

    def test_yf_intraday_windows_differentiate_morning_and_early_afternoon(self):
        raw = self._build_synthetic_15m_bars()
        feat = prepare_yf_intraday_features(raw)
        self.assertFalse(feat.empty)

        comp = simulate_yf_intraday_comparison({"0165.HK": feat})
        tier_a_a = comp[
            (comp["Window"] == "A")
            & (comp["Tier_Rule"] == "Tier A (RVOL>=3.0, VWAP<=3.5%)")
            & (comp["Exit_Rule"] == "SL/TP/15:45")
        ].iloc[0]
        tier_a_b = comp[
            (comp["Window"] == "B")
            & (comp["Tier_Rule"] == "Tier A (RVOL>=3.0, VWAP<=3.5%)")
            & (comp["Exit_Rule"] == "SL/TP/15:45")
        ].iloc[0]

        self.assertEqual(int(tier_a_a["Trades"]), 1)
        self.assertEqual(int(tier_a_b["Trades"]), 2)
        self.assertEqual(int(tier_a_a["TP_Hits"]), 1)

    def test_yf_intraday_tuning_overnight_swing_and_sma60_filter(self):
        raw = self._build_synthetic_15m_bars()
        feat = prepare_yf_intraday_features(raw)
        # Day 8 (index 7) has 13:15 breakout at 6.08 closing strong at 6.05 >= VWAP;
        # add Day 9 gap-up continuation hitting +10.35% TP if held overnight
        d9_rows = [
            {"Datetime": pd.Timestamp("2026-11-20 09:30:00", tz="Asia/Hong_Kong"), "Open": 6.80, "High": 6.85, "Low": 6.75, "Close": 6.82, "Volume": 1_000_000.0},
            {"Datetime": pd.Timestamp("2026-11-20 15:45:00", tz="Asia/Hong_Kong"), "Open": 6.82, "High": 6.85, "Low": 6.80, "Close": 6.84, "Volume": 500_000.0},
        ]
        raw2 = pd.concat([raw, pd.DataFrame(d9_rows).set_index("Datetime")])
        feat2 = prepare_yf_intraday_features(raw2)
        unique_dates = sorted(feat2["trade_date"].unique())
        # unique_dates[-3] = Day 7 (entry ~5.25), unique_dates[-2] = Day 8 (entry ~6.08), unique_dates[-1] = Day 9 (6.80)
        sma_map = {
            ("0165.HK", unique_dates[-3]): 5.50,
            ("0165.HK", unique_dates[-2]): 5.50,
            ("0165.HK", unique_dates[-1]): 5.50,
        }

        res = simulate_yf_intraday_tuning({"0165.HK": feat2}, sma60_map=sma_map)
        day_row = res[
            (res["SMA60_Only"] == False)
            & (res["Tier"] == "Tier A")
            & (res["Rule"] == "daytrade_1545")
            & (res["TP_Pct"] == 10.35)
            & (res["SL_Pct"] == 7.0)
        ].iloc[0]
        swing_row = res[
            (res["SMA60_Only"] == True)
            & (res["Tier"] == "Tier A")
            & (res["Rule"] == "vwap_overnight")
            & (res["Max_Days"] == 3)
            & (res["TP_Pct"] == 10.35)
        ].iloc[0]

        self.assertEqual(int(day_row["Trades"]), 2)
        self.assertEqual(int(swing_row["Trades"]), 1)
        self.assertEqual(int(swing_row["Overnight"]), 1)
        self.assertEqual(int(swing_row["TP_All"]), 1)


if __name__ == "__main__":
    unittest.main()
