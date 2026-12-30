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

        # 1) US RED stock (KOD): red pill MUST be slot 1 (before pos pill)
        row_html, _ = ds._render_single_row_and_card("1", kod, "US", {}, source_tag="日線 1D")
        kod_pills = row_html[row_html.index("sli-bottom"):]
        self.assertIn("🚨 排雷紅牌(配股)", kod_pills)
        self.assertLess(kod_pills.index("🚨 排雷紅牌(配股)"), kod_pills.index("貼20日線"))
        import base64, re
        m = re.search(r'data-ai-b64="([^"]+)"', row_html)
        self.assertIsNotNone(m)
        payload = json.loads(base64.b64decode(m.group(1)).decode("utf-8"))
        self.assertEqual(payload["news_vetting"]["status"], "RED")
        self.assertIn("新聞排雷一票否決", payload["verdict_text"])

        # 2) US CLEAR stock (FIGS): slot order = pos -> ✅ 新聞乾淨 -> RS
        figs_html, _ = ds._render_single_row_and_card("1", figs, "US", {}, source_tag="日線 1D")
        figs_pills = figs_html[figs_html.index("sli-bottom"):]
        self.assertLess(figs_pills.index("貼20日線"), figs_pills.index("✅ 新聞乾淨"))
        self.assertLess(figs_pills.index("✅ 新聞乾淨"), figs_pills.index("RS +80.5%"))

        # 3) US unvetted stock (SN): ⚪ 未審新聞 MUST sit at the very end (after RS)
        sn = {
            "ticker": "SN", "name": "SharkNinja", "close": 253.36, "boll_mid": 245.64,
            "boll_up": 266.89, "boll_low": 224.4, "trend_ok": True, "rs_value": 55.3, "total_score": 4.0,
        }
        sn_html, _ = ds._render_single_row_and_card("4", sn, "US", {}, source_tag="日線 1D")
        sn_pills = sn_html[sn_html.index("sli-bottom"):]
        self.assertLess(sn_pills.index("RS +55.3%"), sn_pills.index("⚪ 未審新聞"))

        # 4) HK early breakout (1024.HK): 🔥 放量起爆初段 before 四關 2.0/10, and ⚪ 未審新聞 at end
        hk_brk = {
            "ticker": "1024.HK", "name": "快手-W", "close": 23.38, "boll_mid": 21.14,
            "boll_up": 23.16, "boll_low": 19.13, "total_score": 2.0, "hk_early_breakout": True,
            "rs_value": 16.9, "rvol": 1.56,
        }
        brk_html, _ = ds._render_single_row_and_card("4", hk_brk, "HK", {}, source_tag="日線 1D")
        brk_pills = brk_html[brk_html.index("sli-bottom"):]
        self.assertLess(brk_pills.index("🔥 放量起爆初段"), brk_pills.index("四關 2.0/10"))
        self.assertLess(brk_pills.index("四關 2.0/10"), brk_pills.index("⚪ 未審新聞"))

        # 5) HK 8.0/10 narrow-runway rebound (0300.HK): capped at 6.5/10 (Option 2) while preserving raw_score=8.0
        unvetted_hk = {
            "ticker": "0300.HK", "name": "Midea Group", "close": 102.9, "boll_mid": 101.28,
            "boll_up": 103.62, "boll_low": 98.95, "trend_ok": False, "rs_value": -0.1,
            "total_score": 8.0,
        }
        uv_html, _ = ds._render_single_row_and_card("5", unvetted_hk, "HK", {}, source_tag="日線 1D")
        uv_pills = uv_html[uv_html.index("sli-bottom"):]
        self.assertIn("空間偏窄(原8)", uv_pills)
        self.assertIn('data-score="6.5"', uv_html)
        self.assertIn('data-raw-score="8.0"', uv_html)
        self.assertIn('data-style="寬鬆機會波段"', uv_html)
        self.assertLess(uv_pills.index("空間偏窄(原8)"), uv_pills.index("⚪ 未審新聞"))

        # HK top-ranked 8.5/10 trend+RS leader must be selected before lower-scored breakout
        hk_strong = {
            "ticker": "0300.HK", "name": "Midea Group", "total_score": 8.5,
            "trend_ok": True, "rs_value": 1.2,
        }
        targets, _ = nv._pick_vetting_targets({"US": {"all_items": []}, "HK": {"all_items": [hk_brk, hk_strong]}}, max_gemini_tickers=8)
        self.assertEqual(targets[0]["ticker"], "0300.HK")

        # Regenerated template must contain risk disclaimer and unvetted fallback copy
        tpl = open(os.path.join(ds.PROJECT_DIR, "radar_template.html"), encoding="utf-8").read()
        self.assertIn("公開版風險提示", tpl)
        self.assertIn("尚未經 AI 新聞排雷", tpl)

    def test_gemini_news_vetting_graceful_fallback_without_key(self):
        res = nv.fetch_gemini_news_vetting_batch([{"ticker": "AAPL", "name": "Apple"}], api_key="")
        self.assertEqual(res, {})

    def test_space_and_rr_pills_and_filter_option_c(self):
        # 1) Tight HK resistance + low R:R (0300.HK) -> 🧱 近阻 +0.9% · 1:0.6, data-space-ok="0"
        midea = {
            "ticker": "0300.HK", "name": "Midea Group", "close": 102.7, "boll_mid": 101.28,
            "boll_up": 103.58, "boll_low": 98.95, "res1_price": 103.58, "res1_pct": 0.9,
            "sup1_price": 101.27, "rr_ratio": 0.62, "total_score": 8.0, "trend_ok": False, "rs_value": -0.1,
        }
        m_html, _ = ds._render_single_row_and_card("5", midea, "HK", {}, source_tag="日線 1D")
        m_pills = m_html[m_html.index("sli-bottom"):]
        self.assertIn('data-space-ok="0"', m_html)
        self.assertIn("🧱 近阻 +0.9% · 1:0.6", m_pills)
        self.assertLess(m_pills.index("空間偏窄(原8)"), m_pills.index("🧱 近阻 +0.9% · 1:0.6"))
        self.assertLess(m_pills.index("🧱 近阻 +0.9% · 1:0.6"), m_pills.index("⚪ 未審新聞"))

        # 2) US near Call Wall (< 2%) even when chart R1 is far -> 🧱 近Call牆, data-space-ok="0"
        amzn = {
            "ticker": "AMZN", "name": "Amazon", "close": 267.83, "boll_mid": 256.19,
            "boll_up": 275.0, "boll_low": 245.19, "res1_price": 285.0, "res1_pct": 6.4,
            "sup1_price": 256.19, "rr_ratio": 2.2, "trend_ok": True, "rs_value": 10.6, "total_score": 7.0,
            "options_intel": {"call_wall_pct": 0.8},
        }
        a_html, _ = ds._render_single_row_and_card("4", amzn, "US", {}, source_tag="日線 1D")
        self.assertIn('data-space-ok="0"', a_html)
        self.assertIn("🧱 近Call牆 +0.8% · 1:2.2", a_html[a_html.index("sli-bottom"):])

        # 3) Ample runway (MRNA: +7.6% & 1:2.4) -> 🎯 空間 +7.6% · 1:2.4, data-space-ok="1"
        mrna = {
            "ticker": "MRNA", "name": "Moderna", "close": 245.66, "boll_mid": 237.88,
            "boll_up": 264.38, "boll_low": 211.0, "res1_price": 264.38, "res1_pct": 7.6,
            "sup1_price": 237.88, "rr_ratio": 2.41, "trend_ok": True, "rs_value": 40.0, "total_score": 9.5,
        }
        mr_html, _ = ds._render_single_row_and_card("3", mrna, "US", {}, source_tag="日線 1D")
        self.assertIn('data-space-ok="1"', mr_html)
        self.assertIn("🎯 空間 +7.6% · 1:2.4", mr_html[mr_html.index("sli-bottom"):])

        # 4) Both US and HK filter groups include SPACE_OK button + handler
        tpl = open(os.path.join(ds.PROJECT_DIR, "radar_template.html"), encoding="utf-8").read()
        self.assertEqual(tpl.count('data-fval="SPACE_OK"'), 2)
        self.assertIn('style === "SPACE_OK"', tpl)

    def test_hk_runway_score_cap_and_us_low_price_fee_warn(self):
        import base64, re

        # 1) HK stock with ample runway (res1=6.5%, res2=18.0%) is NOT capped and outranks narrow 9.0->6.5 HK stock
        hk_good = {
            "ticker": "0700.HK", "name": "騰訊控股", "close": 350.0, "boll_mid": 340.0,
            "boll_up": 372.75, "boll_low": 307.25, "res1_price": 372.75, "res1_pct": 6.5,
            "res2_price": 413.0, "res2_pct": 18.0, "sup1_price": 330.0, "total_score": 8.5,
            "trend_ok": False, "rs_value": 2.0,
        }
        hk_narrow = {
            "ticker": "0293.HK", "name": "國泰航空", "close": 14.93, "boll_mid": 14.5,
            "boll_up": 15.15, "boll_low": 13.85, "res1_price": 15.15, "res1_pct": 1.5,
            "res2_price": 16.27, "res2_pct": 9.0, "sup1_price": 13.85, "total_score": 9.0,
            "trend_ok": False, "rs_value": -3.6,
        }
        g_html, _ = ds._render_single_row_and_card("1", hk_good, "HK", {}, source_tag="日線 1D")
        self.assertIn('data-score="8.5"', g_html)
        self.assertIn('data-style="嚴格順勢精選"', g_html)
        self.assertIn("轉勢反彈", g_html[g_html.index("sli-bottom"):])

        ranked_hk = sorted([hk_narrow, hk_good], key=ds._hk_investability_sort_key, reverse=True)
        self.assertEqual(ranked_hk[0]["ticker"], "0700.HK")
        self.assertEqual(ranked_hk[1]["ticker"], "0293.HK")
        # Raw cache score must not be mutated
        self.assertEqual(hk_narrow["total_score"], 9.0)

        # 2) HK weekly (1W) with narrow res1 is NOT capped
        sc_w, capped_w, _, _ = ds._hk_effective_score_and_cap(hk_narrow, "週線 1W")
        self.assertEqual(sc_w, 9.0)
        self.assertFalse(capped_w)

        # 3) US leader with RS line near high and narrow res1=2.0% is NOT capped and stays top ranked
        us_lead = {
            "ticker": "VRT", "name": "Vertiv", "close": 100.0, "boll_mid": 98.0,
            "boll_up": 102.0, "boll_low": 94.0, "res1_price": 102.0, "res1_pct": 2.0,
            "res2_price": 103.0, "res2_pct": 3.0, "trend_ok": True, "rs_value": 55.0,
            "rs_line_near_high": True, "total_score": 8.0,
        }
        us_other = {
            "ticker": "XYZ", "name": "Other Corp", "close": 50.0, "boll_mid": 49.0,
            "boll_up": 56.0, "boll_low": 42.0, "res1_price": 56.0, "res1_pct": 12.0,
            "res2_price": 62.0, "res2_pct": 24.0, "trend_ok": True, "rs_value": 30.0,
            "rs_line_near_high": False, "total_score": 8.0,
        }
        ranked_us = sorted([us_other, us_lead], key=ds._us_investability_sort_key, reverse=True)
        self.assertEqual(ranked_us[0]["ticker"], "VRT")
        u_html, _ = ds._render_single_row_and_card("1", us_lead, "US", {}, source_tag="日線 1D")
        self.assertIn('data-score="8.0"', u_html)
        self.assertNotIn("空間偏窄(原", u_html)

        # 4) US sub-$10 stock displays ⚠️ <$10費貴 pill and payload flag without altering US rank
        us_penny = {
            "ticker": "ASPI", "name": "ASP Isotopes", "close": 2.58, "boll_mid": 2.50,
            "boll_up": 3.00, "boll_low": 2.00, "res1_price": 3.00, "res1_pct": 16.3,
            "trend_ok": True, "rs_value": 60.0, "total_score": 7.0,
        }
        p_html, _ = ds._render_single_row_and_card("1", us_penny, "US", {}, source_tag="日線 1D")
        self.assertIn("⚠️ &lt;$10費貴", p_html[p_html.index("sli-bottom"):])
        m = re.search(r'data-ai-b64="([^"]+)"', p_html)
        self.assertIsNotNone(m)
        payload = json.loads(base64.b64decode(m.group(1)).decode("utf-8"))
        self.assertTrue(payload["us_low_price_fee_warn"])
        ranked_us2 = sorted([us_lead, us_penny], key=ds._us_investability_sort_key, reverse=True)
        self.assertEqual(ranked_us2[0]["ticker"], "VRT")

        # 5) guide.html & radar_template.html contain Option 2 teaching and fee calculator assets
        guide = open(os.path.join(ds.PROJECT_DIR, "guide.html"), encoding="utf-8").read()
        self.assertIn('id="fees"', guide)
        self.assertIn("交易成本與市場選擇鐵律", guide)
        self.assertIn('id="pct-guide"', guide)
        self.assertIn("階段 6", guide)
        self.assertIn("Grok", guide)
        self.assertIn("Antigravity", guide)
        tpl = open(os.path.join(ds.PROJECT_DIR, "radar_template.html"), encoding="utf-8").read()
        self.assertIn("hk-cost-banner", tpl)
        self.assertIn("applyPresetTargetPct", tpl)
        self.assertIn("0.38", tpl)

    def test_low_atr_buyout_detection_and_expanded_top13_quota(self):
        import local_advisor as la

        # 1) INSM-style post-buyout-gap stock: wide 20d BOLL (11%), dead 14d ATR (0.28% < 0.8%)
        insm = {
            "ticker": "INSM", "name": "Insmed Incorporated", "close": 170.12,
            "boll_mid": 169.32, "boll_up": 178.62, "boll_low": 160.03,
            "atr14_pct": 0.28, "trend_ok": True, "rs_value": 46.2, "total_score": 6.0,
        }
        mrna = {
            "ticker": "MRNA", "name": "Moderna, Inc.", "close": 245.66,
            "boll_mid": 237.88, "boll_up": 264.38, "boll_low": 211.0,
            "atr14_pct": 6.5, "trend_ok": True, "rs_value": 40.0, "total_score": 7.0,
        }
        etf_ok = {
            "ticker": "2800.HK", "name": "盈富基金", "close": 22.4,
            "boll_mid": 22.5, "boll_up": 23.04, "boll_low": 21.96,
            "atr14_pct": 1.4, "trend_ok": False, "rs_value": 0.0, "total_score": 7.0,
        }
        self.assertEqual(ds._is_buyout_flatline_item(insm), (True, 0.28))
        self.assertEqual(la.is_suspected_buyout_flatline(insm), (True, 0.28))
        self.assertTrue(nv._is_buyout_flatline(insm))
        self.assertEqual(ds._is_buyout_flatline_item(etf_ok), (False, 0.0))
        self.assertFalse(nv._is_buyout_flatline(etf_ok))

        # INSM must be demoted to Tier 0 below healthy MRNA and render buyout warning
        ranked = sorted([insm, mrna], key=ds._us_investability_sort_key, reverse=True)
        self.assertEqual(ranked[0]["ticker"], "MRNA")
        self.assertEqual(ranked[1]["ticker"], "INSM")
        insm_html, _ = ds._render_single_row_and_card("13", insm, "US", {}, source_tag="日線 1D")
        self.assertIn("⚠️ 橫線鎖死(疑收購)", insm_html)
        self.assertIn('data-near-mid="0"', insm_html)

        # 2) BUYOUT badge helper
        self.assertEqual(nv.make_news_badge("RED", "BUYOUT"), "🚨 排雷紅牌(收購鎖價)")

        # 3) Default Top-16 quota picks 10 US + 6 HK (including 5.5+ HK candidates), skipping low-ATR buyout INSM & HK crash knife 2723.HK
        us_pool = [
            {"ticker": f"U{i}", "name": f"US{i}", "close": 100.0, "boll_mid": 98.0, "boll_up": 108.0, "boll_low": 88.0,
             "atr14_pct": 3.0, "trend_ok": True, "rs_value": 90.0 - i * 3}
            for i in range(1, 12)
        ] + [insm, mrna]
        hk_crash = {
            "ticker": "2723.HK", "name": "DeepZero", "close": 45.0, "boll_mid": 30.8, "boll_up": 64.2, "boll_low": -2.6,
            "atr14_pct": 31.0, "total_score": 5.5, "trend_ok": True, "rs_value": 117.8,
        }
        hk_pool = [
            {"ticker": f"000{i}.HK", "name": f"HK{i}", "close": 50.0, "boll_mid": 48.0, "boll_up": 54.0, "boll_low": 42.0,
             "atr14_pct": 2.5, "total_score": 8.5 if i <= 3 else 6.0, "res1_pct": 8.0, "res2_pct": 15.0,
             "trend_ok": True, "rs_value": 10.0 - i}
            for i in range(1, 8)
        ] + [hk_crash]
        targets, _ = nv._pick_vetting_targets({"US": {"all_items": us_pool}, "HK": {"all_items": hk_pool}})
        tks = [t["ticker"] for t in targets]
        self.assertEqual(len(targets), 16)
        self.assertNotIn("INSM", tks)
        self.assertNotIn("2723.HK", tks)
        self.assertEqual(sum(1 for t in tks if not t.endswith(".HK")), 10)
        self.assertEqual(sum(1 for t in tks if t.endswith(".HK")), 6)

        # 4) Template copy reflects US Top 10 / HK Top 6
        with open(os.path.join(ds.PROJECT_DIR, "radar_template.html"), encoding="utf-8") as f:
            tpl_txt = f.read()
        self.assertIn("美股前 10／港股前 6", tpl_txt)

    def test_vetted_first_ranking_and_friends_transparency_banner(self):
        # 1) US Tier 4 ordering: ✅ CLEAR > ⚠️ WARN > ⚪ UNVETTED > 🚨 RED (even if unvetted/warn has higher RS63)
        us_clear = {
            "ticker": "CLR", "name": "ClearCo", "close": 102.0, "boll_mid": 100.0,
            "boll_up": 110.0, "boll_low": 90.0, "trend_ok": True, "rs_value": 20.0, "total_score": 5.0,
            "news_vetting": {"status": "CLEAR", "badge": "✅ 新聞乾淨"},
        }
        us_warn = {
            "ticker": "WRN", "name": "WarnCo", "close": 102.0, "boll_mid": 100.0,
            "boll_up": 110.0, "boll_low": 90.0, "trend_ok": True, "rs_value": 60.0, "total_score": 5.0,
            "news_vetting": {"status": "WARN", "badge": "⚠️ 須留意(減持)"},
        }
        us_unvet = {
            "ticker": "UNV", "name": "UnvetCo", "close": 102.0, "boll_mid": 100.0,
            "boll_up": 110.0, "boll_low": 90.0, "trend_ok": True, "rs_value": 95.0, "total_score": 5.0,
        }
        us_red = {
            "ticker": "RED", "name": "RedCo", "close": 102.0, "boll_mid": 100.0,
            "boll_up": 110.0, "boll_low": 90.0, "trend_ok": True, "rs_value": 120.0, "total_score": 5.0,
            "news_vetting": {"status": "RED", "badge": "🚨 排雷紅牌(配股)"},
        }
        ranked_us = sorted([us_red, us_unvet, us_warn, us_clear], key=ds._us_investability_sort_key, reverse=True)
        self.assertEqual([x["ticker"] for x in ranked_us], ["CLR", "WRN", "UNV", "RED"])

        # 2) HK same qual_tier + space_ok ordering: CLEAR > WARN > UNVETTED > RED
        def _hk_item(tk: str, status: str | None, rvol: float, rs: float) -> dict:
            d = {
                "ticker": tk, "name": tk, "close": 50.0, "boll_mid": 48.0, "boll_up": 54.0, "boll_low": 42.0,
                "res1_pct": 8.0, "res2_pct": 16.0, "total_score": 6.5, "trend_ok": True, "rs_value": rs, "rvol": rvol,
                "atr14_pct": 2.5,
            }
            if status:
                d["news_vetting"] = {"status": status, "badge": status}
            return d

        hk_clear = _hk_item("0001.HK", "CLEAR", 0.6, 5.0)
        hk_warn = _hk_item("0002.HK", "WARN", 1.2, 10.0)
        hk_unvet = _hk_item("0003.HK", None, 1.8, 25.0)
        hk_red = _hk_item("0004.HK", "RED", 2.0, 40.0)
        ranked_hk = sorted([hk_red, hk_unvet, hk_warn, hk_clear], key=ds._hk_investability_sort_key, reverse=True)
        self.assertEqual([x["ticker"] for x in ranked_hk], ["0001.HK", "0002.HK", "0003.HK", "0004.HK"])

        # 3) Public HTML banner shows update frequency, exact per-market timestamps, and independent news reminder
        cache_data = {
            "US": {"updated_at": "2026-12-30 07:10 HKT", "all_items": [us_clear, us_unvet]},
            "HK": {"updated_at": "2026-12-30 06:55 HKT", "all_items": [hk_clear, hk_unvet]},
            "WEEKLY_US": {"all_items": []},
            "WEEKLY_HK": {"all_items": []},
            "CUSTOM": {},
            "news_vetting_cache": {
                "CLR": {"ts": 1.0, "data": {"status": "CLEAR", "checked_at_hk": "2026-12-30 07:15 HKT"}},
            },
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            out_html = os.path.join(tmpdir, "index.html")
            with patch.object(ds, "OUTPUT_HTML_PATH", out_html), patch.object(ds, "load_trades", return_value=[]):
                ds.generate_html_report(cache_data, {"overall_status": "PASS", "total_findings": 0, "checks": []})
            with open(out_html, "r", encoding="utf-8") as f_h:
                html_txt = f_h.read()
        self.assertIn("每日更新頻率與最新時間", html_txt)
        self.assertIn("港股日線 <b>2026-12-30 06:55 HKT</b>", html_txt)
        self.assertIn("美股日線 <b>2026-12-30 07:10 HKT</b>", html_txt)
        self.assertIn("AI＋SEC 排雷 <b>2026-12-30 07:15 HKT</b>", html_txt)
        self.assertIn("必須自行透過最新新聞、業績、配股、減持及其他非技術面資訊再作獨立判斷", html_txt)

        # 4) Cost optimization defaults on webpage vetting
        self.assertEqual(nv.DEFAULT_WEB_VET_MODELS[0], "gemini-3.5-flash-lite")
        self.assertEqual(nv.GEMINI_CACHE_TTL_SECONDS, 18 * 3600)


if __name__ == "__main__":
    unittest.main()
