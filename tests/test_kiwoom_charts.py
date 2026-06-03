import unittest

from src.kiwoom_client import KiwoomTRResult
from src.kr.kiwoom.charts import MA_WINDOWS, fetch_kiwoom_chart_bundle, normalize_chart_candle_limit, normalize_chart_venue, normalize_daily_scope, normalize_minute_scope


class FakeConfig:
    normalized_env = "mock"
    rest_base_url = "https://mockapi.kiwoom.com"


class FakeChartClient:
    config = FakeConfig()

    def __init__(self):
        self.calls = []

    def post_tr(self, api_id, endpoint, body, cont_yn="N", next_key=""):
        self.calls.append((api_id, endpoint, dict(body)))
        payloads = {
            "ka10080": {
                "stk_min_pole_chart_qry": getattr(self, "minute_rows", [
                    {"cntr_tm": "20260528090500", "open_pric": "-1000", "high_pric": "-1050", "low_pric": "-990", "cur_prc": "-1040", "trde_qty": "100"},
                    {"cntr_tm": "20260528090000", "open_pric": "-980", "high_pric": "-1010", "low_pric": "-970", "cur_prc": "-1000", "trde_qty": "80"},
                ]),
                "return_code": 0,
                "return_msg": "정상",
            },
            "ka10081": {
                "stk_dt_pole_chart_qry": getattr(self, "daily_rows", [
                    {"dt": "20260528", "open_pric": "1000", "high_pric": "1200", "low_pric": "900", "cur_prc": "1100", "trde_qty": "1000"},
                    {"dt": "20260527", "open_pric": "900", "high_pric": "1000", "low_pric": "880", "cur_prc": "990", "trde_qty": "900"},
                ]),
                "return_code": 0,
                "return_msg": "정상",
            },
        }
        return KiwoomTRResult(data=payloads[api_id], status_code=200)


