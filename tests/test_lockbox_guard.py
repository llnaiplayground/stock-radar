# -*- coding: utf-8 -*-
"""
tests/test_lockbox_guard.py
Unit tests for backtest/lockbox_guard.py (3-way IS/VAL/LOCKBOX split & weekly peek quota).
"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from backtest.lockbox_guard import (
    compute_three_way_splits,
    evaluate_lockbox_gate,
    record_lockbox_peek,
)

HK_TZ = ZoneInfo("Asia/Hong_Kong")


class TestLockboxGuard(unittest.TestCase):
    def test_three_way_splits_are_chronological_and_non_overlapping(self):
        dates = pd.bdate_range("2024-01-01", periods=520)
        sp = compute_three_way_splits(dates, val_days=126, lockbox_days=126)

        self.assertLess(sp["is_end"], sp["val_start"])
        self.assertLessEqual(sp["val_start"], sp["val_end"])
        self.assertLess(sp["val_end"], sp["lockbox_start"])
        self.assertLessEqual(sp["lockbox_start"], sp["lockbox_end"])
        self.assertEqual(sp["val_days"], 126)
        self.assertEqual(sp["lockbox_days"], 126)
        self.assertEqual(sp["is_days"], 520 - 252)

        self.assertEqual(sp["assign_phase"](sp["is_end"]), "IS")
        self.assertEqual(sp["assign_phase"](sp["val_start"]), "VAL")
        self.assertEqual(sp["assign_phase"](sp["val_end"]), "VAL")
        self.assertEqual(sp["assign_phase"](sp["lockbox_start"]), "LOCKBOX")

        with self.assertRaises(ValueError):
            compute_three_way_splits(pd.bdate_range("2026-01-01", periods=100), val_days=126, lockbox_days=126)

    def test_evaluate_lockbox_gate_pass_fail_and_insufficient_sample(self):
        val_start = pd.Timestamp("2026-01-01")
        lb_start = pd.Timestamp("2026-07-01")

        # 1) PASS case
        df_pass = pd.DataFrame([
            {"entry_date": "2025-06-01", "net_ret": 0.08},
            {"entry_date": "2025-09-01", "net_ret": -0.04},
            {"entry_date": "2026-02-01", "net_ret": 0.06},
            {"entry_date": "2026-04-01", "net_ret": -0.03},
            {"entry_date": "2026-08-01", "net_ret": 0.05},
            {"entry_date": "2026-09-01", "net_ret": 0.04},
            {"entry_date": "2026-10-01", "net_ret": -0.03},
        ])
        res_pass = evaluate_lockbox_gate(df_pass, val_start, lb_start)
        self.assertEqual(res_pass["verdict"], "PASS")
        self.assertTrue(res_pass["passed"])

        # 2) FAIL_LOCKBOX (strong IS & VAL, losing LOCKBOX)
        df_fail_lb = pd.DataFrame([
            {"entry_date": "2025-06-01", "net_ret": 0.10},
            {"entry_date": "2025-09-01", "net_ret": -0.02},
            {"entry_date": "2026-02-01", "net_ret": 0.07},
            {"entry_date": "2026-04-01", "net_ret": -0.02},
            {"entry_date": "2026-08-01", "net_ret": -0.05},
            {"entry_date": "2026-09-01", "net_ret": -0.04},
            {"entry_date": "2026-10-01", "net_ret": 0.02},
        ])
        res_fail_lb = evaluate_lockbox_gate(df_fail_lb, val_start, lb_start)
        self.assertEqual(res_fail_lb["verdict"], "FAIL_LOCKBOX")
        self.assertFalse(res_fail_lb["passed"])

        # 3) FAIL_VAL (strong IS & LOCKBOX, weak VAL)
        df_fail_val = pd.DataFrame([
            {"entry_date": "2025-06-01", "net_ret": 0.10},
            {"entry_date": "2025-09-01", "net_ret": -0.02},
            {"entry_date": "2026-02-01", "net_ret": -0.05},
            {"entry_date": "2026-04-01", "net_ret": 0.01},
            {"entry_date": "2026-08-01", "net_ret": 0.06},
            {"entry_date": "2026-09-01", "net_ret": 0.05},
            {"entry_date": "2026-10-01", "net_ret": -0.02},
        ])
        res_fail_val = evaluate_lockbox_gate(df_fail_val, val_start, lb_start)
        self.assertEqual(res_fail_val["verdict"], "FAIL_VAL")
        self.assertFalse(res_fail_val["passed"])

        # 4) INSUFFICIENT_LOCKBOX_SAMPLE (N=2 < 3)
        df_insuff = pd.DataFrame([
            {"entry_date": "2025-06-01", "net_ret": 0.10},
            {"entry_date": "2026-02-01", "net_ret": 0.08},
            {"entry_date": "2026-08-01", "net_ret": 0.05},
            {"entry_date": "2026-09-01", "net_ret": 0.04},
        ])
        res_insuff = evaluate_lockbox_gate(df_insuff, val_start, lb_start)
        self.assertEqual(res_insuff["verdict"], "INSUFFICIENT_LOCKBOX_SAMPLE")
        self.assertFalse(res_insuff["passed"])

    def test_record_lockbox_peek_enforces_weekly_quota_per_family(self):
        base = datetime(2026, 12, 26, 12, 0, 0, tzinfo=HK_TZ)
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "lockbox_audit_log.json"

            # Old entry (> 7 days before r1 at base - 2d) should NOT count toward rolling 7d quota
            record_lockbox_peek("family_a", "old", "PASS", log_path, weekly_quota=3, now_dt=base - timedelta(days=10))

            r1 = record_lockbox_peek("family_a", "run1", "PASS", log_path, weekly_quota=3, now_dt=base - timedelta(days=2))
            r2 = record_lockbox_peek("family_a", "run2", "FAIL", log_path, weekly_quota=3, now_dt=base - timedelta(days=1))
            r3 = record_lockbox_peek("family_a", "run3", "PASS", log_path, weekly_quota=3, now_dt=base)
            r4 = record_lockbox_peek("family_a", "run4", "PASS", log_path, weekly_quota=3, now_dt=base + timedelta(minutes=5))
            r_other = record_lockbox_peek("family_b", "runB", "PASS", log_path, weekly_quota=3, now_dt=base + timedelta(minutes=6))

            self.assertFalse(r1["quota_exceeded"])
            self.assertEqual(r1["used_this_week"], 1)
            self.assertEqual(r2["used_this_week"], 2)
            self.assertFalse(r3["quota_exceeded"])
            self.assertEqual(r3["used_this_week"], 3)
            self.assertEqual(r3["remaining"], 0)
            self.assertTrue(r4["quota_exceeded"])
            self.assertEqual(r4["used_this_week"], 4)
            self.assertFalse(r_other["quota_exceeded"])
            self.assertEqual(r_other["used_this_week"], 1)


if __name__ == "__main__":
    unittest.main()
