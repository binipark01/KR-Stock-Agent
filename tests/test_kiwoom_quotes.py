import unittest

from src.kr.kiwoom.client import KiwoomTRResult
from src.kr.kiwoom.quotes import fetch_kiwoom_venue_quote_bundle


class FakeKiwoomQuoteClient:
    def post_tr(self, api_id, endpoint, body, cont_yn="N", next_key=""):
        code = body["stk_cd"]
        if api_id == "ka10001":
            prices = {"005930_AL": "+313500", "005930_NX": "+313000", "005930": "+307000"}
            return KiwoomTRResult(
                data={
                    "return_code": 0,
                    "return_msg": "정상",
                    "stk_cd": code,
                    "stk_nm": "삼성전자",
                    "cur_prc": prices[code],
                    "pred_pre": "+14500" if code.endswith("_AL") else "+8000",
                    "flu_rt": "+4.85" if code.endswith("_AL") else "+2.68",
                    "base_pric": "299000",
                }
            )
        if api_id == "ka10004":
            return KiwoomTRResult(
                data={
                    "return_code": 0,
                    "return_msg": "정상",
                    "bid_req_base_tm": "180254",
                    "sel_fpr_bid": "+313500",
                    "buy_fpr_bid": "+313000",
                }
            )
        raise AssertionError(api_id)


class KiwoomQuotesTest(unittest.TestCase):
    def test_fetch_venue_quote_bundle_defaults_to_sor_only(self):
        bundle = fetch_kiwoom_venue_quote_bundle("005930", client=FakeKiwoomQuoteClient())

        self.assertEqual(bundle["preferred_venues"], ["SOR"])
        self.assertEqual([item["item"] for item in bundle["quotes"]], ["005930_AL"])
        self.assertEqual(bundle["best"]["venue"], "SOR")

    def test_fetch_venue_quote_bundle_prefers_sor_code(self):
        bundle = fetch_kiwoom_venue_quote_bundle("005930", client=FakeKiwoomQuoteClient(), venues=["SOR", "NXT", "KRX"])

        self.assertEqual(bundle["source"], "kiwoom_venue_quote")
        self.assertEqual(bundle["best"]["item"], "005930_AL")
        self.assertEqual(bundle["best"]["venue"], "SOR")
        self.assertEqual(bundle["best"]["current_price"], 313500)
        self.assertEqual(bundle["best"]["change_pct"], 4.85)
        self.assertEqual(bundle["best"]["orderbook"]["best_bid"], 313000)
        self.assertEqual([item["item"] for item in bundle["quotes"]], ["005930_AL", "005930_NX", "005930"])


if __name__ == "__main__":
    unittest.main()
