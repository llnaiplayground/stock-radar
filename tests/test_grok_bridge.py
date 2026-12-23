import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

import grok_bridge as gb


class TestGrokBridge(unittest.TestCase):
    def test_parse_and_apply_futu_sync_updates_state_and_ledger(self):
        sample_sync = """
[FUTU_SYNC_FOR_ANTIGRAVITY]
Date: 2026-12-10
Equity_HKD: 392500.00
Cash_HKD: 185000.00
Holdings_US: [COST, LLY, GMAB, VRSK]
Holdings_HK: [00300.HK, 02800.HK, 06078.HK]
Trades_Today:
- OPEN | US | VRSK | Verisk | US_First2H | 2026-12-09 | 209.67 | 10.0% | 196.14 | 5日波段
- CLOSE | VRSK | 2026-12-10 | 231.99 | 止賺 +10%
[/FUTU_SYNC_FOR_ANTIGRAVITY]
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            ledger_csv = os.path.join(tmpdir, "trades.csv")
            state_json = os.path.join(tmpdir, "state.json")
            scanner_py = os.path.join(tmpdir, "daily_scanner.py")
            with open(scanner_py, "w", encoding="utf-8") as f:
                f.write('MY_HOLDINGS_US = ["COST"]\nMY_HOLDINGS_HK = ["02800.HK"]\n')

            res = gb.parse_and_apply_futu_sync(
                sample_sync,
                ledger_path=ledger_csv,
                state_path=state_json,
                scanner_path=scanner_py,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["equity_hkd"], 392500.0)
            self.assertEqual(res["cash_hkd"], 185000.0)
            self.assertEqual(res["us_holdings"], ["COST", "LLY", "GMAB", "VRSK"])
            self.assertEqual(res["trades_opened"], 1)
            self.assertEqual(res["trades_closed"], 1)
            self.assertTrue(res["holdings_file_updated"])

            with open(scanner_py, "r", encoding="utf-8") as f:
                updated_src = f.read()
            self.assertIn('"VRSK"', updated_src)

    def test_push_to_grok_webhook_posts_payload(self):
        fake_resp = MagicMock(status_code=200, text="ok")
        with patch.object(gb.requests, "post", return_value=fake_resp) as mock_post:
            ok = gb.push_to_grok_webhook("測試訊號", "1. VRSK 現價 209.67", webhook_url="https://example.com/webhook")
        self.assertTrue(ok)
        self.assertEqual(mock_post.call_count, 1)
        sent_json = mock_post.call_args.kwargs["json"]
        self.assertIn("VRSK", sent_json["message"])
        self.assertIn("一票否決", sent_json["message"])
        self.assertIn("最低回報", sent_json["message"])
        self.assertIn("先審視富途現倉與可用現金", sent_json["message"])
        self.assertIn("OCO 已掛妥無須改單", sent_json["message"])
        self.assertIn("今日你需親手執行的富途操作", sent_json["message"])

    def test_poll_remote_futu_sync_url_ingests_cash_ratio_and_dedups(self):
        remote_txt = """
