import unittest

import pandas as pd

from backtest.us_intraday_backtest import (
    prepare_us_intraday_features,
    simulate_us_intraday_suite,
)


class TestUsIntradayBacktest(unittest.TestCase):
    def _build_synthetic_us_bars(self) -> pd.DataFrame:
        rows = []
        dates = pd.bdate_range("2026-11-10", periods=8)
        slots = ["09:30", "10:15", "11:15", "13:30", "15:45"]
        for d_idx, d in enumerate(dates):
            ds = d.strftime("%Y-%m-%d")
            for s in slots:
                px, high, low, vol = 100.0, 100.5, 99.5, 200_000.0
                if d_idx == 6:
                    # 10:15 ET breakout (+4% vs 100 prev_close -> 104, high RVOL)
                    if s == "09:30":
                        px, high, low, vol = 100.5, 101.0, 99.8, 200_000.0
                    elif s == "10:15":
                        px, high, low, vol = 104.0, 104.5, 102.0, 2_000_000.0
                    else:
                        px, high, low, vol = 106.0, 106.5, 103.5, 400_000.0
                elif d_idx == 7:
                    # Day+1 continuation hitting +10% TP (114.4+)
                    px, high, low, vol = 114.5, 115.0, 113.0, 500_000.0
                rows.append({
                    "Datetime": pd.Timestamp(f"{ds} {s}:00", tz="America/New_York"),
                    "Open": px,
                    "High": high,
                    "Low": low,
                    "Close": px,
                    "Volume": vol,
                })
        return pd.DataFrame(rows).set_index("Datetime")

    def test_us_intraday_first2h_and_trend_rs63_overnight(self):
        raw = self._build_synthetic_us_bars()
        feat = prepare_us_intraday_features(raw)
        self.assertFalse(feat.empty)
        entry_date = sorted(feat["trade_date"].unique())[1]
        trend_map = {("NVDA", entry_date): True}

        res = simulate_us_intraday_suite({"NVDA": feat}, trend_map=trend_map)
        hit = res[
            (res["Window"] == "First2H")
            & (res["Trend_RS63"] == True)
            & (res["Min_RVOL"] == 2.5)
            & (res["Rule"] == "vwap_overnight")
            & (res["Max_Days"] == 3)
            & (res["TP_Pct"] == 10.0)
        ].iloc[0]

        self.assertEqual(int(hit["Trades"]), 1)
        self.assertEqual(int(hit["Overnight"]), 1)
        self.assertEqual(int(hit["TP_All"]), 1)


if __name__ == "__main__":
    unittest.main()
