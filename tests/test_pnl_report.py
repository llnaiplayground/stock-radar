# -*- coding: utf-8 -*-
"""Unit tests for pnl_report.py (100% offline mocked, zero real balances or secrets)."""

import json
import os
import tempfile
import unittest
from datetime import date, datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pnl_report as pr

HK_TZ = ZoneInfo("Asia/Hong_Kong")


class TestPnlReport(unittest.TestCase):
    def test_fifo_matching_partial_order_fee_allocation_and_cross_month(self):
        # BUY order O1 split into two fills (60 + 40 = 100 shares), total fee HK$50 -> allocates 30 + 20
        # Cross-month: bought 2026-11-25, sold 2026-12-10
        fills = [
            {
                "deal_id": "d1", "order_id": "O1", "market": "HK", "currency": "HKD",
                "ticker": "00100.HK", "name": "TEST-HK", "side": "BUY",
                "qty": 60.0, "price": 100.0, "ts_hk": datetime(2026, 11, 25, 10, 0, tzinfo=HK_TZ),
                "trade_date": "2026-11-25",
            },
            {
                "deal_id": "d2", "order_id": "O1", "market": "HK", "currency": "HKD",
                "ticker": "00100.HK", "name": "TEST-HK", "side": "BUY",
                "qty": 40.0, "price": 105.0, "ts_hk": datetime(2026, 11, 25, 10, 1, tzinfo=HK_TZ),
                "trade_date": "2026-11-25",
            },
            {
                "deal_id": "d3", "order_id": "O2", "market": "HK", "currency": "HKD",
                "ticker": "00100.HK", "name": "TEST-HK", "side": "SELL",
                "qty": 80.0, "price": 120.0, "ts_hk": datetime(2026, 12, 10, 14, 0, tzinfo=HK_TZ),
                "trade_date": "2026-12-10",
            },
            # US trade inside Dec
            {
                "deal_id": "d4", "order_id": "O3", "market": "US", "currency": "USD",
                "ticker": "AAPL", "name": "Apple", "side": "BUY",
                "qty": 10.0, "price": 200.0, "ts_hk": datetime(2026, 12, 2, 23, 0, tzinfo=HK_TZ),
                "trade_date": "2026-12-02",
            },
            {
                "deal_id": "d5", "order_id": "O4", "market": "US", "currency": "USD",
                "ticker": "AAPL", "name": "Apple", "side": "SELL",
                "qty": 10.0, "price": 220.0, "ts_hk": datetime(2026, 12, 12, 23, 0, tzinfo=HK_TZ),
                "trade_date": "2026-12-12",
            },
            # Open HK buy inside Dec (unmatched fee must appear in period_cash_fees & unmatched_buy_fees)
            {
                "deal_id": "d6", "order_id": "O5", "market": "HK", "currency": "HKD",
                "ticker": "02269.HK", "name": "OPEN-HK", "side": "BUY",
                "qty": 100.0, "price": 50.0, "ts_hk": datetime(2026, 12, 21, 13, 0, tzinfo=HK_TZ),
                "trade_date": "2026-12-21",
            },
        ]
        order_fees = {
            "O1": {"order_id": "O1", "currency": "HKD", "total_fee": 50.0, "breakdown": {"平台費": 15.0, "印花稅": 35.0}},
            "O2": {"order_id": "O2", "currency": "HKD", "total_fee": 40.0, "breakdown": {"平台費": 15.0, "印花稅": 25.0}},
            "O3": {"order_id": "O3", "currency": "USD", "total_fee": 2.0, "breakdown": {"平台費": 1.0, "佣金": 1.0}},
            "O4": {"order_id": "O4", "currency": "USD", "total_fee": 3.0, "breakdown": {"平台費": 1.0, "佣金": 1.0, "美股監管費": 1.0}},
            "O5": {"order_id": "O5", "currency": "HKD", "total_fee": 25.0, "breakdown": {"平台費": 15.0, "印花稅": 10.0}},
        }
        ledger = [
            {"ticker": "0100.HK", "entry_date": "2026-11-25", "exit_date": "2026-12-10", "source": "PERSONAL"},
            {"ticker": "AAPL", "entry_date": "2026-12-02", "exit_date": "2026-12-12", "source": "AI"},
        ]

        rep = pr.compute_fifo_pnl_report(
            fills=fills,
            order_fees=order_fees,
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
            period_key="2026-12",
            period_label="2026 年 12 月月報",
            ledger_trades=ledger,
            usd_to_hkd=7.8,
        )
        # HK FIFO: 60*100 + 20*105 = 8100 cost, 80*120 = 9600 proceeds -> gross = 1500
        # Buy fee alloc: 80 * (50/100) = 40; Sell fee: 40 -> total fee = 80; net = 1420
        hk_t = next(t for t in rep["trades"] if t["ticker"] == "00100.HK")
        self.assertEqual(hk_t["source"], "PERSONAL")
        self.assertEqual(hk_t["gross_pnl"], 1500.0)
        self.assertEqual(hk_t["buy_fee"], 40.0)
        self.assertEqual(hk_t["sell_fee"], 40.0)
        self.assertEqual(hk_t["net_pnl"], 1420.0)
        self.assertEqual(hk_t["hold_days"], 15)

        # US FIFO: gross = 200 USD, fee = 5 USD, net = 195 USD (= 1521 HKD)
        us_t = next(t for t in rep["trades"] if t["ticker"] == "AAPL")
        self.assertEqual(us_t["source"], "AI")
        self.assertEqual(us_t["net_pnl"], 195.0)
        self.assertEqual(us_t["net_pnl_hkd"], 1521.0)

        # Totals & unmatched open buy fee (O5 = HK$25)
        self.assertEqual(rep["summary"]["net_pnl_hkd"], 1420.0 + 1521.0)
        self.assertEqual(rep["period_unmatched_buy_fees_hkd"], 25.0)
        # Cash fees in Dec = O2 (40) + O3 (2*7.8) + O4 (3*7.8) + O5 (25) = 104.0
        self.assertEqual(rep["period_cash_fees_hkd"], 104.0)
        self.assertEqual(rep["by_source"]["AI"]["count"], 1)
        self.assertEqual(rep["by_source"]["PERSONAL"]["count"], 1)

        # Write local HTML + CSV strictly into temp dir
        with tempfile.TemporaryDirectory() as tmp:
            paths = pr.write_local_pnl_reports(rep, reports_dir=tmp)
            self.assertTrue(os.path.exists(paths["html_path"]))
            self.assertTrue(os.path.exists(paths["csv_path"]))
            html_txt = open(paths["html_path"], encoding="utf-8").read()
            self.assertIn("00100.HK", html_txt)
            self.assertIn("印花稅", html_txt)
            tg_txt = pr.format_pnl_telegram_message(rep, html_filename=paths["html_path"])
            self.assertIn("真實淨賺蝕", tg_txt)
            self.assertIn("港股", tg_txt)
            self.assertIn("美股", tg_txt)

    def test_scheduled_pnl_reports_dedup_weekly_and_monthly(self):
        with tempfile.TemporaryDirectory() as tmp:
            st_p = os.path.join(tmp, "pnl_schedule_state.json")
            with patch.object(pr, "generate_pnl_report", return_value={"ok": True}) as mock_gen:
                # Saturday 09:15 HKT triggers weekly once
                dt_sat = datetime(2026, 12, 19, 9, 15, tzinfo=HK_TZ)
                r1 = pr.maybe_run_scheduled_pnl_reports(now_dt=dt_sat, state_path=st_p, reports_dir=tmp)
                r2 = pr.maybe_run_scheduled_pnl_reports(now_dt=dt_sat, state_path=st_p, reports_dir=tmp)
                self.assertTrue(r1["weekly_sent"])
                self.assertFalse(r1["monthly_sent"])
                self.assertFalse(r2["weekly_sent"])
                self.assertEqual(mock_gen.call_count, 1)

                # 2027-01-01 09:05 HKT triggers monthly (Dec 2026) once
                dt_jan1 = datetime(2027, 1, 1, 9, 5, tzinfo=HK_TZ)
                r3 = pr.maybe_run_scheduled_pnl_reports(now_dt=dt_jan1, state_path=st_p, reports_dir=tmp)
                r4 = pr.maybe_run_scheduled_pnl_reports(now_dt=dt_jan1, state_path=st_p, reports_dir=tmp)
                self.assertTrue(r3["monthly_sent"])
                self.assertFalse(r4["monthly_sent"])
                self.assertEqual(mock_gen.call_count, 2)

    def test_hub_store_ai_era_comparison_and_html_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            fees_p = os.path.join(tmp, "fees.json")
            fake_fills = [
                {
                    "deal_id": "d1", "order_id": "O1", "market": "HK", "currency": "HKD",
                    "ticker": "00700.HK", "name": "TENCENT", "side": "BUY", "qty": 100.0, "price": 300.0,
                    "ts_hk": datetime(2026, 1, 5, 10, 0, tzinfo=HK_TZ), "trade_date": "2026-01-05",
                },
                {
                    "deal_id": "d2", "order_id": "O2", "market": "HK", "currency": "HKD",
                    "ticker": "00700.HK", "name": "TENCENT", "side": "SELL", "qty": 100.0, "price": 290.0,
                    "ts_hk": datetime(2026, 1, 10, 14, 0, tzinfo=HK_TZ), "trade_date": "2026-01-10",
                },
                {
                    "deal_id": "d3", "order_id": "O3", "market": "US", "currency": "USD",
                    "ticker": "SMCI", "name": "SMCI", "side": "BUY", "qty": 10.0, "price": 20.0,
                    "ts_hk": datetime(2026, 12, 10, 23, 0, tzinfo=HK_TZ), "trade_date": "2026-12-10",
                },
                {
                    "deal_id": "d4", "order_id": "O4", "market": "US", "currency": "USD",
                    "ticker": "SMCI", "name": "SMCI", "side": "SELL", "qty": 10.0, "price": 25.0,
                    "ts_hk": datetime(2026, 12, 15, 23, 0, tzinfo=HK_TZ), "trade_date": "2026-12-15",
                },
            ]
            fake_fees = {
                "O1": {"order_id": "O1", "currency": "HKD", "total_fee": 50.0, "breakdown": {"印花稅": 30.0, "平台費": 20.0}},
                "O2": {"order_id": "O2", "currency": "HKD", "total_fee": 50.0, "breakdown": {"印花稅": 30.0, "平台費": 20.0}},
                "O3": {"order_id": "O3", "currency": "USD", "total_fee": 2.0, "breakdown": {"平台費": 2.0}},
                "O4": {"order_id": "O4", "currency": "USD", "total_fee": 2.0, "breakdown": {"平台費": 2.0}},
            }
            with patch.object(pr, "_select_active_account_id", return_value="DUMMY_ACC"), patch.object(
                pr, "fetch_fills_history_paginated", side_effect=lambda c, a, m, s, e, max_pages=40: [f for f in fake_fills if f["market"] == m and s <= f["ts_hk"] <= e]
            ), patch.object(pr, "fetch_order_fees_cached", return_value=fake_fees), patch.object(
                pr, "fetch_cash_logs_non_trade", return_value=[]
            ):
                res = pr.backfill_monthly_history(
                    start_month="2026-01",
                    end_date=date(2026, 12, 22),
                    include_current_week=True,
                    client=MagicMock(),
                    reports_dir=tmp,
                    fees_cache_path=fees_p,
                    open_hub=False,
                )

            self.assertEqual(len(res["months_done"]), 12)
            self.assertTrue(os.path.exists(res["hub_path"]))
            store = pr.load_reports_store(tmp)
            self.assertIn("2026-01", store["monthly"])
            self.assertIn("2026-12", store["monthly"])
            self.assertTrue(store["monthly"]["2026-12"]["is_mtd"])
            self.assertEqual(len(store["weekly"]), 1)

            cmp_d = res["ai_comparison"]
            self.assertEqual(cmp_d["pre_ai"]["count"], 1)
            self.assertEqual(cmp_d["post_ai"]["count"], 1)
            self.assertEqual(cmp_d["pre_ai"]["win_rate_pct"], 0.0)
            self.assertEqual(cmp_d["post_ai"]["win_rate_pct"], 100.0)

            with open(res["hub_path"], encoding="utf-8") as f:
                hub_txt = f.read()
            self.assertIn("chart-net-cum", hub_txt)
            self.assertIn("chart-activity-fee", hub_txt)
            self.assertIn("chart-wr-mkt", hub_txt)
            self.assertIn("12 個月趨勢", hub_txt)
            self.assertIn("每月報告", hub_txt)
            self.assertIn("每週報告", hub_txt)
            self.assertNotIn("<script src=", hub_txt)

    def test_order_roundtrip_fee_estimator_and_private_tg_reminder(self):
        # 1) HK round-trip fee (>= HK$36, ~0.38% incl. stamp duty)
        fe_hk = pr.estimate_order_roundtrip_fee("HK", 100, 100.0)
        self.assertEqual(fe_hk["currency"], "HK$")
        self.assertAlmostEqual(fe_hk["fee_native"], 38.0, places=1)
        self.assertIn("含0.2%印花稅", fe_hk["short_label"])

        # 2) US normal stock & <$10 low-price warning
        fe_us = pr.estimate_order_roundtrip_fee("US", 15, 162.0)
        self.assertEqual(fe_us["currency"], "US$")
        self.assertAlmostEqual(fe_us["fee_native"], 3.98, places=2)
        self.assertNotIn("<$10", fe_us["short_label"])

        fe_low = pr.estimate_order_roundtrip_fee("US", 500, 3.0)
        self.assertIn("<$10低價股費貴", fe_low["short_label"])

        # 3) Local cumulative fee reminder reads store outside repo and is idempotent
        with tempfile.TemporaryDirectory() as tmpdir:
            self.assertEqual(pr.format_telegram_fee_reminder_line(reports_dir=tmpdir), "")
            store = {
                "updated_at_hk": "2026-12-23 09:00 HKT",
                "monthly": {
                    "2026-01": {"period_cash_fees_hkd": 4200.0, "period_order_count": 30},
                    "2026-12": {"period_cash_fees_hkd": 1850.0, "period_order_count": 12},
                    "2025-12": {"period_cash_fees_hkd": 9999.0, "period_order_count": 50},
                },
                "weekly": {},
            }
            with open(os.path.join(tmpdir, "pnl_reports_store.json"), "w", encoding="utf-8") as f:
                json.dump(store, f)
            now_dt = datetime(2026, 12, 23, 18, 0, tzinfo=pr.HK_TZ)
            line = pr.format_telegram_fee_reminder_line(reports_dir=tmpdir, now_dt=now_dt)
            self.assertIn("HK$1,850", line)
            self.assertIn("2026 全年累計 HK$6,050", line)
            self.assertNotIn("9,999", line)

            appended = pr.append_local_fee_reminder("測試訊息", reports_dir=tmpdir, now_dt=now_dt)
            self.assertIn("費用紀律提醒", appended)
            # Idempotent
            self.assertEqual(pr.append_local_fee_reminder(appended, reports_dir=tmpdir, now_dt=now_dt), appended)

    def test_same_day_partial_sell_fills_aggregated_to_one_trade(self):
        fills = [
            {
                "deal_id": "b1", "order_id": "OB1", "market": "HK", "currency": "HKD",
                "ticker": "00165.HK", "name": "CHINA EB LTD", "side": "BUY",
                "qty": 12000.0, "price": 4.40, "ts_hk": datetime(2026, 12, 9, 10, 0, tzinfo=HK_TZ),
                "trade_date": "2026-12-09",
            },
            {
                "deal_id": "s1", "order_id": "OS1", "market": "HK", "currency": "HKD",
                "ticker": "00165.HK", "name": "CHINA EB LTD", "side": "SELL",
                "qty": 4000.0, "price": 4.37, "ts_hk": datetime(2026, 12, 9, 14, 0, tzinfo=HK_TZ),
                "trade_date": "2026-12-09",
            },
            {
                "deal_id": "s2", "order_id": "OS1", "market": "HK", "currency": "HKD",
                "ticker": "00165.HK", "name": "CHINA EB LTD", "side": "SELL",
                "qty": 2000.0, "price": 4.37, "ts_hk": datetime(2026, 12, 9, 14, 1, tzinfo=HK_TZ),
                "trade_date": "2026-12-09",
            },
            {
                "deal_id": "s3", "order_id": "OS2", "market": "HK", "currency": "HKD",
                "ticker": "00165.HK", "name": "CHINA EB LTD", "side": "SELL",
                "qty": 2000.0, "price": 4.36, "ts_hk": datetime(2026, 12, 9, 14, 2, tzinfo=HK_TZ),
                "trade_date": "2026-12-09",
            },
            {
                "deal_id": "s4", "order_id": "OS2", "market": "HK", "currency": "HKD",
                "ticker": "00165.HK", "name": "CHINA EB LTD", "side": "SELL",
                "qty": 2000.0, "price": 4.36, "ts_hk": datetime(2026, 12, 9, 14, 3, tzinfo=HK_TZ),
                "trade_date": "2026-12-09",
            },
            # Next-day sell must stay a separate logical trade
            {
                "deal_id": "s5", "order_id": "OS3", "market": "HK", "currency": "HKD",
                "ticker": "00165.HK", "name": "CHINA EB LTD", "side": "SELL",
                "qty": 2000.0, "price": 4.50, "ts_hk": datetime(2026, 12, 10, 10, 0, tzinfo=HK_TZ),
                "trade_date": "2026-12-10",
            },
        ]
        order_fees = {
            "OB1": {"order_id": "OB1", "currency": "HKD", "total_fee": 60.0, "breakdown": {"印花稅": 45.0, "平台費": 15.0}},
            "OS1": {"order_id": "OS1", "currency": "HKD", "total_fee": 30.0, "breakdown": {"印花稅": 20.0, "平台費": 10.0}},
            "OS2": {"order_id": "OS2", "currency": "HKD", "total_fee": 20.0, "breakdown": {"印花稅": 15.0, "平台費": 5.0}},
            "OS3": {"order_id": "OS3", "currency": "HKD", "total_fee": 15.0, "breakdown": {"印花稅": 10.0, "平台費": 5.0}},
        }
        ledger = [
            {"ticker": "0165.HK", "entry_date": "2026-12-09", "exit_date": "2026-12-09", "source": "AI"},
        ]
        rep = pr.compute_fifo_pnl_report(
            fills=fills,
            order_fees=order_fees,
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
            period_key="2026-12",
            period_label="2026 年 12 月月報",
            ledger_trades=ledger,
            usd_to_hkd=7.78,
        )
        # 4 same-day fills on 12-09 merged into 1 loss trade; 12-10 sell stays separate win trade
        self.assertEqual(rep["summary"]["count"], 2)
        self.assertEqual(rep["summary"]["wins"], 1)
        self.assertEqual(rep["summary"]["losses"], 1)
        self.assertEqual(rep["summary"]["win_rate_pct"], 50.0)
        self.assertEqual(rep["by_source"]["AI"]["count"], 2)

        t_day0 = next(t for t in rep["trades"] if t["exit_date"] == "2026-12-09")
        self.assertEqual(t_day0["fill_count"], 4)
        self.assertEqual(t_day0["qty"], 10000.0)
        # Buy notional: 10000 * 4.40 = 44000; Sell notional: 6000*4.37 + 4000*4.36 = 43660 -> gross = -340
        # Weighted avg exit = 43660 / 10000 = 4.366
        self.assertAlmostEqual(t_day0["exit_price"], 4.366, places=4)
        self.assertAlmostEqual(t_day0["gross_pnl"], -340.0, places=2)
        # Buy fee alloc: 50; Sell fee: 30 + 20 = 50 -> total fee = 100; net = -440
        self.assertAlmostEqual(t_day0["total_fee"], 100.0, places=2)
        self.assertAlmostEqual(t_day0["net_pnl"], -440.0, places=2)

        # Next-day trade: 2000 * (4.50 - 4.40) = +200; fee = 10 + 15 = 25; net = +175
        t_day1 = next(t for t in rep["trades"] if t["exit_date"] == "2026-12-10")
        self.assertEqual(t_day1["fill_count"], 1)
        self.assertEqual(t_day1["qty"], 2000.0)
        self.assertAlmostEqual(t_day1["net_pnl"], 175.0, places=2)
        self.assertAlmostEqual(rep["summary"]["net_pnl_hkd"], -265.0, places=2)

    def test_hk_alias_matching_and_5d_lookback_for_auto_sync(self):
        import futu_mcp_client as fmc
        import grok_bridge as gb

        ref_dt = datetime(2026, 12, 29, 17, 0, tzinfo=HK_TZ)
        fake_grok_hist = [
            {"date": "2026-12-25", "ticker": "BAH", "verdict": "BUY"},
            {"date": "2026-12-28", "ticker": "2018.HK", "verdict": "BUY"},
            {"date": "2026-12-20", "ticker": "OLD.US", "verdict": "BUY"},
        ]
        with patch.object(gb, "load_grok_decisions_history", return_value=fake_grok_hist), patch(
            "gemini_advisor.load_antigravity_decisions_history", return_value=[]
        ):
            tks = gb._recent_ai_buy_tickers(ref_dt=ref_dt)
        # 5-day lookback catches Christmas 12-25 BAH, and expands 2018.HK <-> 02018.HK
        self.assertIn("BAH", tks)
        self.assertIn("2018.HK", tks)
        self.assertIn("02018.HK", tks)
        self.assertNotIn("OLD.US", tks)

        fake_snap = {
            "cash_ratio_pct": 12.5,
            "holdings": [
                {
                    "ticker": "02018.HK", "market": "HK", "name": "AAC TECH",
                    "weight_pct": 4.4, "current_price": 35.8, "active_orders": [],
                }
            ],
        }
        fake_fills = [
            {"ticker": "02018.HK", "market": "HK", "name": "AAC TECH", "side": "BUY", "avg_price": 35.5}
        ]
        with patch.object(fmc, "fetch_sanitized_portfolio_snapshot", return_value=fake_snap), patch.object(
            fmc, "fetch_today_fills", return_value=fake_fills
        ):
            res = fmc.build_futu_sync_block_from_mcp(client=MagicMock(), ai_buy_tickers={"2018.HK"}, now_dt=ref_dt)
        self.assertIn("| AI | 富途雲端MCP自動同步買入", res["block_text"])


if __name__ == "__main__":
    unittest.main()