[FUTU_SYNC_FOR_ANTIGRAVITY]
Date: 2026-12-10
Cash_Ratio_Pct: 50.0%
Holdings_US: [COST, LLY, GMAB]
Holdings_HK: [00300.HK, 02800.HK, 06078.HK]
Trades_Today:
- OPEN | US | VRSK | Verisk | US_First2H | 2026-12-10 | 210.00 | 10.0% | 195.30 | 自動同步
[/FUTU_SYNC_FOR_ANTIGRAVITY]
"""
        fake_resp = MagicMock(status_code=200, text=remote_txt)
        with tempfile.TemporaryDirectory() as tmpdir:
            ledger_csv = os.path.join(tmpdir, "trades.csv")
            state_json = os.path.join(tmpdir, "state.json")
            scanner_py = os.path.join(tmpdir, "daily_scanner.py")
            with open(scanner_py, "w", encoding="utf-8") as f:
                f.write('MY_HOLDINGS_US = ["COST"]\nMY_HOLDINGS_HK = ["02800.HK"]\n')

            with patch.object(gb.requests, "get", return_value=fake_resp):
                res1 = gb.poll_remote_futu_sync_url(
                    sync_url="https://example.com/futu_sync.txt",
                    state_path=state_json,
                    ledger_path=ledger_csv,
                    scanner_path=scanner_py,
                    notify_telegram=False,
                )
                res2 = gb.poll_remote_futu_sync_url(
                    sync_url="https://example.com/futu_sync.txt",
                    state_path=state_json,
                    ledger_path=ledger_csv,
                    scanner_path=scanner_py,
                    notify_telegram=False,
                )

            self.assertIsNotNone(res1)
            self.assertEqual(res1["trades_opened"], 1)
            self.assertIsNone(res2)  # Second poll with identical hash is skipped

    def test_collect_syncable_repo_files_excludes_local_brief_and_scan_cache(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            for rel in ("daily_scanner.py", "radar_template.html", "local_brief.txt", "scan_cache.json"):
                with open(os.path.join(tmpdir, rel), "w", encoding="utf-8") as f:
                    f.write("test")
            cache_dir = os.path.join(tmpdir, "backtest", "data_cache")
            os.makedirs(cache_dir, exist_ok=True)
            with open(os.path.join(cache_dir, "AAPL.json"), "w", encoding="utf-8") as f:
                f.write("{}")

            files = gb.collect_syncable_repo_files(tmpdir)
            rels = [r for r, _ in files]
            self.assertIn("daily_scanner.py", rels)
            self.assertIn("radar_template.html", rels)
            self.assertNotIn("local_brief.txt", rels)
            self.assertNotIn("scan_cache.json", rels)
            self.assertFalse(any("data_cache" in r for r in rels))

    def test_scheduled_tick_skips_during_quiet_hours_and_installs_tasks(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        quiet_dt = datetime(2026, 12, 10, 2, 15, tzinfo=ZoneInfo("Asia/Hong_Kong"))
        res_quiet = gb.run_scheduled_tick(now_dt=quiet_dt)
        self.assertEqual(res_quiet["mode"], "quiet_hours_skip")

        fake_proc = MagicMock(returncode=0, stdout="SUCCESS", stderr="")
        with patch.object(gb.subprocess, "run", return_value=fake_proc) as mock_run:
            sched_res = gb.install_windows_schedules(python_exe="python.exe")
        self.assertTrue(sched_res["ok"])
        self.assertEqual(len(sched_res["installed"]), 6)
        self.assertEqual(mock_run.call_count, 6)
        self.assertIn("StockRadar_DailyReview_1715", sched_res["installed"])

    def test_dispatch_if_changed_only_triggers_when_files_changed(self):
        with patch.object(gb, "sync_repo_to_github_api", return_value={"ok": True, "changed_count": 0}), patch.object(
            gb, "trigger_github_workflow", return_value=True
        ) as mock_trig:
            rc0 = gb.main(["--sync-repo", "--dispatch-if-changed"])
        self.assertEqual(rc0, 0)
        self.assertEqual(mock_trig.call_count, 0)

        with patch.object(gb, "sync_repo_to_github_api", return_value={"ok": True, "changed_count": 3}), patch.object(
            gb, "trigger_github_workflow", return_value=True
        ) as mock_trig2:
            rc3 = gb.main(["--sync-repo", "--dispatch-if-changed"])
        self.assertEqual(rc3, 0)
        self.assertEqual(mock_trig2.call_count, 1)

    def test_ingest_grok_decisions_deduplicates_and_sanitizes(self):
        fake_mail = "trader" + chr(64) + "company.com"
        raw_jsonl = (
            f'{{"ts":"2026-12-10 22:46 HKT","event":"US_First2H","market":"US","ticker":"MWH","price":28.4,"verdict":"BUY","reason_cat":"CLEAN","sl":26.41,"tp":31.24,"note":"強量突破 {fake_mail}"}}\n'
            '{"ts":"2026-12-10 22:46 HKT","event":"US_First2H","market":"US","ticker":"ACN","price":360.0,"verdict":"❌ 建議唔買","reason_cat":"EARNINGS","note":"7日內財報避雷"}\n'
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            hist_file = os.path.join(tmpdir, "grok_decisions_history.jsonl")
            r1 = gb.ingest_grok_decisions(raw_jsonl, history_path=hist_file)
            self.assertEqual(r1["added"], 2)
            self.assertEqual(r1["total"], 2)

            # 重複拉取同一批滾動紀錄不會重複寫入
            r2 = gb.ingest_grok_decisions(raw_jsonl, history_path=hist_file)
            self.assertEqual(r2["added"], 0)
            self.assertEqual(r2["total"], 2)

            saved = gb.load_grok_decisions_history(hist_file)
            self.assertEqual(saved[0]["verdict"], "BUY")
            self.assertNotIn(chr(64), saved[0]["note"])
            self.assertEqual(saved[1]["verdict"], "VETO")
            self.assertEqual(saved[1]["reason_cat"], "EARNINGS")

            # 測試從 Secret Gist API 直接拉取雙檔
            fake_gist_resp = MagicMock(status_code=200)
            fake_gist_resp.json.return_value = {
                "files": {
                    "grok_decisions.jsonl": {
                        "content": '{"ts":"2026-12-11 22:46 HKT","event":"US_First2H","ticker":"PCOR","price":79.29,"verdict":"SWITCH","reason_cat":"CLEAN","note":"賣弱換強"}'
                    }
                }
            }
            with patch.object(gb.requests, "get", return_value=fake_gist_resp):
                p_res = gb.poll_remote_grok_decisions(gist_id="gist123456", history_path=hist_file)
            self.assertIsNotNone(p_res)
            self.assertEqual(p_res["added"], 1)
            self.assertEqual(len(gb.load_grok_decisions_history(hist_file)), 3)

    def test_futu_sync_auto_separates_ai_vs_personal_trades(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ledger_csv = os.path.join(tmpdir, "trades.csv")
            state_json = os.path.join(tmpdir, "state.json")
            scanner_py = os.path.join(tmpdir, "daily_scanner.py")
            digest_txt = os.path.join(tmpdir, "ai_digest.txt")
            signals_txt = os.path.join(tmpdir, "live_signals.txt")
            with open(scanner_py, "w", encoding="utf-8") as f:
                f.write('MY_HOLDINGS_US = ["COST"]\nMY_HOLDINGS_HK = ["02800.HK"]\n')
            with open(digest_txt, "w", encoding="utf-8") as f:
                f.write("[3. 美股日線]\n1. PCOR(Procore) | 現價:79.29\n[5. 我的現有持倉]\n1. COST\n")
            with open(signals_txt, "w", encoding="utf-8") as f:
                f.write("1. [Tier A 10%倉] MWH (SOLV Energy) | 現價 $28.40\n")

            sync_text = """
