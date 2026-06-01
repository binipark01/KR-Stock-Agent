import unittest
from unittest.mock import patch

from src.kiwoom_client import KiwoomTRResult
from src.krx_symbol_flow_kiwoom import build_krx_symbol_flow_snapshot_v2, format_krx_symbol_flow_snapshot_v2


class FakeConfig:
    normalized_env = "mock"
    rest_base_url = "https://mockapi.kiwoom.com"


class FakeClient:
    config = FakeConfig()

    def __init__(self):
        self.calls = []

    def post_tr(self, api_id, endpoint, body, cont_yn="N", next_key=""):
        self.calls.append((api_id, endpoint, dict(body)))
        if api_id == "ka10059":
            if body.get("amt_qty_tp") == "2":
                row = {"dt": "20260508", "orgn": "-138096", "frgnr_invsr": "-1584", "ind_invsr": "100", "cur_prc": "100000"}
            else:
                row = {"dt": "20260508", "orgn": "-12000", "frgnr_invsr": "-150", "ind_invsr": "10", "cur_prc": "100000"}
            return KiwoomTRResult(data={"stk_invsr_orgn": [row], "return_code": 0, "return_msg": "정상"}, status_code=200)
        payloads = {
            "ka10009": {"date": "20260508", "orgn_daly_nettrde": "-138096", "frgnr_daly_nettrde": "-1584", "return_code": 0, "return_msg": "정상"},
            "ka10045": {"stk_orgn_trde_trnsn": [
                {"dt": "20260508", "orgn_daly_nettrde_qty": "0", "for_daly_nettrde_qty": "0", "trde_qty": "1000000"}
            ], "return_code": 0, "return_msg": "정상"},
            "ka90013": {"stk_daly_prm_trde_trnsn": [
                {"dt": "20260508", "prm_netprps_qty": "--913990", "prm_netprps_amt": "--1479223", "stex_tp": "통합"}
            ], "return_code": 0, "return_msg": "정상"},
            "ka10008": {"stk_frgnr": [
                {"dt": "20260508", "chg_qty": "-1584", "limit_exh_rt": "+26.14"}
            ], "return_code": 0, "return_msg": "정상"},
        }
        return KiwoomTRResult(data=payloads[api_id], status_code=200)


class StaleClient(FakeClient):
    def post_tr(self, api_id, endpoint, body, cont_yn="N", next_key=""):
        if api_id == "ka10009":
            self.calls.append((api_id, endpoint, dict(body)))
            return KiwoomTRResult(data={"date": "20260507", "orgn_daly_nettrde": "293", "frgnr_daly_nettrde": "-1584", "return_code": 0, "return_msg": "정상"}, status_code=200)
        if api_id == "ka10045":
            self.calls.append((api_id, endpoint, dict(body)))
            return KiwoomTRResult(data={"stk_orgn_trde_trnsn": [{"dt": "20260507", "orgn_daly_nettrde_qty": "293", "for_daly_nettrde_qty": "-1584"}], "return_code": 0, "return_msg": "정상"}, status_code=200)
        if api_id == "ka10059":
            self.calls.append((api_id, endpoint, dict(body)))
            return KiwoomTRResult(data={"stk_invsr_orgn": [{"dt": "20260507", "orgn": "293", "frgnr_invsr": "-1584", "ind_invsr": "0"}], "return_code": 0, "return_msg": "정상"}, status_code=200)
        return super().post_tr(api_id, endpoint, body, cont_yn, next_key)


