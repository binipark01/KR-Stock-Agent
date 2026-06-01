import unittest
from types import SimpleNamespace

from src.kiwoom_client import KiwoomTRResult
from src.kr.market.context import build_krx_market_context


class FakeMarketContextClient:
    def __init__(self):
        self.config = SimpleNamespace(normalized_env="mock", rest_base_url="https://mockapi.kiwoom.com")
        self.calls = []

    def post_tr(self, api_id, endpoint, body, cont_yn="N", next_key=""):
        self.calls.append((api_id, endpoint, body))
        payloads = {
            "ka20003": {
                "return_code": 0,
                "return_msg": "정상",
                "all_stk_indx": [
                    {"stk_cd": "001", "stk_nm": "코스피", "cur_prc": "2720.55", "flu_rt": "+0.82", "trde_prica": "8100000000000"},
                    {"stk_cd": "101", "stk_nm": "코스닥", "cur_prc": "865.10", "flu_rt": "-0.35", "trde_prica": "6200000000000"},
                ],
            },
            "ka10051": {
                "return_code": 0,
                "return_msg": "정상",
                "inds_invsr_netprps": [
                    {"inds_cd": "001", "inds_nm": "코스피", "for_netprps": "+1200", "orgn_netprps": "-800", "indv_netprps": "-400"}
                ],
            },
            "ka10010": {
                "return_code": 0,
                "return_msg": "정상",
                "inds_prm": [
                    {"inds_cd": "101", "inds_nm": "코스닥", "prm_netprps": "-1500"}
                ],
            },
            "ka10063": {
                "return_code": 0,
                "return_msg": "정상",
                "opmr_invsr_trde": [
                    {"stk_nm": "전체", "netprps_amt": "+5000", "netprps_qty": "+120000"}
                ],
            },
        }
        return KiwoomTRResult(data=payloads[api_id], status_code=200)


class KrxMarketContextTest(unittest.TestCase):
    def test_build_market_context_collects_index_and_flow_sections(self):
        client = FakeMarketContextClient()

        context = build_krx_market_context(client, limit=5)

        self.assertEqual("krx_market_context", context["mode"])
        self.assertEqual(["ka20003", "ka10051", "ka10010", "ka10063"], [call[0] for call in client.calls])
        self.assertEqual("mock", context["env"])
        self.assertEqual(4, len(context["sections"]))
        self.assertEqual("ok", context["sections"]["sector_index"]["status"])
        self.assertEqual(0.82, context["indices"]["kospi"]["change_pct"])
        self.assertEqual(-0.35, context["indices"]["kosdaq"]["change_pct"])
        self.assertEqual("mixed", context["market_regime"])


if __name__ == "__main__":
    unittest.main()
