import os
import tempfile
import unittest

import trade_ledger as tl


class TestTradeLedger(unittest.TestCase):
    def test_record_close_and_evaluate_showcase(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = os.path.join(tmpdir, "trades_ledger.csv")
            t1 = tl.record_trade(
                ticker="GMAB",
                entry_price=56.0,
                weight_pct=10.0,
                stop_price=53.0,
                strategy="US_RS63_VCP",
                name="Genmab",
                entry_date="2026-12-09",
                csv_path=csv_path,
            )
            t2 = tl.record_trade(
                ticker="06078",
                entry_price=10.0,
                weight_pct=10.0,
                stop_price=9.2,
                strategy="HK_4GATE",
                name="海吉亞醫療",
                entry_date="2026-12-09",
                csv_path=csv_path,
            )
            self.assertEqual(t1["trade_id"], "T001")
            self.assertEqual(t2["ticker"], "6078.HK")

            tl.close_trade("T001", exit_price=61.6, exit_date="2026-12-19", csv_path=csv_path)
            trades = tl.load_trades(csv_path)
            summary = tl.evaluate_showcase(trades, {"6078.HK": 11.0})

            self.assertEqual(summary["closed_count"], 1)
            self.assertEqual(summary["open_count"], 1)
            # T001: +10% * 10% = +1.0%; T002: +10% * 10% = +1.0% -> total +2.0%
            self.assertEqual(summary["closed_weighted_return_pct"], 1.0)
            self.assertEqual(summary["open_weighted_return_pct"], 1.0)
            self.assertEqual(summary["total_weighted_return_pct"], 2.0)
            self.assertEqual(summary["win_rate_pct"], 100.0)

            html_out = tl.render_showcase_html(summary, "2026-12-19 16:00 HKT")
            self.assertIn("6078.HK", html_out)
            self.assertIn("GMAB", html_out)
            self.assertIn("<b>GMAB</b> <span style='color:#8b949e;'>Genmab</span>", html_out)
            self.assertIn("<th>標的</th><th>策略</th><th>持有期</th>", html_out)
            self.assertIn("+2.00%", html_out)

    def test_empty_ledger_renders_placeholder_cleanly(self):
        summary = tl.evaluate_showcase([], {})
        self.assertEqual(summary["open_count"], 0)
        self.assertEqual(summary["closed_count"], 0)
        html_out = tl.render_showcase_html(summary, "2026-12-09 12:00 HKT")
        self.assertIn("待錄入第一筆跟從雷達的新開倉交易", html_out)

    def test_ai_and_personal_trades_are_separated_and_compared_in_showcase(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = os.path.join(tmpdir, "trades_ledger.csv")
            tl.record_trade(
                ticker="GMAB",
                entry_price=50.0,
                weight_pct=10.0,
                strategy="US_RS63_VCP",
                source="AI",
                csv_path=csv_path,
            )
            p_row = tl.record_trade(
                ticker="SHAZ",
                entry_price=25.0,
                weight_pct=10.0,
                strategy="私人波段",
                source="PERSONAL",
                csv_path=csv_path,
            )
            self.assertEqual(p_row["source"], "PERSONAL")

            trades = tl.load_trades(csv_path)
            # GMAB +10% (AI +1.0% contrib), SHAZ -4% (PERSONAL -0.4% contrib)
            summary = tl.evaluate_showcase(trades, {"GMAB": 55.0, "SHAZ": 24.0})

            # 預設頂層只計入 AI 交易，完全不受私人倉影響
            self.assertEqual(summary["open_count"], 1)
            self.assertEqual(summary["total_weighted_return_pct"], 1.0)
            self.assertEqual(summary["personal"]["open_count"], 1)
            self.assertEqual(summary["personal"]["total_weighted_return_pct"], -0.4)

            html_out = tl.render_showcase_html(summary, "2026-12-11 09:50 HKT")
            self.assertIn("🤖 AI 建議實戰 (1)", html_out)
            self.assertIn("👤 私人自主決定 (1)", html_out)
            self.assertIn("⚖️ AI vs 私人 PK 比較", html_out)
            self.assertIn("目前領先：🤖 AI 建議實戰", html_out)

            # 測試手動改標 tag_trade_source
            flipped = tl.tag_trade_source(p_row["trade_id"], "AI", csv_path=csv_path)
            self.assertEqual(flipped["source"], "AI")

    def test_personal_trading_habit_audit_detects_pros_risks_and_renders_tab(self):
        trades = [
            # AI 穩健半倉 + 貼線
            {
                "trade_id": "T1", "market": "US", "ticker": "DAL", "name": "Delta Air Lines",
                "strategy": "US_First2H", "source": "AI", "entry_date": "2026-12-11",
                "entry_price": 84.0, "weight_pct": 5.0, "stop_price": 78.0,
                "exit_date": "", "exit_price": None, "notes": "首2H建議", "status": "OPEN",
            },
            # 私人過緊止蝕 (-1.0%) + 逆否決
            {
                "trade_id": "T2", "market": "HK", "ticker": "6862.HK", "name": "海底撈",
                "strategy": "波段", "source": "PERSONAL", "entry_date": "2026-12-11",
                "entry_price": 10.0, "weight_pct": 8.0, "stop_price": 9.9,
                "exit_date": "", "exit_price": None, "notes": "逆否決自行買入", "status": "OPEN",
            },
            # 私人過闊止蝕 (-12.8%) + 高追 (>+10%) + 同航空板塊重疊 0293.HK
            {
                "trade_id": "T3", "market": "HK", "ticker": "0100.HK", "name": "MINIMAX-W",
                "strategy": "波段", "source": "PERSONAL", "entry_date": "2026-12-16",
                "entry_price": 200.0, "weight_pct": 9.0, "stop_price": 174.4,
                "exit_date": "", "exit_price": None, "notes": "自主高追", "status": "OPEN",
            },
            {
                "trade_id": "T4", "market": "HK", "ticker": "0293.HK", "name": "國泰航空",
                "strategy": "波段", "source": "PERSONAL", "entry_date": "2026-12-11",
                "entry_price": 14.5, "weight_pct": 11.3, "stop_price": 13.5,
                "exit_date": "", "exit_price": None, "notes": "未經建議自主買入", "status": "OPEN",
            },
        ]
        price_map = {"DAL": 80.0, "6862.HK": 10.2, "0100.HK": 212.0, "0293.HK": 14.8}
        entry_sma20_map = {
            "DAL": {"2026-12-11": 82.0},       # +2.4% 貼線
            "6862.HK": {"2026-12-11": 9.8},    # +2.0% 貼線
            "0100.HK": {"2026-12-16": 150.0},  # +33.3% 高追
            "0293.HK": {"2026-12-11": 13.0},   # +11.5% 高追
        }
        red_dates = {"US": {"2026-12-11"}, "HK": {"2026-12-11", "2026-12-16"}}
        grok_decisions = [{"date": "2026-12-11", "ticker": "6862.HK", "verdict": "VETO"}]

        habit_ctx = {
            "entry_sma20_map": entry_sma20_map,
            "red_regime_dates": red_dates,
            "grok_decisions": grok_decisions,
        }
        summary = tl.evaluate_showcase(trades, price_map, habit_context=habit_ctx)
        ha = summary["habit_audit"]
        by_id = {c["id"]: c for c in ha["checks"]}

        # 1) 100% 止蝕覆蓋列為優點 + 同時標出過緊與偏闊
        self.assertEqual(by_id["stop_hygiene"]["status"], "WARN")
        self.assertIn("6862.HK", by_id["stop_hygiene"]["verdict"])
        self.assertIn("0100.HK", by_id["stop_hygiene"]["verdict"])
        self.assertTrue(any("100%" in s for s in ha["strengths"]))

        # 2) 0100.HK 單筆風險 9% * 12.8% = 1.152% > 1.05% 紅線
        self.assertEqual(by_id["sizing_risk"]["status"], "ALERT")
        self.assertIn("0100.HK", by_id["sizing_risk"]["verdict"])

        # 3) 高追佔比 2/3 >= 50% -> WARN
        self.assertEqual(by_id["entry_chase_vs_pullback"]["status"], "WARN")

        # 4) 紅燈期私人逆勢 3 筆均倉 > 7% -> WARN
        self.assertEqual(by_id["regime_discipline"]["status"], "WARN")

        # 5) 逆否決 6862.HK 納入追蹤
        self.assertIn("逆Grok否決 1筆", by_id["payoff_and_veto_pk"]["metric"])

        # 6) 航空/旅遊 合併倉位 0293.HK(11.3%) + DAL(5.0%) = 16.3% > 15%
        self.assertEqual(by_id["sector_concentration"]["status"], "WARN")
        self.assertIn("航空/旅遊 16.3%", by_id["sector_concentration"]["metric"])

        # 7) 網頁分頁渲染含 sc-btn-HABITS / sc-pane-HABITS
        html_out = tl.render_showcase_html(summary, "2026-12-17 12:00 HKT")
        self.assertIn("sc-btn-HABITS", html_out)
        self.assertIn("sc-pane-HABITS", html_out)
        self.assertIn("🧠 個人習慣與利弊體檢", html_out)
        self.assertIn("航空/旅遊 16.3%", html_out)

    def test_format_sector_overlap_digest_line_soft_warning_levels(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = os.path.join(tmpdir, "trades.csv")
            # 1) 超過 22% 軟提醒線（嚴禁一票否決）
            t1 = tl.record_trade(
                ticker="SMCI", entry_price=22.5, weight_pct=10.0, stop_price=20.8,
                strategy="US_First2H", name="Super Micro", entry_date="2026-12-16",
                source="AI", csv_path=csv_path,
            )
            tl.record_trade(
                ticker="0100.HK", entry_price=201.8, weight_pct=13.5, stop_price=175.9,
                strategy="波段", name="MINIMAX-W", entry_date="2026-12-16",
                source="PERSONAL", csv_path=csv_path,
            )
            line_alert = tl.format_sector_overlap_digest_line(ledger_path=csv_path)
            self.assertIn("⚠️ AI/算力/半導體 合計 23.5%", line_alert)
            self.assertIn("嚴禁單因重疊一票否決", line_alert)

            # 2) 平倉其中一筆後降回 13.5% (<=15%) -> 不輸出雜訊
            tl.close_trade(t1["trade_id"], exit_price=25.4, exit_date="2026-12-18", csv_path=csv_path)
            line_clean = tl.format_sector_overlap_digest_line(ledger_path=csv_path)
            self.assertEqual(line_clean, "")

    def test_sector_mapping_avoids_false_other_stocks_overlap_alert(self):
        self.assertEqual(tl._infer_trade_sector("2018.HK"), "消費電子/光學")
        self.assertEqual(tl._infer_trade_sector("BAH"), "電力/工業/國防")
        self.assertEqual(tl._infer_trade_sector("VNT"), "電力/工業/國防")
        self.assertEqual(tl._infer_trade_sector("TGT"), "消費/零售/餐飲")
        self.assertEqual(tl._infer_trade_sector("FIGS"), "消費/零售/餐飲")
        self.assertEqual(tl._infer_trade_sector("NTSK"), "互聯網/軟件/金融")
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = os.path.join(tmp, "ledger.csv")
            tl.record_trade(
                ticker="ZZZZ", entry_price=10.0, weight_pct=15.0, stop_price=9.0,
                strategy="US_Daily", name="Unclassified A", entry_date="2026-12-01",
                source="AI", csv_path=csv_path,
            )
            tl.record_trade(
                ticker="YYYY", entry_price=10.0, weight_pct=15.0, stop_price=9.0,
                strategy="US_Daily", name="Unclassified B", entry_date="2026-12-01",
                source="AI", csv_path=csv_path,
            )
            self.assertEqual(tl.format_sector_overlap_digest_line(ledger_path=csv_path), "")

    def test_wide_stops_lists_all_four_widest_first(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = os.path.join(tmpdir, "trades.csv")
            for tk, ep, sp in [
                ("SHAZ", 100.0, 87.86),     # -12.1%
                ("0100.HK", 100.0, 87.17),  # -12.8%
                ("GKOS", 100.0, 88.64),     # -11.4%
                ("MRNA", 246.6, 212.0),     # -14.0%
            ]:
                tl.record_trade(
                    ticker=tk, entry_price=ep, weight_pct=6.0, stop_price=sp,
                    strategy="波段", name=tk, entry_date="2026-12-18",
                    source="PERSONAL", csv_path=csv_path,
                )
            audit = tl.analyze_personal_trading_habits(tl.load_trades(csv_path), {})
            wide_risk = [r for r in (audit.get("risks") or []) if "偏闊(>10%)" in r]
            self.assertTrue(wide_risk)
            msg = wide_risk[0]
            for tk in ("MRNA", "0100.HK", "SHAZ", "GKOS"):
                self.assertIn(tk, msg)
            self.assertLess(msg.index("MRNA"), msg.index("0100.HK"))
            self.assertLess(msg.index("0100.HK"), msg.index("GKOS"))


if __name__ == "__main__":
    unittest.main()
