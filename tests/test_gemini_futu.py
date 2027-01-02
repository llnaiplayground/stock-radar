# -*- coding: utf-8 -*-
"""Unit tests for futu_mcp_client.py and gemini_advisor.py (100% offline mocked, zero real secrets)."""

import base64
import hashlib
import json
import os
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import requests

import futu_mcp_client as fmc
import gemini_advisor as ga


class TestFutuMcpClient(unittest.TestCase):
    def test_generate_pkce_pair_s256(self):
        verifier, challenge = fmc.generate_pkce_pair()
        self.assertGreaterEqual(len(verifier), 43)
        self.assertNotIn("=", verifier)
        self.assertNotIn("=", challenge)
        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        self.assertEqual(challenge, expected)

    def test_parse_mcp_response_json(self):
        raw = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": "get_quote"}]}})
        out = fmc.parse_mcp_response(raw, "application/json")
        self.assertEqual(out["result"]["tools"][0]["name"], "get_quote")

    def test_parse_mcp_response_sse_multiline(self):
        sse = (
            "event: message\n"
            'data: {"jsonrpc":"2.0","method":"notifications/progress","params":{}}\n\n'
            "event: message\n"
            'data: {"jsonrpc":"2.0","id":2,"result":{"tools":[{"name":"get_positions"}]}}\n\n'
        )
        out = fmc.parse_mcp_response(sse, "text/event-stream; charset=utf-8")
        self.assertEqual(out["id"], 2)
        self.assertEqual(out["result"]["tools"][0]["name"], "get_positions")

    def test_get_valid_access_token_cached_and_auto_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            tok_path = os.path.join(tmp, "futu_mcp_tokens.json")
            # 1) Fresh cached token returns directly without HTTP POST
            fmc.save_tokens(
                {
                    "client_id": "dummy_client",
                    "token_endpoint": "https://example.invalid/oauth2/token",
                    "access_token": "FRESH_DUMMY_TOKEN",
                    "refresh_token": "REFRESH_DUMMY_1",
                    "expires_at": time.time() + 3600,
                },
                token_path=tok_path,
            )
            with patch("futu_mcp_client.requests.post") as mock_post:
                self.assertEqual(fmc.get_valid_access_token(token_path=tok_path), "FRESH_DUMMY_TOKEN")
                mock_post.assert_not_called()

            # 2) Near-expiry token automatically refreshes and persists new token
            fmc.save_tokens(
                {
                    "client_id": "dummy_client",
                    "token_endpoint": "https://example.invalid/oauth2/token",
                    "access_token": "STALE_DUMMY_TOKEN",
                    "refresh_token": "REFRESH_DUMMY_1",
                    "expires_at": time.time() + 30,
                },
                token_path=tok_path,
            )
            fake_resp = MagicMock(status_code=200)
            fake_resp.json.return_value = {"access_token": "NEW_DUMMY_TOKEN", "expires_in": 7200}
            with patch("futu_mcp_client.requests.post", return_value=fake_resp) as mock_post:
                tok = fmc.get_valid_access_token(token_path=tok_path)
                self.assertEqual(tok, "NEW_DUMMY_TOKEN")
                mock_post.assert_called_once()
            saved = fmc.load_tokens(tok_path)
            self.assertEqual(saved["access_token"], "NEW_DUMMY_TOKEN")
            # Preserves existing refresh_token when server omits it on refresh
            self.assertEqual(saved["refresh_token"], "REFRESH_DUMMY_1")

    def test_mcp_client_initialize_session_and_list_tools(self):
        client = fmc.FutuMcpClient(access_token="DUMMY_BEARER")
        r_init = MagicMock(status_code=200, headers={"Mcp-Session-Id": "sess-xyz", "Content-Type": "application/json"})
        r_init.text = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": fmc.MCP_PROTOCOL_VERSION}})
        r_notif = MagicMock(status_code=202, headers={}, text="")
        r_tools = MagicMock(status_code=200, headers={"Content-Type": "application/json"})
        r_tools.text = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "get_account_info"}]}})

        with patch("futu_mcp_client.requests.post", side_effect=[r_init, r_notif, r_tools]) as mock_post:
            tools = client.list_tools()
            self.assertEqual(len(tools), 1)
            self.assertEqual(tools[0]["name"], "get_account_info")
            self.assertEqual(client.session_id, "sess-xyz")
            # Verify Mcp-Session-Id propagated to subsequent calls
            third_headers = mock_post.call_args_list[2].kwargs["headers"]
            self.assertEqual(third_headers.get("Mcp-Session-Id"), "sess-xyz")
            self.assertEqual(third_headers.get("Authorization"), "Bearer DUMMY_BEARER")

    def test_mcp_client_retries_once_on_connection_error(self):
        client = fmc.FutuMcpClient(access_token="DUMMY_BEARER")
        r_init1 = MagicMock(status_code=200, headers={"Mcp-Session-Id": "s1", "Content-Type": "application/json"})
        r_init1.text = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}})
        r_notif1 = MagicMock(status_code=202, headers={}, text="")
        r_init2 = MagicMock(status_code=200, headers={"Mcp-Session-Id": "s2", "Content-Type": "application/json"})
        r_init2.text = json.dumps({"jsonrpc": "2.0", "id": 3, "result": {}})
        r_notif2 = MagicMock(status_code=202, headers={}, text="")
        r_tools = MagicMock(status_code=200, headers={"Content-Type": "application/json"})
        r_tools.text = json.dumps({"jsonrpc": "2.0", "id": 5, "result": {"tools": [{"name": "ok_after_retry"}]}})

        with patch(
            "futu_mcp_client.requests.post",
            side_effect=[
                r_init1,
                r_notif1,
                requests.exceptions.ConnectionError("RemoteDisconnected"),
                r_init2,
                r_notif2,
                r_tools,
            ],
        ):
            tools = client.list_tools()
        self.assertEqual(tools[0]["name"], "ok_after_retry")
        self.assertEqual(client.session_id, "s2")

    def test_fetch_sanitized_portfolio_snapshot_strips_sensitive_fields(self):
        def fake_call(name, arguments=None):
            if name == "account_authorized_trd_accs":
                return {"content": [{"type": "text", "text": json.dumps({"s": 0, "d": {"accounts": [{"account_id_str": "ACC_SECRET_1"}, {"account_id_str": "ACC_EMPTY"}]}})}]}
            if name == "account_positions":
                if arguments["acc_id"] == "ACC_EMPTY":
                    return {"content": [{"type": "text", "text": json.dumps({"s": 0, "d": []})}]}
                return {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "s": 0,
                                    "d": [
                                        {
                                            "code": "US.SMCI",
                                            "stock_name": "Super Micro",
                                            "qty": 50,
                                            "cost_price": 20.0,
                                            "nominal_price": 24.0,
                                            "pl_ratio": 0.2,
                                            "market_val": 1200.0,
                                            "currency": "USD",
                                            "security_type": "STOCK",
                                        },
                                        {
                                            "code": "HK.00293",
                                            "stock_name": "Cathay",
                                            "qty": 1000,
                                            "cost_price": 15.0,
                                            "nominal_price": 14.4,
                                            "pl_ratio": -0.04,
                                            "market_val": 14400.0,
                                            "currency": "HKD",
                                            "security_type": "STOCK",
                                        },
                                        {
                                            "code": "HK.02800",
                                            "stock_name": "Tracker Fund",
                                            "qty": 500,
                                            "cost_price": 25.0,
                                            "nominal_price": 22.0,
                                            "pl_ratio": -0.12,
                                            "market_val": 11000.0,
                                            "currency": "HKD",
                                            "security_type": "ETF",
                                        },
                                    ],
                                }
                            ),
                        }
                    ]
                }
            if name == "account_funds":
                return {"content": [{"type": "text", "text": json.dumps({"s": 0, "d": {"total_assets": 100000.0, "max_withdrawal": 25000.0, "cash": 20000.0}})}]}
            if name == "account_orders_active":
                if arguments["trd_market"] == "US":
                    orders = [
                        {"code": "US.SMCI", "side": "SELL", "order_type": "STOP_LIMIT", "aux_price": 21.0, "price": 20.9, "time_in_force": "GTC", "session": "ETH"},
                        {"code": "US.SMCI", "side": "SELL", "order_type": "LIMIT", "price": 27.5, "time_in_force": "GTC", "session": "ETH"},
                    ]
                else:
                    orders = [
                        {"code": "HK.00293", "side": "SELL", "order_type": "STOP_LIMIT", "aux_price": 13.5, "price": 13.48, "time_in_force": "GTC", "session": "RTH"},
                    ]
                return {"content": [{"type": "text", "text": json.dumps({"s": 0, "d": {"orders": orders}})}]}
            return {}

        mock_client = MagicMock()
        mock_client.call_tool.side_effect = fake_call
        snap = fmc.fetch_sanitized_portfolio_snapshot(client=mock_client)

        self.assertEqual(snap["cash_ratio_pct"], 25.0)
        self.assertEqual(snap["holdings_count"], 3)
        by_tk = {h["ticker"]: h for h in snap["holdings"]}
        self.assertEqual(by_tk["SMCI"]["pl_ratio_pct"], 20.0)
        self.assertTrue(by_tk["SMCI"]["has_sl_order"])
        self.assertTrue(by_tk["SMCI"]["has_tp_order"])
        self.assertEqual(by_tk["00293.HK"]["pl_ratio_pct"], -4.0)
        self.assertTrue(by_tk["00293.HK"]["has_sl_order"])
        self.assertFalse(by_tk["00293.HK"]["has_tp_order"])
        # Lowest non-ETF must skip 02800.HK (-12%) and pick 00293.HK (-4%)
        self.assertEqual(snap["lowest_non_etf"]["ticker"], "00293.HK")
        self.assertFalse(snap["sl_coverage_ok"])
        self.assertEqual(snap["missing_sl_tickers"], ["02800.HK"])

        # Strict privacy verification: zero raw dollar amounts, share counts, or account IDs
        dumped = json.dumps(snap)
        for forbidden in ("total_assets", "max_withdrawal", "market_val", "qty", "ACC_SECRET_1", "100000", "25000"):
            self.assertNotIn(forbidden, dumped)


