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
            "habit_audit": {
                "summary_line": "樣本 11 筆（私人 5 ／ AI 6，早期觀察<20筆）｜止蝕覆蓋 100%",
                "sample_maturity": "早期觀察（累計 11/20 筆）",
                "strengths": ["止蝕執行力滿分（100% 持倉皆設硬止蝕）"],
                "risks": ["航空/旅遊 合計 16.3% 留意同板塊重疊"],
            },
        }
        btn_cls, btn_txt, body_html = rex.render_excellence_panel_html(sample_report)
        self.assertEqual(btn_cls, "btn-sec-pass")
        self.assertIn("開源雷達：正常", btn_txt)
        self.assertIn("quant-lab/sec-form4-insider-alpha", body_html)
        self.assertIn("個人買賣習慣與利弊體檢", body_html)
        self.assertIn("止蝕執行力滿分", body_html)

        md_out = rex.render_excellence_markdown(sample_report)
        self.assertIn("每週個人買賣習慣與利弊體檢", md_out)
        self.assertIn("航空/旅遊 合計 16.3%", md_out)

        tg_weekly = rex.format_excellence_telegram_message(sample_report, is_weekly_digest=True)
        self.assertIn("🧠 【3. 每週個人買賣習慣與利弊覆盤】", tg_weekly)
        self.assertIn("止蝕覆蓋 100%", tg_weekly)
        self.assertNotIn("C:\\Users", tg_weekly)
        self.assertNotIn("$", tg_weekly)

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

    def test_evaluate_grok_decision_scorecard_tracks_buy_winrate_and_veto_saves(self):
        decisions = [
            # BUY #1: 5日後由 100 升至 112 (+12% 勝)
            {"date": "2026-12-01", "ticker": "MWH", "price": 100.0, "verdict": "BUY", "reason_cat": "CLEAN"},
            # BUY #2: 5日後由 50 跌至 48 (-4% 負)
            {"date": "2026-12-01", "ticker": "NOV", "price": 50.0, "verdict": "SWITCH", "reason_cat": "CLEAN"},
            # VETO #1: 否決後 5 日暴跌至 82 (-18% 成功避雷!)
            {"date": "2026-12-01", "ticker": "ACN", "price": 100.0, "verdict": "VETO", "reason_cat": "EARNINGS"},
            # VETO #2: 否決後 5 日大升至 109 (+9% 疑似過度保守錯殺!)
            {"date": "2026-12-01", "ticker": "FIGS", "price": 100.0, "verdict": "VETO", "reason_cat": "REGIME"},
            # PENDING: 啱啱今日記錄未滿 5 日
            {"date": "2026-12-11", "ticker": "PCOR", "price": 79.0, "verdict": "BUY", "reason_cat": "CLEAN"},
        ]
        post_prices = {
            "MWH": [("2026-12-02", 102), ("2026-12-03", 105), ("2026-12-04", 108), ("2026-12-07", 110), ("2026-12-08", 112.0)],
            "NOV": [("2026-12-02", 49.5), ("2026-12-03", 49.0), ("2026-12-04", 48.5), ("2026-12-07", 48.2), ("2026-12-08", 48.0)],
            "ACN": [("2026-12-02", 95), ("2026-12-03", 90), ("2026-12-04", 86), ("2026-12-07", 84), ("2026-12-08", 82.0)],
            "FIGS": [("2026-12-02", 101), ("2026-12-03", 103), ("2026-12-04", 105), ("2026-12-07", 107), ("2026-12-08", 109.0)],
            "PCOR": [("2026-12-11", 79.0)],
        }
        sc = rex.evaluate_grok_decision_scorecard(
            decisions=decisions,
            post_price_map=post_prices,
            current_price_map={},
            check_network=False,
            now_dt=datetime(2026, 12, 11, 9, 0, tzinfo=HK_TZ),
        )
        self.assertEqual(sc["total_logged"], 5)
        self.assertEqual(sc["pending_count"], 1)
        self.assertEqual(sc["buy_matured"], 2)
        self.assertAlmostEqual(sc["buy_win_rate_pct"], 50.0)
        self.assertAlmostEqual(sc["buy_pf"], 3.0)  # +12% / |-4%| = 3.0
        self.assertEqual(sc["veto_matured"], 2)
        self.assertAlmostEqual(sc["veto_save_rate_pct"], 50.0)
        self.assertEqual(len(sc["missed_winners"]), 1)
        self.assertEqual(sc["missed_winners"][0]["ticker"], "FIGS")

    def test_scorecard_three_bucket_crash_vs_neutral_and_strict_trading_day_horizons(self):
        # 驗證：1) 橫行悶股 (+1.5% / -1.5%) 計入 neutral 不充數真避大雷
        #       2) 盤中曾插穿 -7% (如 -8.5%) 但收市反彈至 -1.0%，仍計入真避大雷
        #       3) 聖誕假期過咗 6 日曆日但僅 3 交易日，絕不提早結算（必須 pending）
        #       4) 美日線 21d 滿 5 交易日只過初檢，終審 horizon_final 仍 pending
        grok_decs = [
            {"date": "2026-12-01", "ticker": "FLAT", "price": 100.0, "verdict": "VETO", "reason_cat": "REGIME"},
            {"date": "2026-12-01", "ticker": "DIPR", "price": 100.0, "verdict": "VETO", "reason_cat": "EARNINGS"},
            {"date": "2026-12-01", "ticker": "BULL", "price": 100.0, "verdict": "VETO", "reason_cat": "ORDERBOOK"},
            {"date": "2026-12-21", "ticker": "HLDY", "price": 50.0, "verdict": "VETO", "reason_cat": "OFFERING"},
            {"date": "2026-12-21", "ticker": "INPR", "price": 100.0, "verdict": "BUY", "reason_cat": "CLEAN"},
        ]
        ag_decs = [
            {"date": "2026-12-21", "ticker": "INPR", "price": 100.0, "verdict": "BUY", "reason": "NEWS_CLEAR"},
            {"date": "2026-12-21", "ticker": "HLDY", "price": 50.0, "verdict": "VETO", "reason": "配股稀釋"},
        ]
        post_prices = {
            # (date, close, low)
            "FLAT": [
                ("2026-12-02", 99.0, 98.5), ("2026-12-03", 100.5, 99.0),
                ("2026-12-04", 101.0, 99.5), ("2026-12-07", 98.5, 97.8), ("2026-12-08", 98.5, 98.0),
            ],
            "DIPR": [
                ("2026-12-02", 94.0, 91.5), ("2026-12-03", 96.0, 93.0),
                ("2026-12-04", 97.5, 95.5), ("2026-12-07", 98.0, 96.0), ("2026-12-08", 99.0, 97.5),
            ],
            "BULL": [
                ("2026-12-02", 101.0, 100.0), ("2026-12-03", 103.0, 100.5),
                ("2026-12-04", 105.0, 102.0), ("2026-12-07", 106.0, 103.0), ("2026-12-08", 107.0, 104.0),
            ],
            # Only 3 trading days despite 6 calendar days elapsed (2026-12-21 -> 2026-12-27)
            "HLDY": [("2026-12-22", 49.0, 48.5), ("2026-12-23", 48.0, 47.5), ("2026-12-24", 49.5, 48.0)],
            "INPR": [("2026-12-22", 101.0, 99.5), ("2026-12-23", 102.0, 100.5), ("2026-12-24", 103.0, 101.5)],
        }
        sc = rex.evaluate_grok_decision_scorecard(
            decisions=grok_decs,
            post_price_map=post_prices,
            current_price_map={"HLDY": 40.0},
            check_network=False,
            now_dt=datetime(2026, 12, 27, 9, 0, tzinfo=HK_TZ),
        )
        self.assertEqual(sc["veto_matured"], 3)  # HLDY 必須仍未結算
        self.assertEqual(sc["pending_count"], 2)  # HLDY + INPR
        self.assertEqual(sc["veto_crash_avoided"], 1)  # 只有 DIPR (盤中 -8.5%)
        self.assertEqual(sc["veto_neutral_count"], 1)  # FLAT (-1.5%)
        self.assertEqual(sc["veto_missed_count"], 1)   # BULL (+7.0%)
        self.assertEqual(sc["veto_by_source"]["regime_veto"]["neutral"], 1)
        self.assertEqual(sc["veto_by_source"]["stock_veto"]["crash_avoided"], 1)
        self.assertEqual(sc["veto_by_source"]["stock_veto"]["missed"], 1)
        self.assertEqual(sc["buy_interim_count"], 1)
        self.assertAlmostEqual(sc["buy_interim_avg_ret_pct"], 3.0)
        # 終審 21d 尚未有任何到期項目
        self.assertEqual(sc["horizon_final"]["veto_matured"], 0)
        self.assertEqual(sc["horizon_final"]["veto_pending"], 4)

        ag_sc = rex.evaluate_grok_decision_scorecard(
            decisions=ag_decs,
            post_price_map=post_prices,
            check_network=False,
            now_dt=datetime(2026, 12, 27, 9, 0, tzinfo=HK_TZ),
        )
        h2h = rex.evaluate_head_to_head_pk(
            grok_decisions=grok_decs,
            ag_decisions=ag_decs,
            post_price_map=post_prices,
            check_network=False,
            now_dt=datetime(2026, 12, 27, 9, 0, tzinfo=HK_TZ),
        )
        self.assertEqual(h2h["overlap_start"], "2026-12-21")
        self.assertEqual(h2h["grok"]["logged"], 2)
        self.assertEqual(h2h["antigravity"]["logged"], 2)
        self.assertEqual(h2h["antigravity"]["ge1d"]["buy_n"], 1)

        rep = {
            "checked_at": "2026-12-27 09:05 HKT",
            "overall_status": "PASS",
            "static_security_status": "PASS",
            "static_security_findings": 0,
            "qa_checks": [],
            "hygiene_checks": [],
            "grok_scorecard": sc,
            "antigravity_scorecard": ag_sc,
            "head_to_head_pk": h2h,
            "habit_audit": {},
            "discoveries": [],
        }
        _, _, panel_html = rex.render_excellence_panel_html(rep)
        self.assertIn("真避大雷", panel_html)
        self.assertIn("悶股", panel_html)
        self.assertIn("同場公平 PK", panel_html)
        self.assertIn("2026-12-21", panel_html)
        self.assertNotIn("$", panel_html)

        tg_msg = rex.format_excellence_telegram_message(rep, is_weekly_digest=True)
        self.assertIn("真避大雷", tg_msg)
        self.assertIn("悶股", tg_msg)
        self.assertIn("同場公平 PK", tg_msg)
        self.assertNotIn("$", tg_msg)

    def test_weekly_missed_review_renders_in_digest_md_and_panel_only_weekly(self):
        rep = {
            "checked_at": "2027-01-02 09:05 HKT",
            "overall_status": "PASS",
            "static_security_status": "PASS",
            "static_security_findings": 0,
            "qa_checks": [],
            "hygiene_checks": [],
            "grok_scorecard": {},
            "antigravity_scorecard": {},
            "head_to_head_pk": {},
            "habit_audit": {},
            "weekly_missed_review": {
                "date_range": "2026-12-28..2026-12-31",
                "total_missed": 12,
                "cause_breakdown": [
                    {"gate_code": "GATE_2_TECH_SCORE", "gate_label": "② 技術濾網：T-1趨勢/量比未達起爆線", "count": 7, "share_pct": 58.3},
                    {"gate_code": "GATE_2_EXTENDED", "gate_label": "② 技術濾網：偏離20MA嫌貴等回調", "count": 5, "share_pct": 41.7},
                ],
                "top_movers": [
                    {"market": "HK", "ticker": "1208.HK", "name": "五礦資源", "chg_pct": 14.9, "gate_label": "① 初篩池盲區"},
                ],
                "alpha_hypothesis": "測試 10MA 二波回踩買點",
                "summary_line": "近 4 交易日累計 12 隻漏網大升股｜頭號死因：② 技術濾網：T-1趨勢/量比未達起爆線 (7 隻 / 58%)",
            },
            "discoveries": [],
        }
        tg_weekly = rex.format_excellence_telegram_message(rep, is_weekly_digest=True)
        self.assertIn("本週漏網大升股死因彙總", tg_weekly)
        self.assertIn("1208.HK", tg_weekly)
        self.assertIn("10MA 二波回踩買點", tg_weekly)

        tg_alert = rex.format_excellence_telegram_message(rep, is_weekly_digest=False)
        self.assertNotIn("本週漏網大升股死因彙總", tg_alert)

        md_out = rex.render_excellence_markdown(rep)
        self.assertIn("每週漏網大升股死因彙總", md_out)
        self.assertIn("1208.HK", md_out)

        _, _, panel_html = rex.render_excellence_panel_html(rep)
        self.assertIn("本週漏網大升股死因彙總", panel_html)
        self.assertIn("1208.HK", panel_html)


if __name__ == "__main__":
    unittest.main()