class KiwoomChartsTest(unittest.TestCase):
    def test_fetch_chart_bundle_normalizes_ohlcv_oldest_first(self):
        client = FakeChartClient()
        bundle = fetch_kiwoom_chart_bundle("005930", client=client, periods=("minute", "daily"), base_dt="20260528")

        self.assertEqual(["ka10080", "ka10081"], [call[0] for call in client.calls])
        self.assertEqual("005930_AL", client.calls[0][2]["stk_cd"])
        self.assertEqual("005930_AL", client.calls[1][2]["stk_cd"])
        self.assertEqual("5", client.calls[0][2]["tic_scope"])
        self.assertEqual("20260528", client.calls[1][2]["base_dt"])
        self.assertEqual("SOR", bundle["chart_venue"])
        self.assertEqual("005930_AL", bundle["query_symbol"])
        minute = bundle["periods"]["minute"]["candles"]
        daily = bundle["periods"]["daily"]["candles"]
        self.assertEqual(["20260528090000", "20260528090500"], [item["time"] for item in minute])
        self.assertEqual(980, minute[0]["open"])
        self.assertEqual(1040, minute[1]["close"])
        for window in MA_WINDOWS:
            self.assertIn(f"ma{window}", minute[1])
        self.assertEqual(3, MA_WINDOWS[0])
        self.assertEqual(244, MA_WINDOWS[-1])
        self.assertIsNone(minute[1]["ma3"])
        self.assertEqual(["20260527", "20260528"], [item["time"] for item in daily])
        self.assertEqual(1100, bundle["periods"]["daily"]["summary"]["close"])
        self.assertTrue(bundle["periods"]["daily"]["summary"]["breakout"])

    def test_fetch_chart_bundle_passes_selected_minute_scope(self):
        client = FakeChartClient()
        bundle = fetch_kiwoom_chart_bundle("005930", client=client, periods=("minute",), minute_scope="1")

        self.assertEqual("1", client.calls[0][2]["tic_scope"])
        self.assertEqual("1", bundle["minute_scope"])
        self.assertEqual("1분봉", bundle["periods"]["minute"]["label"])

    def test_fetch_chart_bundle_uses_visible_limit_and_continuation_for_monthly(self):
        def month_row(offset: int) -> dict[str, str]:
            month_index = 2026 * 12 + 5 - offset
            year = month_index // 12
            month = month_index % 12
            if month == 0:
                year -= 1
                month = 12
            price = 1000 + offset
            return {
                "dt": f"{year:04d}{month:02d}01",
                "open_pric": str(price),
                "high_pric": str(price + 10),
                "low_pric": str(price - 10),
                "cur_prc": str(price + 5),
                "trde_qty": "100",
            }

        class PagingChartClient(FakeChartClient):
            def post_tr(self, api_id, endpoint, body, cont_yn="N", next_key=""):
                self.calls.append((api_id, endpoint, dict(body), cont_yn, next_key))
                start = 0 if cont_yn != "Y" else 240
                count = 240 if cont_yn != "Y" else 120
                return KiwoomTRResult(
                    data={
                        "stk_mth_pole_chart_qry": [month_row(offset) for offset in range(start, start + count)],
                        "return_code": 0,
                        "return_msg": "정상",
                    },
                    cont_yn="Y" if cont_yn != "Y" else "N",
                    next_key="page-2" if cont_yn != "Y" else "",
                    status_code=200,
                )

        client = PagingChartClient()
        bundle = fetch_kiwoom_chart_bundle("005930", client=client, periods=("monthly",), max_candles=300)
        monthly = bundle["periods"]["monthly"]

        self.assertEqual(300, len(monthly["candles"]))
        self.assertEqual(300, monthly["row_count"])
        self.assertEqual(2, len(client.calls))
        self.assertEqual(("Y", "page-2"), client.calls[1][3:5])

    def test_fetch_chart_bundle_uses_visible_limit_and_continuation_for_daily(self):
        def day_row(offset: int) -> dict[str, str]:
            day = 28 - (offset % 20)
            month = 5 - (offset // 20)
            year = 2026
            while month <= 0:
                year -= 1
                month += 12
            price = 2000 + offset
            return {
                "dt": f"{year:04d}{month:02d}{day:02d}",
                "open_pric": str(price),
                "high_pric": str(price + 10),
                "low_pric": str(price - 10),
                "cur_prc": str(price + 5),
                "trde_qty": "100",
            }

        class PagingChartClient(FakeChartClient):
            def post_tr(self, api_id, endpoint, body, cont_yn="N", next_key=""):
                self.calls.append((api_id, endpoint, dict(body), cont_yn, next_key))
                start = 0 if cont_yn != "Y" else 240
                count = 240 if cont_yn != "Y" else 120
                return KiwoomTRResult(
                    data={
                        "stk_dt_pole_chart_qry": [day_row(offset) for offset in range(start, start + count)],
                        "return_code": 0,
                        "return_msg": "정상",
                    },
                    cont_yn="Y" if cont_yn != "Y" else "N",
                    next_key="page-2" if cont_yn != "Y" else "",
                    status_code=200,
                )

        client = PagingChartClient()
        bundle = fetch_kiwoom_chart_bundle("005930", client=client, periods=("daily",), max_candles=300)
        daily = bundle["periods"]["daily"]

        self.assertGreaterEqual(len(daily["candles"]), 300)
        self.assertGreaterEqual(daily["row_count"], 300)
        self.assertEqual(2, len(client.calls))
        self.assertEqual(("Y", "page-2"), client.calls[1][3:5])

    def test_normalize_chart_candle_limit_caps_all_fetch(self):
        self.assertEqual(600, normalize_chart_candle_limit("600"))
        self.assertEqual(1200, normalize_chart_candle_limit("all"))
        self.assertIsNone(normalize_chart_candle_limit("bad"))

    def test_fetch_chart_bundle_can_use_nxt_or_krx_symbol_suffix(self):
        nxt_client = FakeChartClient()
        nxt_bundle = fetch_kiwoom_chart_bundle("005930", client=nxt_client, periods=("minute",), chart_venue="NXT")
        self.assertEqual("005930_NX", nxt_client.calls[0][2]["stk_cd"])
        self.assertEqual("NXT", nxt_bundle["chart_venue"])
        self.assertEqual("005930_NX", nxt_bundle["query_symbol"])

        krx_client = FakeChartClient()
        krx_bundle = fetch_kiwoom_chart_bundle("005930", client=krx_client, periods=("minute",), chart_venue="KRX")
        self.assertEqual("005930", krx_client.calls[0][2]["stk_cd"])
        self.assertEqual("KRX", krx_bundle["chart_venue"])
        self.assertEqual("005930", krx_bundle["query_symbol"])

    def test_normalize_minute_scope_falls_back_to_default(self):
        self.assertEqual("15", normalize_minute_scope("15"))
        self.assertEqual("5", normalize_minute_scope("2"))

    def test_fetch_chart_bundle_aggregates_selected_daily_scope(self):
        client = FakeChartClient()
        client.daily_rows = [
            {"dt": "20260528", "open_pric": "1400", "high_pric": "1500", "low_pric": "1300", "cur_prc": "1450", "trde_qty": "500"},
            {"dt": "20260527", "open_pric": "1300", "high_pric": "1420", "low_pric": "1250", "cur_prc": "1380", "trde_qty": "400"},
            {"dt": "20260526", "open_pric": "1200", "high_pric": "1310", "low_pric": "1180", "cur_prc": "1290", "trde_qty": "300"},
            {"dt": "20260525", "open_pric": "1100", "high_pric": "1210", "low_pric": "1080", "cur_prc": "1190", "trde_qty": "200"},
            {"dt": "20260522", "open_pric": "1000", "high_pric": "1120", "low_pric": "980", "cur_prc": "1090", "trde_qty": "100"},
        ]

        bundle = fetch_kiwoom_chart_bundle("005930", client=client, periods=("daily",), daily_scope="3", base_dt="20260528")
        daily = bundle["periods"]["daily"]
        candles = daily["candles"]

        self.assertEqual("3", bundle["daily_scope"])
        self.assertEqual("3일봉", daily["label"])
        self.assertEqual(["20260525", "20260528"], [item["time"] for item in candles])
        self.assertEqual(1000, candles[0]["open"])
        self.assertEqual(1210, candles[0]["high"])
        self.assertEqual(980, candles[0]["low"])
        self.assertEqual(1190, candles[0]["close"])
        self.assertEqual(1200, candles[1]["open"])
        self.assertEqual(1500, candles[1]["high"])
        self.assertEqual(1180, candles[1]["low"])
        self.assertEqual(1450, candles[1]["close"])
        self.assertEqual(1200, candles[1]["volume"])

    def test_fetch_chart_bundle_repairs_obvious_bad_wick(self):
        client = FakeChartClient()
        client.daily_rows = [
            {"dt": "20260528", "open_pric": "1000", "high_pric": "1080", "low_pric": "980", "cur_prc": "1040", "trde_qty": "100"},
            {"dt": "20260527", "open_pric": "1020", "high_pric": "1060", "low_pric": "700", "cur_prc": "1030", "trde_qty": "100"},
            {"dt": "20260526", "open_pric": "1010", "high_pric": "1050", "low_pric": "990", "cur_prc": "1020", "trde_qty": "100"},
        ]

        bundle = fetch_kiwoom_chart_bundle("005930", client=client, periods=("daily",), base_dt="20260528")
        candles = bundle["periods"]["daily"]["candles"]
        repaired = next(item for item in candles if item["time"] == "20260527")

        self.assertEqual(1020, repaired["low"])
        self.assertEqual({"low": 700}, repaired["raw"]["wick_repaired"])

    def test_fetch_chart_bundle_repairs_minute_day_range_wick(self):
        client = FakeChartClient()
        client.minute_rows = [
            {"cntr_tm": "20260528100200", "open_pric": "298500", "high_pric": "313000", "low_pric": "287500", "cur_prc": "298500", "trde_qty": "100"},
            {"cntr_tm": "20260528100100", "open_pric": "298000", "high_pric": "298500", "low_pric": "298000", "cur_prc": "298500", "trde_qty": "80"},
            {"cntr_tm": "20260528100000", "open_pric": "298000", "high_pric": "298500", "low_pric": "298000", "cur_prc": "298000", "trde_qty": "70"},
        ]

        bundle = fetch_kiwoom_chart_bundle("005930", client=client, periods=("minute",), minute_scope="1")
        latest = bundle["periods"]["minute"]["candles"][-1]

        self.assertEqual(298500, latest["high"])
        self.assertEqual(298500, latest["low"])
        self.assertEqual({"high": 313000, "low": 287500}, latest["raw"]["wick_repaired"])

    def test_normalize_daily_scope_falls_back_to_default(self):
        self.assertEqual("5", normalize_daily_scope("5"))
        self.assertEqual("1", normalize_daily_scope("2"))

    def test_normalize_chart_venue_falls_back_to_sor(self):
        self.assertEqual("NXT", normalize_chart_venue("nxt"))
        self.assertEqual("SOR", normalize_chart_venue("bad"))


if __name__ == "__main__":
    unittest.main()