class TestGeminiAdvisor(unittest.TestCase):
    def test_build_gemini_endpoint_url(self):
        v_url = ga.build_gemini_endpoint_url("gemini-4-hydrogen", "vertex_express", "TEST_DUMMY_KEY_123")
        self.assertIn("aiplatform.googleapis.com/v1/publishers/google/models/gemini-4-hydrogen:generateContent", v_url)
        self.assertTrue(v_url.endswith("?key=TEST_DUMMY_KEY_123"))

        g_url = ga.build_gemini_endpoint_url("gemini-4-hydrogen", "genai_dev", "TEST_DUMMY_KEY_123")
        self.assertIn("generativelanguage.googleapis.com/v1beta/models/gemini-4-hydrogen:generateContent", g_url)

    def test_build_generate_payload(self):
        payload = ga.build_generate_payload(
            prompt="Check NVDA offering",
            system_instruction="Strict risk rule",
            enable_search=True,
            temperature=0.1,
        )
        self.assertEqual(payload["contents"][0]["parts"][0]["text"], "Check NVDA offering")
        self.assertEqual(payload["systemInstruction"]["parts"][0]["text"], "Strict risk rule")
        self.assertEqual(payload["tools"], [{"googleSearch": {}}])
        self.assertEqual(payload["generationConfig"]["temperature"], 0.1)

    def test_extract_gemini_text_and_grounding(self):
        sample = {
            "candidates": [
                {
                    "content": {"parts": [{"text": "Hello "}, {"text": "World"}]},
                    "groundingMetadata": {
                        "webSearchQueries": ["NVDA news 2026"],
                        "groundingChunks": [{"web": {"title": "Example News", "uri": "https://example.com/a"}}],
                    },
                }
            ],
            "usageMetadata": {"totalTokenCount": 42},
        }
        out = ga.extract_gemini_text_and_grounding(sample)
        self.assertEqual(out["text"], "Hello World")
        self.assertEqual(out["search_queries"], ["NVDA news 2026"])
        self.assertEqual(out["sources"][0]["title"], "Example News")
        self.assertEqual(out["usage"]["totalTokenCount"], 42)

    def test_scrub_secrets_masks_keys_in_errors(self):
        raw = (
            "Failed URL https://x.test/ep?key=TEST_DUMMY_KEY_123 "
            "tok=AQ.DummyExampleTokenValue0000 other=AIzaDummyExampleValue0000"
        )
        cleaned = ga.scrub_secrets(raw)
        self.assertNotIn("TEST_DUMMY_KEY_123", cleaned)
        self.assertNotIn("DummyExampleTokenValue0000", cleaned)
        self.assertNotIn("AIzaDummyExampleValue0000", cleaned)
        self.assertIn("key=***", cleaned)

        fake_resp = MagicMock(status_code=403)
        fake_resp.json.return_value = {"error": {"message": "aiplatform.googleapis.com disabled for TEST_DUMMY_KEY_123?key=TEST_DUMMY_KEY_123"}}
        fake_resp.text = ""
        with patch("gemini_advisor.requests.post", return_value=fake_resp):
            res = ga.generate_with_gemini(
                "hi",
                model="gemini-4-hydrogen",
                endpoint_type="vertex_express",
                api_key="TEST_DUMMY_KEY_123",
            )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status_code"], 403)
        self.assertNotIn("key=TEST_DUMMY_KEY_123", res["error"])
        self.assertIn("aiplatform.googleapis.com", res["hint"])

    def test_filled_and_cancelled_orders_filtered_from_snapshot(self):
        def fake_call(name, arguments=None):
            if name == "account_authorized_trd_accs":
                return {"content": [{"type": "text", "text": json.dumps({"s": 0, "d": {"accounts": [{"account_id_str": "ACC_1"}]}})}]}
            if name == "account_positions":
                return {"content": [{"type": "text", "text": json.dumps({"s": 0, "d": [{"code": "HK.02269", "stock_name": "WUXI BIO", "qty": 100, "cost_price": 50.0, "nominal_price": 49.9, "market_val": 4990.0, "currency": "HKD", "security_type": "STOCK"}]})}]}
            if name == "account_funds":
                return {"content": [{"type": "text", "text": json.dumps({"s": 0, "d": {"total_assets": 50000.0, "max_withdrawal": 10000.0}})}]}
            if name == "account_orders_active":
                if arguments["trd_market"] == "HK":
                    orders = [
                        {"code": "HK.02269", "side": "SELL", "order_type": "STOP", "aux_price": 46.0, "price": "", "order_status": "WAITING_SUBMIT", "time_in_force": "GTC", "session": "RTH"},
                        {"code": "HK.02269", "side": "BUY", "order_type": "LIMIT", "price": 50.0, "order_status": "FILLED_ALL", "time_in_force": "DAY", "session": "RTH"},
                        {"code": "HK.02269", "side": "SELL", "order_type": "LIMIT", "price": 60.0, "order_status": "CANCELLED_ALL", "time_in_force": "GTC", "session": "RTH"},
                    ]
                    return {"content": [{"type": "text", "text": json.dumps({"s": 0, "d": {"orders": orders}})}]}
                return {"content": [{"type": "text", "text": json.dumps({"s": 0, "d": {"orders": []}})}]}
            return {}

        mock_client = MagicMock()
        mock_client.call_tool.side_effect = fake_call
        snap = fmc.fetch_sanitized_portfolio_snapshot(client=mock_client)
        h = snap["holdings"][0]
        self.assertEqual(len(h["active_orders"]), 1)
        self.assertEqual(h["active_orders"][0]["order_type"], "STOP")
        self.assertEqual(h["active_orders"][0]["order_status"], "WAITING_SUBMIT")
        self.assertTrue(h["has_sl_order"])
        self.assertFalse(h["has_tp_order"])

    def test_extract_decisions_and_dedup_history(self):
        raw = (
            "候選結論如下。\n"
            "[ANTIGRAVITY_DECISIONS]\n"
            "```json\n"
            '[{"ticker":"figs","verdict":"BUY","price":22.16,"reason":"NEWS_CLEAR"},'
            '{"ticker":"MRNA","verdict":"VETO","price":242.0,"reason":"EARNINGS"}]\n'
            "```\n"
            "[/ANTIGRAVITY_DECISIONS]\n"
        )
        cleaned, decs = ga.extract_and_strip_antigravity_decisions(raw)
        self.assertNotIn("ANTIGRAVITY_DECISIONS", cleaned)
        self.assertEqual(cleaned, "候選結論如下。")
        self.assertEqual(len(decs), 2)
        self.assertEqual(decs[0]["ticker"], "FIGS")
        self.assertEqual(decs[0]["reason_cat"], "CLEAN")
        self.assertEqual(decs[1]["verdict"], "VETO")
        self.assertEqual(decs[1]["reason_cat"], "EARNINGS")

        with tempfile.TemporaryDirectory() as tmp:
            hist_p = os.path.join(tmp, "gemini_decisions_history.jsonl")
            added1 = ga.append_antigravity_decisions(decs, event_type="US_OPEN", history_path=hist_p)
            added2 = ga.append_antigravity_decisions(decs, event_type="US_OPEN", history_path=hist_p)
            self.assertEqual(added1, 2)
            self.assertEqual(added2, 0)
            loaded = ga.load_antigravity_decisions_history(hist_p)
            self.assertEqual(len(loaded), 2)
            self.assertEqual(loaded[0]["source"], "ANTIGRAVITY_GEMINI")
            self.assertEqual(loaded[0]["reason_cat"], "CLEAN")
            self.assertEqual(loaded[1]["reason_cat"], "EARNINGS")

    def test_format_antigravity_telegram_message_branding(self):
        msg = ga.format_antigravity_telegram_message("美股開市", "測試內文", model_name="gemini-4-hydrogen", created_hk="2026-12-21 15:00 HKT")
        self.assertIn("🟣🟣🟣 <b>【Antigravity AI 顧問｜gemini-4-hydrogen】</b>", msg)
        self.assertIn("非 Grok App 回覆", msg)
        self.assertIn("測試內文", msg)
        self.assertIn("已自動寫入雙 AI 分期實戰 PK 成績表", msg)
        self.assertIn(ga.MOBILE_DIVIDER, msg)
        self.assertNotIn("━━━━━━━━━━━━━━━━━━━━", msg)

    def test_format_telegram_mobile_html_cleans_markdown_and_separates_stocks(self):
        raw_md = (
            "### 第一區：【現倉現金審視 & 大市定調】\n"
            "- **大市政權**：SPY **`🟢 偏強`** (VIX < 22)\n"
            "- **現金**：**`20.0%`**\n"
            "---\n"
            "🔍 二、個股排雷分析\n"
            "📌 DAL（Delta）｜🛡️ 守住止蝕\n"
            "- **消息**：巴郡連買 3 日\n"
            "- **走勢**：盤前回升至 **$82.98**\n"
            "- **防守**：止蝕 **$78.00**\n"
            "📌 GKOS（Glaukos）｜🎯 首選觀察\n"
            "- **消息**：Citi 升目標至 **$313**\n"
            "- **走勢**：VCP 貼 20MA\n"
        )
        out = ga.format_telegram_mobile_html(raw_md)
        # Zero raw Markdown symbols left
        self.assertNotIn("###", out)
        self.assertNotIn("**", out)
        self.assertNotIn("`", out)
        self.assertNotIn("---", out)
        # Proper HTML bold, code & escaping
        self.assertIn("<b>▍ 第一區：【現倉現金審視 &amp; 大市定調】</b>", out)
        self.assertIn("<b>大市政權</b>", out)
        self.assertIn("<b><code>🟢 偏強</code></b>", out)
        self.assertIn("VIX &lt; 22", out)
        # Blank line between bullets in section 1
        self.assertIn("• <b>大市政權</b>：SPY <b><code>🟢 偏強</code></b> (VIX &lt; 22)\n\n• <b>現金</b>：<b><code>20.0%</code></b>", out)
        # Distinct stocks separated by sub-divider while each stock's own details stay grouped
        self.assertIn("<b>📌 DAL（Delta）｜🛡️ 守住止蝕</b>\n• <b>消息</b>：巴郡連買 3 日\n• <b>走勢</b>：盤前回升至 <b>$82.98</b>", out)
        self.assertIn(f"{ga.MOBILE_SUB_DIVIDER}\n\n<b>📌 GKOS（Glaukos）｜🎯 首選觀察</b>", out)

    def test_post_telegram_message_falls_back_to_plain_text_on_html_parse_error(self):
        import hk_intraday_radar as hir

        bad_resp = MagicMock(status_code=400, text='{"ok":false,"description":"Bad Request: can\'t parse entities"}')
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {"ok": True}
        with patch.object(hir, "TELEGRAM_ENABLED", True), patch.object(hir, "TELEGRAM_BOT_TOKEN", "TOK"), patch.object(
            hir, "TELEGRAM_CHAT_ID", "123"
        ), patch("hk_intraday_radar.time.sleep"), patch(
            "hk_intraday_radar.requests.post", side_effect=[bad_resp, ok_resp]
        ) as mock_post:
            ok = hir._post_telegram_message("<b>DAL</b> &lt; 80", parse_mode="HTML")
        self.assertTrue(ok)
        self.assertEqual(mock_post.call_count, 2)
        self.assertEqual(mock_post.call_args_list[0].kwargs["json"].get("parse_mode"), "HTML")
        self.assertNotIn("parse_mode", mock_post.call_args_list[1].kwargs["json"])
        self.assertEqual(mock_post.call_args_list[1].kwargs["json"]["text"], "DAL < 80")

    def test_spawn_async_respects_quiet_hours_and_skips_housekeeping(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        hk = ZoneInfo("Asia/Hong_Kong")
        with patch("gemini_advisor.subprocess.Popen") as mock_popen:
            # Quiet hours 02:30 HKT must not spawn
            ok_q = ga.spawn_async_antigravity_review("美股開市", "x", now_dt=datetime(2026, 12, 21, 2, 30, tzinfo=hk))
            self.assertFalse(ok_q)
            # Housekeeping prompt sync must not spawn
            ok_h = ga.spawn_async_antigravity_review("系統策略規則自動熱更新", "v3.7", now_dt=datetime(2026, 12, 21, 15, 0, tzinfo=hk))
            self.assertFalse(ok_h)
            mock_popen.assert_not_called()

    def test_build_futu_sync_block_and_structural_hash_stability(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        import grok_bridge as gb

        hk = ZoneInfo("Asia/Hong_Kong")
        dt_now = datetime(2026, 12, 21, 16, 45, tzinfo=hk)

        def make_fake_client(max_withdrawal: float):
            def fake_call(name, arguments=None):
                if name == "account_authorized_trd_accs":
                    return {"content": [{"type": "text", "text": json.dumps({"s": 0, "d": {"accounts": [{"account_id_str": "ACC_SECRET"}]}})}]}
                if name == "account_positions":
                    return {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        "s": 0,
                                        "d": [
                                            {"code": "HK.02269", "stock_name": "WUXI BIO", "qty": 100, "cost_price": 50.0, "nominal_price": 50.0, "market_val": 5000.0, "currency": "HKD", "security_type": "STOCK"},
                                            {"code": "US.GEV", "stock_name": "GE Vernova", "qty": 3, "cost_price": 723.95, "nominal_price": 817.66, "market_val": 2452.98, "currency": "USD", "security_type": "STOCK"},
                                        ],
                                    }
                                ),
                            }
                        ]
                    }
                if name == "account_funds":
                    return {"content": [{"type": "text", "text": json.dumps({"s": 0, "d": {"total_assets": 100000.0, "max_withdrawal": max_withdrawal}})}]}
                if name == "account_orders_active":
                    if arguments["trd_market"] == "HK":
                        return {"content": [{"type": "text", "text": json.dumps({"s": 0, "d": {"orders": [{"code": "HK.02269", "side": "SELL", "order_type": "STOP_LIMIT", "aux_price": 46.0, "price": 46.0, "order_status": "WAITING_SUBMIT"}]}})}]}
                    return {"content": [{"type": "text", "text": json.dumps({"s": 0, "d": {"orders": []}})}]}
                if name == "account_order_fills_today":
                    if arguments["trd_market"] == "HK":
                        return {
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps(
                                        {
                                            "s": 0,
                                            "d": {
                                                "order_fills": [
                                                    {"code": "HK.00100", "stock_name": "MINIMAX-W", "trd_side": "SELL", "price": "250", "qty": "20", "status": "OK"},
                                                    {"code": "HK.02269", "stock_name": "WUXI BIO", "trd_side": "BUY", "price": "50", "qty": "100", "status": "OK"},
                                                ]
                                            },
                                        }
                                    ),
                                }
                            ]
                        }
                    return {"content": [{"type": "text", "text": json.dumps({"s": 0, "d": {"order_fills": [{"code": "US.GEV", "stock_name": "GE Vernova", "trd_side": "BUY", "price": "724", "qty": "3", "status": "OK"}]}})}]}
                return {}

            c = MagicMock()
            c.call_tool.side_effect = fake_call
            return c

        out1 = fmc.build_futu_sync_block_from_mcp(client=make_fake_client(28000.0), ai_buy_tickers={"GEV"}, now_dt=dt_now)
        out2 = fmc.build_futu_sync_block_from_mcp(client=make_fake_client(28500.0), ai_buy_tickers={"GEV"}, now_dt=dt_now)
        # Tiny cash ratio wiggle must NOT change structural_hash
        self.assertEqual(out1["structural_hash"], out2["structural_hash"])
        # Zero sensitive raw figures in generated block
        for bad in ("ACC_SECRET", "100000", "28000"):
            self.assertNotIn(bad, out1["block_text"])
        self.assertIn("CLOSE | 00100.HK | 2026-12-21 | 250.00", out1["block_text"])
        self.assertIn("OPEN | HK | 02269.HK | WUXI BIO | 波段 | 2026-12-21 | 50.00 | 5.0% | 46.00 | PERSONAL", out1["block_text"])
        self.assertIn("OPEN | US | GEV | GE Vernova | 波段 | 2026-12-21 | 724.00 | 19.1% | 666.08 | AI", out1["block_text"])

        with tempfile.TemporaryDirectory() as tmp:
            st_p = os.path.join(tmp, "portfolio_state.json")
            ld_p = os.path.join(tmp, "trades_ledger.csv")
            sc_p = os.path.join(tmp, "daily_scanner.py")
            with open(sc_p, "w", encoding="utf-8") as f:
                f.write('MY_HOLDINGS_US = ["GEV"]\nMY_HOLDINGS_HK = ["00100.HK"]\n')
            with open(ld_p, "w", encoding="utf-8") as f:
                f.write("trade_id,market,ticker,name,strategy,entry_date,entry_price,pos_pct,stop_price,source,status,exit_date,exit_price,return_pct,notes\n")
                f.write("T1,HK,00100.HK,MINIMAX-W,波段,2026-12-16,201.8,7.4,175.9,PERSONAL,OPEN,,,,\n")
            with patch("grok_bridge._post_telegram_message", return_value=True), patch(
                "grok_bridge._recent_ai_buy_tickers", return_value={"GEV"}
            ):
                r1 = gb.sync_futu_from_mcp(
                    state_path=st_p,
                    ledger_path=ld_p,
                    scanner_path=sc_p,
                    notify_telegram=False,
                    now_dt=dt_now,
                    mcp_client=make_fake_client(28000.0),
                )
                r2 = gb.sync_futu_from_mcp(
                    state_path=st_p,
                    ledger_path=ld_p,
                    scanner_path=sc_p,
                    notify_telegram=False,
                    now_dt=dt_now,
                    mcp_client=make_fake_client(28500.0),
                )
            self.assertIsNotNone(r1)
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["trades_closed"], 1)
            self.assertEqual(r1["trades_opened"], 2)
            # Second identical call (only cash% changed) must dedup cleanly
            self.assertIsNone(r2)

    def test_run_cloud_job_from_gist_end_to_end(self):
        fake_req = {
            "request_id": "req-unit-1",
            "event_type": "平行試跑核對",
            "prompt": "核對現倉止蝕",
            "portfolio": {"cash_ratio_pct": 25.0, "holdings": []},
            "notify_telegram": False,
        }
        fake_reply = {
            "ok": True,
            "status_code": 200,
            "model": "gemini-4-hydrogen",
            "endpoint_type": "genai_dev",
            "text": "✅ 現倉無須改單",
            "search_queries": ["SMCI news"],
            "sources": [{"title": "Example", "uri": "https://example.com"}],
            "usage": {"totalTokenCount": 99},
            "error": "",
            "hint": "",
        }
        with patch("gemini_advisor.read_gist_json", return_value=fake_req), patch(
            "gemini_advisor.generate_with_gemini", return_value=fake_reply
        ) as mock_gen, patch("gemini_advisor.write_gist_json", return_value=True) as mock_write:
            rc = ga.run_cloud_job_from_gist()
        self.assertEqual(rc, 0)
        self.assertEqual(mock_gen.call_args.kwargs["endpoint_type"], "genai_dev")
        self.assertTrue(mock_gen.call_args.kwargs["enable_search"])
        written_name, written_payload = mock_write.call_args.args
        self.assertEqual(written_name, ga.GIST_REPLY_FILE)
        self.assertEqual(written_payload["request_id"], "req-unit-1")
        self.assertTrue(written_payload["ok"])
        self.assertEqual(written_payload["text"], "✅ 現倉無須改單")

    def test_sanitized_snapshot_includes_live_sector_exposure_without_dollars(self):
        fake_client = MagicMock()

        def fake_call(tool_name, args=None):
            def _wrap(obj):
                return {"content": [{"type": "text", "text": json.dumps(obj)}]}

            if tool_name == "account_authorized_trd_accs":
                return _wrap({"accounts": [{"account_id_str": "ACC_HIDDEN_999"}]})
            if tool_name == "account_positions":
                return _wrap(
                    {
                        "positions": [
                            {"code": "US.GKOS", "stock_name": "Glaukos", "qty": 15, "cost_price": 268.5, "nominal_price": 275.0, "market_val": 4125.0, "pl_ratio": 2.42, "currency": "USD"},
                            {"code": "US.MRNA", "stock_name": "Moderna", "qty": 8, "cost_price": 241.0, "nominal_price": 245.0, "market_val": 1960.0, "pl_ratio": 1.66, "currency": "USD"},
                            {"code": "HK.02269", "stock_name": "WUXI BIO", "qty": 500, "cost_price": 50.0, "nominal_price": 50.5, "market_val": 25250.0, "pl_ratio": 1.0, "currency": "HKD"},
                        ]
                    }
                )
            if tool_name == "account_funds":
                return _wrap({"total_assets": 400000.0, "max_withdrawal": 80000.0, "cash": 80000.0})
            return _wrap({"orders": []})

        fake_client.call_tool.side_effect = fake_call
        snap = fmc.fetch_sanitized_portfolio_snapshot(client=fake_client)
        # Must expose aggregated healthcare sector weight from LIVE holdings (incl. newly bought MRNA)
        sec_list = snap.get("sector_exposure_pct") or []
        self.assertTrue(len(sec_list) >= 1)
        med = next((s for s in sec_list if s["sector"] == "醫藥/醫療"), None)
        self.assertIsNotNone(med)
        self.assertEqual(len(med["tickers"]), 3)
        self.assertGreater(med["weight_pct"], 15.0)
        # Strict privacy: zero raw account id or dollar figures in sanitized snapshot
        raw_dump = json.dumps(snap, ensure_ascii=False)
        for bad in ("ACC_HIDDEN_999", "400000", "25250", "4125"):
            self.assertNotIn(bad, raw_dump)

    def test_inject_local_order_sizing_us_shares_margin_warn_and_hk_lots(self):
        # 1) US GILD 5% @ $162 with $50,606 total & $8,603 USD cash -> 15 shares, $2,430, SL -$165
        reply_us = (
            "✅ 三、今日富途操作\n\n"
            "📌 GILD（買入 5% 倉｜Limit $162.00）\n"
            "• 止蝕：$151.00（觸價限價）\n"
            "• 止賺：$178.60（限價）\n"
            "• 理由：FDA 批新藥催化"
        )
        funds_ok = {"total_assets_usd": 50606.0, "total_assets_hkd": 394726.0, "us_cash_usd": 8603.0, "hk_cash_hkd": 70000.0}
        out_us = ga.inject_local_order_sizing_into_reply(reply_us, [{"ticker": "GILD", "verdict": "BUY", "price": 162.0}], funds_ok)
        self.assertIn("買入 15 股", out_us)
        self.assertIn("US$2,430", out_us)
        self.assertIn("實佔 4.8%", out_us)
        self.assertIn("足夠免孖展", out_us)
        self.assertIn("-$165", out_us)
        self.assertIn("估計來回費約 US$4.0", out_us)
        # Idempotent if called twice
        self.assertEqual(ga.inject_local_order_sizing_into_reply(out_us, [], funds_ok), out_us)

        # Cumulative private fee reminder appended when local reports_dir exists
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, "pnl_reports_store.json"), "w", encoding="utf-8") as f:
                json.dump({"monthly": {"2026-12": {"period_cash_fees_hkd": 1500.0}}}, f)
            from datetime import datetime as _dt
            out_with_fee = ga.inject_local_order_sizing_into_reply(
                reply_us,
                [{"ticker": "GILD", "verdict": "BUY", "price": 162.0}],
                funds_ok,
                reports_dir=tmpdir,
                now_dt=_dt(2026, 12, 23, 18, 0, tzinfo=fmc.HK_TZ),
            )
            self.assertIn("費用紀律提醒", out_with_fee)
            self.assertIn("HK$1,500", out_with_fee)
            self.assertEqual(
                ga.inject_local_order_sizing_into_reply(out_with_fee, [], funds_ok, reports_dir=tmpdir, now_dt=_dt(2026, 12, 23, 18, 0, tzinfo=fmc.HK_TZ)),
                out_with_fee,
            )

        # 2) Insufficient USD cash must warn against margin
        funds_low = {"total_assets_usd": 50606.0, "total_assets_hkd": 394726.0, "us_cash_usd": 1000.0, "hk_cash_hkd": 70000.0}
        out_low = ga.inject_local_order_sizing_into_reply(reply_us, [], funds_low)
        self.assertIn("不足", out_low)
        self.assertIn("防借孖展", out_low)

        # 3) HK stock board-lot sizing
        reply_hk = (
            "📌 0700.HK（買入 10% 倉｜Limit $350.00）\n"
            "• 止蝕：$322.00（觸價限價）"
        )
        with patch.dict("local_advisor.HK_LOT_SIZES", {"0700.HK": 100}):
            out_hk = ga.inject_local_order_sizing_into_reply(reply_hk, [], funds_ok)
        self.assertIn("買入 1 手（100 股", out_hk)
        self.assertIn("HK$35,000", out_hk)

        # 4) Cloud prompt enforces >22% sector overlap rule, v3.16 SEC XBRL + 3b data guide + E2 red-light profit lock + 24h bad-news/earnings early exit, anti-prompt-injection firewall, 21d US advisory, HK-to-US rotation, RTH OCO, and HK 1-lot hard guard
        long_digest = "A" * 13000 + "TAIL_MARKER_MRNA"
        prompt = ga.build_cloud_advisor_prompt(
            "首2H訊號",
            "評審 GILD",
            {"sector_exposure_pct": [{"sector": "醫藥/醫療", "weight_pct": 18.8}]},
            ai_digest_text=long_digest,
        )
        self.assertGreaterEqual(ga.MAX_DIGEST_CHARS, 20000)
        self.assertIn("TAIL_MARKER_MRNA", prompt)
        self.assertIn("sector_exposure_pct", prompt)
        self.assertIn("22%", prompt)
        self.assertIn("v3.16", prompt)
        self.assertIn("[SEC財報]", prompt)
        self.assertIn("10MA 強龍頭二波", prompt)
        self.assertIn("[ATR波動配倉]", prompt)
        self.assertIn("Call牆", prompt)
        self.assertIn("1B", prompt)
        self.assertIn("四關低分", prompt)
        self.assertIn("妖股", prompt)
        self.assertIn("紅燈高位鎖半利", prompt)
        self.assertIn("24h 突發實質壞新聞", prompt)
        self.assertIn("<=5 交易日", prompt)
        self.assertIn("不可信外部數據", prompt)
        self.assertIn("僅限正規盤 RTH", prompt)
        self.assertIn("us_time_review_21d_tickers", prompt)
        self.assertIn("滿 21 交易日", prompt)
        self.assertIn("港轉美候選", prompt)
        self.assertIn("港股空間達標", prompt)
        self.assertIn("hk_candidate_lot_constraints", prompt)

    def test_hk_lot_constraints_from_mcp_and_10pct_cash_buffer_guard(self):
        fake_client = MagicMock()
        fake_client.call_tool.return_value = {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "ret_code": 0,
                            "data": {
                                "basic_list": [
                                    {"code": "HK.01138", "lot_size": 2000},
                                    {"code": "HK.01211", "lot_size": 100},
                                ]
                            },
                        }
                    ),
                }
            ]
        }
        lot_map = fmc.fetch_hk_lot_sizes_from_mcp(["1138.HK", "1211.HK"], client=fake_client)
        self.assertEqual(lot_map["1138.HK"], 2000)
        self.assertEqual(lot_map["01138.HK"], 2000)
        self.assertEqual(lot_map["1211.HK"], 100)

        # Extract HK candidates from live-style prompt text
        sample_prompt = (
            "1. 1138.HK(COSCO SHIP ENGY) | 現價:15.55 (+2.17%)\n"
            "2. 1211.HK(比亞迪股份) | 現價:57.05 (+0.88%)\n"
            "3. 02800.HK(盈富基金) | 現價:22.86 (+0.4%)\n"
        )
        cands = ga.extract_hk_candidates_from_text(sample_prompt)
        self.assertEqual([c["ticker"] for c in cands], ["1138.HK", "1211.HK"])
        self.assertAlmostEqual(cands[0]["price"], 15.55)

        # Build sanitized 1-lot constraints (zero dollar amounts leaked!)
        constraints = fmc.build_sanitized_hk_lot_constraints(
            cands,
            total_assets_hkd=400261.0,
            cash_ratio_pct=14.3,
            lot_sizes_map=lot_map,
        )
        by_tk = {c["ticker"]: c for c in constraints}
        self.assertEqual(by_tk["1138.HK"]["lot_size"], 2000)
        self.assertAlmostEqual(by_tk["1138.HK"]["min_1lot_weight_pct"], 7.8, places=1)
        self.assertAlmostEqual(by_tk["1138.HK"]["min_1lot_risk_pct_at_8sl"], 0.62, places=2)
        self.assertAlmostEqual(by_tk["1138.HK"]["post_1lot_cash_pct"], 6.5, places=1)
        self.assertTrue(by_tk["1138.HK"]["exceeds_half_risk_05"])
        self.assertTrue(by_tk["1138.HK"]["breaches_cash_buffer_10"])

        self.assertEqual(by_tk["1211.HK"]["lot_size"], 100)
        self.assertFalse(by_tk["1211.HK"]["exceeds_half_risk_05"])
        self.assertFalse(by_tk["1211.HK"]["breaches_cash_buffer_10"])

        serialized = json.dumps(constraints, ensure_ascii=False)
        for forbidden in ("400261", "31100"):
            self.assertNotIn(forbidden, serialized)

        # Local sizing uses live hk_lot_sizes (2,000 shares for 1138.HK, NOT 100 fallback!) and flags <10% cash buffer
        reply_hk = (
            "📌 1138.HK（買入 8% 倉｜Limit $15.55）\n"
            "• 止蝕：$14.31（觸價限價）"
        )
        local_funds = {
            "total_assets_hkd": 400261.0,
            "total_assets_usd": 51315.0,
            "hk_cash_hkd": 92000.0,
            "us_cash_usd": 7300.0,
            "cash_ratio_pct": 14.3,
            "hk_lot_sizes": lot_map,
        }
        out_hk = ga.inject_local_order_sizing_into_reply(reply_hk, [], local_funds)
        self.assertIn("買入 1 手（2,000 股", out_hk)
        self.assertIn("HK$31,100", out_hk)
        self.assertIn("買完可提取現金降至 6.5% (<10%緩衝)", out_hk)

    def test_fetch_sanitized_portfolio_snapshot_includes_us_21d_maturity(self):
        from datetime import datetime

        def _wrap(data):
            return {"content": [{"type": "text", "text": json.dumps({"d": data})}]}

        fake_client = MagicMock()

        def fake_call(tool_name, args):
            if tool_name == "account_authorized_trd_accs":
                return _wrap({"accounts": [{"account_id_str": "ACC_HIDDEN_1"}]})
            if tool_name == "account_positions":
                return _wrap(
                    [
                        {"code": "US.COST", "stock_name": "Costco", "qty": 10, "cost_price": 100.0, "nominal_price": 108.0, "market_val": 1080.0, "currency": "USD"},
                        {"code": "US.SGOV", "stock_name": "SGOV", "qty": 50, "cost_price": 100.0, "nominal_price": 100.5, "market_val": 5025.0, "currency": "USD"},
                        {"code": "HK.00300", "stock_name": "美的集團", "qty": 100, "cost_price": 95.0, "nominal_price": 102.0, "market_val": 10200.0, "currency": "HKD"},
                    ]
                )
            if tool_name == "account_funds":
                return _wrap({"total_assets": 200000.0, "max_withdrawal": 40000.0, "cash": 40000.0})
            return _wrap({"orders": []})

        fake_client.call_tool.side_effect = fake_call
        with tempfile.TemporaryDirectory() as tmpdir:
            lp = os.path.join(tmpdir, "trades_ledger.csv")
            with open(lp, "w", encoding="utf-8", newline="") as f:
                f.write(
                    "trade_id,market,ticker,name,strategy,source,entry_date,entry_price,weight_pct,stop_price,exit_date,exit_price,notes\n"
                    "T1,US,COST,Costco,波段,AI,2026-11-24,100.0,5.0,93.0,,,\n"
                    "T2,US,SGOV,SGOV,ETF,AI,2026-11-01,100.0,10.0,99.0,,,\n"
                    "T3,HK,0300.HK,美的集團,波段,AI,2026-11-01,95.0,6.0,88.0,,,\n"
                )
            snap = fmc.fetch_sanitized_portfolio_snapshot(
                client=fake_client,
                ledger_path=lp,
                ref_dt=datetime(2026, 12, 23, 9, 0, tzinfo=fmc.HK_TZ),
            )
        self.assertEqual(len(snap["us_time_review_21d_tickers"]), 1)
        self.assertEqual(snap["us_time_review_21d_tickers"][0]["ticker"], "COST")
        self.assertEqual(snap["us_time_review_21d_tickers"][0]["held_trading_days"], 21)
        by_tk = {h["ticker"]: h for h in snap["holdings"]}
        self.assertTrue(by_tk["COST"]["time_review_21d"])
        self.assertFalse(by_tk["SGOV"]["time_review_21d"])
        self.assertFalse(by_tk["00300.HK"]["time_review_21d"])
        self.assertNotIn("ACC_HIDDEN_1", json.dumps(snap, ensure_ascii=False))
        self.assertNotIn("200000", json.dumps(snap, ensure_ascii=False))

    def test_cost_accounting_thinking_budget_daily_cap_and_402_alert(self):
        from datetime import datetime as _dt

        # 1) thinking_budget only injected when explicitly specified
        p_default = ga.build_generate_payload("hello", enable_search=False)
        self.assertNotIn("thinkingConfig", p_default["generationConfig"])
        p_capped = ga.build_generate_payload("hello", enable_search=True, thinking_budget=2048)
        self.assertEqual(p_capped["generationConfig"]["thinkingConfig"]["thinkingBudget"], 2048)

        # 2) Accurate USD/HKD cost estimation + JSONL ledger + monthly summary + footer
        with tempfile.TemporaryDirectory() as tmp:
            ledger_p = os.path.join(tmp, "gemini_cost_ledger.jsonl")
            dt_now = _dt(2026, 12, 30, 10, 0, tzinfo=fmc.HK_TZ)
            # Hydrogen: 20k input ($0.03) + (1k cand + 3k thought)=4k out ($0.03) = $0.06
            c1 = ga.record_gemini_usage_cost(
                "gemini-4-hydrogen",
                {"promptTokenCount": 20000, "candidatesTokenCount": 1000, "thoughtsTokenCount": 3000, "totalTokenCount": 24000},
                search_queries=3,
                caller="advisor",
                now_dt=dt_now,
                ledger_path=ledger_p,
            )
            self.assertAlmostEqual(c1["cost_usd"], 0.06, places=5)
            # Flash-Lite: 10k input ($0.003) + 2k out ($0.005) = $0.008
            c2 = ga.record_gemini_usage_cost(
                "gemini-3.5-flash-lite",
                {"promptTokenCount": 10000, "candidatesTokenCount": 2000, "totalTokenCount": 12000},
                search_queries=2,
                caller="news_vet",
                now_dt=dt_now,
                ledger_path=ledger_p,
            )
            self.assertAlmostEqual(c2["cost_usd"], 0.008, places=5)
            # Different month should NOT be counted in 2026-12 summary
            ga.record_gemini_usage_cost(
                "gemini-4-hydrogen",
                {"promptTokenCount": 10000, "candidatesTokenCount": 1000, "totalTokenCount": 11000},
                now_dt=_dt(2026, 11, 30, 10, 0, tzinfo=fmc.HK_TZ),
                ledger_path=ledger_p,
            )
            msum = ga.get_monthly_gemini_cost_summary(now_dt=dt_now, ledger_path=ledger_p)
            self.assertEqual(msum["calls"], 2)
            self.assertAlmostEqual(msum["cost_usd"], 0.068, places=4)
            footer = ga.format_gemini_cost_footer(c1, msum, daily_count=2, daily_cap=3)
            self.assertIn("AI Studio 本次實耗 ~US$0.06", footer)
            self.assertIn("本月累計 ~US$0.07", footer)
            self.assertIn("今日自動配額 2/3", footer)

            # 3) Option 1 default-OFF: blocks auto Telegram Cloud Bot unless ENABLE_ANTIGRAVITY_TG_BOT=1
            state_p = os.path.join(tmp, "dispatch_state.json")

            def _secret_off(name):
                return "" if name == "ENABLE_ANTIGRAVITY_TG_BOT" else "DUMMY"

            with patch.object(ga, "LOCAL_APPDATA_DIR", tmp), patch.object(
                ga, "_load_local_secret", side_effect=_secret_off
            ), patch("gemini_advisor.subprocess.Popen") as mock_popen:
                self.assertFalse(ga.is_auto_antigravity_tg_dispatch_enabled())
                self.assertFalse(ga.spawn_async_antigravity_review("訊號", "E0", now_dt=dt_now, state_path=state_p, max_daily=3))
                self.assertEqual(mock_popen.call_count, 0)

            # 3b) Opt-in ON (ENABLE_ANTIGRAVITY_TG_BOT=1) enforces daily dispatch cap (max_daily=3) and resets next day
            def _secret_on(name):
                return "1" if name == "ENABLE_ANTIGRAVITY_TG_BOT" else "DUMMY"

            with patch.object(ga, "LOCAL_APPDATA_DIR", tmp), patch.object(
                ga, "_load_local_secret", side_effect=_secret_on
            ), patch("gemini_advisor.subprocess.Popen") as mock_popen:
                self.assertTrue(ga.is_auto_antigravity_tg_dispatch_enabled())
                self.assertTrue(ga.spawn_async_antigravity_review("訊號", "E1", now_dt=dt_now, state_path=state_p, max_daily=3))
                self.assertTrue(ga.spawn_async_antigravity_review("訊號", "E2", now_dt=dt_now, state_path=state_p, max_daily=3))
                self.assertTrue(ga.spawn_async_antigravity_review("訊號", "E3", now_dt=dt_now, state_path=state_p, max_daily=3))
                self.assertFalse(ga.spawn_async_antigravity_review("訊號", "E4", now_dt=dt_now, state_path=state_p, max_daily=3))
                self.assertEqual(mock_popen.call_count, 3)
                # Next HKT day resets quota
                dt_next = _dt(2026, 12, 31, 6, 0, tzinfo=fmc.HK_TZ)
                self.assertTrue(ga.spawn_async_antigravity_review("訊號", "E4", now_dt=dt_next, state_path=state_p, max_daily=3))
                self.assertEqual(mock_popen.call_count, 4)

            # 4) HTTP 402 Telegram alert dedups 1x/HKT day and respects sleep mute window
            alert_p = os.path.join(tmp, "alert_402.json")
            with patch.object(ga, "_load_local_secret", return_value="DUMMY"), patch.object(
                ga, "_post_telegram_message", return_value=True
            ) as mock_tg:
                self.assertFalse(ga.notify_gemini_402_if_needed("評審", "depleted", now_dt=_dt(2026, 12, 30, 3, 0, tzinfo=fmc.HK_TZ), state_path=alert_p))
                self.assertTrue(ga.notify_gemini_402_if_needed("評審", "depleted", now_dt=dt_now, state_path=alert_p))
                self.assertFalse(ga.notify_gemini_402_if_needed("排雷", "depleted", now_dt=dt_now, state_path=alert_p))
                self.assertEqual(mock_tg.call_count, 1)
                self.assertIn("aistudio.google.com/billing", mock_tg.call_args.args[0])

    def test_desktop_bridge_export_context_and_commit_review(self):
        from datetime import datetime as _dt

        with tempfile.TemporaryDirectory() as tmp:
            digest_p = os.path.join(tmp, "ai_digest.txt")
            live_p = os.path.join(tmp, "live_signals.txt")
            hist_p = os.path.join(tmp, "gemini_decisions_history.jsonl")
            with open(digest_p, "w", encoding="utf-8") as f:
                f.write("[3. 美股候選]\nFIGS 現價 22.76\n")
            with open(live_p, "w", encoding="utf-8") as f:
                f.write("[美股開市首2H 5日短波段訊號]\n1. [Tier A] ZS 現價 $310.46\n")

            dt_mute = _dt(2026, 12, 30, 3, 15, tzinfo=fmc.HK_TZ)
            dt_morning = _dt(2026, 12, 30, 8, 45, tzinfo=fmc.HK_TZ)
            dt_evening = _dt(2026, 12, 30, 22, 50, tzinfo=fmc.HK_TZ)
            ts_ev = dt_evening.timestamp() - 180.0
            os.utime(live_p, (ts_ev, ts_ev))

            ctx = ga.export_local_desktop_context(
                digest_path=digest_p,
                include_futu=False,
                history_path=hist_p,
                now_dt=dt_evening,
                live_signals_path=live_p,
            )
            self.assertIn("FIGS 現價 22.76", ctx["digest_excerpt"])
            self.assertTrue(bool(ctx["digest_mtime_hk"]))
            self.assertIn("ZS 現價 $310.46", ctx["live_signals_excerpt"])
            self.assertTrue(ctx["has_fresh_us_first2h_signal"])
            self.assertEqual(ctx["already_logged_today"], [])

            ctx_stale = ga.export_local_desktop_context(
                digest_path=digest_p,
                include_futu=False,
                history_path=hist_p,
                now_dt=dt_morning,
                live_signals_path=live_p,
            )
            self.assertFalse(ctx_stale["has_fresh_us_first2h_signal"])

            sample_review = (
                "🎯 結論：美股黃燈半注，FIGS 小注跟進。\n\n"
                "📊 一、大市 ＆ 倉位快覽\n• 大市：黃燈半注\n\n"
                "[ANTIGRAVITY_DECISIONS]\n"
                '[{"ticker":"FIGS","verdict":"BUY","price":22.76,"weight_pct":2.5,"reason_cat":"CLEAN","horizon_days":21,"reason":"NEWS_CLEAR"},'
                '{"ticker":"2723.HK","verdict":"VETO","price":45.0,"reason_cat":"OTHER","horizon_days":35,"reason":"CRASH_KNIFE"}]\n'
                "[/ANTIGRAVITY_DECISIONS]"
            )

            # Mute window: logs decisions to PK ledger, suppresses Telegram push
            with patch.object(ga, "_load_local_secret", return_value="DUMMY"), patch.object(
                ga, "_send_telegram_chunks"
            ) as mock_send:
                r1 = ga.commit_local_desktop_review(
                    sample_review,
                    event_type="晨間滿血評審 (Desktop Ultra)",
                    send_tg=True,
                    include_futu=False,
                    history_path=hist_p,
                    now_dt=dt_mute,
                )
            self.assertEqual(r1["decisions_parsed"], 2)
            self.assertEqual(r1["decisions_added"], 2)
            self.assertTrue(r1["skipped_mute_window"])
            self.assertFalse(r1["telegram_sent"])
            mock_send.assert_not_called()

            # Context now reflects today's already-logged decisions
            ctx2 = ga.export_local_desktop_context(
                digest_path=digest_p,
                include_futu=False,
                history_path=hist_p,
                now_dt=dt_morning,
            )
            self.assertEqual(len(ctx2["already_logged_today"]), 2)

            # Morning push: deduplicates PK entries (added == 0), strips JSON tag, sends HTML card with HK$0 footer
            with patch.object(ga, "_load_local_secret", return_value="DUMMY"), patch.object(
                ga, "_send_telegram_chunks"
            ) as mock_send:
                r2 = ga.commit_local_desktop_review(
                    sample_review,
                    event_type="晨間滿血評審 (Desktop Ultra)",
                    send_tg=True,
                    include_futu=False,
                    history_path=hist_p,
                    now_dt=dt_morning,
                )
            self.assertEqual(r2["decisions_parsed"], 2)
            self.assertEqual(r2["decisions_added"], 0)
            self.assertFalse(r2["skipped_mute_window"])
            self.assertTrue(r2["telegram_sent"])
            mock_send.assert_called_once()
            sent_html = mock_send.call_args.args[0]
            self.assertNotIn("[ANTIGRAVITY_DECISIONS]", sent_html)
            self.assertIn("AI Studio 額外費用 HK$0", sent_html)
            self.assertIn("Antigravity Desktop Pro (AI Ultra)", sent_html)

    def test_inject_local_order_sizing_skips_section2_and_deducts_cumulative_cash(self):
        reply_multi = (
            "🔍 二、個股排雷分析\n\n"
            "📌 VNT（Vontier）｜✅ 建議買入（半注 0.5% 風險）\n"
            "• 防守：止蝕 $41.54\n\n"
            "✅ 三、今日富途操作\n\n"
            "📌 VNT（買入 7.3% 倉｜Limit $44.58）\n"
            "• 止蝕：$41.54（觸價限價）\n\n"
            "📌 NAVN（買入 4.2% 倉｜Limit $31.26）\n"
            "• 止蝕：$28.05（觸價限價）"
        )
        funds = {
            "total_assets_usd": 50600.0,
            "total_assets_hkd": 394680.0,
            "us_cash_usd": 4022.0,
            "hk_cash_hkd": 70000.0,
            "cash_ratio_pct": 23.8,
        }
        out = ga.inject_local_order_sizing_into_reply(
            reply_multi,
            [{"ticker": "VNT", "verdict": "BUY", "price": 44.58, "weight_pct": 7.3}],
            funds,
        )
        sec2, sec3 = out.split("✅ 三、今日富途操作", 1)
        self.assertNotIn("實際落單", sec2)
        self.assertNotIn("買入 5 股", sec2)
        self.assertIn("買入 82 股", sec3)
        self.assertIn("可用美元 $4,022 足夠免孖展（買後餘約", sec3)
        self.assertIn("買完前單後餘可用美元", sec3)
        self.assertIn("不足（尚欠約 US$", sec3)
        self.assertIn("請先從港幣兌匯或只買單一首選防借孖展", sec3)


if __name__ == "__main__":
    unittest.main()
