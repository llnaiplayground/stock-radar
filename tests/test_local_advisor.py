import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import MagicMock, mock_open, patch
from zoneinfo import ZoneInfo

import local_advisor as la


class TestLocalAdvisor(unittest.TestCase):
    def setUp(self):
        self._p_us = patch.object(la.ds, "MY_HOLDINGS_US", ["COST", "LLY"])
        self._p_hk = patch.object(la.ds, "MY_HOLDINGS_HK", ["06078.HK", "02800.HK", "00300.HK"])
        self._p_us.start()
        self._p_hk.start()
        self.addCleanup(self._p_us.stop)
        self.addCleanup(self._p_hk.stop)

    def test_compute_position_plan_hk_lot_rounding_and_8pct_cap(self):
        item = {
            "ticker": "0300.HK",
            "name": "美的集團",
            "close": 100.0,
            "boll_mid": 98.0,
            "sup1_price": 90.0,
            "res1_price": 116.0,
            "trend_ok": True,
        }
        plan = la.compute_position_plan(item, market="HK", equity_hkd=400_000.0, cash_hkd=220_000.0)
        self.assertTrue(plan["ok"])
        self.assertEqual(plan["stop_trigger_px"], 92.0)
        self.assertIn("買入 5 手，共 500 股", plan["qty_label"])

    def test_compute_position_plan_us_pullback_entry_and_tight_vcp_tp(self):
        item = {
            "ticker": "NVDA",
            "name": "NVIDIA",
            "close": 110.0,
            "boll_mid": 100.0,
            "sup1_price": 100.0,
            "res1_price": 125.0,
            "trend_ok": True,
        }
        plan = la.compute_position_plan(item, market="US", equity_hkd=400_000.0, cash_hkd=220_000.0)
        self.assertTrue(plan["ok"])
        self.assertEqual(plan["entry_px"], 101.0)
        self.assertIn("預埋低吸", plan["entry_mode"])

        tight_vcp = {
            "ticker": "BRZE",
            "name": "Braze",
            "close": 46.64,
            "boll_mid": 46.5,
            "sup1_price": 46.5,
            "res1_price": 46.76,
            "res2_price": 46.81,
            "trend_ok": True,
        }
        vcp_plan = la.compute_position_plan(tight_vcp, market="US", equity_hkd=400_000.0, cash_hkd=220_000.0)
        self.assertTrue(vcp_plan["ok"])
        self.assertGreaterEqual(vcp_plan["tp_px"], round(46.64 * 1.10, 2))

    def test_compute_position_plan_us_atr_risk_parity_scales_shares_inversely(self):
        high_vol = {
            "ticker": "HIGHV",
            "name": "HighVol",
            "close": 50.0,
            "boll_mid": 49.0,
            "sup1_price": 46.0,
            "res1_price": 56.0,
            "trend_ok": True,
            "atr14_pct": 4.5,  # 2.5 * 4.5 = 11.25% 止蝕 -> 自動買細注
        }
        low_vol = dict(high_vol, ticker="LOWV", name="LowVol", atr14_pct=2.0)  # 2.5 * 2.0 = 5.0% 止蝕 -> 自動買大注

        hv_plan = la.compute_position_plan(high_vol, market="US", equity_hkd=400_000.0, cash_hkd=220_000.0)
        lv_plan = la.compute_position_plan(low_vol, market="US", equity_hkd=400_000.0, cash_hkd=220_000.0)
        self.assertTrue(hv_plan["ok"] and lv_plan["ok"])
        self.assertEqual(hv_plan["stop_trigger_px"], round(50.0 * (1.0 - 0.1125), 2))
        self.assertEqual(lv_plan["stop_trigger_px"], 47.5)
        self.assertEqual(hv_plan["stop_pct"], 11.2)
        self.assertEqual(lv_plan["stop_pct"], 5.0)
        # 同價 $50：低波股股數顯著多於高波股（反比例以損定量，受單股 20% 上限約束）
        import re
        hv_sh = int(re.search(r"買入 (\d+) 股", hv_plan["qty_label"]).group(1))
        lv_sh = int(re.search(r"買入 (\d+) 股", lv_plan["qty_label"]).group(1))
        self.assertLess(hv_sh, lv_sh)
        self.assertEqual(hv_plan["size_mult"], 0.62)
        self.assertEqual(lv_plan["size_mult"], 1.25)

    def test_build_local_brief_skips_near_earnings_and_uses_plain_labels(self):
        cache_data = {
            "market_regime": {"US": "SPY 724 [偏弱]", "HK": "02800.HK 22.56 [偏弱]"},
            "US": {
                "all_items": [
                    {
                        "ticker": "NTSK",
                        "name": "Netskope",
                        "close": 37.21,
                        "boll_mid": 26.99,
                        "sup1_price": 26.99,
                        "res1_price": 37.67,
                        "total_score": 5.5,
                        "trend_ok": True,
                        "rs_value": 162.3,
                        "vcp_tight": False,
                        "rsi1": 78.8,
                        "badge_text": "US趨勢+RS63 · RS +162.3%",
                    },
                    {
                        "ticker": "BRZE",
                        "name": "Braze",
                        "close": 46.64,
                        "boll_mid": 46.50,
                        "sup1_price": 46.50,
                        "res1_price": 46.76,
                        "res2_price": 46.81,
                        "total_score": 5.0,
                        "trend_ok": True,
                        "rs_value": 101.6,
                        "vcp_tight": True,
                        "rsi1": 74.6,
                        "badge_text": "US趨勢+RS63 | VCP波動收縮 · RS +101.6%",
                    },
                    {
                        "ticker": "GMAB",
                        "name": "Genmab",
                        "close": 56.67,
                        "boll_mid": 54.78,
                        "sup1_price": 54.78,
                        "res1_price": 60.64,
                        "res2_price": 61.13,
                        "total_score": 5.0,
                        "trend_ok": True,
                        "rs_value": 76.5,
                        "vcp_tight": True,
                        "rsi1": 51.3,
                        "badge_text": "US趨勢+RS63 | VCP波動收縮 · RS +76.5%",
                    },
                    {
                        "ticker": "COST",
                        "name": "Costco",
                        "close": 1085.86,
                        "boll_mid": 1093.64,
                        "sup1_price": 1071.38,
                        "res1_price": 1093.64,
                        "total_score": 1.5,
                        "trend_ok": True,
                        "rsi1": 44.3,
                        "rvol": 0.63,
                    },
                ]
            },
            "HK": {
                "all_items": [
                    {
                        "ticker": "2800.HK",
                        "name": "盈富基金",
                        "close": 22.56,
                        "boll_mid": 22.99,
                        "sup1_price": 21.73,
                        "res1_price": 22.99,
                        "total_score": 2.5,
                        "trend_ok": False,
                        "rsi1": 40.3,
                        "rvol": 1.01,
                    },
                ]
            },
            "WEEKLY_US": {"all_items": []},
            "WEEKLY_HK": {"all_items": []},
        }

        def fake_earnings(sym, _now):
            return {"BRZE": 0, "GMAB": 60, "NTSK": 92}.get(sym)

        with patch.object(la, "fetch_upcoming_earnings_days", side_effect=fake_earnings):
            brief = la.build_local_brief(cache_data, equity_hkd=400_000.0, cash_hkd=220_000.0, check_earnings=True)

        self.assertIn("[已自動避險跳過] BRZE(Braze)：距財報僅 0 日", brief)
        self.assertIn("[可部署限價買入] 波段 GMAB(Genmab)", brief)
        self.assertIn("[預埋低吸掛單｜勿現價追入] 波段 NTSK(Netskope)", brief)
        self.assertIn("[觀察防守｜暫唔使郁] 波段 COST(Costco)", brief)
        self.assertIn("[核心ETF不推止賺]", brief)

    def test_main_refresh_passes_argv_to_daily_scanner(self):
        with patch.object(la.ds, "main") as mock_ds_main, patch.object(
            la.ds, "load_cache", return_value={"US": {}, "HK": {}, "WEEKLY_US": {}, "WEEKLY_HK": {}}
        ), patch("builtins.open", mock_open()):
            rc = la.main(["--refresh", "--no-earnings", "--equity", "400000", "--cash", "220000"])
        self.assertEqual(rc, 0)
        mock_ds_main.assert_called_once_with(["--force", "--market", "ALL", "--timeframe", "1d"])

    def test_traffic_light_classification_and_telegram_dedup(self):
        cache_data = {
            "market_regime": {"US": "SPY 700 [偏強]", "HK": "02800.HK 22.8 [偏強]"},
            "US": {
                "all_items": [
                    {
                        "ticker": "COST",
                        "name": "Costco",
                        "close": 1000.0,
                        "chg_pct": -1.5,
                        "boll_mid": 1050.0,
                        "sup1_price": 1010.0,
                        "res1_price": 1050.0,
                        "total_score": 3.0,
                        "trend_ok": False,
                        "rsi1": 38.0,
                        "rvol": 1.1,
                    },
                    {
                        "ticker": "LLY",
                        "name": "Eli Lilly",
                        "close": 890.0,
                        "chg_pct": 1.8,
                        "boll_mid": 850.0,
                        "sup1_price": 850.0,
                        "res1_price": 900.0,
                        "total_score": 8.0,
                        "trend_ok": True,
                        "rsi1": 68.0,
                        "rvol": 1.3,
                    },
                ]
            },
            "HK": {
                "all_items": [
                    {
                        "ticker": "0300.HK",
                        "name": "美的集團",
                        "close": 72.0,
                        "chg_pct": 0.5,
                        "boll_mid": 70.0,
                        "sup1_price": 66.0,
                        "res1_price": 78.0,
                        "total_score": 8.0,
                        "trend_ok": True,
                        "rsi1": 55.0,
                        "rvol": 1.0,
                    },
                    {
                        "ticker": "6078.HK",
                        "name": "海吉亞醫療",
                        "close": 10.4,
                        "chg_pct": 2.0,
                        "boll_mid": 9.8,
                        "sup1_price": 9.6,
                        "res1_price": 11.5,
                        "total_score": 7.5,
                        "trend_ok": True,
                        "rsi1": 58.0,
                        "rvol": 1.2,
                    },
                    {
                        "ticker": "2800.HK",
                        "name": "盈富基金",
                        "close": 22.8,
                        "chg_pct": 0.3,
                        "boll_mid": 22.5,
                        "sup1_price": 22.0,
                        "res1_price": 23.8,
                        "total_score": 7.5,
                        "trend_ok": False,
                        "rsi1": 52.0,
                        "rvol": 1.0,
                    },
                ]
            },
        }
        rows = {r["ticker"]: r for r in la.evaluate_holdings_traffic_light(cache_data)}
        self.assertEqual(rows["COST"]["light"], "RED")
        self.assertEqual(rows["LLY"]["light"], "YELLOW")
        self.assertEqual(rows["0300.HK"]["light"], "GREEN")
        self.assertEqual(rows["2800.HK"]["light"], "GREEN")

        with tempfile.TemporaryDirectory() as tmpdir:
            st_file = os.path.join(tmpdir, "state.json")
            dt_now = datetime(2026, 12, 9, 22, 0, tzinfo=ZoneInfo("Asia/Hong_Kong"))
            with patch.object(la, "_post_telegram_message", return_value=True) as mock_tg, patch(
                "grok_bridge.write_and_sync_live_signals"
            ) as mock_grok_red:
                sent1 = la.send_holdings_traffic_light_telegram(cache_data, state_path=st_file, now_dt=dt_now)
                sent2 = la.send_holdings_traffic_light_telegram(cache_data, state_path=st_file, now_dt=dt_now)

            self.assertTrue(sent1)
            self.assertFalse(sent2)
            self.assertEqual(mock_tg.call_count, 1)
            # COST 為 RED 紅燈，自動觸發一次 Grok 紅燈緊急去留審核且第二次去重跳過
            self.assertEqual(mock_grok_red.call_count, 1)
            self.assertIn("持倉紅燈緊急去留審核", mock_grok_red.call_args[0][0])
            self.assertIn("COST", mock_grok_red.call_args[0][1])
            msg_sent = mock_tg.call_args[0][0]
            self.assertIn("🔴 紅燈警戒 COST", msg_sent)
            self.assertIn("已自動轉交 Grok 查新聞審核", msg_sent)
            self.assertIn("🟡 黃燈止賺/上移 LLY", msg_sent)
            self.assertIn("免改單・守實原 OCO", msg_sent)
            self.assertNotIn("必選盤前盤後+夜盤", msg_sent)
            self.assertIn("🟢 綠燈續抱 6078.HK(海吉亞醫療) 現:10.40 (+2.00%) 分:7.5/10", msg_sent)
            self.assertIn("\n\n", msg_sent)

            # 純黃燈＋綠燈組合（無 RED 紅燈）不應觸發 Grok Webhook（節省 Token）
            yellow_only_cache = {
                "market_regime": cache_data["market_regime"],
                "US": {"all_items": [cache_data["US"]["all_items"][1]]},  # LLY (YELLOW) only
                "HK": cache_data["HK"],
            }
            st_file_y = os.path.join(tmpdir, "state_y.json")
            with patch.object(la, "_post_telegram_message", return_value=True), patch(
                "grok_bridge.write_and_sync_live_signals"
            ) as mock_grok_yellow, patch.object(la.ds, "MY_HOLDINGS_US", ["LLY"]):
                la.send_holdings_traffic_light_telegram(yellow_only_cache, state_path=st_file_y, now_dt=dt_now)
            self.assertEqual(mock_grok_yellow.call_count, 0)

    def test_red_grok_alert_respects_market_session_and_per_ticker_dedup(self):
        cache_us_red = {
            "market_regime": {"US": "SPY 697 [🔴深度偏弱]", "HK": "02800.HK 22.5 [🔴深度偏弱]"},
            "US": {
                "all_items": [
                    {
                        "ticker": "DAL",
                        "name": "Delta Air Lines",
                        "close": 81.72,
                        "chg_pct": -4.51,
                        "boll_mid": 83.35,
                        "sup1_price": 78.00,
                        "res1_price": 87.31,
                        "total_score": 4.0,
                        "trend_ok": False,
                        "rsi1": 45.0,
                        "rvol": 1.5,
                    },
                    {
                        "ticker": "GEV",
                        "name": "GE Vernova",
                        "close": 703.58,
                        "chg_pct": 2.72,
                        "boll_mid": 715.0,
                        "sup1_price": 672.58,
                        "res1_price": 760.0,
                        "total_score": 4.0,
                        "trend_ok": False,
                        "rsi1": 46.0,
                        "rvol": 1.1,
                    },
                ]
            },
            "HK": {"all_items": []},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            st_file = os.path.join(tmpdir, "state.json")
            dt_hk_noon = datetime(2026, 12, 15, 13, 15, tzinfo=ZoneInfo("Asia/Hong_Kong"))
            with patch.object(la.ds, "MY_HOLDINGS_US", ["DAL", "GEV"]), patch.object(
                la.ds, "MY_HOLDINGS_HK", []
            ), patch.object(la, "_post_telegram_message", return_value=True) as mock_tg, patch(
                "grok_bridge.write_and_sync_live_signals"
            ) as mock_grok:
                # 1) 港股時段 (13:15 HKT)：美股紅燈唔可以喚醒 Grok，但應在 TG 註明美股休市待 21:30 核查
                la.send_holdings_traffic_light_telegram(cache_us_red, state_path=st_file, now_dt=dt_hk_noon)
                self.assertEqual(mock_grok.call_count, 0)
                self.assertIn("美股現正休市", mock_tg.call_args[0][0])

                # 2) 美股時段 (22:00 HKT)：第一次應推 DAL + GEV 去 Grok
                dt_us_open = datetime(2026, 12, 15, 22, 0, tzinfo=ZoneInfo("Asia/Hong_Kong"))
                la.send_holdings_traffic_light_telegram(cache_us_red, state_path=st_file, now_dt=dt_us_open)
                self.assertEqual(mock_grok.call_count, 1)
                self.assertIn("DAL", mock_grok.call_args[0][1])
                self.assertIn("GEV", mock_grok.call_args[0][1])

                # 3) 即使稍後名單有小變動（DAL 仍在 + 新增 SHAZ），DAL 已推過今日去重鎖定，只推 SHAZ！
                cache_us_red["US"]["all_items"].append(
                    {
                        "ticker": "SHAZ",
                        "name": "SharonAI",
                        "close": 22.60,
                        "chg_pct": -10.16,
                        "boll_mid": 23.0,
                        "sup1_price": 22.0,
                        "res1_price": 28.0,
                        "total_score": 3.5,
                        "trend_ok": False,
                        "rsi1": 40.0,
                        "rvol": 1.6,
                    }
                )
                with patch.object(la.ds, "MY_HOLDINGS_US", ["DAL", "SHAZ"]):
                    la.send_holdings_traffic_light_telegram(cache_us_red, state_path=st_file, now_dt=dt_us_open)
                self.assertEqual(mock_grok.call_count, 2)
                self.assertIn("SHAZ", mock_grok.call_args[0][1])
                self.assertNotIn("DAL", mock_grok.call_args[0][1])

    def test_red_grok_alert_dedups_intraday_score_oscillation_and_allows_stop_escalation(self):
        def _make_cache(close_px: float, score_val: float) -> dict:
            return {
                "market_regime": {"US": "SPY 727 [🟢偏強]", "HK": "02800.HK 22.4 [🔴深度偏弱]"},
                "US": {"all_items": []},
                "HK": {
                    "all_items": [
                        {
                            "ticker": "0293.HK",
                            "name": "國泰航空",
                            "close": close_px,
                            "chg_pct": -0.5,
                            "boll_mid": 15.0,
                            "sup1_price": 14.0,
                            "res1_price": 16.0,
                            "total_score": score_val,
                            "trend_ok": False,
                            "rsi1": 45.0,
                            "rvol": 1.0,
                        }
                    ]
                },
            }

        with tempfile.TemporaryDirectory() as tmpdir:
            st_file = os.path.join(tmpdir, "state.json")
            dt_hk = datetime(2026, 12, 21, 9, 46, tzinfo=ZoneInfo("Asia/Hong_Kong"))
            with patch.object(la.ds, "MY_HOLDINGS_US", []), patch.object(
                la.ds, "MY_HOLDINGS_HK", ["0293.HK"]
            ), patch.object(la, "_post_telegram_message", return_value=True), patch(
                "grok_bridge.write_and_sync_live_signals"
            ) as mock_grok:
                # 1) 09:46 首次紅燈 (4.5/10) -> 觸發第 1 次
                la.send_holdings_traffic_light_telegram(_make_cache(14.55, 4.5), state_path=st_file, now_dt=dt_hk)
                self.assertEqual(mock_grok.call_count, 1)

                # 2) 10:16 評分跳至 5.0/10 -> 去數字化去重，不可重複觸發
                la.send_holdings_traffic_light_telegram(_make_cache(14.60, 5.0), state_path=st_file, now_dt=dt_hk)
                self.assertEqual(mock_grok.call_count, 1)

                # 3) 10:46 評分跳回 4.5/10 -> 依然鎖定，不可重複觸發
                la.send_holdings_traffic_light_telegram(_make_cache(14.52, 4.5), state_path=st_file, now_dt=dt_hk)
                self.assertEqual(mock_grok.call_count, 1)

                # 4) 11:16 進一步跌至逼近硬止蝕位 (sup1=14.0 -> stop_ref=13.58; close=13.70 -> dist~0.9% <=2%) -> 允許升級推第 2 次
                la.send_holdings_traffic_light_telegram(_make_cache(13.70, 4.0), state_path=st_file, now_dt=dt_hk)
                self.assertEqual(mock_grok.call_count, 2)

                # 5) 11:46 反彈回一般紅燈 -> 單調不降級，不可再推
                la.send_holdings_traffic_light_telegram(_make_cache(14.50, 4.5), state_path=st_file, now_dt=dt_hk)
                self.assertEqual(mock_grok.call_count, 2)

    def test_daily_picks_telegram_picks_up_to_2_and_deduplicates(self):
        cache_data = {
            "market_regime": {"US": "SPY 724 [偏弱]", "HK": "02800.HK 22.6 [偏弱]"},
            "US": {
                "all_items": [
                    {
                        "ticker": "GMAB",
                        "name": "Genmab",
                        "close": 56.67,
                        "boll_mid": 54.78,
                        "sup1_price": 54.78,
                        "res1_price": 60.64,
                        "res2_price": 61.13,
                        "total_score": 5.0,
                        "trend_ok": True,
                        "rs_value": 76.5,
                        "vcp_tight": True,
                        "rsi1": 51.3,
                        "badge_text": "US趨勢+RS63 | VCP波動收縮 · RS +76.5%",
                    },
                ]
            },
            "HK": {
                "all_items": [
                    {
                        "ticker": "0700.HK",
                        "name": "騰訊控股",
                        "close": 410.0,
                        "boll_mid": 402.0,
                        "sup1_price": 395.0,
                        "res1_price": 450.0,
                        "res2_price": 460.0,
                        "total_score": 8.5,
                        "trend_ok": True,
                        "rs_value": 12.0,
                        "rsi1": 62.0,
                        "badge_text": "HK中趨勢+RS20 · RS +12.0%",
                    },
                ]
            },
            "WEEKLY_HK": {"all_items": []},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            st_file = os.path.join(tmpdir, "state.json")
            dt_now = datetime(2026, 12, 9, 21, 10, tzinfo=ZoneInfo("Asia/Hong_Kong"))
            with patch.object(la, "fetch_upcoming_earnings_days", return_value=45), patch.object(
                la, "_post_telegram_message", return_value=True
            ) as mock_tg, patch("grok_bridge.write_and_sync_live_signals") as mock_sync:
                sent1 = la.send_daily_picks_telegram(cache_data, 400_000.0, 220_000.0, state_path=st_file, now_dt=dt_now)
                sent2 = la.send_daily_picks_telegram(cache_data, 400_000.0, 220_000.0, state_path=st_file, now_dt=dt_now)

        self.assertTrue(sent1)
        self.assertFalse(sent2)
        self.assertEqual(mock_tg.call_count, 1)
        self.assertEqual(mock_sync.call_count, 1)
        msg = mock_tg.call_args[0][0]
        self.assertIn("🎯 【每日雙引擎新波段精選】", msg)
        self.assertIn("GMAB(Genmab)", msg)
        self.assertIn("0700.HK(騰訊控股)", msg)

    def test_buyout_flatline_detector_deprioritizes_pinned_stocks(self):
        brze_pinned = {
            "ticker": "BRZE",
            "name": "Braze",
            "close": 46.64,
            "boll_mid": 46.50,
            "boll_up": 46.76,
            "boll_low": 46.24,
            "sup1_price": 46.50,
            "res1_price": 46.76,
            "trend_ok": True,
            "rs_value": 101.6,
            "vcp_tight": True,
            "rsi1": 74.6,
        }
        gmab_healthy = {
            "ticker": "GMAB",
            "name": "Genmab",
            "close": 56.67,
            "boll_mid": 54.78,
            "boll_up": 60.64,
            "boll_low": 48.91,
            "sup1_price": 54.78,
            "res1_price": 60.64,
            "trend_ok": True,
            "rs_value": 76.5,
            "vcp_tight": True,
            "rsi1": 51.3,
        }
        is_flat, bw = la.is_suspected_buyout_flatline(brze_pinned)
        self.assertTrue(is_flat)
        self.assertAlmostEqual(bw, 1.1)
        self.assertFalse(la.is_suspected_buyout_flatline(gmab_healthy)[0])

        picks, _ = la.collect_daily_swing_picks(
            {"US": {"all_items": [brze_pinned, gmab_healthy]}, "HK": {"all_items": []}},
            equity_hkd=390_009.0,
            cash_hkd=240_738.0,
            check_earnings=False,
        )
        self.assertEqual(len(picks), 1)
        self.assertEqual(picks[0]["item"]["ticker"], "GMAB")

        card = la._format_buy_card(brze_pinned, "US", "測試", 390_009.0, 240_738.0)
        self.assertIn("疑似併購鎖價", card)

    def test_quiet_hours_and_morning_summary_schedule(self):
        hk_tz = ZoneInfo("Asia/Hong_Kong")
        # 02:30 HKT must be quiet (False)
        self.assertFalse(la._is_any_market_watch_window(datetime(2026, 12, 10, 2, 30, tzinfo=hk_tz)))
        # 23:50 HKT must be quiet (False)
        self.assertFalse(la._is_any_market_watch_window(datetime(2026, 12, 9, 23, 50, tzinfo=hk_tz)))
        # 22:30 HKT active (True)
        self.assertTrue(la._is_any_market_watch_window(datetime(2026, 12, 9, 22, 30, tzinfo=hk_tz)))
        # 05:35 HKT Thursday is morning summary window
        self.assertTrue(la.is_morning_summary_window(datetime(2026, 12, 10, 5, 35, tzinfo=hk_tz)))
        # 05:35 HKT Sunday is NOT morning summary window
        self.assertFalse(la.is_morning_summary_window(datetime(2026, 12, 13, 5, 35, tzinfo=hk_tz)))

        msg = la.build_morning_summary_telegram(
            {"US": {"all_items": []}, "HK": {"all_items": []}},
            equity_hkd=390_000.0,
            cash_hkd=200_000.0,
            spillover_lines=["• 🟢 石油能源 隔夜均升 +2.10%：可留意三桶油順勢機會"],
            check_earnings=False,
            now_dt=datetime(2026, 12, 10, 5, 30, tzinfo=hk_tz),
        )
        self.assertIn("05:30 晨間美股收市總結", msg)
        self.assertIn("857日回測規律", msg)
        self.assertIn("石油能源", msg)

    def test_dynamic_oco_step_up_and_market_specific_step_down(self):
        hk_tz = ZoneInfo("Asia/Hong_Kong")
        dt_now = datetime(2026, 12, 15, 15, 0, tzinfo=hk_tz)
        cache_data = {
            "market_regime": {"US": "SPY 730 [偏強]", "HK": "02800.HK 23.0 [偏強]"},
            "US": {
                "all_items": [
                    {
                        "ticker": "COST",
                        "name": "Costco",
                        "close": 1110.0,  # +11% above 1000 entry -> STEP_UP_L1
                        "chg_pct": 2.0,
                        "boll_mid": 1050.0,
                        "sup1_price": 1040.0,
                        "res1_price": 1150.0,
                        "total_score": 8.0,
                        "trend_ok": True,
                        "rsi1": 64.0,
                        "rvol": 1.3,
                    },
                    {
                        "ticker": "LLY",
                        "name": "Eli Lilly",
                        "close": 985.0,  # -1.5% below 1000 entry, below 20MA 1005, held >=3d -> Option 1B: NO technical step-down!
                        "chg_pct": -0.8,
                        "boll_mid": 1005.0,
                        "sup1_price": 940.0,
                        "res1_price": 1020.0,
                        "total_score": 6.0,
                        "trend_ok": True,
                        "rsi1": 43.0,
                        "rvol": 0.65,
                    },
                ]
            },
            "HK": {
                "all_items": [
                    {
                        "ticker": "0300.HK",
                        "name": "美的集團",
                        "close": 98.5,  # HK slightly below 20MA 100.5 -> MUST NOT trigger technical step-down!
                        "chg_pct": -0.8,
                        "boll_mid": 100.5,
                        "sup1_price": 93.0,
                        "res1_price": 106.0,
                        "total_score": 7.0,
                        "trend_ok": True,
                        "rsi1": 43.0,
                        "rvol": 0.65,
                    },
                    {
                        "ticker": "6078.HK",
                        "name": "海吉亞醫療",
                        "close": 12.0,  # +20% above 10.0 entry -> STEP_UP_L2 (+38%)
                        "chg_pct": 3.5,
                        "boll_mid": 10.8,
                        "sup1_price": 10.5,
                        "res1_price": 13.0,
                        "total_score": 8.5,
                        "trend_ok": True,
                        "rsi1": 69.0,
                        "rvol": 1.6,
                    },
                ]
            },
        }
        open_trades = [
            {"ticker": "COST", "status": "OPEN", "entry_price": 1000.0, "entry_date": "2026-12-10"},
            {"ticker": "LLY", "status": "OPEN", "entry_price": 1000.0, "entry_date": "2026-12-10"},
            {"ticker": "0300.HK", "status": "OPEN", "entry_price": 100.0, "entry_date": "2026-12-10"},
            {"ticker": "6078.HK", "status": "OPEN", "entry_price": 10.0, "entry_date": "2026-12-10"},
        ]

        rows = {r["ticker"]: r for r in la.evaluate_holdings_traffic_light(cache_data, open_trades=open_trades, now_dt=dt_now)}
        self.assertEqual(rows["COST"]["dynamic_oco"]["stage"], "STEP_UP_L1")
        self.assertEqual(rows["COST"]["dynamic_oco"]["new_tp"], 1240.0)
        self.assertEqual(rows["COST"]["dynamic_oco"]["new_sl"], 1050.0)
        # 選項 1B：浮盈 +8.5% 未達 +10% 門檻，保留呼吸空間不提早鎖利
        self.assertIsNone(
            la.evaluate_dynamic_oco_signal(
                {"close": 1085.0, "boll_mid": 1050.0},
                "US",
                {"status": "OPEN", "entry_price": 1000.0, "entry_date": "2026-12-10"},
                ref_dt=dt_now,
            )
        )
        # 選項 1B：美股與港股統一停用第 3 日純技術破線／縮量下調止賺，避免破壞 ATR 2.5x 止蝕
        self.assertIsNone(rows["LLY"]["dynamic_oco"])
        self.assertFalse(rows["LLY"]["needs_grok_oco"])
        self.assertEqual(rows["6078.HK"]["dynamic_oco"]["stage"], "STEP_UP_L2")
        self.assertEqual(rows["6078.HK"]["dynamic_oco"]["new_tp"], 13.8)
        # 港股絕不因普通技術陰線觸發下調
        self.assertIsNone(rows["0300.HK"]["dynamic_oco"])
        self.assertFalse(rows["0300.HK"]["needs_grok_oco"])

        with tempfile.TemporaryDirectory() as tmpdir:
            st_p = os.path.join(tmpdir, "oco_state.json")
            with patch.object(la, "_post_telegram_message", return_value=True), patch(
                "grok_bridge.write_and_sync_live_signals"
            ) as mock_grok:
                la.send_holdings_traffic_light_telegram(cache_data, state_path=st_p, now_dt=dt_now, open_trades=open_trades)
                # 次日若仍在同一階梯 STEP_UP_L1，不會重複打擾 Grok
                dt_next = datetime(2026, 12, 16, 15, 0, tzinfo=hk_tz)
                la.send_holdings_traffic_light_telegram(cache_data, state_path=st_p, now_dt=dt_next, open_trades=open_trades)

            self.assertEqual(mock_grok.call_count, 1)
            self.assertIn("持倉動態OCO止賺止損調整審核", mock_grok.call_args[0][0])
            self.assertIn("1240.00", mock_grok.call_args[0][1])
            self.assertIn("待 Grok 核對富途現單", rows["COST"]["action"])

        # 週六 05:30 早報必須明確標註「週六美股收市總結（週末休市・下週一開市前參考）」
        sat_msg = la.build_morning_summary_telegram(
            {"US": {"all_items": []}, "HK": {"all_items": []}},
            equity_hkd=390_000.0,
            cash_hkd=200_000.0,
            spillover_lines=[],
            check_earnings=False,
            now_dt=datetime(2026, 12, 19, 5, 30, tzinfo=hk_tz),
        )
        self.assertIn("05:30 週六美股收市總結（週末休市・下週一開市前參考）", sat_msg)

    def test_morning_summary_verifies_futu_orders_and_folds_compliant_positions(self):
        hk_tz = ZoneInfo("Asia/Hong_Kong")
        dt_now = datetime(2026, 12, 22, 8, 30, tzinfo=hk_tz)
        cache_data = {
            "market_regime": {"US": "SPY 731 [偏強]", "HK": "02800.HK 22.19 [偏弱]"},
            "US": {
                "all_items": [
                    {
                        "ticker": "COST",
                        "name": "Costco",
                        "close": 1120.0,  # +12% -> STEP_UP_L1 (req SL 1050, TP 1240)
                        "chg_pct": 1.5,
                        "boll_mid": 1050.0,
                        "sup1_price": 1040.0,
                        "res1_price": 1150.0,
                        "total_score": 8.0,
                        "trend_ok": True,
                        "rsi1": 64.0,
                    },
                    {
                        "ticker": "LLY",
                        "name": "Eli Lilly",
                        "close": 900.0,  # Near resistance -> must NOT show vague "浮盈厚者可按需上移"
                        "chg_pct": 1.0,
                        "boll_mid": 860.0,
                        "sup1_price": 840.0,
                        "res1_price": 905.0,
                        "total_score": 7.0,
                        "trend_ok": True,
                        "rsi1": 74.0,
                    },
                ]
            },
            "HK": {"all_items": []},
        }
        open_trades = [
            {"ticker": "COST", "status": "OPEN", "entry_price": 1000.0, "entry_date": "2026-12-10"},
            {"ticker": "LLY", "status": "OPEN", "entry_price": 890.0, "entry_date": "2026-12-18"},
        ]

        # 1) All compliant snapshot -> "今日 0 隻要改單"
        compliant_snap = {
            "holdings": [
                {
                    "ticker": "COST",
                    "has_sl_order": True,
                    "has_tp_order": True,
                    "active_orders": [
                        {"side": "SELL", "order_type": "STOP_LIMIT", "aux_price": 1050.0, "price": 1050.0},
                        {"side": "SELL", "order_type": "LIMIT", "price": 1240.0},
                    ],
                },
                {
                    "ticker": "LLY",
                    "has_sl_order": True,
                    "has_tp_order": True,
                    "active_orders": [
                        {"side": "SELL", "order_type": "STOP_LIMIT", "aux_price": 830.0, "price": 830.0},
                        {"side": "SELL", "order_type": "LIMIT", "price": 1020.0},
                    ],
                },
            ]
        }
        with patch.object(la.ds, "MY_HOLDINGS_US", ["COST", "LLY"]), patch.object(
            la.ds, "MY_HOLDINGS_HK", []
        ), patch("trade_ledger.load_trades", return_value=open_trades):
            msg_ok = la.build_morning_summary_telegram(
                cache_data,
                equity_hkd=400_000.0,
                cash_hkd=100_000.0,
                spillover_lines=[],
                check_earnings=False,
                now_dt=dt_now,
                futu_snapshot=compliant_snap,
            )
            self.assertIn("今日 0 隻要改單", msg_ok)
            self.assertIn("已到位免改（2 隻）", msg_ok)
            self.assertIn("COST(+12.0%)", msg_ok)
            self.assertNotIn("若富途已改妥可忽略", msg_ok)
            self.assertNotIn("浮盈厚者可按需上移", msg_ok)

            # 2) Non-compliant COST (SL too low) + LLY missing SL -> explicit "今日必須改單（2 隻）"
            non_compliant_snap = {
                "holdings": [
                    {
                        "ticker": "COST",
                        "has_sl_order": True,
                        "has_tp_order": True,
                        "active_orders": [
                            {"side": "SELL", "order_type": "STOP_LIMIT", "aux_price": 980.0, "price": 980.0},
                            {"side": "SELL", "order_type": "LIMIT", "price": 1150.0},
                        ],
                    },
                    {
                        "ticker": "LLY",
                        "has_sl_order": False,
                        "has_tp_order": False,
                        "active_orders": [],
                    },
                ]
            }
            msg_fix = la.build_morning_summary_telegram(
                cache_data,
                equity_hkd=400_000.0,
                cash_hkd=100_000.0,
                spillover_lines=[],
                check_earnings=False,
                now_dt=dt_now,
                futu_snapshot=non_compliant_snap,
            )
            self.assertIn("今日必須改單（2 隻）", msg_fix)
            self.assertIn("現 980.00 ➔ 改 1050.00", msg_fix)
            self.assertIn("現 1150.00 ➔ 改 1240.00", msg_fix)
            self.assertIn("漏掛硬止蝕", msg_fix)

    def test_parse_digest_candidate_blocks_uses_authoritative_digest(self):
        sample_digest = (
            "=== STOCK-RADAR AI DIGEST (2026-12-22 05:52 HKT) ===\n"
            "[3. 美股日線動能領頭羊精選 (Trend+RS63+VCP)]\n"
            "1. FIGS(FIGS, Inc.) | 現價:22.96 (+0.44%) | 量比 0.02x | 🎯即食優先 | ✅貼近20日線(+4.5%<=5%)優先部署\n"
            "   20日線(BOLL中):21.97 | 動能標籤:US趨勢+RS63 · RS +82.86%\n"
            "   [ATR波動配倉] 14日波幅ATR:4.15% | 建議OCO止蝕:20.58 (-10.4%) | 初始止賺:28.06 (+22.2%) | 注碼係數:0.67x\n"
            "   [期權唯讀參考] 期權(01-15): Call牆$25(+8.9%,OI554) | 1W預期±10.9%(IV77%) [⚠️高波幅(1W±10.9%)]\n"
            "2. BRK-B(Berkshire Hathaway) | 現價:576.68 (+0.09%) | ✅貼近中軌(<=3%)可現價掛單 | 🕵️ 高層增持 $308.67M\n"
            "   動能標籤:US趨勢+RS63 | VCP波動收縮 · RS +20.10%\n"
            "   [ATR波動配倉] 14日波幅ATR:1.52% | 建議OCO止蝕:547.85 (-5.0%) | 初始止賺:638.38 (+10.7%) | 注碼係數:1.25x\n"
            "\n"
            "[4. 港股日線順勢精選 (1D >= 8.0分)]\n"
            "暫無 >= 8.0 分或放量起爆初段標的\n"
            "[5. 我的現有持倉技術防守位]\n"
            "1. VNT(Old Stale) | 現價:43.89\n"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            dp = os.path.join(tmpdir, "ai_digest.txt")
            with open(dp, "w", encoding="utf-8") as f:
                f.write(sample_digest)
            blocks, ts = la._parse_digest_candidate_blocks(digest_path=dp)
        self.assertEqual(ts, "2026-12-22 05:52 HKT")
        self.assertEqual(len(blocks), 2)
        joined = "\n".join(blocks)
        self.assertIn("FIGS (FIGS, Inc.)", joined)
        self.assertIn("止蝕 20.58 (-10.4%)", joined)
        self.assertIn("高波幅", joined)
        self.assertIn("BRK-B", joined)
        self.assertIn("高層增持", joined)
        self.assertNotIn("VNT", joined)

    def test_us_21_trading_day_time_review_reminder_gentle_and_hk_exempt(self):
        dt_now = datetime(2026, 12, 23, 5, 30, tzinfo=ZoneInfo("Asia/Hong_Kong"))
        self.assertEqual(la._count_trading_days_held("2026-11-24", ref_dt=dt_now), 21)
        self.assertEqual(la._count_trading_days_held("2026-11-25", ref_dt=dt_now), 20)

        cache_data = {
            "market_regime": {"US": "SPY 700 [偏強]", "HK": "02800.HK 22.8 [偏強]"},
            "US": {
                "all_items": [
                    {
                        "ticker": "COST",
                        "name": "Costco",
                        "close": 1080.0,
                        "chg_pct": 0.4,
                        "boll_mid": 1060.0,
                        "sup1_price": 1030.0,
                        "res1_price": 1100.0,
                        "total_score": 6.0,
                        "trend_ok": True,
                        "rsi1": 58.0,
                    },
                    {
                        "ticker": "LLY",
                        "name": "Eli Lilly",
                        "close": 900.0,
                        "chg_pct": 0.2,
                        "boll_mid": 880.0,
                        "sup1_price": 860.0,
                        "res1_price": 930.0,
                        "total_score": 6.5,
                        "trend_ok": True,
                        "rsi1": 55.0,
                    },
                    {
                        "ticker": "SGOV",
                        "name": "Treasury ETF",
                        "close": 100.5,
                        "chg_pct": 0.0,
                        "boll_mid": 100.3,
                        "sup1_price": 100.0,
                        "res1_price": 101.0,
                        "total_score": 5.0,
                        "trend_ok": True,
                        "rsi1": 50.0,
                    },
                ]
            },
            "HK": {
                "all_items": [
                    {
                        "ticker": "0300.HK",
                        "name": "美的集團",
                        "close": 102.0,
                        "chg_pct": 0.5,
                        "boll_mid": 98.0,
                        "sup1_price": 95.0,
                        "res1_price": 115.0,
                        "total_score": 8.0,
                        "trend_ok": True,
                        "rsi1": 58.0,
                    },
                ]
            },
        }
        open_trades = [
            {"ticker": "COST", "status": "OPEN", "entry_price": 1000.0, "entry_date": "2026-11-24"},
            {"ticker": "LLY", "status": "OPEN", "entry_price": 880.0, "entry_date": "2026-11-25"},
            {"ticker": "SGOV", "status": "OPEN", "entry_price": 100.0, "entry_date": "2026-11-01"},
            {"ticker": "0300.HK", "status": "OPEN", "entry_price": 95.0, "entry_date": "2026-11-01"},
        ]

        sig_cost = la.evaluate_us_time_review_signal(cache_data["US"]["all_items"][0], "US", open_trades[0], ref_dt=dt_now)
        self.assertIsNotNone(sig_cost)
        self.assertEqual(sig_cost["held_trading_days"], 21)
        self.assertEqual(sig_cost["gain_pct"], 8.0)

        self.assertIsNone(la.evaluate_us_time_review_signal(cache_data["US"]["all_items"][1], "US", open_trades[1], ref_dt=dt_now))
        self.assertIsNone(la.evaluate_us_time_review_signal(cache_data["US"]["all_items"][2], "US", open_trades[2], ref_dt=dt_now))
        self.assertIsNone(la.evaluate_us_time_review_signal(cache_data["HK"]["all_items"][0], "HK", open_trades[3], ref_dt=dt_now))

        compliant_snap = {
            "holdings": [
                {
                    "ticker": "COST",
                    "has_sl_order": True,
                    "has_tp_order": True,
                    "active_orders": [
                        {"side": "SELL", "order_type": "STOP_LIMIT", "aux_price": 1010.0, "price": 1010.0},
                        {"side": "SELL", "order_type": "LIMIT", "price": 1180.0},
                    ],
                },
                {
                    "ticker": "LLY",
                    "has_sl_order": True,
                    "has_tp_order": True,
                    "active_orders": [
                        {"side": "SELL", "order_type": "STOP_LIMIT", "aux_price": 840.0, "price": 840.0},
                        {"side": "SELL", "order_type": "LIMIT", "price": 1000.0},
                    ],
                },
                {
                    "ticker": "0300.HK",
                    "has_sl_order": True,
                    "has_tp_order": True,
                    "active_orders": [
                        {"side": "SELL", "order_type": "STOP_LIMIT", "aux_price": 88.0, "price": 88.0},
                        {"side": "SELL", "order_type": "LIMIT", "price": 120.0},
                    ],
                },
            ]
        }

        with patch.object(la.ds, "MY_HOLDINGS_US", ["COST", "LLY", "SGOV"]), patch.object(
            la.ds, "MY_HOLDINGS_HK", ["0300.HK"]
        ), patch("trade_ledger.load_trades", return_value=open_trades):
            rows = la.evaluate_holdings_traffic_light(cache_data, open_trades=open_trades, now_dt=dt_now)
            cost_row = next(r for r in rows if r["ticker"] == "COST")
            self.assertFalse(cost_row["needs_grok_oco"])
            self.assertNotEqual(cost_row["light"], "RED")
            self.assertIsNotNone(cost_row["time_review"])

            msg = la.build_morning_summary_telegram(
                cache_data,
                equity_hkd=400_000.0,
                cash_hkd=100_000.0,
                spillover_lines=[],
                check_earnings=False,
                now_dt=dt_now,
                futu_snapshot=compliant_snap,
            )
            self.assertIn("今日 0 隻要改單", msg)
            self.assertIn("⏰ 美股滿 21 交易日到期評估（不改 OCO・按 V2 回測防拖單回吐｜1 隻）：", msg)
            self.assertIn("COST(Costco) 滿 21 交易日（+8.0%）", msg)
            self.assertNotIn("LLY(Eli Lilly) 滿", msg)
            self.assertNotIn("0300.HK(美的集團) 滿", msg)
            self.assertNotIn("SGOV(Treasury ETF) 滿", msg)

    def test_hk_to_us_rotation_advisory_dual_condition_and_protects_strong_hk(self):
        from trade_ledger import evaluate_hk_holding_runway

        # 1) Narrow + weak RS (0293.HK style) -> HARD_TARGET
        weak_hk = {
            "ticker": "0293.HK", "name": "國泰航空", "close": 14.85, "chg_pct": 1.0,
            "boll_mid": 14.66, "sup1_price": 14.18, "res1_price": 15.14, "res2_price": 16.28,
            "res1_pct": 1.9, "res2_pct": 9.6, "rs_value": -4.83, "rvol": 0.29,
            "total_score": 6.0, "trend_ok": False, "rsi1": 56.0,
        }
        # 2) Strong RS + room >= 10% (2269.HK style) -> QUALIFIED (protect from accidental sell!)
        strong_hk = {
            "ticker": "2269.HK", "name": "藥明生物", "close": 50.55, "chg_pct": 1.4,
            "boll_mid": 45.69, "sup1_price": 45.69, "res1_price": 50.34, "res2_price": 58.0,
            "res1_pct": -0.4, "res2_pct": 14.7, "rs_value": 18.14, "rvol": 1.50,
            "total_score": 5.5, "trend_ok": True, "rsi1": 80.0,
        }
        # 3) Core ETF (2800.HK) -> exempt (None)
        etf_hk = {
            "ticker": "2800.HK", "name": "盈富基金", "close": 22.19,
            "res1_pct": 1.4, "res2_pct": 5.0, "rs_value": 0.0, "rvol": 0.5,
        }
        rw_weak = evaluate_hk_holding_runway(weak_hk)
        rw_strong = evaluate_hk_holding_runway(strong_hk)
        self.assertIsNotNone(rw_weak)
        self.assertEqual(rw_weak["status"], "HARD_TARGET")
        self.assertIn("港轉美候選", rw_weak["digest_tag"])
        self.assertEqual(rw_weak["hit_21d_pct"], 9.1)
        self.assertIsNotNone(rw_strong)
        self.assertEqual(rw_strong["status"], "QUALIFIED")
        self.assertIn("港股空間達標", rw_strong["digest_tag"])
        self.assertIsNone(evaluate_hk_holding_runway(etf_hk))

        dt_now = datetime(2026, 12, 23, 5, 30, tzinfo=ZoneInfo("Asia/Hong_Kong"))
        futu_snap = {
            "holdings": [
                {"ticker": "0293.HK", "has_sl_order": True, "has_tp_order": True, "active_orders": [{"side": "SELL", "order_type": "STOP_LIMIT", "aux_price": 13.48, "price": 13.48}, {"side": "SELL", "order_type": "LIMIT", "price": 16.50}]},
                {"ticker": "2269.HK", "has_sl_order": True, "has_tp_order": True, "active_orders": [{"side": "SELL", "order_type": "STOP_LIMIT", "aux_price": 46.00, "price": 46.00}, {"side": "SELL", "order_type": "LIMIT", "price": 58.00}]},
            ]
        }
        cache_green_us = {
            "market_regime": {"US": "SPY 728.70 [🟢偏強]", "HK": "02800.HK 22.19 [🔴深度偏弱]"},
            "US": {"all_items": []},
            "HK": {"all_items": [weak_hk, strong_hk]},
        }
        cache_red_us = {
            "market_regime": {"US": "SPY 690.00 [🔴深度偏弱]", "HK": "02800.HK 22.19 [🔴深度偏弱]"},
            "US": {"all_items": []},
            "HK": {"all_items": [weak_hk, strong_hk]},
        }
        with patch.object(la.ds, "MY_HOLDINGS_US", []), patch.object(
            la.ds, "MY_HOLDINGS_HK", ["0293.HK", "2269.HK"]
        ), patch("trade_ledger.load_trades", return_value=[]):
            msg_g = la.build_morning_summary_telegram(cache_green_us, 400_000.0, 100_000.0, [], False, dt_now, futu_snap)
            self.assertIn("港股難達 +15% ➔ 可評估轉移美股", msg_g)
            self.assertIn("0293.HK(國泰航空)", msg_g)
            self.assertNotIn("🔄 2269.HK", msg_g)
            msg_r = la.build_morning_summary_telegram(cache_red_us, 400_000.0, 100_000.0, [], False, dt_now, futu_snap)
            self.assertNotIn("港股難達 +15% ➔ 可評估轉移美股", msg_r)

    def test_send_morning_summary_keeps_private_fee_reminder_out_of_public_live_signals(self):
        dt_now = datetime(2026, 12, 23, 5, 30, tzinfo=ZoneInfo("Asia/Hong_Kong"))
        cache_data = {
            "market_regime": {"US": "SPY 731 [🟢偏強]", "HK": "02800.HK 22.8 [🟢偏強]"},
            "US": {"all_items": []},
            "HK": {"all_items": []},
        }
        fake_fee_line = "💸 費用紀律提醒：本月實付手續費及稅金約 HK$2,100（2026 全年累計 HK$53,700）｜精選高把握機會先出手，免白蝕交易費！"
        with tempfile.TemporaryDirectory() as tmpdir:
            st_path = os.path.join(tmpdir, "state.json")
            with patch.object(la.ds, "MY_HOLDINGS_US", []), patch.object(
                la.ds, "MY_HOLDINGS_HK", []
            ), patch("pnl_report.format_telegram_fee_reminder_line", return_value=fake_fee_line), patch.object(
                la, "_post_telegram_message", return_value=True
            ) as mock_tg, patch("grok_bridge.write_and_sync_live_signals") as mock_pub:
                ok = la.send_morning_summary_telegram(
                    cache_data,
                    equity_hkd=400_000.0,
                    cash_hkd=100_000.0,
                    force_send=True,
                    state_path=st_path,
                    now_dt=dt_now,
                    spillover_lines=["• 測試啟示"],
                    check_earnings=False,
                    futu_snapshot={"holdings": []},
                )
        self.assertTrue(ok)
        mock_tg.assert_called_once()
        mock_pub.assert_called_once()
        tg_payload = mock_tg.call_args[0][0]
        pub_payload = mock_pub.call_args[0][1]
        self.assertIn("費用紀律提醒", tg_payload)
        self.assertIn("HK$53,700", tg_payload)
        # 嚴格私隱隔離：公開 live_signals.txt 絕不可出現個人累計費用金額！
        self.assertNotIn("費用紀律提醒", pub_payload)
        self.assertNotIn("HK$53,700", pub_payload)

    def test_red_light_profit_lock_e2_triggers_only_on_red_market_and_gain_5pct(self):
        # 1) US & HK non-ETF gain >= +5% in Red Light -> triggers E2
        us_item = {"ticker": "GEV", "name": "GEV", "close": 106.5, "chg_pct": 1.0, "boll_mid": 102.0, "sup1_price": 98.0, "res1_price": 115.0, "total_score": 6.5, "trend_ok": True}
        hk_item = {"ticker": "2269.HK", "name": "藥明生物", "close": 53.5, "chg_pct": 0.8, "boll_mid": 50.5, "sup1_price": 47.0, "res1_price": 60.0, "total_score": 6.0, "trend_ok": True}
        etf_item = {"ticker": "02800.HK", "name": "盈富基金", "close": 24.0, "chg_pct": 0.2, "boll_mid": 23.0, "sup1_price": 22.0, "res1_price": 26.0, "total_score": 5.5, "trend_ok": True}
        low_item = {"ticker": "V", "name": "Visa", "close": 103.0, "chg_pct": 0.1, "boll_mid": 101.0, "sup1_price": 96.0, "res1_price": 112.0, "total_score": 5.5, "trend_ok": True}

        open_trades = [
            {"ticker": "GEV", "status": "OPEN", "entry_price": 100.0, "entry_date": "2026-12-20"},
            {"ticker": "2269.HK", "status": "OPEN", "entry_price": 50.0, "entry_date": "2026-12-20"},
            {"ticker": "02800.HK", "status": "OPEN", "entry_price": 20.0, "entry_date": "2026-12-20"},
            {"ticker": "V", "status": "OPEN", "entry_price": 100.0, "entry_date": "2026-12-20"},
        ]
        # Non-red market -> NO trigger
        self.assertIsNone(la.evaluate_red_light_profit_lock_signal(us_item, "US", open_trades[0], "SPY 735 [🟡震盪回踩]"))
        self.assertIsNone(la.evaluate_red_light_profit_lock_signal(hk_item, "HK", open_trades[1], "02800.HK 23.0 [🟢偏強]"))
        # Gain < +5% -> NO trigger even in Red Light
        self.assertIsNone(la.evaluate_red_light_profit_lock_signal(low_item, "US", open_trades[3], "SPY 700 [🔴深度偏弱]"))
        # ETF -> NO trigger even in Red Light with +20% gain
        self.assertIsNone(la.evaluate_red_light_profit_lock_signal(etf_item, "HK", open_trades[2], "02800.HK 21.0 [🔴深度偏弱]"))

        cache_red = {
            "market_regime": {
                "US": "SPY 700 [🔴深度偏弱(暫停日線新倉)]",
                "HK": "02800.HK 21.0 [🔴深度偏弱(暫停日線新倉)]",
            },
            "US": {"all_items": [us_item, low_item]},
            "HK": {"all_items": [hk_item, etf_item]},
        }
        with patch.object(la.ds, "MY_HOLDINGS_US", ["GEV", "V"]), patch.object(la.ds, "MY_HOLDINGS_HK", ["2269.HK", "02800.HK"]):
            rows = la.evaluate_holdings_traffic_light(cache_red, open_trades=open_trades, now_dt=datetime(2027, 1, 1, 10, 0, tzinfo=ZoneInfo("Asia/Hong_Kong")))
            by_tk = {r["ticker"]: r for r in rows}
            self.assertIsNotNone(by_tk["GEV"]["red_profit_lock"])
            self.assertEqual(by_tk["GEV"]["red_profit_lock"]["stage"], "RED_TRIM_HALF_E2")
            self.assertEqual(by_tk["GEV"]["red_profit_lock"]["breakeven_sl"], 101.0)
            self.assertTrue(by_tk["GEV"]["needs_grok_oco"])
            self.assertIsNotNone(by_tk["2269.HK"]["red_profit_lock"])
            self.assertEqual(by_tk["2269.HK"]["red_profit_lock"]["breakeven_sl"], 50.5)
            self.assertIn("1 手", by_tk["2269.HK"]["red_profit_lock"]["note"])
            self.assertIsNone(by_tk["V"]["red_profit_lock"])
            self.assertIsNone(by_tk["2800.HK"]["red_profit_lock"])

            # Verify morning summary surfaces E2 block cleanly
            with patch("trade_ledger.load_trades", return_value=open_trades):
                msg = la.build_morning_summary_telegram(
                    cache_red,
                    equity_hkd=400_000.0,
                    cash_hkd=100_000.0,
                    now_dt=datetime(2027, 1, 1, 5, 30, tzinfo=ZoneInfo("Asia/Hong_Kong")),
                    check_earnings=False,
                    futu_snapshot={"holdings": [{"ticker": "GEV", "has_sl_order": True, "has_tp_order": True, "active_orders": [{"side": "SELL", "order_type": "STOP_LIMIT", "aux_price": 93.0}]}]},
                )
            self.assertIn("大市紅燈高位鎖半利（E2 實證", msg)
            self.assertIn("GEV", msg)


if __name__ == "__main__":
    unittest.main()
