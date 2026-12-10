import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import radar_excellence as rex

HK_TZ = ZoneInfo("Asia/Hong_Kong")


class TestRadarExcellence(unittest.TestCase):
    def test_extract_digest_section5_and_contract_qa(self):
        sample_digest = (
            "=== STOCK-RADAR AI DIGEST ===\n"
            "[4. 港股日線順勢精選]\n暫無\n\n"
            "[5. 我的現有持倉技術防守位 (含轉弱股)]\n"
            "1. COST(Costco) | 現價:1081.25 | 總分:1.5/10\n"
            "2. 2800.HK(盈富基金) | 現:22.66 | [✅趨勢正常]\n"
        )
        tks = rex._extract_digest_section5_tickers(sample_digest)
        self.assertEqual(tks, {"COST", "2800.HK"})

        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, "ai_digest.txt"), "w", encoding="utf-8") as f:
                f.write(sample_digest)
            with open(os.path.join(tmpdir, "GROK_SYSTEM_PROMPT.md"), "w", encoding="utf-8") as f:
                f.write("🎯即食優先 [FUTU_SYNC_FOR_ANTIGRAVITY] 一票否決 最低回報 live_signals.txt")
            wf_dir = os.path.join(tmpdir, ".github", "workflows")
            os.makedirs(wf_dir, exist_ok=True)
            with open(os.path.join(wf_dir, "hk_intraday.yml"), "w", encoding="utf-8") as f:
                f.write('TELEGRAM_ENABLED: "false"\n')

            with patch("daily_scanner.MY_HOLDINGS_US", ["COST"]), patch(
                "daily_scanner.MY_HOLDINGS_HK", ["02800.HK"]
            ), patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}, clear=False):
                checks = rex.run_coordination_qa(
                    base_dir=tmpdir,
                    check_network=False,
                    now_dt=datetime(2026, 12, 10, 14, 0, tzinfo=HK_TZ),
                )

        by_id = {c["id"]: c for c in checks}
        self.assertEqual(by_id["holdings_sync"]["status"], "PASS")
        self.assertEqual(by_id["grok_contract"]["status"], "PASS")

    def test_repo_quality_filter_rejects_crypto_and_sanitizes_email(self):
        crypto_repo = {
            "full_name": "degen/solana-sniper-bot",
            "description": "Fastest solana memecoin sniper bot with backtest",
            "stargazers_count": 900,
            "pushed_at": "2026-12-01T00:00:00Z",
            "archived": False,
            "fork": False,
        }
        dummy_contact = "dev" + "@" + "quant.org"
        quant_repo = {
            "full_name": "quant-lab/sec-form4-insider-alpha",
            "description": f"Python SEC EDGAR Form 4 insider trading factor backtest for US equities. Contact {dummy_contact}",
            "stargazers_count": 420,
            "pushed_at": "2026-12-05T00:00:00Z",
            "archived": False,
            "fork": False,
            "topics": ["stocks", "backtest", "sec-edgar"],
        }
        self.assertFalse(rex._is_high_quality_stock_repo(crypto_repo))
        self.assertTrue(rex._is_high_quality_stock_repo(quant_repo))

        fake_resp = MagicMock(status_code=200)
        fake_resp.json.return_value = {"items": [crypto_repo, quant_repo]}
        with patch.object(rex.requests, "get", return_value=fake_resp):
            found = rex.scout_opensource_alpha(max_themes=1, now_dt=datetime(2026, 12, 10, 14, 0, tzinfo=HK_TZ))

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["full_name"], "quant-lab/sec-form4-insider-alpha")
        self.assertNotIn(dummy_contact, found[0]["description"])

    def test_quiet_hours_and_weekday_silent_vs_weekly_digest_and_html_panel(self):
        sample_report = {
            "checked_at": "2026-12-12 09:05 HKT",
            "overall_status": "PASS",
            "static_security_status": "PASS",
            "static_security_findings": 0,
            "qa_checks": [{"id": "grok_contract", "label": "Grok契約", "status": "PASS", "detail": "全數對齊"}],
            "hygiene_checks": [],
            "discoveries": [
                {
                    "theme_id": "insider_smart_money",
                    "theme_title": "🕵️ 內部人與機構聰明錢",
                    "full_name": "quant-lab/sec-form4-insider-alpha",
                    "html_url": "https://github.com/quant-lab/sec-form4-insider-alpha",
                    "stars": 420,
                    "pushed_at": "2026-12-05",
                    "description": "SEC Form 4 insider backtest",
                    "complement": "過濾假突破",
                    "backtest_idea": "疊加美股 RS63+VCP 回測",
                }
            ],
        }
        btn_cls, btn_txt, body_html = rex.render_excellence_panel_html(sample_report)
        self.assertEqual(btn_cls, "btn-sec-pass")
        self.assertIn("開源雷達：正常", btn_txt)
        self.assertIn("quant-lab/sec-form4-insider-alpha", body_html)

        with tempfile.TemporaryDirectory() as tmpdir:
            st_file = os.path.join(tmpdir, "exc_state.json")
            with patch.object(rex, "_post_telegram_message", return_value=True) as mock_tg:
                # 1) 凌晨 02:00 HKT 靜音期絕不發送
                sent_quiet = rex.maybe_send_excellence_telegram(
                    sample_report,
                    is_weekly_digest=True,
                    state_path=st_file,
                    now_dt=datetime(2026, 12, 12, 2, 0, tzinfo=HK_TZ),
                )
                self.assertFalse(sent_quiet)
                # 2) 平日 PASS 狀態保持靜音免打擾
                sent_weekday_ok = rex.maybe_send_excellence_telegram(
                    sample_report,
                    is_weekly_digest=False,
                    state_path=st_file,
                    now_dt=datetime(2026, 12, 10, 14, 0, tzinfo=HK_TZ),
                )
                self.assertFalse(sent_weekday_ok)
                # 3) 週六 09:05 HKT 發送週報且同日去重
                sent_sat_1 = rex.maybe_send_excellence_telegram(
                    sample_report,
                    is_weekly_digest=True,
                    state_path=st_file,
                    now_dt=datetime(2026, 12, 12, 9, 5, tzinfo=HK_TZ),
                )
                sent_sat_2 = rex.maybe_send_excellence_telegram(
                    sample_report,
                    is_weekly_digest=True,
                    state_path=st_file,
                    now_dt=datetime(2026, 12, 12, 10, 5, tzinfo=HK_TZ),
                )
                self.assertTrue(sent_sat_1)
                self.assertFalse(sent_sat_2)
                self.assertEqual(mock_tg.call_count, 1)


if __name__ == "__main__":
    unittest.main()