[FUTU_SYNC_FOR_ANTIGRAVITY]
Date: 2026-12-11
Holdings_US: [COST, MWH, SHAZ]
Holdings_HK: [02800.HK]
Trades_Today:
- OPEN | US | MWH | SOLV Energy | 波段 | 2026-12-10 | 28.40 | 10.0% | 26.41 | 跟首2H訊號
- OPEN | US | SHAZ | SharonAI | 波段 | 2026-12-10 | 25.04 | 8.0% | 22.00 | 自己買入
[/FUTU_SYNC_FOR_ANTIGRAVITY]
"""
            res = gb.parse_and_apply_futu_sync(
                sync_text,
                ledger_path=ledger_csv,
                state_path=state_json,
                scanner_path=scanner_py,
                decisions_history=[],
                digest_path=digest_txt,
                live_signals_path=signals_txt,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["trades_opened"], 2)
            saved_trades = gb.load_trades(ledger_csv)
            by_tk = {t["ticker"]: t["source"] for t in saved_trades}
            self.assertEqual(by_tk["MWH"], "AI")
            self.assertEqual(by_tk["SHAZ"], "PERSONAL")

    def test_parse_and_poll_macro_events_markdown(self):
        sample_md = """
[MACRO_RADAR]
Updated: 2026-12-11 20:30 HKT
Tonight_Alert: 今晚 21:30 HKT 公布美國 CPI，開市首 30 分鐘勿急追高
Events:
- 2026-12-11 (週五) | [🇺🇸宏觀] 美國 11 月 CPI 通脹數據 | 決定短線減息預期與科技股估值
- 2026-12-16 (週三) | [🇺🇸宏觀] 聯儲局 FOMC 議息決議 | 公布前宜控制總倉位
[/MACRO_RADAR]

