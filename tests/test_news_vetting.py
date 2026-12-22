# -*- coding: utf-8 -*-
"""Unit tests for radar_signals/news_vetting.py and daily_scanner.py news vetting integration (100% offline)."""

import json
import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import daily_scanner as ds
import radar_signals.news_vetting as nv


class TestNewsVetting(unittest.TestCase):
    def test_detect_recent_equity_offering_catches_424b5_and_skips_bonds(self):
        recent_equity = {
            "form": ["8-K", "424B5", "4"],
            "filingDate": ["2026-12-19", "2026-12-18", "2026-12-10"],
            "primaryDocDescription": ["8-K", "PROSPECTUS SUPPLEMENT", "FORM 4"],
            "primaryDocument": ["f8k.htm", "kod_424b5.htm", "form4.xml"],
        }
        flag = nv.detect_recent_equity_offering(recent_equity, cutoff_str="2026-12-01")
        self.assertIsNotNone(flag)
        self.assertEqual(flag["form"], "424B5")
        self.assertEqual(flag["filing_date"], "2026-12-18")

        recent_bond = {
            "form": ["424B5"],
            "filingDate": ["2026-12-18"],
            "primaryDocDescription": ["Senior Notes due 2031"],
            "primaryDocument": ["notes_424b5.htm"],
        }
        self.assertIsNone(nv.detect_recent_equity_offering(recent_bond, cutoff_str="2026-12-01"))

    def test_parse_gemini_news_vetting_json_handles_fences_and_aliases(self):
        raw = (
            "以下是排雷結果：\n```json\n"
            '[{"ticker":"kod","status":"RED","reason_tag":"offering","summary":"完成 5 億美元配股並跌穿配股價"},'
            '{"ticker":"SN","status":"黃牌","reason_tag":"INSIDER_SELL","summary":"CEO 近期減持套現"},'
            '{"ticker":"00700","status":"CLEAR","reason_tag":"NEWS_CLEAR","summary":"無配股或重大利空"}]\n'
            "```\n完。"
        )
        rows = nv.parse_gemini_news_vetting_json(raw)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["ticker"], "KOD")
        self.assertEqual(rows[0]["status"], "RED")
        self.assertEqual(rows[1]["status"], "WARN")
        self.assertEqual(rows[2]["status"], "CLEAR")

    def test_merge_sec_and_gemini_forces_red_on_offering(self):
        sec_flag = {"form": "424B5", "filing_date": "2026-12-18", "description": "PROSPECTUS SUPPLEMENT"}
        gemini_clear = {
            "status": "CLEAR",
            "badge": "✅ 新聞乾淨",
            "summary": "臨床數據正面",
            "reason_tag": "NEWS_CLEAR",
            "source": "GEMINI_SEARCH",
            "checked_at_hk": "2026-12-22 11:30 HKT",
        }
        merged = nv.merge_sec_and_gemini_vetting("KOD", sec_flag, gemini_clear, "2026-12-22 11:30 HKT")
        self.assertEqual(merged["status"], "RED")
        self.assertEqual(merged["source"], "SEC+GEMINI")
        self.assertIn("配股", merged["badge"])
        self.assertIn("424B5", merged["summary"])

    def test_attach_news_vetting_cache_respects_6h_ttl_and_demotes_red_stock(self):
        hk_tz = ZoneInfo("Asia/Hong_Kong")
        dt_now = datetime(2026, 12, 22, 11, 30, tzinfo=hk_tz)
        kod = {
            "ticker": "KOD",
            "name": "Kodiak Sciences",
            "close": 117.3,
            "boll_mid": 118.45,
            "boll_up": 131.37,
            "boll_low": 105.52,
            "trend_ok": True,
            "rs_value": 252.46,
            "vcp_tight": False,
            "total_score": 4.0,
        }
        figs = {
            "ticker": "FIGS",
            "name": "FIGS, Inc.",
            "close": 22.67,
            "boll_mid": 21.95,
            "boll_up": 23.33,
            "boll_low": 20.58,
            "trend_ok": True,
            "rs_value": 80.48,
            "vcp_tight": False,
            "total_score": 5.0,
        }
        cache_data = {
            "US": {"all_items": [kod, figs], "items": [kod, figs]},
            "HK": {"all_items": [], "items": []},
        }
        fake_gemini = {
            "KOD": {
                "status": "RED",
                "badge": "🚨 排雷紅牌(配股)",
                "summary": "12/18 完成公開配股破發",
                "reason_tag": "OFFERING",
                "source": "GEMINI_SEARCH",
                "checked_at_hk": "2026-12-22 11:30 HKT",
            },
            "FIGS": {
                "status": "CLEAR",
                "badge": "✅ 新聞乾淨",
                "summary": "無配股或負面公告",
                "reason_tag": "NEWS_CLEAR",
                "source": "GEMINI_SEARCH",
                "checked_at_hk": "2026-12-22 11:30 HKT",
            },
        }
        with patch.object(
            nv,
            "fetch_us_sec_offering_flags",
            return_value={"KOD": {"form": "424B5", "filing_date": "2026-12-18"}, "FIGS": None},
        ), patch.object(nv, "fetch_gemini_news_vetting_batch", return_value=fake_gemini) as mock_gem:
            stats1 = nv.attach_news_vetting_to_cache(cache_data, now_dt=dt_now, max_gemini_tickers=6)
            # Second call within 6h must reuse cache and NOT invoke Gemini again
            stats2 = nv.attach_news_vetting_to_cache(cache_data, now_dt=dt_now, max_gemini_tickers=6)

        self.assertEqual(mock_gem.call_count, 1)
        self.assertEqual(stats1["sec_flagged"], 1)
        self.assertEqual(stats1["gemini_fetched"], 2)
        self.assertEqual(stats2["gemini_fetched"], 0)
        self.assertEqual(kod["news_vetting"]["status"], "RED")
        self.assertEqual(figs["news_vetting"]["status"], "CLEAR")

        # RED news stock must be demoted below healthy near-20MA leader FIGS
        ranked = sorted([kod, figs], key=ds._us_investability_sort_key, reverse=True)
        self.assertEqual(ranked[0]["ticker"], "FIGS")
        self.assertEqual(ranked[1]["ticker"], "KOD")

        # Row HTML must render exact red pill + veto banner text + news_vetting in base64 payload
        row_html, _ = ds._render_single_row_and_card("1", kod, "US", {}, source_tag="日線 1D")
        self.assertIn("🚨 排雷紅牌(配股)", row_html)
        import base64, re
        m = re.search(r'data-ai-b64="([^"]+)"', row_html)
        self.assertIsNotNone(m)
        payload = json.loads(base64.b64decode(m.group(1)).decode("utf-8"))
        self.assertEqual(payload["news_vetting"]["status"], "RED")
        self.assertIn("新聞排雷一票否決", payload["verdict_text"])

        # Unvetted daily row MUST display explicit neutral badge "⚪ 未審新聞"
        unvetted_hk = {
            "ticker": "0300.HK",
            "name": "Midea Group",
            "close": 102.9,
            "boll_mid": 101.28,
            "boll_up": 103.62,
            "boll_low": 98.95,
            "trend_ok": True,
            "rs_value": 1.2,
            "total_score": 8.5,
        }
        uv_html, _ = ds._render_single_row_and_card("1", unvetted_hk, "HK", {}, source_tag="日線 1D")
        self.assertIn("⚪ 未審新聞", uv_html)

        # HK top-ranked 8.5/10 trend+RS leader must be selected before lower-scored breakout
        hk_brk = {"ticker": "2018.HK", "name": "AAC", "total_score": 4.0, "hk_early_breakout": True, "rs_value": 5.0}
        targets, _ = nv._pick_vetting_targets({"US": {"all_items": []}, "HK": {"all_items": [hk_brk, unvetted_hk]}}, max_gemini_tickers=8)
        self.assertEqual(targets[0]["ticker"], "0300.HK")

        # Regenerated template must contain risk disclaimer and unvetted fallback copy
        tpl = open(os.path.join(ds.PROJECT_DIR, "radar_template.html"), encoding="utf-8").read()
        self.assertIn("公開版風險提示", tpl)
        self.assertIn("尚未經 AI 新聞排雷", tpl)

    def test_gemini_news_vetting_graceful_fallback_without_key(self):
        res = nv.fetch_gemini_news_vetting_batch([{"ticker": "AAPL", "name": "Apple"}], api_key="")
        self.assertEqual(res, {})


if __name__ == "__main__":
    unittest.main()
