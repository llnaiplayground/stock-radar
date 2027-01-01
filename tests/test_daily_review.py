import os
import tempfile
import unittest

import numpy as np
import pandas as pd

import daily_review as dr


def _make_ohlcv_df(n_bars: int, base_px: float = 50.0, t1_surge: float = 0.0, t0_gap_pct: float = 0.0, vol: float = 2_000_000.0) -> pd.DataFrame:
    dates = pd.bdate_range("2026-08-01", periods=n_bars)
    closes = np.linspace(base_px * 0.85, base_px, n_bars)
    if t1_surge != 0.0 and n_bars >= 3:
        closes[-2] = closes[-3] * (1.0 + t1_surge)
    t1_c = closes[-2] if n_bars >= 2 else base_px
    t0_o = t1_c * (1.0 + t0_gap_pct / 100.0)
    t0_c = max(t0_o * 1.02, t1_c * 1.10)
    closes[-1] = t0_c
    opens = closes * 0.995
    opens[-1] = t0_o
    highs = np.maximum(opens, closes) * 1.01
    lows = np.minimum(opens, closes) * 0.99
    vols = np.full(n_bars, vol)
    return pd.DataFrame({"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": vols}, index=dates)


class TestDailyReview(unittest.TestCase):
    def test_classify_missed_mover_four_gates(self):
        # Gate 3: Grok VETO
        m_veto = {"market": "HK", "ticker": "6862.HK", "name": "海底撈", "close": 10.6, "chg_pct": 6.8, "rvol": 2.4}
        res_v = dr.classify_missed_mover_root_cause(
            m_veto,
            hist_df=_make_ohlcv_df(80, 10.0),
            bench_close=None,
            decisions_history=[{"ticker": "6862.HK", "verdict": "VETO", "reason_cat": "REGIME", "note": "大市跌穿50MA"}],
        )
        self.assertEqual(res_v["gate_code"], "GATE_3_GROK_VETO")
        self.assertTrue(res_v["needs_grok_catalyst"])

        # Gate 4: 純突發巨幅跳空事件 (美股開市直跳 +14% 且 T-1 無放量)
        m_gap = {"market": "US", "ticker": "BIOX", "name": "BioCorp", "close": 58.0, "chg_pct": 16.0, "rvol": 5.1}
        res_gap = dr.classify_missed_mover_root_cause(
            m_gap,
            hist_df=_make_ohlcv_df(90, 50.0, t0_gap_pct=14.0),
            bench_close=None,
        )
        self.assertEqual(res_gap["gate_code"], "GATE_4_EVENT_GAP")
        self.assertFalse(res_gap["needs_grok_catalyst"])

        # Gate 1: 次新股歷史不足 63 日
        m_ipo = {"market": "HK", "ticker": "0100.HK", "name": "MiniMax", "close": 140.0, "chg_pct": 12.0, "rvol": 3.0}
        res_ipo = dr.classify_missed_mover_root_cause(
            m_ipo,
            hist_df=_make_ohlcv_df(18, 120.0),
            bench_close=None,
        )
        self.assertEqual(res_ipo["gate_code"], "GATE_1_UNIVERSE")

        # Gate 2: T-1 已偏離 20MA > +5% (美股延伸等回調)
        m_ext = {"market": "US", "ticker": "APP", "name": "AppLovin", "close": 95.0, "chg_pct": 9.2, "rvol": 2.1}
        res_ext = dr.classify_missed_mover_root_cause(
            m_ext,
            hist_df=_make_ohlcv_df(90, 75.0, t1_surge=0.14, t0_gap_pct=1.5),
            bench_close=None,
        )
        self.assertEqual(res_ext["gate_code"], "GATE_2_EXTENDED")

    def test_evaluate_decisions_and_render_panel(self):
        decisions = [
            {"date": "2026-12-10", "ticker": "GMAB", "verdict": "BUY", "reason_cat": "CLEAN", "price": 55.0},
            {"date": "2026-12-11", "ticker": "6862.HK", "verdict": "VETO", "reason_cat": "REGIME", "price": 9.93},
            {"date": "2026-12-10", "ticker": "MWH", "verdict": "VETO", "reason_cat": "OFFERING", "price": 28.40},
            {"date": "2026-12-12", "ticker": "FLAT", "verdict": "VETO", "reason_cat": "REGIME", "price": 100.0},
        ]
        trades = [
            {"ticker": "GMAB", "name": "Genmab", "source": "AI", "status": "OPEN", "entry_price": 52.0},
            {"ticker": "6862.HK", "name": "海底撈", "source": "PERSONAL", "status": "OPEN", "entry_price": 9.92},
        ]
        price_map = {"GMAB": 57.5, "6862.HK": 10.45, "MWH": 26.10, "FLAT": 98.8}
        out = dr.evaluate_daily_decisions_and_holdings(decisions, trades, price_map)
        by_tk = {d["ticker"]: d for d in out["decision_reviews"]}
        self.assertEqual(by_tk["GMAB"]["effect"], "POSITIVE")
        self.assertEqual(by_tk["6862.HK"]["effect"], "ADVERSE")
        self.assertEqual(by_tk["MWH"]["effect"], "POSITIVE")
        self.assertIn("真避大雷", by_tk["MWH"]["attribution"])
        self.assertEqual(by_tk["FLAT"]["effect"], "NEUTRAL")
        self.assertIn("未見大雷", by_tk["FLAT"]["attribution"])
        self.assertNotIn("正面避雷", by_tk["FLAT"]["attribution"])

        hyp = dr.synthesize_alpha_hypothesis([], out["decision_reviews"], {"GATE_3_GROK_VETO": 2})
        self.assertIn("6862.HK", hyp)

        with tempfile.TemporaryDirectory() as tmpdir:
            hist_p = os.path.join(tmpdir, "rev_hist.jsonl")
            rep = dr.build_daily_review_report(base_dir=tmpdir, fetch_live=False, history_path=hist_p)
            html_out = dr.render_daily_review_panel_html(rep)
            self.assertIn("四關死因解剖", html_out)

    def test_reconciles_section3_catalyst_gate_label_with_section2(self):
        import json
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmpdir:
            macro_p = os.path.join(tmpdir, "macro_events.json")
            with open(macro_p, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "missed_catalysts": [
                            "MISSED | HK | 6127.HK | 昭衍新藥 | +8.3% | ② 未達起爆線；12-24 收市 24.74，距 20 日線約 +16.5%",
                        ]
                    },
                    f,
                    ensure_ascii=False,
                )
            prev_p = os.path.join(tmpdir, "daily_review.json")
            with open(prev_p, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "missed_movers": [
                            {
                                "market": "HK",
                                "ticker": "6127.HK",
                                "name": "昭衍新藥",
                                "close": 24.74,
                                "chg_pct": 8.32,
                                "gate_code": "GATE_3_RADAR_UNBOUGHT",
                                "gate_label": "③ 雷達已上榜・觀察/未執行開倉",
                                "detail": "Python 雷達其實已納入候選池",
                                "needs_grok_catalyst": True,
                            }
                        ]
                    },
                    f,
                    ensure_ascii=False,
                )
            hist_p = os.path.join(tmpdir, "rev_hist.jsonl")
            rep = dr.build_daily_review_report(base_dir=tmpdir, fetch_live=False, history_path=hist_p)
            self.assertEqual(len(rep["grok_missed_catalysts"]), 1)
            self.assertIn("③ 雷達已上榜・觀察/未執行開倉", rep["grok_missed_catalysts"][0])
            self.assertNotIn("② 未達起爆線", rep["grok_missed_catalysts"][0])

    def test_append_history_stores_top_movers_and_weekly_summary_aggregates(self):
        import json
        from datetime import datetime
        from zoneinfo import ZoneInfo

        with tempfile.TemporaryDirectory() as tmpdir:
            hist_p = os.path.join(tmpdir, "daily_review_history.jsonl")
            # Seed an older legacy row without top_movers (backward compatibility)
            with open(hist_p, "w", encoding="utf-8") as f:
                f.write(json.dumps({"date": "2026-12-29", "counts": {"GATE_2_EXTENDED": 2, "GATE_1_UNIVERSE": 1}}, ensure_ascii=False) + "\n")
                f.write(json.dumps({"date": "2026-12-01", "counts": {"GATE_2_TECH_SCORE": 9}}, ensure_ascii=False) + "\n")

            movers = [
                {"market": "HK", "ticker": "1208.HK", "name": "五礦資源", "chg_pct": 14.9, "gate_code": "GATE_1_UNIVERSE", "gate_label": "① 初篩池盲區"},
                {"market": "US", "ticker": "RBRK", "name": "Rubrik", "chg_pct": 10.2, "gate_code": "GATE_2_EXTENDED", "gate_label": "② 技術濾網：偏離20MA嫌貴等回調"},
            ]
            dr._append_and_tally_history("2026-12-31", movers, history_path=hist_p)

            summary = dr.summarize_weekly_missed_movers(
                base_dir=tmpdir,
                history_path=hist_p,
                lookback_days=7,
                now_dt=datetime(2027, 1, 2, 9, 0, tzinfo=ZoneInfo("Asia/Hong_Kong")),
            )
            # Excludes 2026-12-01, aggregates 12-29 (3) + 12-31 (2) = 5
            self.assertEqual(summary["total_missed"], 5)
            self.assertEqual(summary["days_covered"], 2)
            self.assertEqual(summary["cause_breakdown"][0]["gate_code"], "GATE_2_EXTENDED")
            self.assertEqual(summary["cause_breakdown"][0]["count"], 3)
            self.assertEqual(summary["top_movers"][0]["ticker"], "1208.HK")
            self.assertEqual(summary["top_movers"][1]["ticker"], "RBRK")


if __name__ == "__main__":
    unittest.main()