[MISSED_CATALYSTS]
- 6862.HK (+6.8%) | 催化：內地消費政策提振（有延續性） | 同板塊貼20MA接力：9987.HK 百勝中國
[/MISSED_CATALYSTS]
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = os.path.join(tmpdir, "macro_events.json")
            fake_gist_resp = MagicMock(status_code=200)
            fake_gist_resp.json.return_value = {"files": {"macro_events.md": {"content": sample_md}}}
            with patch.object(gb.requests, "get", return_value=fake_gist_resp):
                m_res = gb.poll_remote_macro_events(gist_id="gist999", cache_path=cache_file)
            self.assertIsNotNone(m_res)
            self.assertIn("美國 CPI", m_res["tonight_alert"])
            self.assertEqual(len(m_res["events"]), 2)
            self.assertEqual(len(m_res["missed_catalysts"]), 1)
            self.assertIn("9987.HK", m_res["missed_catalysts"][0])
            loaded = gb.load_macro_events_cache(cache_file)
            self.assertEqual(loaded["events"], m_res["events"])
            self.assertEqual(loaded["missed_catalysts"], m_res["missed_catalysts"])

    def test_poll_and_push_hk_daytime_picks_pushes_once_and_caps_daily(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        hk_tz = ZoneInfo("Asia/Hong_Kong")
        sample_digest = """=== STOCK-RADAR AI DIGEST (2026-12-11 11:15 HKT) ===
更新時間: 日線港股[2026-12-11 11:15 HKT]

[4. 港股日線順勢精選 (1D >= 8.0分 或 🔥放量起爆初段<=12%距20MA)]
1. 6862.HK(海底撈) | 現價:10.05 (+0.85%) | 總分:7.0/10 | 🔥港股放量起爆初段
   BOLL中:9.82 | 阻力1:10.42 | 防守1:9.82
   四關: BOLL(企穩中軌) / MACD(DIF上穿零軸轉強)
2. 0100.HK(MiniMax) | 現價:132.6 (+12.0%) | 總分:6.5/10 | 🔥港股放量起爆初段
   BOLL中:126.5 | 阻力1:152.0 | 防守1:126.5
3. 0700.HK(騰訊控股) | 現價:415.0 (+2.1%) | 總分:8.5/10
   BOLL中:402.0 | 阻力1:440.0 | 防守1:402.0

[5. 我的現有持倉技術防守位]
1. 0300.HK
"""
        import daily_scanner as ds

        with tempfile.TemporaryDirectory() as tmpdir:
            local_dig = os.path.join(tmpdir, "ai_digest.txt")
            st_path = os.path.join(tmpdir, "hk_daytime_state.json")
            empty_ls = os.path.join(tmpdir, "live_signals.txt")
            with open(local_dig, "w", encoding="utf-8") as f:
                f.write(sample_digest)

            with patch.object(ds, "MY_HOLDINGS_HK", ["02800.HK"]), patch.object(
                gb, "LIVE_SIGNALS_PATH", empty_ls
            ), patch.object(
                gb, "write_and_sync_live_signals"
            ) as mock_push:
                # 1) 09:40 HKT 開市首半小時洗盤期不觸發
                early_out = gb.poll_and_push_hk_daytime_picks(
                    now_dt=datetime(2026, 12, 11, 9, 40, tzinfo=hk_tz),
                    digest_url="",
                    local_digest_path=local_dig,
                    state_path=st_path,
                    max_daily=2,
                )
                self.assertEqual(early_out, [])
                self.assertEqual(mock_push.call_count, 0)

                # 2) 11:20 HKT 推送前 2 隻（上限 2 隻）至 Grok
                pushed1 = gb.poll_and_push_hk_daytime_picks(
                    now_dt=datetime(2026, 12, 11, 11, 20, tzinfo=hk_tz),
                    digest_url="",
                    local_digest_path=local_dig,
                    state_path=st_path,
                    max_daily=2,
                )
                self.assertEqual(pushed1, ["6862.HK", "0100.HK"])
                self.assertEqual(mock_push.call_count, 1)
                self.assertIn("6862.HK", mock_push.call_args[0][1])

                # 3) 同日 11:50 HKT 再次巡檢，已滿每日 2 隻上限且已去重，不再重複打擾
                pushed2 = gb.poll_and_push_hk_daytime_picks(
                    now_dt=datetime(2026, 12, 11, 11, 50, tzinfo=hk_tz),
                    digest_url="",
                    local_digest_path=local_dig,
                    state_path=st_path,
                    max_daily=2,
                )
                self.assertEqual(pushed2, [])
                self.assertEqual(mock_push.call_count, 1)

    def test_overruling_grok_veto_on_radar_candidate_is_classified_as_personal(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ledger_csv = os.path.join(tmpdir, "trades.csv")
            state_json = os.path.join(tmpdir, "state.json")
            scanner_py = os.path.join(tmpdir, "daily_scanner.py")
            digest_txt = os.path.join(tmpdir, "ai_digest.txt")
            signals_txt = os.path.join(tmpdir, "live_signals.txt")
            with open(scanner_py, "w", encoding="utf-8") as f:
                f.write('MY_HOLDINGS_US = ["COST"]\nMY_HOLDINGS_HK = ["02800.HK"]\n')
            with open(digest_txt, "w", encoding="utf-8") as f:
                f.write("[4. 港股日線]\n1. 6862.HK(海底撈) | 現價:10.05 | 🔥港股放量起爆初段\n[5. 我的現有持倉]\n1. 02800.HK\n")
            with open(signals_txt, "w", encoding="utf-8") as f:
                f.write("1. 6862.HK(海底撈) | 現價:10.05 | 🔥港股放量起爆初段\n")

            decisions_hist = [
                {
                    "date": "2026-12-11",
                    "ts": "2026-12-11 11:20 HKT",
                    "event": "HK_Daily",
                    "market": "HK",
                    "ticker": "6862.HK",
                    "price": 9.935,
                    "verdict": "VETO",
                    "reason_cat": "REGIME",
                }
            ]
            # 即使該股在 ai_digest.txt 與 live_signals.txt 上榜、且策略欄寫 HK_4GATE，逆 Grok VETO 自主買入仍必須歸入 PERSONAL
            sync_text = """
[FUTU_SYNC_FOR_ANTIGRAVITY]
Date: 2026-12-11
Holdings_US: [COST]
Holdings_HK: [02800.HK, 06862.HK]
Trades_Today:
- OPEN | HK | 06862.HK | 海底撈 | HK_4GATE | 2026-12-11 | 9.95 | 8.0% | 9.15 | 備註
[/FUTU_SYNC_FOR_ANTIGRAVITY]
"""
            res = gb.parse_and_apply_futu_sync(
                sync_text,
                ledger_path=ledger_csv,
                state_path=state_json,
                scanner_path=scanner_py,
                decisions_history=decisions_hist,
                digest_path=digest_txt,
                live_signals_path=signals_txt,
            )
            self.assertTrue(res["ok"])
            saved_trades = gb.load_trades(ledger_csv)
            self.assertEqual(len(saved_trades), 1)
            self.assertEqual(saved_trades[0]["ticker"], "6862.HK")
            self.assertEqual(saved_trades[0]["source"], "PERSONAL")

    def test_sync_repo_notifies_grok_when_prompt_changes_and_respects_quiet_hours(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            p_file = os.path.join(tmpdir, "GROK_SYSTEM_PROMPT.md")
            with open(p_file, "w", encoding="utf-8") as f:
                f.write("# Grok Bot System Prompt (v3.2)\n")
            self.assertEqual(gb.extract_grok_prompt_version(p_file), "v3.2")

            # 1) 靜音期 (02:00 HKT) 略過即時推送
            with patch.object(gb, "push_to_grok_webhook", return_value=True) as mock_push:
                sent_q = gb.notify_grok_prompt_updated(
                    prompt_path=p_file,
                    now_dt=datetime(2026, 12, 18, 2, 0, tzinfo=gb.HK_TZ),
                )
                self.assertFalse(sent_q)
                mock_push.assert_not_called()

            # 2) 正常時段 (15:00 HKT) 自動發 Webhook 通知熱更新
            with patch.object(gb, "push_to_grok_webhook", return_value=True) as mock_push:
                sent_ok = gb.notify_grok_prompt_updated(
                    prompt_path=p_file,
                    now_dt=datetime(2026, 12, 18, 15, 0, tzinfo=gb.HK_TZ),
                )
                self.assertTrue(sent_ok)
                mock_push.assert_called_once()
                self.assertIn("v3.2", mock_push.call_args[0][1])
                self.assertIn("GROK_SYSTEM_PROMPT.md", mock_push.call_args[0][1])

            # 3) --sync-repo 僅在 GROK_SYSTEM_PROMPT.md 有變更時觸發 notify_grok_prompt_updated
            with patch.object(
                gb,
                "sync_repo_to_github_api",
                return_value={"ok": True, "changed_count": 1, "changed_files": ["GROK_SYSTEM_PROMPT.md"]},
            ), patch.object(gb, "notify_grok_prompt_updated", return_value=True) as mock_notify:
                rc = gb.main(["--sync-repo"])
                self.assertEqual(rc, 0)
                mock_notify.assert_called_once()

            with patch.object(
                gb,
                "sync_repo_to_github_api",
                return_value={"ok": True, "changed_count": 1, "changed_files": ["PROJECT_STATE.md"]},
            ), patch.object(gb, "notify_grok_prompt_updated", return_value=True) as mock_notify2:
                rc2 = gb.main(["--sync-repo"])
                self.assertEqual(rc2, 0)
                mock_notify2.assert_not_called()

    def test_build_grok_decision_prompt_includes_v39_21d_review_and_rotation(self):
        prompt = gb.build_grok_decision_prompt("晨間早報", "測試訊號", "2026-12-23 05:30 HKT")
        self.assertIn("v3.10", prompt)
        self.assertIn("滿21交易日到期評估", prompt)
        self.assertIn("已滿 21 交易日且動能轉平之美股非 ETF 持倉", prompt)
        self.assertIn("港轉美候選", prompt)
        self.assertIn("港股空間達標", prompt)

    def test_sync_repo_skips_stale_local_ai_digest_and_pulls_newer_remote(self):
        import base64

        with tempfile.TemporaryDirectory() as tmpdir:
            local_digest = os.path.join(tmpdir, "ai_digest.txt")
            old_txt = "=== STOCK-RADAR AI DIGEST (2026-12-16 10:12 HKT) ===\nOLD\n"
            new_txt = "=== STOCK-RADAR AI DIGEST (2026-12-19 09:42 HKT) ===\nNEW\n"
            with open(local_digest, "w", encoding="utf-8") as f:
                f.write(old_txt)

            self.assertEqual(gb._extract_digest_timestamp(old_txt), "2026-12-16 10:12")
            self.assertEqual(gb._extract_digest_timestamp(new_txt), "2026-12-19 09:42")

            def fake_get(url, headers=None, timeout=15):
                resp = MagicMock(status_code=200)
                if url.endswith("/git/ref/heads/main"):
                    resp.json.return_value = {"object": {"sha": "commit123"}}
                elif url.endswith("/git/commits/commit123"):
                    resp.json.return_value = {"tree": {"sha": "tree123"}}
                elif "/git/trees/tree123" in url:
                    resp.json.return_value = {
                        "tree": [{"type": "blob", "path": "ai_digest.txt", "sha": "remote_blob_sha"}]
                    }
                elif url.endswith("/git/blobs/remote_blob_sha"):
                    resp.json.return_value = {
                        "content": base64.b64encode(new_txt.encode("utf-8")).decode("ascii"),
                        "encoding": "base64",
                    }
                return resp

            with patch.object(gb.requests, "get", side_effect=fake_get), patch.object(
                gb.requests, "post"
            ) as mock_post:
                out = gb.sync_repo_to_github_api(github_pat="ghp_test_token", base_dir=tmpdir)

            self.assertTrue(out["ok"])
            self.assertEqual(out["changed_count"], 0)
            self.assertEqual(out["pulled_remote_files"], ["ai_digest.txt"])
            mock_post.assert_not_called()
            with open(local_digest, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), new_txt)

    def test_poll_remote_futu_sync_dispatches_mode_full(self):
        remote_txt = """
[FUTU_SYNC_FOR_ANTIGRAVITY]
Date: 2026-12-19
Cash_Ratio_Pct: 45.0%
Holdings_US: [GEV, SMCI]
Holdings_HK: [02800.HK]
Trades_Today:
[/FUTU_SYNC_FOR_ANTIGRAVITY]
"""
        fake_resp = MagicMock(status_code=200, text=remote_txt)
        with tempfile.TemporaryDirectory() as tmpdir:
            state_json = os.path.join(tmpdir, "state.json")
            with patch.object(gb.requests, "get", return_value=fake_resp), patch.object(
                gb,
                "parse_and_apply_futu_sync",
                return_value={"ok": True, "date": "2026-12-19", "us_holdings": ["GEV", "SMCI"], "hk_holdings": ["02800.HK"], "trades_opened": 0, "trades_closed": 0},
            ), patch.object(gb, "_load_local_secret", return_value="ghp_fake"), patch.object(
                gb, "sync_repo_to_github_api", return_value={"ok": True, "changed_count": 1}
            ), patch.object(gb, "trigger_github_workflow", return_value=True) as mock_trig:
                res = gb.poll_remote_futu_sync_url(
                    sync_url="https://example.com/futu_sync.txt",
                    state_path=state_json,
                    notify_telegram=False,
                )
            self.assertIsNotNone(res)
            mock_trig.assert_called_once_with("update_radar.yml", mode="full")

    def test_build_grok_decision_prompt_enforces_oco_check_and_no_silence(self):
        prompt = gb.build_grok_decision_prompt("05:30 晨間美股收市總結與今日候選早報", "🚀 一階上調OCO GEV", "2026-12-19 05:30 HKT")
        self.assertIn("一階上調OCO", prompt)
        self.assertIn("富途 OCO 已到位免改", prompt)
        self.assertIn("禁止靜默鐵律", prompt)

    def test_parse_and_apply_futu_sync_dedups_cross_midnight_open_trade(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ledger_csv = os.path.join(tmpdir, "trades_ledger.csv")
            state_json = os.path.join(tmpdir, "portfolio_state.json")
            scanner_py = os.path.join(tmpdir, "daily_scanner.py")
            with open(scanner_py, "w", encoding="utf-8") as f:
                f.write('MY_HOLDINGS_US = ["GKOS"]\nMY_HOLDINGS_HK = []\n')
            with open(ledger_csv, "w", encoding="utf-8") as f:
                f.write(
                    "trade_id,market,ticker,name,strategy,source,entry_date,entry_price,weight_pct,stop_price,exit_date,exit_price,notes\n"
                    "T001,US,GKOS,Glaukos,波段,PERSONAL,2026-12-21,268.5,7.8,238.0,,,富途雲端MCP自動同步買入\n"
                )
            sync_text = """
[FUTU_SYNC_FOR_ANTIGRAVITY]
Date: 2026-12-22
Holdings_US: [GKOS]
Holdings_HK: []
Trades_Today:
- OPEN | US | GKOS | Glaukos | 波段 | 2026-12-22 | 268.50 | 8.0% | 238.00 | PERSONAL | 富途雲端MCP自動同步買入
[/FUTU_SYNC_FOR_ANTIGRAVITY]
"""
            res = gb.parse_and_apply_futu_sync(
                sync_text,
                ledger_path=ledger_csv,
                state_path=state_json,
                scanner_path=scanner_py,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["trades_opened"], 0)
            saved_trades = gb.load_trades(ledger_csv)
            self.assertEqual(len(saved_trades), 1)
            self.assertEqual(saved_trades[0]["entry_date"], "2026-12-21")


if __name__ == "__main__":
    unittest.main()