class CurrentSessionClient(FakeClient):
    def post_tr(self, api_id, endpoint, body, cont_yn="N", next_key=""):
        if api_id == "ka10059":
            self.calls.append((api_id, endpoint, dict(body)))
            if body.get("amt_qty_tp") == "2":
                row = {"dt": "20260528", "ind_invsr": "0", "frgnr_invsr": "-419000", "orgn": "-58000", "cur_prc": "-300000"}
            else:
                row = {"dt": "20260528", "ind_invsr": "0", "frgnr_invsr": "-126119", "orgn": "-17124", "cur_prc": "-300000"}
            return KiwoomTRResult(data={"stk_invsr_orgn": [row], "return_code": 0, "return_msg": "정상"}, status_code=200)
        if api_id == "ka90013":
            self.calls.append((api_id, endpoint, dict(body)))
            qty = "--3800000" if str(body.get("stk_cd") or "").endswith("_AL") else "--820000"
            amt = "--1140000" if str(body.get("stk_cd") or "").endswith("_AL") else "--246000"
            return KiwoomTRResult(
                data={"stk_daly_prm_trde_trnsn": [{"dt": "20260528", "prm_netprps_qty": qty, "prm_netprps_amt": amt, "stex_tp": "통합"}], "return_code": 0, "return_msg": "정상"},
                status_code=200,
            )
        return super().post_tr(api_id, endpoint, body, cont_yn, next_key)


class PreOpenPreviousSessionClient(CurrentSessionClient):
    def post_tr(self, api_id, endpoint, body, cont_yn="N", next_key=""):
        if api_id == "ka10009":
            self.calls.append((api_id, endpoint, dict(body)))
            return KiwoomTRResult(
                data={"date": "20260528", "orgn_daly_nettrde": "-58000", "frgnr_daly_nettrde": "-419000", "return_code": 0, "return_msg": "정상"},
                status_code=200,
            )
        if api_id == "ka10045":
            self.calls.append((api_id, endpoint, dict(body)))
            return KiwoomTRResult(
                data={"stk_orgn_trde_trnsn": [{"dt": "20260528", "orgn_daly_nettrde_qty": "-58000", "for_daly_nettrde_qty": "-419000"}], "return_code": 0, "return_msg": "정상"},
                status_code=200,
            )
        if api_id == "ka10008":
            self.calls.append((api_id, endpoint, dict(body)))
            return KiwoomTRResult(data={"stk_frgnr": [{"dt": "20260528", "chg_qty": "-419000"}], "return_code": 0, "return_msg": "정상"}, status_code=200)
        return super().post_tr(api_id, endpoint, body, cont_yn, next_key)


class WeekendPreviousSessionClient(CurrentSessionClient):
    def post_tr(self, api_id, endpoint, body, cont_yn="N", next_key=""):
        if api_id == "ka10009":
            self.calls.append((api_id, endpoint, dict(body)))
            return KiwoomTRResult(
                data={"date": "20260529", "orgn_daly_nettrde": "-58000", "frgnr_daly_nettrde": "-419000", "return_code": 0, "return_msg": "정상"},
                status_code=200,
            )
        if api_id == "ka10045":
            self.calls.append((api_id, endpoint, dict(body)))
            return KiwoomTRResult(
                data={"stk_orgn_trde_trnsn": [{"dt": "20260529", "orgn_daly_nettrde_qty": "-58000", "for_daly_nettrde_qty": "-419000"}], "return_code": 0, "return_msg": "정상"},
                status_code=200,
            )
        if api_id == "ka10008":
            self.calls.append((api_id, endpoint, dict(body)))
            return KiwoomTRResult(data={"stk_frgnr": [{"dt": "20260529", "chg_qty": "-419000"}], "return_code": 0, "return_msg": "정상"}, status_code=200)
        if api_id == "ka10059":
            self.calls.append((api_id, endpoint, dict(body)))
            if body.get("amt_qty_tp") == "2":
                row = {"dt": "20260529", "ind_invsr": "0", "frgnr_invsr": "-419000", "orgn": "-58000", "cur_prc": "-300000"}
            else:
                row = {"dt": "20260529", "ind_invsr": "0", "frgnr_invsr": "-126119", "orgn": "-17124", "cur_prc": "-300000"}
            return KiwoomTRResult(data={"stk_invsr_orgn": [row], "return_code": 0, "return_msg": "정상"}, status_code=200)
        if api_id == "ka90013":
            self.calls.append((api_id, endpoint, dict(body)))
            return KiwoomTRResult(
                data={"stk_daly_prm_trde_trnsn": [{"dt": "20260529", "prm_netprps_qty": "--3800000", "prm_netprps_amt": "--1140000", "stex_tp": "통합"}], "return_code": 0, "return_msg": "정상"},
                status_code=200,
            )
        return super().post_tr(api_id, endpoint, body, cont_yn, next_key)


