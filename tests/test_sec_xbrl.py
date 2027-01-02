# -*- coding: utf-8 -*-
"""Offline unit tests for radar_signals/sec_xbrl.py (zero network, zero secrets)."""

import json
import os
import tempfile
import unittest

import daily_scanner as ds
from radar_signals import sec_xbrl as sx


class TestSecXbrl(unittest.TestCase):
    def test_extract_derives_q4_and_enforces_strict_point_in_time_filed_date(self):
        fake_gaap = {
            "Revenues": {
                "units": {
                    "USD": [
                        # Prior year Q3 & FY/9M for Q4 derivation
                        {"start": "2024-07-01", "end": "2024-09-30", "val": 100, "form": "10-Q", "filed": "2024-11-01"},
                        {"start": "2024-01-01", "end": "2024-09-30", "val": 280, "form": "10-Q", "filed": "2024-11-01"},
                        {"start": "2024-01-01", "end": "2024-12-31", "val": 400, "form": "10-K", "filed": "2025-02-20"},  # Q4=120
                        # Current year Q3 (YoY +10%) & Q4 (YoY +25% -> accelerating!)
                        {"start": "2025-07-01", "end": "2025-09-30", "val": 110, "form": "10-Q", "filed": "2025-11-01"},
                        {"start": "2025-01-01", "end": "2025-09-30", "val": 310, "form": "10-Q", "filed": "2025-11-01"},
                        {"start": "2025-01-01", "end": "2025-12-31", "val": 460, "form": "10-K", "filed": "2026-02-20"},  # Q4=150
                    ]
                }
            }
        }
        rev_s = sx.extract_quarterly_series(fake_gaap, sx.REVENUE_TAGS, "USD")
        bundle = {"rev": rev_s, "eps": []}

        # Before 2026-02-20 filing -> must ONLY see Q3 (YoY +10%), zero look-ahead to Q4!
        pre_q4 = sx.compute_pit_xbrl_signal(bundle, as_of_date="2026-01-15")
        self.assertTrue(pre_q4["has_rev"])
        self.assertAlmostEqual(pre_q4["rev_yoy"], 10.0, places=1)
        self.assertFalse(pre_q4["rev_accel_up"])

        # After 2026-02-20 filing -> sees Q4=150 vs 120 (+25%), accel = +25 - +10 = +15pp!
        post_q4 = sx.compute_pit_xbrl_signal(bundle, as_of_date="2026-03-01")
        self.assertAlmostEqual(post_q4["rev_yoy"], 25.0, places=1)
        self.assertAlmostEqual(post_q4["rev_accel"], 15.0, places=1)
        self.assertTrue(post_q4["rev_accel_up"])
        self.assertIn("營收加速", post_q4["xbrl_badge"])

    def test_double_weak_deprioritized_and_rev_accel_bonus_applied_in_sort(self):
        base = {
            "trend_ok": True,
            "rs_value": 20.0,
            "vcp_tight": False,
            "rs_line_near_high": False,
            "boll_mid": 100.0,
            "boll_up": 110.0,
            "boll_low": 90.0,
            "close": 102.0,
            "total_score": 5.5,
        }
        plain = {**base, "ticker": "PLAIN"}
        rev_acc = {**base, "ticker": "ACC", "rs_value": 12.0, "xbrl_rev_accel_up": True}
        eps_acc_only = {**base, "ticker": "EPSONLY", "rs_value": 12.0, "xbrl_eps_accel_up": True}
        dbl_weak = {**base, "ticker": "WEAK", "rs_value": 45.0, "xbrl_double_weak": True}

        ranked = sorted([plain, rev_acc, eps_acc_only, dbl_weak], key=ds._us_investability_sort_key, reverse=True)
        # ACC (+12 + 15 = 27) beats PLAIN (+20); EPSONLY (+12 + 0 = 12) stays below PLAIN; WEAK drops to Tier 1 bottom!
        self.assertEqual([x["ticker"] for x in ranked], ["ACC", "PLAIN", "EPSONLY", "WEAK"])

    def test_fetch_reads_fresh_cache_without_network(self):
        import time

        with tempfile.TemporaryDirectory() as tmp:
            cp = os.path.join(tmp, "xbrl.json")
            payload = {
                "schema_version": sx.CACHE_SCHEMA_VERSION,
                "cik_map": {},
                "cik_updated_ts": time.time(),
                "items": {
                    "NVDA": {
                        "fetched_ts": time.time(),
                        "rev": [
                            {"e": "2025-09-30", "f": "2025-11-01", "v": 100.0},
                            {"e": "2026-09-30", "f": "2026-11-01", "v": 80.0},
                        ],
                        "eps": [
                            {"e": "2025-09-30", "f": "2025-11-01", "v": 1.00},
                            {"e": "2026-09-30", "f": "2026-11-01", "v": 0.70},
                        ],
                    }
                },
            }
            with open(cp, "w", encoding="utf-8") as f:
                json.dump(payload, f)
            out = sx.fetch_us_xbrl_fundamental_signals(["NVDA"], cache_path=cp, as_of_date="2026-12-01")
            self.assertTrue(out["NVDA"]["double_weak"])
            self.assertIn("營收EPS雙弱", out["NVDA"]["xbrl_badge"])


if __name__ == "__main__":
    unittest.main()
