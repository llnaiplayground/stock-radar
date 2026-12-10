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


if __name__ == "__main__":
    unittest.main()