class NoKa10059Client(CurrentSessionClient):
    def post_tr(self, api_id, endpoint, body, cont_yn="N", next_key=""):
        if api_id == "ka10059":
            self.calls.append((api_id, endpoint, dict(body)))
            return KiwoomTRResult(data={"stk_invsr_orgn": [], "return_code": 0, "return_msg": "정상"}, status_code=200)
        return super().post_tr(api_id, endpoint, body, cont_yn, next_key)


class PreferredProgramFallbackClient(CurrentSessionClient):
    def post_tr(self, api_id, endpoint, body, cont_yn="N", next_key=""):
        if api_id == "ka10099":
            self.calls.append((api_id, endpoint, dict(body)))
            rows = [
                {"stk_cd": "066570", "stk_nm": "LG전자"},
                {"stk_cd": "066575", "stk_nm": "LG전자우"},
            ] if body.get("mrkt_tp") == "0" else []
            return KiwoomTRResult(data={"list": rows, "return_code": 0, "return_msg": "정상"}, status_code=200)
        if api_id == "ka90013":
            self.calls.append((api_id, endpoint, dict(body)))
            stk_cd = str(body.get("stk_cd") or "")
            if stk_cd.startswith("066575"):
                row = {"dt": "20260528", "prm_netprps_qty": "0", "prm_netprps_amt": "0", "trde_qty": "1000000", "stex_tp": "통합"}
            else:
                row = {"dt": "20260528", "prm_netprps_qty": "--664723", "prm_netprps_amt": "--244479", "stex_tp": "통합"}
            return KiwoomTRResult(data={"stk_daly_prm_trde_trnsn": [row], "return_code": 0, "return_msg": "정상"}, status_code=200)
        return super().post_tr(api_id, endpoint, body, cont_yn, next_key)


