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


if __name__ == "__main__":
    unittest.main()
