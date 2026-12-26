import unittest

from backtest import sec_form4_insider_backtest as sfb
from radar_signals import sec_form4 as sf_live


class TestSecForm4InsiderBacktest(unittest.TestCase):
    def test_parse_form4_xml_extracts_only_open_market_p_and_s(self):
        sample_xml = """<?xml version="1.0"?>
        <ownershipDocument>
            <reportingOwner>
                <reportingOwnerRelationship>
                    <isDirector>0</isDirector>
                    <isOfficer>1</isOfficer>
                </reportingOwnerRelationship>
            </reportingOwner>
            <nonDerivativeTable>
                <nonDerivativeTransaction>
                    <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
                    <transactionAmounts>
                        <transactionShares><value>1000</value></transactionShares>
                        <transactionPricePerShare><value>55.5</value></transactionPricePerShare>
                    </transactionAmounts>
                </nonDerivativeTransaction>
                <nonDerivativeTransaction>
                    <transactionCoding><transactionCode>A</transactionCode></transactionCoding>
                    <transactionAmounts>
                        <transactionShares><value>5000</value></transactionShares>
                        <transactionPricePerShare><value>55.5</value></transactionPricePerShare>
                    </transactionAmounts>
                </nonDerivativeTransaction>
                <nonDerivativeTransaction>
                    <transactionCoding><transactionCode>S</transactionCode></transactionCoding>
                    <transactionAmounts>
                        <transactionShares><value>200</value></transactionShares>
                        <transactionPricePerShare><value>60.0</value></transactionPricePerShare>
                    </transactionAmounts>
                </nonDerivativeTransaction>
            </nonDerivativeTable>
        </ownershipDocument>
        """
        res = sfb.parse_form4_xml(sample_xml)
        self.assertTrue(res["is_officer"])
        self.assertFalse(res["is_director"])
        self.assertEqual(res["buy_shares"], 1000.0)
        self.assertEqual(res["buy_usd"], 55500.0)
        self.assertEqual(res["sell_shares"], 200.0)
        self.assertEqual(res["sell_usd"], 12000.0)

    def test_summarize_point_in_time_insider_strictly_prevents_lookahead(self):
        filings = [
            # 已於訊號日前公開申報的高層買入 ($60k) -> 應計入
            {"filingDate": "2026-05-10", "buy_usd": 60_000.0, "sell_usd": 0.0, "is_officer": True},
            # 訊號日之後一日才申報的大額賣出 ($25M) -> 嚴禁偷看未來！必須忽略
            {"filingDate": "2026-05-16", "buy_usd": 0.0, "sell_usd": 25_000_000.0, "is_officer": True},
        ]
        pit = sfb.summarize_point_in_time_insider(filings, signal_date_str="2026-05-15")
        self.assertTrue(pit["has_meaningful_buy"])
        self.assertFalse(pit["has_heavy_net_sell"])
        self.assertEqual(pit["sell_usd_45d"], 0.0)

    def test_live_sec_form4_badge_formatter(self):
        self.assertEqual(sf_live.format_insider_buy_badge(10_000.0), "")
        self.assertEqual(sf_live.format_insider_buy_badge(85_000.0), "🕵️ 高層增持 $85k")
        self.assertEqual(sf_live.format_insider_buy_badge(1_250_000.0), "🕵️ 高層增持 $1.25M")

    def test_parse_form4_rejects_issuer_mismatch_and_allows_dual_class(self):
        # 模擬巴郡 (CIK 0001067983) 申報買入達美航空 DAL (CIK 0000027904)
        dal_buy_xml = """<?xml version="1.0"?>
        <ownershipDocument>
            <issuer>
                <issuerCik>0000027904</issuerCik>
                <issuerTradingSymbol>DAL</issuerTradingSymbol>
            </issuer>
            <reportingOwner>
                <reportingOwnerRelationship><isDirector>0</isDirector><isOfficer>0</isOfficer></reportingOwnerRelationship>
            </reportingOwner>
            <nonDerivativeTable>
                <nonDerivativeTransaction>
                    <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
                    <transactionAmounts>
                        <transactionShares><value>3820000</value></transactionShares>
                        <transactionPricePerShare><value>80.80</value></transactionPricePerShare>
                    </transactionAmounts>
                </nonDerivativeTransaction>
            </nonDerivativeTable>
        </ownershipDocument>
        """
        r_live = sf_live.parse_form4_open_market_buy_xml(dal_buy_xml, expected_cik=1067983, expected_symbol="BRK-B")
        self.assertTrue(r_live["issuer_mismatch"])
        self.assertEqual(r_live["buy_usd"], 0.0)
        self.assertEqual(r_live["issuer_symbol"], "DAL")

        r_bt = sfb.parse_form4_xml(dal_buy_xml, expected_cik=1067983, expected_symbol="BRK-B")
        self.assertTrue(r_bt["issuer_mismatch"])
        self.assertEqual(r_bt["buy_usd"], 0.0)

        # 只有 symbol 無 CIK 時仍須擋走 mismatch
        no_cik_xml = dal_buy_xml.replace("<issuerCik>0000027904</issuerCik>", "")
        r_sym = sf_live.parse_form4_open_market_buy_xml(no_cik_xml, expected_symbol="BRK-B")
        self.assertTrue(r_sym["issuer_mismatch"])
        self.assertEqual(r_sym["buy_usd"], 0.0)

        # 同一發行人雙股權類別（BRK-A vs BRK-B）必須放行
        brk_self_xml = """<?xml version="1.0"?>
        <ownershipDocument>
            <issuer>
                <issuerCik>0001067983</issuerCik>
                <issuerTradingSymbol>BRK.A</issuerTradingSymbol>
            </issuer>
            <reportingOwner>
                <reportingOwnerRelationship><isDirector>1</isDirector><isOfficer>1</isOfficer></reportingOwnerRelationship>
            </reportingOwner>
            <nonDerivativeTable>
                <nonDerivativeTransaction>
                    <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
                    <transactionAmounts>
                        <transactionShares><value>10</value></transactionShares>
                        <transactionPricePerShare><value>500000</value></transactionPricePerShare>
                    </transactionAmounts>
                </nonDerivativeTransaction>
            </nonDerivativeTable>
        </ownershipDocument>
        """
        r_ok = sf_live.parse_form4_open_market_buy_xml(brk_self_xml, expected_cik=1067983, expected_symbol="BRK-B")
        self.assertFalse(r_ok["issuer_mismatch"])
        self.assertEqual(r_ok["buy_usd"], 5_000_000.0)

    def test_fetch_us_insider_buy_signals_invalidates_stale_schema_cache(self):
        import json
        import os
        import tempfile
        import time
        from datetime import datetime
        from unittest.mock import MagicMock, patch

        dal_xml = """<?xml version="1.0"?>
        <ownershipDocument>
            <issuer><issuerCik>0000027904</issuerCik><issuerTradingSymbol>DAL</issuerTradingSymbol></issuer>
            <nonDerivativeTable><nonDerivativeTransaction>
                <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
                <transactionAmounts><transactionShares><value>100</value></transactionShares><transactionPricePerShare><value>80</value></transactionPricePerShare></transactionAmounts>
            </nonDerivativeTransaction></nonDerivativeTable>
        </ownershipDocument>"""

        with tempfile.TemporaryDirectory() as tmpdir:
            cp = os.path.join(tmpdir, "sec_cache.json")
            # 模擬舊版 v1 快取誤存 BRK-B $308.67M（無 schema_ver）
            with open(cp, "w", encoding="utf-8") as f:
                json.dump({
                    "cik_map": {"BRK-B": 1067983},
                    "cik_updated_ts": time.time(),
                    "items": {
                        "BRK-B": {
                            "as_of": "2026-12-23",
                            "ts": time.time(),
                            "data": {"insider_buy_usd_60d": 308666760.6, "insider_buy_count_60d": 1, "insider_badge": "🕵️ 高層增持 $308.67M"},
                        }
                    },
                }, f)

            sub_resp = MagicMock(status_code=200)
            sub_resp.json.return_value = {
                "filings": {"recent": {"form": ["4"], "filingDate": ["2026-12-18"], "accessionNumber": ["0001-26-000001"], "primaryDocument": ["xslF345X05/form4.xml"]}}
            }
            xml_resp = MagicMock(status_code=200, text=dal_xml)
            mock_sess = MagicMock()
            mock_sess.get.side_effect = [sub_resp, xml_resp]

            with patch.object(sf_live.requests, "Session", return_value=mock_sess), patch.object(sf_live.time, "sleep"):
                out = sf_live.fetch_us_insider_buy_signals(
                    ["BRK-B"], cache_path=cp, now_dt=datetime(2026, 12, 23, 9, 0, tzinfo=sf_live.US_TZ)
                )
            self.assertEqual(out["BRK-B"]["insider_buy_usd_60d"], 0.0)
            self.assertEqual(out["BRK-B"]["insider_badge"], "")
            with open(cp, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["items"]["BRK-B"]["schema_ver"], sf_live.CACHE_SCHEMA_VERSION)

    def test_backtest_cache_v2_evicts_legacy_buys_missing_issuer_cik(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import MagicMock, patch

        dal_xml = """<?xml version="1.0"?>
        <ownershipDocument>
            <issuer><issuerCik>0000027904</issuerCik><issuerTradingSymbol>DAL</issuerTradingSymbol></issuer>
            <reportingOwner><reportingOwnerRelationship><isDirector>0</isDirector><isOfficer>0</isOfficer></reportingOwnerRelationship></reportingOwner>
            <nonDerivativeTable><nonDerivativeTransaction>
                <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
                <transactionAmounts><transactionShares><value>100</value></transactionShares><transactionPricePerShare><value>80</value></transactionPricePerShare></transactionAmounts>
            </nonDerivativeTransaction></nonDerivativeTable>
        </ownershipDocument>"""

        with tempfile.TemporaryDirectory() as tmpdir:
            cp = Path(tmpdir) / "sec_form4_cache.json"
            cp.write_text(
                json.dumps({
                    "cik_map": {"BRK-B": 1067983},
                    "parsed_acc": {
                        "0001-26-000099": {"filingDate": "2026-12-01", "buy_usd": 308_000_000.0, "sell_usd": 0.0, "is_officer": False, "is_director": False},
                        "0001-26-000002": {"filingDate": "2026-12-02", "buy_usd": 0.0, "sell_usd": 0.0, "is_officer": False, "is_director": False},
                    },
                }),
                encoding="utf-8",
            )
            sub_resp = MagicMock(status_code=200)
            sub_resp.json.return_value = {
                "filings": {"recent": {"form": ["4"], "filingDate": ["2026-12-01"], "accessionNumber": ["0001-26-000099"], "primaryDocument": ["form4.xml"]}}
            }
            xml_resp = MagicMock(status_code=200, text=dal_xml)
            mock_sess = MagicMock()
            mock_sess.get.side_effect = [sub_resp, xml_resp]
            with patch.object(sfb.requests, "Session", return_value=mock_sess), patch.object(sfb.time, "sleep"):
                res = sfb.fetch_sec_form4_history_for_windows({"BRK-B": [("2026-10-01", "2026-12-08")]}, cache_path=cp)
            self.assertEqual(res["BRK-B"], [])
            saved = json.loads(cp.read_text(encoding="utf-8"))
            self.assertEqual(saved["schema_version"], sfb.BACKTEST_CACHE_SCHEMA_VERSION)
            self.assertTrue(saved["parsed_acc"]["0001-26-000099"]["issuer_mismatch"])
            self.assertEqual(saved["parsed_acc"]["0001-26-000099"]["buy_usd"], 0.0)


if __name__ == "__main__":
    unittest.main()