class KrxSymbolFlowKiwoomTest(unittest.TestCase):
    def test_symbol_flow_uses_ka10059_for_investor_rows_and_ka90013_for_program(self):
        client = FakeClient()
        snapshot = build_krx_symbol_flow_snapshot_v2(client, "000660", as_of_date="20260508")

        self.assertEqual(["ka10009", "ka10045", "ka90013", "ka10008", "ka10059", "ka10059"], [call[0] for call in client.calls])
        self.assertEqual("20260508", snapshot["requested_date"])
        self.assertTrue(snapshot["is_today_confirmed"])
        self.assertEqual(-138096, snapshot["institution_net_buy_qty"])
        self.assertEqual(-1584, snapshot["foreign_net_buy_qty"])
        self.assertEqual(100, snapshot["individual_net_buy_qty"])
        self.assertEqual(-12000, snapshot["institution_net_buy_amt"])
        self.assertEqual(-150, snapshot["foreign_net_buy_amt"])
        self.assertEqual(-913990, snapshot["program_net_buy_qty"])
        self.assertEqual("ka10059", snapshot["flow_freshness"]["foreign"]["source"])
        self.assertEqual("ka10059", snapshot["flow_freshness"]["institution"]["source"])
        self.assertEqual("ka10059", snapshot["flow_freshness"]["individual"]["source"])

    def test_symbol_flow_warns_when_latest_rows_are_stale_or_tiny(self):
        snapshot = build_krx_symbol_flow_snapshot_v2(StaleClient(), "000660", as_of_date="20260508")

        self.assertFalse(snapshot["is_today_confirmed"])
        self.assertEqual(293, snapshot["institution_net_buy_qty"])
        text = "\n".join(format_krx_symbol_flow_snapshot_v2(snapshot))
        self.assertIn("requested_date=20260508", text)
        self.assertIn("materiality threshold", text)
        self.assertIn("env=mock", text)

    def test_current_session_uses_ka10059_and_all_ka90013_values_user_compared(self):
        client = CurrentSessionClient()
        with (
            patch("src.kr.flow.symbol_flow.today_kst", return_value="20260528"),
            patch("src.kr.flow.symbol_flow._is_after_close_investor_table_time", return_value=False),
        ):
            snapshot = build_krx_symbol_flow_snapshot_v2(client, "005930", as_of_date="20260528")

        self.assertEqual(0, snapshot["individual_net_buy_qty"])
        self.assertEqual(-419000, snapshot["foreign_net_buy_qty"])
        self.assertEqual(-58000, snapshot["institution_net_buy_qty"])
        self.assertEqual(0, snapshot["individual_net_buy_amt"])
        self.assertEqual(-126119, snapshot["foreign_net_buy_amt"])
        self.assertEqual(-17124, snapshot["institution_net_buy_amt"])
        self.assertEqual(-3800000, snapshot["program_net_buy_qty"])
        self.assertEqual(-1140000, snapshot["program_net_buy_amt"])
        self.assertEqual("", snapshot["program_time"])
        self.assertEqual("20260528", snapshot["data_dates"]["ka10059"])
        self.assertEqual("20260528", snapshot["data_dates"]["ka90013_all_date"])
        self.assertEqual("ka10059", snapshot["flow_freshness"]["foreign"]["source"])
        self.assertEqual("ka90013", snapshot["flow_freshness"]["program"]["source"])
        self.assertEqual("ka90013_symbol_daily_trend", snapshot["realtime_level"])
        ka90013_calls = [call for call in client.calls if call[0] == "ka90013"]
        self.assertEqual("005930_AL", ka90013_calls[0][2]["stk_cd"])
        self.assertNotIn("ka10066", [call[0] for call in client.calls])

    def test_preferred_share_program_falls_back_to_common_stock_when_program_row_is_zero(self):
        client = PreferredProgramFallbackClient()
        with (
            patch("src.kr.flow.symbol_flow.today_kst", return_value="20260528"),
            patch("src.kr.flow.symbol_flow._is_after_close_investor_table_time", return_value=False),
        ):
            snapshot = build_krx_symbol_flow_snapshot_v2(client, "066575", as_of_date="20260528")

        self.assertEqual(-664723, snapshot["program_net_buy_qty"])
        self.assertEqual(-244479, snapshot["program_net_buy_amt"])
        self.assertEqual("066570", snapshot["program_reference"]["common_code"])
        self.assertEqual("066575", snapshot["program_reference"]["preferred_code"])
        self.assertIn("program_trend_common_stock", snapshot["calls"])
        ka90013_calls = [call for call in client.calls if call[0] == "ka90013"]
        self.assertEqual("066575_AL", ka90013_calls[0][2]["stk_cd"])
        self.assertEqual("066570_AL", ka90013_calls[1][2]["stk_cd"])

    def test_current_session_defaults_to_all_symbol_ka90013_even_if_websocket_mock_exists(self):
        client = CurrentSessionClient()
        realtime_event = {
            "source": "kiwoom_websocket",
            "source_type": "0w",
            "venue": "KRX",
            "time": "124326",
            "collected_at": "2026-05-28T12:43:26+09:00",
            "current_price": 293000,
            "change_pct": -4.56,
            "program_net_buy_quantity": -2406448,
            "program_net_buy_amount": -727717,
        }
        with (
            patch("src.kr.flow.symbol_flow.today_kst", return_value="20260528"),
            patch("src.kr.flow.symbol_flow._is_after_close_investor_table_time", return_value=False),
            patch("src.kr.flow.symbol_flow.fetch_program_realtime_event", return_value=realtime_event),
        ):
            snapshot = build_krx_symbol_flow_snapshot_v2(client, "005930", as_of_date="20260528")

        ka90013_calls = [call for call in client.calls if call[0] == "ka90013"]
        self.assertTrue(ka90013_calls)
        self.assertEqual("005930_AL", ka90013_calls[0][2]["stk_cd"])
        self.assertEqual(-3800000, snapshot["program_net_buy_qty"])
        self.assertEqual(-1140000, snapshot["program_net_buy_amt"])
        self.assertEqual("", snapshot["program_time"])
        self.assertEqual("ka90013", snapshot["flow_freshness"]["program"]["source"])
        self.assertFalse(snapshot["flow_freshness"]["program"]["realtime"])
        self.assertEqual("ka90013_symbol_daily_trend", snapshot["realtime_level"])

    def test_intraday_hides_investor_flows_when_ka10059_has_no_today_row(self):
        client = NoKa10059Client()
        with (
            patch("src.kr.flow.symbol_flow.today_kst", return_value="20260528"),
            patch("src.kr.flow.symbol_flow._is_before_regular_open_time", return_value=False),
            patch("src.kr.flow.symbol_flow._is_after_close_investor_table_time", return_value=False),
            patch("src.kr.flow.symbol_flow.fetch_program_realtime_event", return_value={}),
        ):
            snapshot = build_krx_symbol_flow_snapshot_v2(client, "005930", as_of_date="20260528")

        self.assertIsNone(snapshot["institution_net_buy_qty"])
        self.assertIsNone(snapshot["foreign_net_buy_qty"])
        self.assertIsNone(snapshot["individual_net_buy_qty"])
        self.assertNotIn("current_investor_quantity", snapshot["calls"])
        self.assertEqual("장중 개별 투자자 수급 미표시", snapshot["flow_freshness"]["foreign"]["basis"])
        self.assertIn("ka10059 당일 투자자 row", "\n".join(snapshot["warnings"]))

    def test_preopen_uses_latest_completed_session_investor_rows(self):
        client = PreOpenPreviousSessionClient()
        with (
            patch("src.kr.flow.symbol_flow.today_kst", return_value="20260529"),
            patch("src.kr.flow.symbol_flow._is_before_regular_open_time", return_value=True),
            patch("src.kr.flow.symbol_flow._is_after_close_investor_table_time", return_value=False),
            patch("src.kr.flow.symbol_flow.fetch_program_realtime_event", return_value={}),
        ):
            snapshot = build_krx_symbol_flow_snapshot_v2(client, "005930", as_of_date="20260529")

        self.assertTrue(snapshot["previous_session_fallback"])
        self.assertTrue(snapshot["is_today_confirmed"])
        self.assertEqual(-419000, snapshot["foreign_net_buy_qty"])
        self.assertEqual(-58000, snapshot["institution_net_buy_qty"])
        self.assertEqual(0, snapshot["individual_net_buy_qty"])
        self.assertEqual(-126119, snapshot["foreign_net_buy_amt"])
        self.assertEqual(-17124, snapshot["institution_net_buy_amt"])
        self.assertEqual(-3800000, snapshot["program_net_buy_qty"])
        self.assertEqual("20260528", snapshot["flow_freshness"]["program"]["data_date"])
        self.assertEqual("20260528", snapshot["flow_freshness"]["foreign"]["data_date"])
        self.assertEqual("ka10059", snapshot["flow_freshness"]["foreign"]["source"])
        self.assertIn("최신 완료 거래일", snapshot["flow_freshness"]["foreign"]["basis"])
        self.assertIn("장 시작 전", "\n".join(snapshot["warnings"]))

    def test_weekend_uses_latest_completed_session_without_after_close_table(self):
        client = WeekendPreviousSessionClient()
        with (
            patch("src.kr.flow.symbol_flow.today_kst", return_value="20260530"),
            patch("src.kr.flow.symbol_flow._is_before_regular_open_time", return_value=False),
            patch("src.kr.flow.symbol_flow._is_after_close_investor_table_time", return_value=True),
            patch("src.kr.flow.symbol_flow.fetch_program_realtime_event", return_value={}),
        ):
            snapshot = build_krx_symbol_flow_snapshot_v2(client, "005930", as_of_date="20260530")

        self.assertTrue(snapshot["previous_session_fallback"])
        self.assertTrue(snapshot["is_today_confirmed"])
        self.assertEqual("20260529", snapshot["flow_freshness"]["program"]["data_date"])
        self.assertEqual("20260529", snapshot["flow_freshness"]["foreign"]["data_date"])
        self.assertIn("휴장일", "\n".join(snapshot["warnings"]))
        self.assertNotIn("current_investor_quantity", snapshot["calls"])


if __name__ == "__main__":
    unittest.main()
