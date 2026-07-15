from __future__ import annotations

import json
from io import BytesIO
import time
import unittest
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote_from_bytes

import src.web_ui as web_ui
from src.web_ui import (
    HTML,
    build_chart_live_payload,
    build_chart_condition_payload,
    build_discovery_payload,
    build_huke_terminal_payload,
    build_industry_flow_payload,
    build_market_index_chart_payload,
    build_market_index_tick_payload,
    build_preferred_share_payload,
    build_stock_header,
    build_supply_history_payload,
    build_supply_recent_payload,
    build_supply_summary,
    build_ui_analysis,
    cancel_ui_analysis_job,
    get_ui_analysis_job,
    project_ui_response,
    start_ui_analysis_job,
)


FIXTURE = Path(__file__).resolve().parents[1] / "kr_trading_agents_ext" / "fixtures" / "sample_evidence.json"


class WebUITests(unittest.TestCase):
    def test_to_number_parses_kiwoom_double_minus_sign(self):
        # Kiwoom ka90013은 순매도(음수)를 이중 마이너스 "--143308"로 내려준다.
        # 정규화하지 않으면 float()가 실패해 프로그램 순매도가 전부 0으로 유실됐던 회귀 버그.
        self.assertEqual(web_ui._to_number("--143308"), -143308.0)
        self.assertEqual(web_ui._to_number("--305195"), -305195.0)
        self.assertEqual(web_ui._to_number("+2572635"), 2572635.0)
        self.assertEqual(web_ui._to_number("-208"), -208.0)
        self.assertEqual(web_ui._to_number("143308"), 143308.0)
        # 부호만 있는 쓰레기 입력은 여전히 None.
        self.assertIsNone(web_ui._to_number("--"))
        self.assertIsNone(web_ui._to_number("-"))

    def test_flow_detail_panel_and_flow_daily_wired(self):
        # 오른쪽 상세 패널: 순위에서 종목 클릭 → 최근 2주 일별 수급.
        self.assertIn('class="huke-rank-layout"', HTML)
        self.assertIn('id="flowDetailPanel"', HTML)
        self.assertIn('id="flowDetailBody"', HTML)
        self.assertIn("loadFlowDetail(code, name)", HTML)          # 행 클릭 시 로드
        self.assertIn("function renderFlowDetail", HTML)
        self.assertIn("refreshFlowDetailIfOpen()", HTML)            # 표시기준 전환 시 갱신
        self.assertIn("/api/flow-daily?code=", HTML)
        self.assertIn('["foreign", "institution", "individual", "pension", "program"]', HTML)  # 순위표 단일뷰 5주체
        # 6자리 코드 아니면 ValueError(네트워크 도달 전 검증).
        with self.assertRaises(ValueError):
            web_ui.build_flow_daily_payload("abc")
        # 인라인 종목 차트: 클릭한 행 아래 차트 행 삽입(재클릭=접기, 재렌더 후 복원) + 홈 차트급 툴바.
        self.assertIn("function insertFlowChartRow", HTML)
        self.assertIn("function renderFlowInlineChart", HTML)
        self.assertIn('tr.className = "flow-chart-row"', HTML)
        self.assertIn("insertFlowChartRow();  // 재렌더로 지워진 인라인 차트 행 복원(chartCode 유지 시)", HTML)
        self.assertIn("data-inline-period", HTML)                  # 기간 전환(분/일/주/월)
        self.assertIn("data-inline-ma", HTML)                      # MA 토글
        self.assertIn("function flowInlineBollinger", HTML)        # 볼린저(20,2)
        self.assertIn("subscribeCrosshairMove", HTML)              # 크로스헤어 레전드

    def test_build_huke_terminal_payload_groups_terminal_views(self):
        payload = build_huke_terminal_payload(query="삼성")

        self.assertEqual(payload["brand"], "KR Stock Agent")
        self.assertLess(payload["theme_map"]["summary"]["sectors"], len(web_ui.HUKE_THEME_SECTORS))
        self.assertEqual(payload["theme_map"]["summary"]["stocks"], 411)
        self.assertTrue(payload["theme_map"]["sectors"])
        self.assertTrue(payload["theme_map"]["treemap"])
        sector_names = {row["name"] for row in payload["theme_map"]["sectors"]}
        self.assertIn("반도체", sector_names)
        self.assertNotIn("반도체/HBM", sector_names)
        merged_sector_names = {
            "PCB/기판",
            "전자부품",
            "디스플레이",
            "소프트웨어",
            "보안",
            "AI/소프트웨어/보안",
            "화장품",
            "리테일테크",
            "에너지",
            "핀테크",
            "가상자산",
            "전력기기/전선",
            "지주/밸류업",
            "수급랭킹",
        }
        self.assertFalse(sector_names & merged_sector_names)
        for sector in payload["theme_map"]["sectors"]:
            shown_count = sector.get("shown_count", sector["count"])
            self.assertLessEqual(sector["up"] + sector["down"], shown_count)
            self.assertLessEqual(shown_count, sector["count"])
        self.assertEqual(payload["theme_map"]["selected_theme"], "반도체")
        self.assertIn("반도체", payload["theme_map"]["theme_stocks"])
        self.assertTrue(any(row["code"] == "005930" for row in payload["theme_map"]["theme_stocks"]["반도체"]))
        self.assertEqual(len(payload["theme_map"]["theme_stocks"]["반도체"]), 48)
        self.assertTrue(any(row.get("subtheme") == "반도체/장비" for row in payload["theme_map"]["theme_stocks"]["반도체"]))
        self.assertTrue(any(row["name"] == "HPSP" for row in payload["theme_map"]["theme_stocks"]["반도체"]))
        self.assertIn("반도체/HBM", payload["theme_map"]["theme_stocks"])
        self.assertEqual(len(payload["theme_map"]["theme_stocks"]["반도체/HBM"]), 12)
        self.assertTrue(any(row["name"] == "이수페타시스" for row in payload["theme_map"]["theme_stocks"]["반도체/HBM"]))
        self.assertIn("로봇/자동화", payload["theme_map"]["theme_stocks"])
        self.assertEqual(len(payload["theme_map"]["theme_stocks"]["로봇/자동화"]), 32)
        # 전력기기는 catch-all 오분류(콘덴서/태양광/방산/검침/잡주)를 걷어낸 정리된 멤버십이다.
        self.assertEqual(len(payload["theme_map"]["theme_stocks"]["전력기기"]), 16)
        self.assertTrue(any(row["name"] == "효성중공업" for row in payload["theme_map"]["theme_stocks"]["전력기기"]))
        power_codes = {row.get("code") for row in payload["theme_map"]["theme_stocks"]["전력기기"]}
        # 콘덴서·태양광·방산·스마트미터·잡주는 전력기기에서 빠져야 한다.
        self.assertEqual(
            power_codes
            & {"001820", "009470", "011930", "042370", "054220", "040160", "057540", "199820"},
            set(),
        )
        self.assertIn("전력기기/전선", payload["theme_map"]["theme_stocks"])
        self.assertEqual(len(payload["theme_map"]["theme_stocks"]["전력기기/전선"]), 14)
        self.assertGreaterEqual(len(payload["theme_map"]["theme_stocks"]["AI"]), 10)
        self.assertIn("AI/소프트웨어/보안", payload["theme_map"]["theme_stocks"])
        self.assertEqual(len(payload["theme_map"]["theme_stocks"]["AI/소프트웨어/보안"]), 26)
        self.assertFalse(any(row.get("subtheme") == "바이오플랫폼/신약" for row in payload["theme_map"]["theme_stocks"]["AI"]))
        # 겹치거나 저가치 대테마는 히트맵·세부맵에서 제외(데이터/유니버스는 보존)
        for hidden in ("교육", "전자부품", "디스플레이", "철강/금속", "의료기기", "보안", "가상자산", "에너지"):
            self.assertNotIn(hidden, sector_names)
            self.assertNotIn(hidden, payload["theme_map"]["theme_stocks"])
        self.assertEqual(payload["flow"]["summary"]["coverage"], "0 / 0")
        self.assertEqual(payload["flow"]["rows"], [])
        self.assertEqual(payload["flow"]["buy"], [])
        self.assertEqual(payload["flow"]["sell"], [])
        self.assertEqual([item["key"] for item in payload["flow"]["investors"]], ["program", "foreign", "institution", "individual"])
        self.assertEqual(payload["preferred"]["summary"]["total"], 29)
        self.assertEqual(payload["preferred"]["summary"]["kosdaq"], 3)
        self.assertTrue(payload["preferred"]["rows"])
        self.assertTrue(any(row["preferred_code"] == "003555" for row in payload["preferred"]["rows"]))
        self.assertTrue(any(row["preferred_code"] == "03481K" for row in payload["preferred"]["rows"]))
        self.assertTrue(any(row["code"] == "005930" for row in payload["discovery"]["candidates"]))
        self.assertTrue(payload["discovery"]["candidates"][0]["conditions"])
        self.assertTrue(payload["discovery"]["candidates"][0]["chart"]["candles"])
        self.assertEqual(payload["chart_conditions"]["selected"], ["중기 추세", "추세강도 PASS"])
        self.assertTrue(payload["forecast"]["cards"])
        self.assertEqual(payload["settings"]["order"], "읽기 전용")
        self.assertEqual(payload["source"], "fallback_seed")
        self.assertEqual(payload["live_status"], "fallback")

    def test_theme_sector_amounts_match_visible_stock_amount_sums(self):
        payload = build_huke_terminal_payload()
        theme_map = payload["theme_map"]

        for sector in theme_map["sectors"]:
            theme_name = sector["name"]
            rows = theme_map["theme_stocks"].get(theme_name) or []
            if not rows:
                continue
            expected_amount = round(sum(float(row.get("amount") or 0) for row in rows), 1)
            self.assertAlmostEqual(sector["amount"], expected_amount, places=1, msg=theme_name)

    def test_theme_stock_map_assigns_each_code_to_one_base_theme(self):
        payload = build_huke_terminal_payload()
        theme_map = payload["theme_map"]
        base_themes = {sector["name"] for sector in theme_map["sectors"]}
        memberships = {}

        for theme_name in base_themes:
            for row in theme_map["theme_stocks"].get(theme_name) or []:
                code = row.get("code")
                if code:
                    memberships.setdefault(code, set()).add(theme_name)

        duplicate_memberships = {code: themes for code, themes in memberships.items() if len(themes) > 1}
        self.assertEqual(duplicate_memberships, {})
        # 삼성전기(009150)는 MLCC/전선 쪽이라 base 테마는 전력기기다(반도체 대표/주요에 끼지 않는다).
        self.assertIn("전력기기", memberships["009150"])
        self.assertNotIn("반도체", memberships["009150"])
        self.assertTrue(any(row.get("code") == "009150" for row in theme_map["theme_stocks"].get("전력기기/전선") or []))

    def test_theme_membership_excludes_misclassified_stocks(self):
        # 전력기기 외 테마의 catch-all 오분류 정리(방산↔2차전지/VC, AI↔의료/방송, 금융↔지주 등).
        payload = build_huke_terminal_payload()
        ts = payload["theme_map"]["theme_stocks"]

        def codes(theme):
            return {row.get("code") for row in ts.get(theme) or []}

        self.assertNotIn("361610", codes("방산"))  # SK아이이테크놀로지 → 2차전지로 재배치
        self.assertIn("361610", codes("2차전지"))   # 분리막이라 2차전지가 맞다
        # 027360 아주IB투자는 "우주" 관련주(이노스페이스)라 방산에 유지 — 제외하지 않는다.
        self.assertIn("027360", codes("방산"))
        self.assertNotIn("099190", codes("AI"))    # 아이센스(의료기기)
        self.assertNotIn("066790", codes("AI"))    # 씨씨에스(케이블TV)
        self.assertNotIn("126340", codes("원전"))  # 비나텍(슈퍼커패시터)
        self.assertNotIn("064960", codes("조선"))  # SNT모티브 → 방산으로 재배치
        self.assertIn("064960", codes("방산"))      # 기관총 등 방산 매출 큼
        self.assertNotIn("126560", codes("자동차"))  # 현대퓨처넷(광고/네트워크)
        # 순수 지주/상사는 본거지 "기타"에만 나타난다(금융 등 다른 테마엔 없음).
        holdings = {"028260", "003550", "267250", "001040", "000150", "402340", "004990", "034730", "078930"}
        for theme, rows in ts.items():
            if theme == "기타":
                continue
            self.assertEqual({r.get("code") for r in rows} & holdings, set(), f"지주가 {theme}에 있음")
        self.assertTrue(holdings <= codes("기타"))  # 7개 모두 기타에 존재
        # 클린룸/케이블TV 등 시드 오분류도 정리됐다.
        self.assertNotIn("053080", codes("로봇"))   # 케이엔솔(클린룸) → 로봇 아님
        self.assertNotIn("053080", codes("원전"))   # 케이엔솔 → 원전 아님
        self.assertNotIn("002790", codes("건설"))   # 아모레G(화장품) → 건설 아님

    def test_terminal_live_row_keeps_kiwoom_investor_fields_exact(self):
        row = web_ui._terminal_live_row_from_candidate(
            {
                "code": "005930",
                "name": "삼성전자",
                "score": 4,
                "metrics": {
                    "current_price": 70000,
                    "change_pct": 1.2,
                    "trading_value": 8580000000,
                    "foreign_net_buy_quantity": 1000,
                    "foreign_net_buy_amount": 70,
                    "institution_net_buy_quantity": -2000,
                    "institution_net_buy_amount": -140,
                    "program_net_buy_quantity": 3000,
                    "program_net_buy_amount": 210,
                },
            },
            1,
            {},
        )

        self.assertIsNotNone(row)
        assert row is not None
        self.assertEqual(row["foreign"], 1_000_000)
        self.assertEqual(row["foreign_amount"], 70)
        self.assertEqual(row["institution"], -2_000_000)
        self.assertEqual(row["institution_amount"], -140)
        self.assertEqual(row["program"], 3_000_000)
        self.assertEqual(row["program_amount"], 210)
        self.assertIsNone(row["individual"])
        self.assertEqual(row["flow_amount_unit"], "million_krw")
        self.assertTrue(row["flow_exact"])

    def test_live_flow_payload_uses_exact_supply_values_without_drift(self):
        payload = web_ui._build_huke_flow_payload(
            [
                {
                    "code": "005930",
                    "name": "삼성전자",
                    "theme": "반도체",
                    "price": 70000,
                    "pct": 1.2,
                    "foreign": 1000,
                    "foreign_amount": 70,
                    "institution": -2000,
                    "institution_amount": -140,
                    "program": 3000,
                    "program_amount": 210,
                    "individual": None,
                    "source": "kiwoom_rank_scan",
                    "flow_exact": True,
                    "flow_amount_unit": "million_krw",
                }
            ],
            [],
            {},
            latest="2026-06-06T10:00:00+09:00",
        )

        self.assertEqual(payload["summary"]["period"], "1d")
        row = payload["rows"][0]
        self.assertEqual(row["foreign"], 1000)
        self.assertEqual(row["institution"], -2000)
        self.assertEqual(row["program"], 3000)
        self.assertIsNone(row["individual"])
        self.assertEqual(row["amounts"]["foreign"], 70)
        self.assertEqual(row["amounts"]["institution"], -140)
        self.assertEqual(row["amounts"]["program"], 210)
        self.assertIsNone(row["amounts"]["individual"])
        for period in ("1d", "5d", "20d", "60d", "120d"):
            metric = row["periods"][period]
            self.assertEqual(metric["foreign"], 1000)
            self.assertEqual(metric["institution"], -2000)
            self.assertEqual(metric["program"], 3000)
            self.assertIsNone(metric["individual"])
            self.assertEqual(metric["amounts"]["program"], 210)

    def test_live_terminal_flow_covers_theme_stock_map_and_preserves_exact_rows(self):
        payload = web_ui._build_terminal_payload_from_rows(
            [
                {
                    "code": "005930",
                    "name": "삼성전자",
                    "theme": "반도체",
                    "price": 70000,
                    "pct": 1.2,
                    "foreign": 1000,
                    "foreign_amount": 70,
                    "source": "kiwoom_rank_scan",
                    "flow_exact": True,
                    "flow_amount_unit": "million_krw",
                }
            ],
            source="kiwoom_rank_scan",
            live_status="ready",
            collected_at="2026-06-06T10:00:00+09:00",
        )

        self.assertEqual(payload["source"], "kiwoom_rank_scan")
        self.assertEqual(payload["flow"]["summary"]["period"], "1d")
        flow_by_code = {row["code"]: row for row in payload["flow"]["rows"]}
        theme_codes = {
            str(row.get("code") or "")
            for rows in payload["theme_map"]["theme_stocks"].values()
            for row in rows
            if str(row.get("code") or "").isdigit()
        }
        self.assertIn("005930", flow_by_code)
        self.assertGreater(len(theme_codes), 1)
        self.assertEqual({"005930"}, set(flow_by_code))
        self.assertTrue(flow_by_code["005930"]["flow_exact"])
        self.assertEqual(flow_by_code["005930"]["foreign"], 1000)
        self.assertTrue(all(row["flow_exact"] for row in payload["flow"]["rows"]))

    def test_terminal_sell_rows_keep_seller_bucket_separate(self):
        rows = web_ui._terminal_sell_rows_from_rank_scan(
            {
                "sections": {
                    "foreign_institution": {
                        "rows": [
                            {
                                "foreign_net_sell_code": "005930",
                                "foreign_net_sell_name": "삼성전자",
                                "foreign_net_sell_quantity": 100,
                                "foreign_net_sell_amount": 70,
                                "institution_net_sell_code": "000660",
                                "institution_net_sell_name": "SK하이닉스",
                                "institution_net_sell_quantity": 200,
                                "institution_net_sell_amount": 140,
                            }
                        ]
                    }
                }
            },
            {},
        )

        by_code = {row["code"]: row for row in rows}
        self.assertEqual(by_code["005930"]["foreign"], -100_000)
        self.assertEqual(by_code["005930"]["foreign_amount"], -70)
        self.assertIsNone(by_code["005930"]["institution"])
        self.assertEqual(by_code["000660"]["institution"], -200_000)
        self.assertEqual(by_code["000660"]["institution_amount"], -140)
        self.assertIsNone(by_code["000660"]["foreign"])

    def test_terminal_sell_rows_merge_seller_buckets_for_same_code(self):
        rows = web_ui._terminal_sell_rows_from_rank_scan(
            {
                "sections": {
                    "foreign_institution": {
                        "rows": [
                            {
                                "foreign_net_sell_code": "005930",
                                "foreign_net_sell_name": "삼성전자",
                                "foreign_net_sell_quantity": 100,
                                "foreign_net_sell_amount": 70,
                                "institution_net_sell_code": "005930",
                                "institution_net_sell_name": "삼성전자",
                                "institution_net_sell_quantity": 200,
                                "institution_net_sell_amount": 140,
                            }
                        ]
                    }
                }
            },
            {},
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["foreign"], -100_000)
        self.assertEqual(rows[0]["foreign_amount"], -70)
        self.assertEqual(rows[0]["institution"], -200_000)
        self.assertEqual(rows[0]["institution_amount"], -140)

    def test_flow_ui_does_not_backfill_missing_investors(self):
        self.assertIn("const amounts = metric?.amounts || {};", HTML)
        self.assertIn("Object.prototype.hasOwnProperty.call(amounts, investor)", HTML)
        self.assertNotIn('const fallback = investor === "program" ? metric.trend : metric.foreign;', HTML)
        self.assertNotIn("metric?.[investor] ?? fallback", HTML)

    def test_theme_universe_rows_do_not_synthesize_missing_quotes(self):
        rows = web_ui._theme_universe_rows_for("AI/소프트웨어/보안")
        row = next(item for item in rows if item["code"] == "377480")

        self.assertIsNone(row["price"])
        self.assertIsNone(row["pct"])
        self.assertIsNone(row["amount"])
        self.assertEqual(row["quote_status"], "needs_quote")

    def test_theme_quote_enrichment_applies_verified_values(self):
        rows = [{"code": "377480", "name": "마음AI", "price": None, "pct": None, "amount": None, "quote_status": "needs_quote"}]

        enriched = web_ui._enrich_theme_rows_with_quotes(
            rows,
            fetcher=lambda code: {
                "code": code,
                "price": 13710,
                "pct": -2.14,
                "amount": 26.8,
                "quote_status": "verified",
                "quote_source": "test",
            },
            max_workers=1,
        )

        self.assertEqual(enriched[0]["price"], 13710)
        self.assertEqual(enriched[0]["pct"], -2.14)
        self.assertEqual(enriched[0]["amount"], 26.8)
        self.assertEqual(enriched[0]["quote_status"], "verified")

    def test_build_theme_quote_payload_can_force_quote_refresh(self):
        with patch(
            "src.web_ui._enrich_theme_rows_with_quotes",
            return_value=[
                {
                    "code": "005930",
                    "name": "Samsung",
                    "price": 70000,
                    "pct": 1.2,
                    "amount": 100.0,
                    "quote_status": "verified",
                }
            ],
        ) as enrich_mock:
            payload = web_ui.build_theme_quote_payload("AI", force_refresh=True)

        self.assertTrue(payload["force_refresh"])
        self.assertEqual(payload["verified_count"], 1)
        self.assertTrue(enrich_mock.call_args.kwargs["force_refresh"])

    def test_theme_query_text_param_accepts_utf8_cp949_and_raw_korean(self):
        utf8_query = "theme=" + quote_from_bytes("반도체".encode("utf-8"))
        cp949_query = "theme=" + quote_from_bytes("반도체".encode("cp949"))

        self.assertEqual(web_ui._query_text_param(utf8_query, "theme"), "반도체")
        self.assertEqual(web_ui._query_text_param(cp949_query, "theme"), "반도체")
        self.assertEqual(web_ui._query_text_param("theme=반도체", "theme"), "반도체")

    def test_log_message_escapes_raw_request_path_for_cp949_console(self):
        handler = object.__new__(web_ui.TradingAgentUIHandler)
        handler.address_string = lambda: "127.0.0.1"  # type: ignore[method-assign]

        with patch("builtins.print") as print_mock:
            handler.log_message('"%s" %s %s', "GET /api/theme-quotes?theme=\xdd\x1b\r\n HTTP/1.1", "200", "-")

        message = print_mock.call_args.args[0]
        self.assertTrue(message.isascii())
        self.assertIn("\\xdd", message)
        self.assertIn("\\x1b", message)
        self.assertIn("\\r", message)
        self.assertIn("\\n", message)
        self.assertNotIn("\x1b", message)
        self.assertNotIn("\r", message)
        self.assertNotIn("\n", message)

    def test_theme_payloads_reject_unknown_theme_with_available_names(self):
        with self.assertRaises(web_ui.UnknownThemeError) as quote_error:
            web_ui.build_theme_quote_payload("없는테마")
        with self.assertRaises(web_ui.UnknownThemeError) as supply_error:
            web_ui.build_theme_supply_payload("없는테마")

        self.assertEqual(quote_error.exception.theme, "없는테마")
        self.assertIn("반도체", quote_error.exception.available)
        self.assertEqual(supply_error.exception.theme, "없는테마")
        self.assertIn("반도체", supply_error.exception.available)

    def test_market_turnover_payload_reports_unavailable_when_source_missing(self):
        payload = web_ui.build_market_turnover_payload()

        self.assertFalse(payload["available"])
        self.assertEqual(payload["source"], "not_available")
        self.assertEqual(payload["unit"], "won")
        self.assertIn("kospi", payload["markets"])
        self.assertFalse(payload["markets"]["kospi"]["available"])
        self.assertIn("원자료", payload["reason"])

    def test_theme_routes_decode_korean_theme_and_return_json(self):
        handler = object.__new__(web_ui.TradingAgentUIHandler)
        sent = []
        handler._send_json = lambda status, payload: sent.append((status, payload))  # type: ignore[method-assign]

        with patch("src.web_ui.build_theme_quote_payload", return_value={"theme": "반도체", "rows": []}) as quote_mock:
            handler.path = "/api/theme-quotes?theme=" + quote_from_bytes("반도체".encode("cp949"))
            web_ui.TradingAgentUIHandler.do_GET(handler)

        with patch("src.web_ui.build_theme_supply_payload", return_value={"theme": "반도체", "rows": []}) as supply_mock:
            handler.path = "/api/theme-supply?theme=반도체"
            web_ui.TradingAgentUIHandler.do_GET(handler)

        self.assertEqual(sent[0], (HTTPStatus.OK, {"theme": "반도체", "rows": []}))
        self.assertEqual(sent[1], (HTTPStatus.OK, {"theme": "반도체", "rows": []}))
        self.assertEqual(quote_mock.call_args.args[0], "반도체")
        self.assertEqual(supply_mock.call_args.args[0], "반도체")

    def test_theme_routes_return_unknown_theme_json_contract(self):
        handler = object.__new__(web_ui.TradingAgentUIHandler)
        sent = []
        handler._send_json = lambda status, payload: sent.append((status, payload))  # type: ignore[method-assign]

        handler.path = "/api/theme-quotes?theme=없는테마"
        web_ui.TradingAgentUIHandler.do_GET(handler)
        handler.path = "/api/theme-supply?theme=없는테마"
        web_ui.TradingAgentUIHandler.do_GET(handler)

        self.assertEqual(sent[0][0], HTTPStatus.BAD_REQUEST)
        self.assertEqual(sent[0][1]["error"], "unknown theme")
        self.assertEqual(sent[0][1]["theme"], "없는테마")
        self.assertIn("반도체", sent[0][1]["available"])
        self.assertEqual(sent[1][0], HTTPStatus.BAD_REQUEST)
        self.assertEqual(sent[1][1]["error"], "unknown theme")

    def test_theme_quote_batch_route_decodes_korean_theme_and_unknown_contract(self):
        handler = object.__new__(web_ui.TradingAgentUIHandler)
        sent = []
        handler._send_json = lambda status, payload: sent.append((status, payload))  # type: ignore[method-assign]

        with patch("src.web_ui.build_theme_quote_batch_payload", return_value={"themes": [{"theme": "반도체", "rows": []}]}) as batch_mock:
            handler.path = "/api/theme-quotes/batch?themes=" + quote_from_bytes("반도체".encode("cp949"))
            web_ui.TradingAgentUIHandler.do_GET(handler)

        handler.path = "/api/theme-quotes/batch?themes=없는테마"
        web_ui.TradingAgentUIHandler.do_GET(handler)

        self.assertEqual(sent[0], (HTTPStatus.OK, {"themes": [{"theme": "반도체", "rows": []}]}))
        self.assertEqual(batch_mock.call_args.args[0], ["반도체"])
        self.assertEqual(sent[1][0], HTTPStatus.BAD_REQUEST)
        self.assertEqual(sent[1][1]["error"], "unknown theme")
        self.assertEqual(sent[1][1]["theme"], "없는테마")

    def test_market_turnover_route_returns_json_contract(self):
        handler = object.__new__(web_ui.TradingAgentUIHandler)
        sent = []
        handler._send_json = lambda status, payload: sent.append((status, payload))  # type: ignore[method-assign]

        with patch("src.web_ui.build_market_turnover_payload", return_value={"available": False, "source": "not_available"}):
            handler.path = "/api/market-turnover"
            web_ui.TradingAgentUIHandler.do_GET(handler)

        self.assertEqual(sent, [(HTTPStatus.OK, {"available": False, "source": "not_available"})])

    def test_trading_journal_get_route_returns_month_payload(self):
        handler = object.__new__(web_ui.TradingAgentUIHandler)
        handler.path = "/api/trading-journal?month=2026-07"
        sent = []
        handler._send_json = lambda status, payload: sent.append((status, payload))  # type: ignore[method-assign]
        payload = {"month": "2026-07", "date": "", "entries": [], "days": {}, "summary": {}}

        with patch.object(web_ui._JOURNAL_STORE, "query", return_value=payload) as query_mock:
            web_ui.TradingAgentUIHandler.do_GET(handler)

        self.assertEqual(sent, [(HTTPStatus.OK, payload)])
        query_mock.assert_called_once_with(month="2026-07", date="")

    def test_trading_journal_create_update_delete_routes(self):
        handler = object.__new__(web_ui.TradingAgentUIHandler)
        sent = []
        handler._send_json = lambda status, payload: sent.append((status, payload))  # type: ignore[method-assign]
        request_payload = {"date": "2026-07-16", "symbol": "005930"}
        body = json.dumps(request_payload).encode("utf-8")
        created = {"id": "entry-1", **request_payload}
        updated = {**created, "date": "2026-07-17"}

        handler.path = "/api/trading-journal"
        handler.headers = {"Content-Length": str(len(body))}
        handler.rfile = BytesIO(body)
        with patch.object(web_ui._JOURNAL_STORE, "create", return_value=created) as create_mock:
            web_ui.TradingAgentUIHandler.do_POST(handler)

        handler.path = "/api/trading-journal/entry-1"
        handler.headers = {"Content-Length": str(len(body))}
        handler.rfile = BytesIO(body)
        with patch.object(web_ui._JOURNAL_STORE, "update", return_value=updated) as update_mock:
            web_ui.TradingAgentUIHandler.do_PUT(handler)

        with patch.object(web_ui._JOURNAL_STORE, "delete", return_value=updated) as delete_mock:
            web_ui.TradingAgentUIHandler.do_DELETE(handler)

        self.assertEqual(sent[0], (HTTPStatus.CREATED, created))
        self.assertEqual(sent[1], (HTTPStatus.OK, updated))
        self.assertEqual(sent[2], (HTTPStatus.OK, {"deleted": True, "entry": updated}))
        create_mock.assert_called_once_with(request_payload)
        update_mock.assert_called_once_with("entry-1", request_payload)
        delete_mock.assert_called_once_with("entry-1")

    def test_trading_journal_validation_error_uses_field_contract(self):
        handler = object.__new__(web_ui.TradingAgentUIHandler)
        handler.path = "/api/trading-journal"
        body = json.dumps({"date": "bad"}).encode("utf-8")
        handler.headers = {"Content-Length": str(len(body))}
        handler.rfile = BytesIO(body)
        sent = []
        handler._send_json = lambda status, payload: sent.append((status, payload))  # type: ignore[method-assign]
        error = web_ui.JournalValidationError({"date": "유효한 날짜가 필요합니다."})

        with patch.object(web_ui._JOURNAL_STORE, "create", side_effect=error):
            web_ui.TradingAgentUIHandler.do_POST(handler)

        self.assertEqual(sent[0][0], HTTPStatus.BAD_REQUEST)
        self.assertEqual(sent[0][1]["error"], "invalid journal entry")
        self.assertEqual(sent[0][1]["fields"], {"date": "유효한 날짜가 필요합니다."})

    def test_trading_journal_assets_are_wired_into_page(self):
        self.assertIn('/assets/trading-journal.css', HTML)
        self.assertIn('/assets/trading-journal.js', HTML)

    def test_market_symbol_route_redacts_external_exception_details(self):
        handler = object.__new__(web_ui.TradingAgentUIHandler)
        handler.path = "/api/market-symbol/resolve?q=삼성전자"
        handler.address_string = lambda: "127.0.0.1"  # type: ignore[method-assign]
        sent = []
        handler._send_json = lambda status, payload: sent.append((status, payload))  # type: ignore[method-assign]

        with patch(
            "src.web_ui.resolve_market_symbol_via_llm",
            side_effect=RuntimeError("secret=abc123 session=019x C:/Users/PSB/.env"),
        ):
            web_ui.TradingAgentUIHandler.do_GET(handler)

        self.assertEqual(sent[0][0], HTTPStatus.INTERNAL_SERVER_ERROR)
        payload_text = json.dumps(sent[0][1], ensure_ascii=False)
        self.assertIn("시장 심볼 해석", payload_text)
        self.assertNotIn("secret", payload_text)
        self.assertNotIn("019x", payload_text)
        self.assertNotIn("C:/Users", payload_text)

    def test_build_theme_quote_batch_payload_deduplicates_codes(self):
        def fake_quote(code, *, force_refresh=False):
            return {
                "code": code,
                "name": f"stock-{code}",
                "price": 1000,
                "pct": 1.5,
                "amount": 10.0,
                "volume": 100,
                "quote_status": "verified",
                "quote_source": "test",
            }

        with patch("src.web_ui._fetch_naver_stock_quote", side_effect=fake_quote) as quote_mock:
            payload = web_ui.build_theme_quote_batch_payload(["AI", "AI"], force_refresh=True)

        called_codes = [call.args[0] for call in quote_mock.call_args_list]
        self.assertTrue(payload["force_refresh"])
        self.assertEqual([item["theme"] for item in payload["themes"]], ["AI"])
        self.assertTrue(payload["themes"][0]["rows"])
        self.assertEqual(len(called_codes), len(set(called_codes)))
        self.assertTrue(all(call.kwargs["force_refresh"] for call in quote_mock.call_args_list))

    def test_build_industry_flow_payload_maps_kiwoom_sector_investor_columns(self):
        from src.kr.kiwoom.client import KiwoomConfig, KiwoomTRResult

        class FakeIndustryFlowClient:
            config = KiwoomConfig(env="prod", appkey="x", secretkey="y")

            def __init__(self):
                self.calls = []

            def post_tr(self, api_id, endpoint, body, cont_yn="N", next_key=""):
                self.calls.append((api_id, endpoint, dict(body)))
                market_name = "종합(KOSDAQ)" if body["mrkt_tp"] == "1" else "종합(KOSPI)"
                code = "101_AL" if body["mrkt_tp"] == "1" else "001_AL"
                base = 10 if body["mrkt_tp"] == "1" else 100
                return KiwoomTRResult(
                    data={
                        "inds_netprps": [
                            {
                                "inds_cd": code,
                                "inds_nm": market_name,
                                "cur_prc": "1000",
                                "flu_rt": "+1.2",
                                "ind_netprps": f"+{base}",
                                "frgnr_netprps": f"-{base + 1}",
                                "orgn_netprps": f"+{base + 2}",
                                "sc_netprps": f"+{base + 3}",
                                "insrnc_netprps": f"-{base + 4}",
                                "invtrt_netprps": f"+{base + 5}",
                                "jnsinkm_netprps": f"+{base + 6}",
                                "bank_netprps": f"-{base + 7}",
                                "endw_netprps": f"+{base + 8}",
                                "samo_fund_netprps": f"+{base + 9}",
                                "natn_netprps": "0",
                                "etc_corp_netprps": f"-{base + 10}",
                            }
                        ],
                        "return_code": 0,
                        "return_msg": "정상",
                    }
                )

        client = FakeIndustryFlowClient()
        payload = build_industry_flow_payload(
            market="all",
            unit="amount",
            exchange="unified",
            period="custom",
            start_date="20260604",
            end_date="20260604",
            client=client,
        )

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["market_label"], "전체")
        self.assertEqual(payload["unit_label"], "금액(억원)")
        self.assertEqual(payload["business_days"], 1)
        self.assertEqual([call[2]["mrkt_tp"] for call in client.calls], ["0", "1"])
        self.assertTrue(all(call[2]["amt_qty_tp"] == "0" for call in client.calls))
        self.assertTrue(all(call[2]["stex_tp"] == "3" for call in client.calls))
        labels = [column["label"] for column in payload["columns"]]
        self.assertEqual(
            labels,
            ["개인", "외국인", "기관계", "금융투자", "보험", "투신", "기타금융", "은행", "연기금등", "사모펀드", "국가", "기타법인"],
        )
        self.assertEqual(len(payload["rows"]), 2)
        self.assertEqual(payload["summary"]["totals"]["individual"], 110)
        self.assertEqual(payload["rows"][0]["values"]["finance_investment"], 103)

    def test_parse_naver_stock_amount_to_eok(self):
        self.assertEqual(web_ui._parse_naver_eok_value("6,628,214백만"), 66282.1)
        self.assertEqual(web_ui._parse_naver_eok_value("44조 31억"), 440031.0)

    def test_build_preferred_share_payload_calculates_gap_and_quality(self):
        payload = build_preferred_share_payload(
            [
                {
                    "common_code": "111111",
                    "common_name": "보통",
                    "preferred_code": "111115",
                    "preferred_name": "보통우",
                    "market": "KOSPI",
                    "common_price": 100000,
                    "preferred_price": 60000,
                    "average_gap_pct": 25,
                    "trading_value": 12.3,
                    "same_days": 100,
                    "quality": "good",
                    "grade": "A",
                },
                {
                    "common_code": "222222",
                    "common_name": "부족",
                    "preferred_code": "222225",
                    "preferred_name": "부족우",
                    "market": "KOSDAQ",
                    "common_price": 10000,
                    "preferred_price": 9000,
                    "average_gap_pct": 20,
                    "trading_value": 0.1,
                    "same_days": 3,
                    "quality": "missing",
                    "grade": "D",
                    "notes": ["데이터 부족"],
                },
            ],
            collected_at="t",
        )

        self.assertEqual(payload["summary"]["total"], 2)
        self.assertEqual(payload["summary"]["calculable"], 2)
        self.assertEqual(payload["summary"]["expanded"], 1)
        self.assertEqual(payload["summary"]["missing"], 1)
        self.assertEqual(payload["rows"][0]["preferred_code"], "111115")
        self.assertEqual(payload["rows"][0]["current_gap_pct"], 40.0)
        self.assertEqual(payload["rows"][0]["gap_delta_pct"], 15.0)
        self.assertEqual(payload["rows"][0]["status"], "평균보다 할인 확대")
        self.assertEqual(payload["rows"][1]["status_tone"], "missing")

    def test_build_preferred_share_payload_enriches_live_quotes(self):
        def fetcher(code: str) -> dict[str, object] | None:
            quotes: dict[str, dict[str, object]] = {
                "034810": {"code": "034810", "price": 6500, "quote_date": "2026-06-04"},
                "03481K": {"code": "03481K", "price": 6060, "amount": 0.06, "quote_date": "2026-06-04"},
            }
            return quotes.get(code)

        payload = build_preferred_share_payload(
            [
                {
                    "common_code": "034810",
                    "common_name": "해성산업",
                    "preferred_code": "03481K",
                    "preferred_name": "해성산업1우",
                    "market": "KOSDAQ",
                    "common_price": 1,
                    "preferred_price": 1,
                    "average_gap_pct": 0,
                    "trading_value": 0,
                    "same_days": 30,
                    "quality": "watch",
                    "grade": "C",
                }
            ],
            collected_at="t",
            fetcher=fetcher,
        )

        row = payload["rows"][0]
        self.assertEqual(row["common_price"], 6500)
        self.assertEqual(row["preferred_price"], 6060)
        self.assertEqual(row["trading_value"], 0.06)
        self.assertEqual(row["current_gap_pct"], 6.77)
        self.assertEqual(row["quote_status"], "verified")
        self.assertEqual(row["quote_date"], "2026-06-04")

    def test_fetch_naver_stock_quote_accepts_alphanumeric_preferred_codes(self):
        with web_ui._NAVER_STOCK_QUOTE_LOCK:
            web_ui._NAVER_STOCK_QUOTE_CACHE.clear()

        with patch("src.web_ui._fetch_naver_stock_quote_uncached", return_value={"code": "03481K", "price": 6060}) as fetch:
            quote = web_ui._fetch_naver_stock_quote("03481k", force_refresh=True)

        self.assertEqual(quote, {"code": "03481K", "price": 6060})
        fetch.assert_called_once_with("03481K")

    def test_fetch_naver_stock_quote_uncached_preserves_sub_eok_amount(self):
        def fake_json(url: str) -> dict[str, object]:
            if url.endswith("/basic"):
                return {"closePrice": "6,060", "fluctuationsRatio": "1.68", "localTradedAt": "2026-06-04T16:10:20+09:00"}
            return {
                "stockName": "해성산업1우",
                "totalInfos": [
                    {"code": "accumulatedTradingValue", "value": "6백만"},
                    {"code": "accumulatedTradingVolume", "value": "961"},
                ],
            }

        with patch("src.web_ui._naver_stock_api_json", side_effect=fake_json):
            quote = web_ui._fetch_naver_stock_quote_uncached("03481K")

        assert quote is not None
        self.assertEqual(quote["amount"], 0.06)
        self.assertEqual(quote["volume"], 961)

    def test_fetch_naver_stock_quote_uncached_extracts_market_cap(self):
        def fake_json(url: str) -> dict[str, object]:
            if url.endswith("/basic"):
                return {"closePrice": "362,500", "fluctuationsRatio": "1.20", "localTradedAt": "2026-06-19T16:10:20+09:00"}
            return {
                "stockName": "삼성전자",
                "totalInfos": [
                    {"code": "accumulatedTradingValue", "value": "27,637,075백만"},
                    {"code": "accumulatedTradingVolume", "value": "76,480,025"},
                    {"code": "marketValue", "value": "2,069조 5,826억"},
                ],
            }

        with patch("src.web_ui._naver_stock_api_json", side_effect=fake_json):
            quote = web_ui._fetch_naver_stock_quote_uncached("005930")

        assert quote is not None
        self.assertEqual(quote["marketCap"], 20695826.0)

    def test_fetch_naver_stock_quote_uncached_market_cap_none_when_missing(self):
        def fake_json(url: str) -> dict[str, object]:
            if url.endswith("/basic"):
                return {"closePrice": "6,060", "fluctuationsRatio": "1.68", "localTradedAt": "2026-06-04T16:10:20+09:00"}
            return {
                "stockName": "해성산업1우",
                "totalInfos": [
                    {"code": "accumulatedTradingValue", "value": "6백만"},
                ],
            }

        with patch("src.web_ui._naver_stock_api_json", side_effect=fake_json):
            quote = web_ui._fetch_naver_stock_quote_uncached("03481K")

        assert quote is not None
        self.assertIsNone(quote["marketCap"])

    def test_theme_quote_enrichment_propagates_market_cap(self):
        rows = [{"code": "005930", "name": "삼성전자", "quote_status": "needs_quote"}]

        enriched = web_ui._enrich_theme_rows_with_quotes(
            rows,
            fetcher=lambda code: {
                "code": code,
                "price": 70000,
                "pct": 1.2,
                "amount": 100.0,
                "marketCap": 20695826.0,
                "quote_status": "verified",
                "quote_source": "test",
            },
            max_workers=1,
        )

        self.assertEqual(enriched[0]["marketCap"], 20695826.0)

    def test_theme_detail_map_filters_junk_by_market_cap(self):
        # 시총 1,000억 미만은 세부맵에서 숨기고, 시총 미확인 시 거래대금으로 보조 판단한다.
        self.assertIn("const MIN_THEME_MARKETCAP_EOK = 1000;", HTML)
        self.assertIn("const cap = Number(row.marketCap);", HTML)
        self.assertIn("if (Number.isFinite(cap) && cap > 0) return cap >= MIN_THEME_MARKETCAP_EOK;", HTML)
        self.assertIn("const MIN_THEME_AMOUNT_EOK = 10;", HTML)
        # 배치 갱신에도 시총이 실려야 시총 필터가 실시간으로 동작한다.
        self.assertIn('"marketCap", "quote_status"', HTML)

    def test_theme_box_gates_numbers_until_quotes_loaded(self):
        # 시세가 충분히 안 들어온 박스는 가짜/과소 숫자 대신 "조회중"을 보여준다.
        self.assertIn("function themeQuoteCoverage", HTML)
        self.assertIn("const THEME_QUOTE_READY_RATIO = 0.8;", HTML)
        self.assertIn("if (row.quotePending) {", HTML)
        self.assertIn("시세 조회중", HTML)
        self.assertIn("is-quote-pending", HTML)

    def test_theme_box_breadth_uses_verified_quotes_only(self):
        # 박스 상승/하락·등락률은 seed가 아니라 실제 조회된 시세(verified)만으로 계산한다.
        self.assertIn("function isThemeRowQuoted", HTML)
        self.assertIn('String(row && row.quote_status) === "verified"', HTML)
        self.assertIn('const quoteRows = stockRows.filter(row => isThemeRowQuoted(row) && hasThemeNumber(row, "pct"));', HTML)
        self.assertIn("const live = quotable.filter(isThemeRowQuoted);", HTML)
        self.assertIn("const target = Math.min(quoteTotal, 48);", HTML)

    def test_theme_tab_prefetches_all_quotes_on_entry(self):
        # 탭 진입 시 전 테마 시세를 청크로 당겨 박스를 순차적으로 채운다.
        self.assertIn("function prefetchDisplayedThemeQuotes", HTML)
        self.assertIn("prefetchDisplayedThemeQuotes();", HTML)
        # 기존 실시간 타이머 시퀀스는 유지된다.
        self.assertIn("ensureThemeRealtimeTimer();\n        refreshThemeRealtime({forceFresh: true});", HTML)
        # 렌더 시 pending 박스가 남으면 prefetch를 재시도해 자가복구한다.
        self.assertIn("function ensureThemePrefetch", HTML)
        self.assertIn("ensureThemePrefetch(sectors);", HTML)
        self.assertIn("function themeKeyNeedsQuotes", HTML)

    def test_theme_controls_are_dropdowns(self):
        # 테마맵 설정(화면방식/테마분류/배치기준/박스크기/색기준)을 드래그 버튼 나열 → 드롭다운으로 전환.
        self.assertIn('id="themeControlPanel"', HTML)
        self.assertIn('class="flow-dropdown" data-flow-dropdown="theme-view"', HTML)
        self.assertIn('class="flow-dropdown" data-flow-dropdown="theme-sort"', HTML)
        self.assertIn('class="flow-dropdown" data-flow-dropdown="theme-color"', HTML)
        # 옵션 버튼은 드롭다운 메뉴 안에 그대로 유지(기존 핸들러 재사용).
        self.assertIn('data-theme-view="map"', HTML)
        self.assertIn('data-theme-color="pct"', HTML)
        # 드래그 재배치는 제거됨 — 그룹에 draggable 없음, 드래그 셋업 호출 안 함.
        self.assertNotIn('class="theme-control-group" draggable="true"', HTML)
        self.assertNotIn("setupThemeControlDrag();", HTML)
        # 테마 드롭다운 트리거 라벨을 수급 드롭다운과 같은 헬퍼로 동기화.
        self.assertIn("updateFlowDropdownLabels();  // 테마 드롭다운", HTML)

    def test_flow_controls_are_dropdowns(self):
        # 수급 탭 필터를 버튼 나열 대신 드롭다운(박스 하나 → 클릭 시 선택)으로 변경한다.
        self.assertIn('class="flow-dropdown" data-flow-dropdown="investor"', HTML)
        self.assertIn('class="flow-dropdown" data-flow-dropdown="sort"', HTML)
        self.assertIn('class="huke-filter flow-dropdown-trigger"', HTML)
        self.assertIn('class="flow-dropdown-menu" role="listbox"', HTML)
        self.assertIn("function setupFlowDropdowns", HTML)
        self.assertIn("function updateFlowDropdownLabels", HTML)
        self.assertIn("setupFlowDropdowns();", HTML)
        # 기존 옵션 버튼/핸들러는 메뉴 안에 그대로 유지된다.
        self.assertIn('data-flow-investor="foreign"', HTML)
        self.assertIn('data-flow-sort="ratio"', HTML)
        # "흐름"(최근 흐름)은 금액과 중복되는 의미없는 지표라 컬럼·정렬옵션을 제거했다.
        self.assertNotIn('data-flow-sort="trend"', HTML)
        self.assertNotIn("flowTrendHead", HTML)
        self.assertNotIn("function flowMetricTrend", HTML)

    def test_theme_list_rows_are_expandable(self):
        # 테마 표(리스트)의 각 행을 펼치고 닫아 종목을 인라인으로 본다.
        self.assertIn("function themeListStockDetailHtml", HTML)
        self.assertIn('class="theme-list-caret"', HTML)
        self.assertIn("hukeState.themeListExpanded", HTML)
        self.assertIn('class="theme-list-detail"', HTML)
        self.assertIn('event.target.closest(".theme-list-row[data-theme-name]")', HTML)

    def test_flow_controls_are_simplified(self):
        # 수급 필터 바는 정돈을 위해 드래그 재배치(⠿ 핸들/makePanelSortable)를 걷어냈다.
        self.assertIn('id="flowControlPanel"', HTML)
        self.assertIn('class="flow-control-row" data-flow-control-key="investor"', HTML)
        self.assertNotIn('class="flow-control-row" draggable="true"', HTML)
        self.assertNotIn("flow-control-handle", HTML)
        self.assertNotIn("function makePanelSortable", HTML)
        self.assertNotIn("krStockAgent.flowControlOrder", HTML)

    def test_flow_value_sort_label_follows_basis(self):
        # 정렬기준의 값 정렬 옵션 라벨은 표시기준(금액/수량)을 따라 금액순/수량순으로 바뀐다.
        self.assertIn('data-flow-sort="quantity"', HTML)
        self.assertIn('activeFlowBasis() === "amount" ? "금액순" : "수량순"', HTML)
        # 칩에는 값 정렬 시 중복 표기를 하지 않고, 다른 축일 때만 "· OO순"을 붙인다.
        self.assertIn(' · 연속일순', HTML)

    def test_flow_combo_dual_supply_filters(self):
        # 동시 수급: 외국인+기관 / 외국인+기관+프로그램 양매수·양매도 필터.
        self.assertIn('data-flow-investor="combo_fi"', HTML)
        self.assertIn('data-flow-investor="combo_fip"', HTML)
        self.assertIn('combo_fi: ["foreign", "institution"]', HTML)
        self.assertIn('combo_fip: ["foreign", "institution", "program"]', HTML)
        self.assertIn("function flowComboMembers", HTML)
        # 멤버 전원이 같은 방향이어야 통과(양매수=전원>0, 양매도=전원<0).
        self.assertIn('side === "buy" && !vals.every(v => v > 0)', HTML)
        self.assertIn('side === "sell" && !vals.every(v => v < 0)', HTML)
        # 프로그램 포함 동시수급이면 ka90013(program)까지 로드.
        self.assertIn('flowComboMembers(c.key) || []).includes("program")', HTML)

    def test_flow_theme_dropdown_drills_into_members(self):
        # 컨트롤 바 "테마" 드롭다운 → 선택 테마의 세부 종목 수급을 표에 보여준다(백엔드 무변경).
        self.assertIn('data-flow-dropdown="theme"', HTML)      # 컨트롤 바 테마 드롭다운
        self.assertIn("function populateFlowThemeMenu", HTML)  # 옵션 = 전체 + base 테마(sectors)
        self.assertIn("data-flow-theme", HTML)
        self.assertIn('flow: {period: "20d"', HTML)
        self.assertIn('theme: "", detailCode: "", detailName: "", chartCode: ""}', HTML)  # theme(빈값=전체) + 상세패널/인라인차트 선택 상태
        # 테마 선택 시 flowRowsRaw가 그 테마 세부 종목으로 행 소스를 교체한다.
        self.assertIn("theme_map?.theme_stocks?.[theme]", HTML)
        self.assertIn("_flowThemeRowsCache", HTML)              # 오버레이 유지용 메모이즈
        # 되돌린 집계/토글 잔재 없음.
        self.assertNotIn("flowThemeAggregates", HTML)
        self.assertNotIn("data-flow-view-toggle", HTML)

    def test_theme_flow_shows_quantity_and_amount(self):
        # 세부 종목맵 수급을 "수량주(금액억)" 형식으로, 큰 수량은 만/억주로 압축 표시.
        self.assertIn("function themeStockFlowQtyAmountText", HTML)
        self.assertIn("function themeFlowQtyCompact", HTML)
        self.assertIn("themeStockFlowQtyAmountText(item)", HTML)
        self.assertIn("만주", HTML)
        self.assertIn("억주", HTML)
        # 수급 글자 크기를 한 단계 작게 조정(셀에 맞춤).
        self.assertIn("font-size:var(--fs-2xs); font-weight:500;", HTML)

    def test_ka10059_period_sums_accumulates_by_days(self):
        # ka10059 일별 시계열을 1D/5D/20D 등으로 누적 합산해 진짜 기간 수급을 만든다.
        qty_rows = [
            {"dt": "20260624", "frgnr_invsr": "100", "orgn": "10", "ind_invsr": "-110", "penfnd_etc": "5"},
            {"dt": "20260623", "frgnr_invsr": "200", "orgn": "20", "ind_invsr": "-220", "penfnd_etc": "7"},
            {"dt": "20260620", "frgnr_invsr": "300", "orgn": "30", "ind_invsr": "-330", "penfnd_etc": "9"},
        ]
        amt_rows = [
            {"dt": "20260624", "frgnr_invsr": "5", "orgn": "1", "ind_invsr": "-6", "acc_trde_prica": "1000"},
            {"dt": "20260623", "frgnr_invsr": "7", "orgn": "2", "ind_invsr": "-9", "acc_trde_prica": "1000"},
        ]
        periods = web_ui._ka10059_period_sums(qty_rows, amt_rows)
        self.assertEqual(periods["1d"]["foreign"], 100)
        self.assertEqual(periods["5d"]["foreign"], 600)
        self.assertEqual(periods["20d"]["institution"], 60)
        self.assertEqual(periods["1d"]["program"], None)
        self.assertEqual(periods["5d"]["amounts"]["foreign"], 12.0)
        self.assertEqual(periods["1d"]["amount_unit"], "million_krw")
        # 연기금(penfnd_etc)도 기간 누적된다.
        self.assertEqual(periods["1d"]["pension"], 5)
        self.assertEqual(periods["5d"]["pension"], 21)
        # 연속일(streak): 부호가 연속으로 같은 최근 일수(매수 +, 매도 -). 기간 무관.
        self.assertEqual(periods["5d"]["streaks"]["foreign"], 3)
        self.assertEqual(periods["5d"]["streaks"]["individual"], -3)
        self.assertEqual(periods["5d"]["streaks"]["pension"], 3)
        self.assertEqual(periods["5d"]["streaks"]["program"], 0)
        self.assertEqual(periods["20d"]["streak"], 3)  # top-level은 외국인 기준
        # 수급비율(ratio) = 기간 순매수금액 / 거래대금 × 100.
        self.assertEqual(periods["1d"]["ratios"]["foreign"], round(100 * 5 / 1000, 2))
        self.assertEqual(periods["5d"]["ratios"]["foreign"], round(100 * 12 / 2000, 2))
        self.assertIsNone(periods["1d"]["ratios"]["program"])

    def test_ka10059_period_sums_single_basis(self):
        # 속도 최적화: 표시기준 한쪽 콜만 받아도 연속일/비율을 계산한다.
        amt_rows = [
            {"dt": "20260624", "frgnr_invsr": "5", "acc_trde_prica": "1000"},
            {"dt": "20260623", "frgnr_invsr": "7", "acc_trde_prica": "1000"},
        ]
        p = web_ui._ka10059_period_sums([], amt_rows)  # 금액만
        self.assertEqual(p["5d"]["amounts"]["foreign"], 12.0)
        self.assertIsNone(p["5d"]["foreign"])  # 수량 콜 생략
        self.assertEqual(p["5d"]["streaks"]["foreign"], 2)  # 금액 부호로 연속일
        self.assertEqual(p["5d"]["ratios"]["foreign"], round(100 * 12 / 2000, 2))
        qty_rows = [
            {"dt": "20260624", "frgnr_invsr": "100", "acc_trde_qty": "1000"},
            {"dt": "20260623", "frgnr_invsr": "200", "acc_trde_qty": "1000"},
        ]
        q = web_ui._ka10059_period_sums(qty_rows, [])  # 수량만
        self.assertEqual(q["5d"]["foreign"], 300)
        self.assertIsNone(q["5d"]["amounts"]["foreign"])
        self.assertEqual(q["5d"]["streaks"]["foreign"], 2)
        self.assertEqual(q["5d"]["ratios"]["foreign"], round(100 * 300 / 2000, 2))  # 거래량 기준 비율

    def test_flow_periods_basis_and_chunked_load_wired(self):
        self.assertIn("&basis=", HTML)  # 표시기준별 단일 콜로 속도 2배
        self.assertIn("const CHUNK = 8", HTML)  # 상위부터 점진 청크 로딩
        self.assertIn("e.basis !== basis", HTML)  # 기준 변경 시 해당 종목 재조회

    def test_signed_run_length_counts_consecutive_same_sign(self):
        self.assertEqual(web_ui._signed_run_length([100.0, 200.0, -10.0]), 2)
        self.assertEqual(web_ui._signed_run_length([-1.0, -2.0, 3.0]), -2)
        self.assertEqual(web_ui._signed_run_length([0.0, 5.0]), 0)  # 첫날 0이면 연속 없음
        self.assertEqual(web_ui._signed_run_length([]), 0)

    def test_merge_program_into_periods_injects_program_metrics(self):
        # ka90013 프로그램 기간값을 ka10059 metric에 주입(수량/금액/비율/연속일).
        periods = web_ui._ka10059_period_sums(
            [{"dt": "20260624", "frgnr_invsr": "100"}],
            [{"dt": "20260624", "frgnr_invsr": "5", "acc_trde_prica": "1000"}],
        )
        program = {"streak": 2, "periods": {"1d": {"qty": 48159, "amt": 22251.0, "ratio": 3.07}, "120d": None}}
        web_ui._merge_program_into_periods(periods, program)
        self.assertEqual(periods["1d"]["program"], 48159)
        self.assertEqual(periods["1d"]["amounts"]["program"], 22251.0)
        self.assertEqual(periods["1d"]["ratios"]["program"], 3.07)
        self.assertEqual(periods["1d"]["streaks"]["program"], 2)
        # 데이터 부족 기간(None)은 프로그램 빈값으로.
        self.assertIsNone(periods["120d"]["program"])
        self.assertEqual(periods["120d"]["streaks"]["program"], 0)

    def test_flow_periods_program_conditional_load_wired(self):
        # 표에 프로그램 컬럼이 있으면 program=1로 ka90013까지 조회(단일=항상, 콤보=프로그램 포함 시).
        self.assertIn('flowSupplyColumns().some(c => c.key === "program"', HTML)
        self.assertIn("&program=1", HTML)
        self.assertIn("needProgram && !e.program", HTML)  # 프로그램 데이터 미보유 종목만 재조회

    def test_flow_period_overlay_reapplies_from_cache(self):
        # 새로고침으로 base 행이 갈려도 캐시된 ka10059 오버레이(연속일/비율/가격)를 매 렌더마다 재적용.
        self.assertIn("flowPeriodCacheByCode", HTML)
        self.assertIn("function applyFlowPeriodOverlay", HTML)
        self.assertIn("applyFlowPeriodOverlay(flowRowsRaw());", HTML)  # renderFlowRows에서 재적용
        self.assertNotIn("flowPeriodLoadedKey", HTML)  # 옛 단일 키 방식 제거

    def test_huke_flow_rows_includes_etf_only_when_toggled(self):
        # 수급 순위는 기본적으로 ETF/ETN 제외. include_products=True면 영숫자코드 상품까지 포함.
        stocks = [
            {"code": "005930", "name": "삼성전자", "source": "kiwoom_rank_scan", "flow_exact": True, "foreign": 100, "product": False, "price": 80000, "pct": 1.0},
            {"code": "069500", "name": "KODEX 200", "source": "kiwoom_rank_scan", "flow_exact": True, "foreign": 200, "product": True, "price": 37000, "pct": 0.5},
            {"code": "0197X0", "name": "SOL SK하이닉스선물단일종목인버스2X", "source": "kiwoom_rank_scan", "flow_exact": True, "foreign": -50, "product": True, "price": 6000, "pct": -2.0},
        ]
        default_codes = {row["code"] for row in web_ui._huke_flow_rows(stocks, [], {})}
        self.assertEqual(default_codes, {"005930"})  # ETF 제외
        incl_codes = {row["code"] for row in web_ui._huke_flow_rows(stocks, [], {}, include_products=True)}
        self.assertEqual(incl_codes, {"005930", "069500", "0197X0"})  # 영숫자코드 ETF 포함

    def test_etf_toggle_ui_and_endpoint_wired(self):
        # 수급 순위 'ETF 포함' 토글 + etf 파라미터 + flow-periods 영숫자 코드 허용.
        self.assertIn("data-flow-products-toggle", HTML)
        self.assertIn("ETF 포함", HTML)
        self.assertIn('params.set("etf", "1")', HTML)
        self.assertIn("includeProducts", HTML)
        self.assertIn("/^[0-9A-Z]{6}$/.test(c)", HTML)  # ETF 영숫자 코드도 기간 데이터 조회

    def test_flow_investor_includes_pension(self):
        # 수급 투자자 선택에 연기금이 노출된다(ka10059 penfnd_etc 기반).
        self.assertIn('data-flow-investor="pension"', HTML)
        self.assertIn('pension: {label: "연기금"', HTML)
        self.assertEqual(web_ui._KA10059_INVESTOR_COLS.get("pension"), "penfnd_etc")
        # 연기금은 기관의 하위라 "기관 세부" 그룹 아래에 들여써서 표시한다.
        self.assertIn('class="flow-dropdown-subhead" aria-hidden="true">기관 세부<', HTML)
        self.assertIn('data-flow-investor="pension">연기금</button>', HTML)
        self.assertIn('flow-suboption', HTML)

    def test_build_flow_periods_payload_handles_empty_codes(self):
        payload = web_ui.build_flow_periods_payload([])
        self.assertEqual(payload["resolved"], 0)
        self.assertEqual(payload["rows"], {})
        self.assertEqual(payload["periods"], ["1d", "5d", "20d", "60d", "120d"])

    def test_flow_period_aggregation_is_wired_to_ui(self):
        # 표시된 수급 종목의 진짜 기간 데이터를 받아 row.periods에 병합한다.
        self.assertIn("/api/flow-periods", HTML)
        self.assertIn("function maybeLoadFlowPeriods", HTML)
        self.assertIn("maybeLoadFlowPeriods();", HTML)
        self.assertIn("function mergeFlowPeriods", HTML)
        # 수급 페이지 stale 가격/등락률을 ka10059 실제값으로 덮어쓴다.
        self.assertIn("row.price = Number(entry.price)", HTML)
        self.assertIn("row.pct = Number(entry.pct)", HTML)

    def test_toss_overlay_computes_price_and_marketcap(self):
        web_ui._TOSS_OVERLAY_CACHE.clear()
        web_ui._TOSS_DISABLED_UNTIL["ts"] = 0.0

        def fake_get(path, token):
            if "/prices" in path:
                return {"result": [{"symbol": "005930", "lastPrice": "339000"}]}
            return {"result": [{"symbol": "005930", "sharesOutstanding": "5969782550"}]}

        with patch("src.web_ui._toss_token", return_value="tok"), patch("src.web_ui._toss_get_json", side_effect=fake_get):
            out = web_ui._fetch_toss_price_marketcap(["005930"])
        self.assertEqual(out["005930"]["price"], 339000)
        self.assertEqual(out["005930"]["marketCap"], round(339000 * 5969782550 / 1e8, 1))
        self.assertEqual(out["005930"]["quote_source"], "toss_open_api")

    def test_toss_overlay_returns_empty_without_token(self):
        web_ui._TOSS_OVERLAY_CACHE.clear()
        web_ui._TOSS_DISABLED_UNTIL["ts"] = 0.0
        with patch("src.web_ui._toss_token", return_value=""):
            self.assertEqual(web_ui._fetch_toss_price_marketcap(["005930"]), {})

    def test_enrich_overlays_toss_price_keeps_naver_pct_amount(self):
        # 폴백: 토스가 현재가/시총만 주고 등락률을 못 주면 등락률/거래대금은 네이버가 채운다.
        rows = [{"code": "005930", "name": "삼성전자", "quote_status": "needs_quote"}]
        naver = {"code": "005930", "price": 338000, "pct": -1.2, "amount": 50.0, "marketCap": 2000000.0, "quote_status": "verified", "quote_source": "naver_mobile_stock"}
        with patch("src.web_ui._fetch_naver_stock_quote", return_value=naver), patch(
            "src.web_ui._fetch_toss_price_marketcap",
            return_value={"005930": {"price": 339000, "marketCap": 2024000.0, "quote_source": "toss_open_api"}},
        ):
            out = web_ui._enrich_theme_rows_with_quotes(rows)
        self.assertEqual(out[0]["price"], 339000)
        self.assertEqual(out[0]["marketCap"], 2024000.0)
        self.assertEqual(out[0]["pct"], -1.2)
        self.assertEqual(out[0]["amount"], 50.0)
        self.assertEqual(out[0]["price_source"], "toss_open_api")

    def test_toss_candle_change_computes_pct_and_amount(self):
        # 일봉 2개로 등락률(종가 대비)·거래대금(대표가×거래량, 억) 근사.
        def fake_get(path, token):
            return {"candles": [
                {"timestamp": "2026-06-25T00:00:00+09:00", "closePrice": "100000", "highPrice": "101000", "lowPrice": "99000", "volume": "1000"},
                {"timestamp": "2026-06-26T00:00:00+09:00", "closePrice": "110000", "highPrice": "112000", "lowPrice": "108000", "volume": "2000"},
            ]}
        with patch("src.web_ui._toss_get_json", side_effect=fake_get):
            out = web_ui._toss_candle_change("005930", "tok")
        self.assertEqual(out["pct"], 10.0)
        self.assertEqual(out["amount"], round((112000 + 108000 + 110000) / 3 * 2000 / 1e8, 1))

    def test_enrich_unifies_on_toss_when_full(self):
        # 토스가 현재가+등락률+거래대금까지 주면 네이버는 호출조차 안 한다(일원화).
        rows = [{"code": "005930", "name": "삼성전자", "quote_status": "needs_quote"}]
        naver_calls: list = []

        def naver(code, force_refresh=False):
            naver_calls.append(code)
            return {"code": code, "price": 1, "pct": 9.9, "amount": 9.9}

        toss = {"005930": {"price": 339000, "marketCap": 2024000.0, "pct": -1.2, "amount": 50.0, "quote_source": "toss_open_api"}}
        with patch("src.web_ui._fetch_naver_stock_quote", side_effect=naver), patch("src.web_ui._fetch_toss_price_marketcap", return_value=toss):
            out = web_ui._enrich_theme_rows_with_quotes(rows)
        self.assertEqual(naver_calls, [])  # 네이버 미호출
        self.assertEqual(out[0]["price"], 339000)
        self.assertEqual(out[0]["pct"], -1.2)
        self.assertEqual(out[0]["amount"], 50.0)
        self.assertEqual(out[0]["quote_source"], "toss_open_api")

    def test_market_index_toolbar_wraps_without_clipping(self):
        # 증시 차트 상단 툴바가 좁아질 때 찌그러지지 않고 줄바꿈된다(클리핑 해제).
        self.assertIn("justify-content:space-between; flex-wrap:wrap; gap:8px 10px; overflow:visible;", HTML)
        self.assertIn(".market-index-controls { display:flex; align-items:center; justify-content:flex-end; flex-wrap:wrap; gap:6px; flex:1 1 auto; min-width:0; overflow:visible;", HTML)

    def test_chart_indicators_menu_and_logic_wired(self):
        # 차트 보조지표(볼린저/RSI/MACD/스토캐스틱) 메뉴 + 계산/드로잉 + 로드/틱 훅 + 기본 OFF.
        for ind in ("chartIndBollinger", "chartIndRsi", "chartIndMacd", "chartIndStoch"):
            self.assertIn(f'id="{ind}" type="checkbox" />', HTML)  # 기본 OFF(현재 차트 동작 보존)
        self.assertIn('id="chartIndMenuButton"', HTML)
        self.assertIn("function recomputeChartIndicators", HTML)
        self.assertIn("function drawOscillatorPane", HTML)
        self.assertIn("function emaSeries", HTML)
        self.assertIn("recomputeAllChartIndicators(chartPayload)", HTML)  # 로드 시 계산
        self.assertIn("recomputeChartIndicators(candles);", HTML)  # 틱 시 재계산
        self.assertIn("oscPanes.forEach(pane => drawOscillatorPane", HTML)  # 서브패널 스택 렌더
        self.assertIn("chartSettings.bollinger", HTML)

    def test_chart_indicators_on_all_charts(self):
        # 증시차트·테마차트·발굴차트에도 동일 지표 메뉴 + 공용 헬퍼 적용.
        self.assertIn('id="marketIndexIndMenuButton"', HTML)  # 증시차트 지표 메뉴
        self.assertIn('id="marketIndexIndBollinger"', HTML)
        self.assertIn('id="themeChartIndMenuButton"', HTML)  # 테마차트 지표 메뉴
        self.assertIn("function themeChartIndRowsHtml", HTML)
        self.assertIn('id="discChartIndMenuButton"', HTML)  # 발굴·진단 차트 지표 메뉴
        self.assertIn('id="discChartMaMenuButton"', HTML)  # 발굴·진단 차트 이평선 메뉴
        self.assertIn('id="caChartIndMenuButton"', HTML)  # 차트분석 차트 지표 메뉴
        self.assertIn('id="caChartMaMenuButton"', HTML)  # 차트분석 차트 이평선 메뉴
        self.assertIn("function wirePreviewChartToolbar", HTML)  # 미리보기 차트 공용 와이어링
        self.assertIn("function readDiscoveryChartSettings", HTML)
        self.assertIn("const discoveryChartSettings", HTML)
        self.assertIn("const chartAnalysisChartSettings", HTML)
        self.assertIn("function oscBlockHeight", HTML)  # 공용 레이아웃 헬퍼
        self.assertIn("function drawBollingerOverlay", HTML)
        self.assertIn("drawBollingerOverlay(ctx, candles, settings", HTML)  # 증시/테마 공용 오버레이
        self.assertIn("applyIndicatorState", HTML)  # 저장/복원 파리티

    def test_discovery_all_presets_filter(self):
        # 발굴·진단 프리셋 5개(돌파/눌림/추세/RS/보유건강도)가 전부 실제로 필터링한다.
        self.assertIn('state.preset === "breakout"', HTML)
        self.assertIn('state.preset === "pullback"', HTML)
        self.assertIn('state.preset === "rs"', HTML)
        self.assertIn('state.preset === "trend"', HTML)     # 이전엔 no-op이었음
        self.assertIn('state.preset === "holding"', HTML)   # 이전엔 no-op이었음

    def test_ui_uses_fluid_type_and_box_scale(self):
        # 글자/박스 크기를 창 비율에 맞춰 유동(clamp)으로 스케일한다.
        self.assertIn("--fs-base: clamp(", HTML)
        self.assertIn("--fs-2xl: clamp(", HTML)
        self.assertIn("font-size: var(--fs-base);", HTML)  # body 기준 폰트
        self.assertIn("--theme-cell-height: clamp(", HTML)
        self.assertIn("grid-auto-rows:var(--theme-cell-height)", HTML)
        self.assertIn("--market-canvas-height: clamp(", HTML)
        # 공통 고정 px 폰트가 유동 변수로 전환됐다.
        self.assertNotIn("font-size:12px", HTML)
        self.assertNotIn("font-size:13px", HTML)
        self.assertNotIn("font-size:17px", HTML)

    def test_market_index_charts_redraw_on_resize(self):
        # 증시 차트(캔버스)가 컨테이너 크기 변경 시 다시 그려져 찌그러짐/잔상을 방지한다.
        self.assertIn("function observeMarketIndexResize", HTML)
        self.assertIn("new ResizeObserver", HTML)
        self.assertIn('document.querySelector("#marketIndexPanel .market-index-grid")', HTML)
        self.assertIn("requestAnimationFrame", HTML)

    def test_theme_control_options_live_in_dropdown_menus(self):
        # 옵션 버튼은 드래그 재배치 대신 드롭다운 메뉴 항목으로 존재한다.
        self.assertIn('class="flow-dropdown" data-flow-dropdown="theme-size"', HTML)
        self.assertIn('data-theme-size="amount20"', HTML)   # 메뉴 옵션 유지
        self.assertIn('data-theme-group="business"', HTML)
        self.assertNotIn("applyThemeControlButtonOrder();", HTML)  # 버튼 드래그 재배치 비활성

    def test_theme_inline_chart_has_no_support_resistance_lines(self):
        # 종목맵 인라인 차트의 저항/지지 가로 점선을 제거한다.
        self.assertNotIn("drawLine(ctx, candles.map(() => resistance)", HTML)
        self.assertNotIn("drawLine(ctx, candles.map(() => support)", HTML)
        self.assertNotIn("if (Number.isFinite(resistance)) priceValues.push(resistance);", HTML)
        self.assertNotIn("ctx.setLineDash([4, 5]);", HTML)

    def test_theme_detail_cells_use_uniform_size(self):
        # 세부 종목맵 셀 크기를 통일해 큰 셀의 빈 공간/격자 어긋남을 없앤다.
        self.assertIn("const span = 2;", HTML)
        self.assertIn("const rowspan = 1;", HTML)
        self.assertNotIn("const rowspan = ratio > 0.58 ? 2 : 1;", HTML)
        # 수급 블록을 하단 정렬해 셀 간 줄을 맞춘다.
        self.assertIn("margin-top:auto; padding-top:8px;", HTML)
        self.assertIn(".theme-stock-cell {\n      grid-column:span var(--span, 2); grid-row:span var(--rowspan, 1); min-height:var(--theme-cell-height);\n      display:flex; flex-direction:column;", HTML)

    def test_build_discovery_payload_builds_candidates_conditions_and_chart(self):
        payload = build_discovery_payload(
            [
                {
                    "code": "005930",
                    "name": "Samsung",
                    "theme": "semiconductor",
                    "price": 73000,
                    "pct": 2.4,
                    "foreign": 420000,
                    "trend": 120000,
                    "streak": 2,
                    "score": 88,
                },
                {
                    "code": "000660",
                    "name": "Hynix",
                    "theme": "semiconductor",
                    "price": 190000,
                    "pct": -1.2,
                    "foreign": -300000,
                    "trend": -95000,
                    "streak": -4,
                    "score": 64,
                },
            ],
            collected_at="2026-06-03T09:00:00+09:00",
        )

        self.assertEqual(payload["summary"]["analyzed"], 2)
        self.assertGreaterEqual(payload["summary"]["pass"], 1)
        self.assertEqual(payload["candidates"][0]["code"], "005930")
        self.assertEqual(payload["candidates"][0]["signal"], "two_up")
        self.assertTrue(payload["candidates"][0]["conditions"])
        self.assertEqual(len(payload["candidates"][0]["chart"]["candles"]), 126)
        self.assertIn("filters", payload)

    def test_build_chart_condition_payload_reuses_discovery_candidates(self):
        discovery = build_discovery_payload(
            [
                {
                    "code": "005930",
                    "name": "Samsung",
                    "theme": "semiconductor",
                    "price": 73000,
                    "pct": 2.4,
                    "foreign": 420000,
                    "trend": 120000,
                    "streak": 2,
                    "score": 88,
                }
            ],
            collected_at="2026-06-03T09:00:00+09:00",
        )

        payload = build_chart_condition_payload(discovery, collected_at="2026-06-03T09:00:00+09:00")

        self.assertEqual(payload["summary"]["pass"], 1)
        self.assertEqual(payload["candidates"][0]["code"], "005930")
        self.assertEqual(payload["candidates"][0]["bars"], 80)
        self.assertTrue(payload["candidates"][0]["conditions"])
        self.assertTrue(payload["candidates"][0]["chart"]["candles"])
        self.assertIn("scan", payload)
        self.assertEqual(payload["selected"], ["중기 추세", "추세강도 PASS"])

    def test_build_ui_analysis_projects_short_term_rule_table(self):
        evidence = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))

        payload = build_ui_analysis(
            {
                "query": "삼성 어때?",
                "horizon": "intraday",
                "evidence": evidence,
                "analysis_engine": "legacy",
            }
        )

        self.assertEqual(payload["mode"], "krx_agent_analyze")
        self.assertEqual(payload["symbols"], ["005930"])
        self.assertEqual([item["label"] for item in payload["supply_summary"]], ["프로그램", "외국인", "기관", "개인"])
        self.assertEqual(payload["supply_summary"][0]["verdict"], "순매수")
        self.assertEqual(payload["supply_summary"][0]["display"], "+42,000주(+315억)")
        self.assertEqual(payload["supply_summary"][1]["display"], "+82,000주(약 +60억)")
        self.assertEqual(payload["supply_summary"][2]["display"], "+125,000주(약 +92억)")
        self.assertEqual(payload["supply_summary"][3]["display"], "확인 필요(금액 확인 필요)")
        self.assertEqual(payload["stock_header"]["name"], "삼성전자")
        self.assertEqual(payload["stock_header"]["symbol"], "005930")
        self.assertEqual(payload["stock_header"]["price_display"], "73,500원")
        self.assertEqual(payload["stock_header"]["change_display"], "+2.10%")
        self.assertEqual(len(payload["short_term_rule_summary"]), 12)
        self.assertIn("decision", payload)
        self.assertIn("final_rating", payload["decision"])
        first = payload["short_term_rule_summary"][0]
        self.assertIn("verdict", first)
        self.assertIn("group", first)
        self.assertIn("good_reasons", first)
        self.assertIn("bad_or_missing_reasons", first)


    def test_project_ui_response_prefers_llm_result(self):
        raw = {
            "agent": "kr-trading-agents-ext",
            "mode": "krx_agent_analyze",
            "symbols": ["005930"],
            "short_term_rule_summary": [
                {
                    "name": "전고점 돌파",
                    "verdict": "관망",
                    "score": "0.64",
                    "good_reasons": ["거래대금 확인 [market.trading_value]"],
                    "bad_or_missing_reasons": ["돌파 유지 부족 [technical.breakout]"],
                    "entry": "재돌파 확인",
                    "exit": "재이탈",
                }
            ],
            "llm_trading_agents_result": {
                "status": "ok",
                "risk_level": "medium",
                "evidence": json.loads(FIXTURE.read_text(encoding="utf-8-sig")),
                "agent_sections": [{"id": "market_flow", "label": "시장/수급", "agents": [{"agent": "flow_analyst"}]}],
                "debate": {"bull": {"thesis": "상방 논리"}, "bear": {"thesis": "하방 논리"}},
                "research_decision": {"rating": "watch", "thesis": "조건부 관찰"},
                "trader_scenario": {"action": "watch", "entry_plan": "조건 확인"},
                "risk_reviews": [{"role": "neutral", "risk_level": "medium"}],
                "data_quality": {"risk_level": "medium", "warnings": []},
                "related_stocks": [
                    {
                        "symbol": "000660",
                        "name": "SK하이닉스",
                        "relationship": "same_theme",
                        "relation_strength": "high",
                        "summary": "반도체/HBM 테마 공유 후보",
                        "program_net_buy_qty": 8000,
                        "foreign_net_buy_qty": 12345,
                        "institution_net_buy_qty": -5000,
                        "news_items": [{"title": "SK하이닉스 HBM 투자 확대", "source": "연합"}],
                        "why_related": [{"claim": "반도체/HBM 테마 공유", "source_refs": ["raw_sections.related_stock_context.items"]}],
                        "risks": [{"claim": "개별 분석 필요", "source_refs": ["raw_sections.related_stock_context.items"]}],
                        "info_gaps": ["실시간 수급 미확인"],
                    }
                ],
                "related_stock_caveats": ["관련주는 후보 맵입니다."],
                "llm_trace": ["flow_analyst", "portfolio_manager"],
                "llm_failures": [],
                "portfolio_decision": {
                    "final_rating": "관망",
                    "final_action": "watch",
                    "summary": "LLM 판단",
                    "core_evidence": [{"claim": "수급 확인", "source_refs": ["flow.foreign.qty"]}],
                    "core_risks": [{"claim": "돌파 유지 부족", "source_refs": ["technical.breakout"]}],
                    "next_checks": ["SOR 확인"],
                },
            },
        }

        with patch(
            "src.web_ui._fetch_naver_stock_quote",
            return_value={
                "code": "000660",
                "name": "SK하이닉스",
                "price": 236300,
                "pct": 1.29,
                "amount": 292.4,
                "volume": 1200000,
                "quote_status": "verified",
                "quote_source": "test",
            },
        ):
            payload = project_ui_response(raw)

        self.assertEqual(payload["analysis_engine"], "llm")
        self.assertEqual(payload["llm_status"], "ok")
        self.assertEqual(payload["decision"]["evidence"], ["수급 확인 [flow.foreign.qty]"])
        self.assertEqual(payload["decision"]["risk_level"], "medium")
        self.assertEqual(payload["stock_header"]["symbol"], "005930")
        self.assertEqual(payload["agent_sections"][0]["id"], "market_flow")
        self.assertEqual(payload["debate"]["bull"]["thesis"], "상방 논리")
        self.assertEqual(payload["research_decision"]["rating"], "watch")
        self.assertEqual(payload["trader_scenario"]["entry_plan"], "조건 확인")
        self.assertEqual(payload["risk_reviews"][0]["role"], "neutral")
        self.assertEqual(payload["data_quality"]["risk_level"], "medium")
        self.assertEqual(payload["related_stocks"][0]["symbol"], "000660")
        self.assertEqual(payload["related_stocks"][0]["price"], 236300)
        self.assertEqual(payload["related_stocks"][0]["pct"], 1.29)
        self.assertEqual(payload["related_stocks"][0]["amount"], 292.4)
        self.assertEqual(payload["related_stocks"][0]["quote_status"], "verified")
        self.assertEqual(payload["related_stocks"][0]["supply_summary"][0]["label"], "프로그램")
        self.assertIn("+8,000주", payload["related_stocks"][0]["supply_summary"][0]["display"])
        self.assertEqual(payload["related_stocks"][0]["news_items"][0]["title"], "SK하이닉스 HBM 투자 확대")
        self.assertEqual(payload["related_stock_caveats"], ["관련주는 후보 맵입니다."])
        self.assertEqual(payload["llm_trace"], ["flow_analyst", "portfolio_manager"])
        rule = payload["short_term_rule_summary"][0]
        self.assertEqual(rule["group"], "가격 돌파")
        self.assertEqual(rule["good_reasons"], ["거래대금 확인"])
        self.assertEqual(rule["bad_or_missing_reasons"], ["돌파 유지 부족"])
        self.assertNotIn("market.trading_value", json.dumps(rule, ensure_ascii=False))

    def test_clean_display_text_removes_internal_report_terms(self):
        text = web_ui._clean_display_text(
            "일봉 summary에서 breakout=false이며 현재가 342,000원은 high 377,000원을 회복하지 못했다. 외국인프로그램 매도 우위"
        )

        self.assertEqual(
            text,
            "일봉 요약상 돌파 조건 미충족이며 현재가는 342,000원으로 이전 고점 377,000원을 회복하지 못했다. 외국인·프로그램 매도 우위",
        )
        self.assertNotIn("summary", text)
        self.assertNotIn("breakout", text)
        self.assertNotIn(" high ", text)

    def test_project_ui_response_builds_plain_brief_summary_without_source_labels(self):
        raw = {
            "agent": "kr-trading-agents-ext",
            "mode": "krx_agent_analyze",
            "symbols": ["009150"],
            "summary": "fallback",
            "llm_trading_agents_result": {
                "status": "ok",
                "evidence": {
                    "symbol": "009150",
                    "name": "삼성전기",
                    "kiwoom_quote": {
                        "best": {
                            "name": "삼성전기",
                            "venue": "SOR",
                            "current_price": 342000,
                            "change_pct": -5.13,
                            "collected_at": "2026-06-05T14:30:01+09:00",
                        }
                    },
                    "symbol_flow": {
                        "program_net_buy_qty": 9300,
                        "foreign_net_buy_qty": 12800,
                        "institution_net_buy_qty": -6400,
                        "individual_net_buy_qty": -14800,
                    },
                },
                "portfolio_decision": {
                    "final_rating": "관망",
                    "final_action": "watch",
                    "summary": "Kiwoom SOR 기준 삼성전기는 약세이며 매물 소화 구간입니다. 별도 매매 리스크 관리가 필요합니다.",
                    "core_evidence": [{"claim": "외국인·프로그램 순매도 우위"}],
                    "core_risks": [{"claim": "일봉 돌파 미확인"}],
                    "next_checks": ["338,500~340,000원 지지 확인"],
                },
            },
        }

        rows = project_ui_response(raw)["brief_summary"]

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["label"], "")
        self.assertEqual(rows[0]["tone"], "summary")
        brief_text = "\n".join(rows[0]["items"])
        self.assertNotIn("Kiwoom SOR 기준", brief_text)
        self.assertNotIn("기준", [row["label"] for row in rows])
        self.assertNotIn("판단", [row["label"] for row in rows])
        self.assertNotIn("삼성전기는 342,000원, -5.13%입니다.", brief_text)
        self.assertIn("가격은 급락권", brief_text)
        # 매수(외인+프로그램)와 매도(기관+개인)가 비슷하면 '팽팽'으로 표기 + 타임스탬프 없음.
        self.assertIn("프로그램·외국인 매수", brief_text)
        self.assertIn("기관·개인 매도", brief_text)
        self.assertNotRegex(brief_text, r"\(\d{1,2}:\d{2}")  # 수급 라벨에 시:분 타임스탬프 노이즈 없음
        self.assertIn("338,500~340,000원 지지 확인", brief_text)

    def test_brief_summary_supply_line_calls_dominant_side(self):
        import src.brief_summary as bs
        # 매수 금액이 매도의 1.3배 이상이면 '순매수 우위'로 단정(혼조 아님), 타임스탬프 제거.
        supply = [
            {"label": "프로그램(13:21:56)", "tone": "good", "amount": 740e8},
            {"label": "외국인(13:21:57)", "tone": "good", "amount": 658e8},
            {"label": "기관(13:21:57)", "tone": "bad", "amount": -262e8},
            {"label": "개인(13:21:57)", "tone": "bad", "amount": -391e8},
        ]
        line = bs._supply_context_item(supply)
        self.assertEqual(line, "수급은 프로그램·외국인 순매수 우위로 단기 방어 근거가 있습니다.")
        self.assertNotIn("13:21", line)

    def test_project_ui_response_falls_back_to_same_theme_related_stocks(self):
        evidence = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
        raw = {
            "agent": "kr-trading-agents-ext",
            "mode": "krx_agent_analyze",
            "symbols": ["005930"],
            "llm_trading_agents_result": {
                "status": "ok",
                "evidence": evidence,
                "portfolio_decision": {"final_rating": "관망", "final_action": "watch", "summary": "LLM 판단"},
            },
        }

        with patch("src.web_ui._fetch_naver_stock_quote", return_value=None):
            payload = project_ui_response(raw)

        self.assertEqual(payload["analysis_engine"], "llm")
        self.assertGreater(len(payload["related_stocks"]), 0)
        self.assertNotIn("005930", [item.get("code") for item in payload["related_stocks"]])
        self.assertEqual(payload["related_stocks"][0]["related_source"], "same_theme_fallback")
        self.assertIn("price", payload["related_stocks"][0])
        self.assertIn("pct", payload["related_stocks"][0])
        self.assertIn("supply_summary", payload["related_stocks"][0])
        self.assertEqual(payload["related_stock_caveats"], [])

    def test_auto_mode_routes_scan_language_to_candidate_scan(self):
        with patch("src.web_ui.build_response") as mocked:
            mocked.return_value = {
                "agent": "kr-trading-agents-ext",
                "mode": "krx_agent_scan",
                "summary": "scan",
                "symbols": [],
                "kr_trading_agents_scan": {"rows": []},
            }

            payload = build_ui_analysis({"query": "수급 상위 후보 찾아줘"})

        request_payload = json.loads(mocked.call_args.args[0])
        self.assertEqual(request_payload["mode"], "krx_agent_scan")
        self.assertEqual(payload["mode"], "krx_agent_scan")

    def test_ui_request_defaults_to_llm_without_hardcoded_horizon(self):
        with (
            patch("src.web_ui.resolve_search_route") as route_mock,
            patch("src.web_ui.build_response") as response_mock,
        ):
            route_mock.return_value = {
                "mode": "krx_agent_analyze",
                "symbols": ["009150"],
                "reason": "LLM 자연어 판단",
            }
            response_mock.return_value = {
                "agent": "kr-trading-agents-ext",
                "mode": "krx_agent_analyze",
                "summary": "analyze",
                "symbols": ["009150"],
                "short_term_rule_summary": [],
                "llm_trading_agents_result": {
                    "status": "ok",
                    "portfolio_decision": {},
                    "risk_review": {},
                    "evidence": {},
                },
            }

            build_ui_analysis(
                {
                    "query": "삼성전기 단타 관점",
                    "llm_model": "gpt-5.3-codex-spark",
                    "llm_reasoning_effort": "high",
                }
            )

        request_payload = json.loads(response_mock.call_args.args[0])
        route_context = route_mock.call_args.kwargs["runtime_context"]
        self.assertEqual(route_context["llm_model"], "gpt-5.3-codex-spark")
        self.assertEqual(route_context["llm_router_model"], "gpt-5.3-codex-spark")
        self.assertEqual(route_context["llm_reasoning_effort"], "high")
        self.assertEqual(route_context["llm_router_reasoning_effort"], "high")
        self.assertEqual(request_payload["request"], "삼성전기 단타 관점")
        self.assertEqual(request_payload["analysis_engine"], "llm")
        self.assertEqual(request_payload["llm_model"], "gpt-5.3-codex-spark")
        self.assertEqual(request_payload["llm_reasoning_effort"], "high")
        self.assertEqual(request_payload["chart_minute_scope"], "5")
        self.assertEqual(request_payload["chart_daily_scope"], "1")
        self.assertEqual(request_payload["chart_visible_count"], "300")
        self.assertEqual(request_payload["chart_venue"], "SOR")
        self.assertEqual(request_payload["mode"], "krx_agent_analyze")
        self.assertEqual(request_payload["symbols"], ["009150"])
        self.assertNotIn("horizon", request_payload)

    def test_foreign_zero_is_marked_as_recheck_not_neutral_zero(self):
        summary = build_supply_summary(
            {
                "symbol_flow": {
                    "program_net_buy_qty": -535128,
                    "program_net_buy_amt": -165862,
                    "program_time": "153015",
                    "foreign_net_buy_qty": 0,
                    "institution_net_buy_qty": 1547491,
                    "individual_net_buy_qty": -1012363,
                    "raw_evidence": {"ka90008_row": {}},
                },
                "flow_snapshot": {
                    "stocks": [
                        {
                            "basic": {
                                "current_price": 307000,
                            }
                        }
                    ]
                },
            }
        )

        self.assertEqual(summary[0]["label"], "프로그램(15:30:15)")
        self.assertEqual(summary[0]["display"], "-535,128주(-1,659억)")
        self.assertEqual(summary[1]["verdict"], "확인 필요")
        self.assertEqual(summary[1]["display"], "확인 필요(금액 확인 필요)")
        self.assertIn("원자료 0", summary[1]["notes"][0])
        self.assertEqual(summary[2]["display"], "+1,547,491주(약 +4,751억)")
        self.assertEqual(summary[3]["display"], "-1,012,363주(약 -3,108억)")

    def test_ka10059_foreign_zero_is_kept_as_real_zero(self):
        summary = build_supply_summary(
            {
                "symbol_flow": {
                    "foreign_net_buy_qty": 0,
                    "foreign_net_buy_amt": 0,
                    "foreign_net_buy_amt_unit": "million_krw",
                    "raw_evidence": {"ka10059_amt_row": {"frgnr_invsr": "0"}},
                    "flow_freshness": {
                        "foreign": {"source": "ka10059", "data_date": "20260528", "realtime": False, "note": "ka10059 date 기준"},
                    },
                }
            }
        )

        self.assertEqual(summary[1]["display"], "+0주(+0원)")
        self.assertNotIn("원자료 0", " ".join(summary[1]["notes"]))

    def test_supply_summary_uses_exact_kiwoom_amounts_when_available(self):
        summary = build_supply_summary(
            {
                "symbol_flow": {
                    "program_net_buy_qty": -535128,
                    "program_net_buy_amt": -165862,
                    "program_net_buy_amt_unit": "million_krw",
                    "program_time": "153015",
                    "foreign_net_buy_qty": -272959,
                    "foreign_net_buy_amt": -80408,
                    "foreign_net_buy_amt_unit": "million_krw",
                    "institution_net_buy_qty": 1547491,
                    "institution_net_buy_amt": 494243,
                    "institution_net_buy_amt_unit": "million_krw",
                    "individual_net_buy_qty": -1012363,
                    "individual_net_buy_amt": -313835,
                    "individual_net_buy_amt_unit": "million_krw",
                    "raw_evidence": {"ka90008_row": {}, "ka10066_amt_row": {}},
                }
            }
        )

        self.assertEqual(summary[0]["label"], "프로그램(15:30:15)")
        self.assertEqual(summary[0]["display"], "-535,128주(-1,659억)")
        self.assertEqual(summary[1]["display"], "-272,959주(-804억)")
        self.assertFalse(summary[1]["amount_estimated"])
        self.assertEqual(summary[2]["display"], "+1,547,491주(+4,942억)")
        self.assertFalse(summary[2]["amount_estimated"])
        self.assertEqual(summary[3]["display"], "-1,012,363주(-3,138억)")
        self.assertFalse(summary[3]["amount_estimated"])

    def test_supply_summary_shows_rest_freshness_time(self):
        summary = build_supply_summary(
            {
                "symbol_flow": {
                    "program_net_buy_qty": 2555,
                    "program_net_buy_amt": 365,
                    "program_net_buy_amt_unit": "million_krw",
                    "program_time": "095851",
                    "foreign_net_buy_qty": 31670,
                    "foreign_net_buy_amt": 4894,
                    "foreign_net_buy_amt_unit": "million_krw",
                    "institution_net_buy_qty": 643,
                    "institution_net_buy_amt": 83,
                    "institution_net_buy_amt_unit": "million_krw",
                    "individual_net_buy_qty": -66160,
                    "individual_net_buy_amt": -10185,
                    "individual_net_buy_amt_unit": "million_krw",
                    "flow_freshness": {
                        "program": {"source": "ka90008", "time": "095851", "collected_at": "2026-05-28T09:58:52+09:00", "realtime": False, "note": "프로그램 REST row"},
                        "foreign": {"source": "ka10066", "collected_at": "2026-05-28T09:58:52+09:00", "realtime": False, "note": "외국인 REST row"},
                        "institution": {"source": "ka10066", "collected_at": "2026-05-28T09:58:52+09:00", "realtime": False, "note": "기관 REST row"},
                        "individual": {"source": "ka10066", "collected_at": "2026-05-28T09:58:52+09:00", "realtime": False, "note": "개인 REST row"},
                    },
                }
            }
        )

        self.assertEqual(summary[0]["label"], "프로그램(09:58:51)")
        self.assertEqual(summary[1]["label"], "외국인(09:58:52)")
        self.assertEqual(summary[1]["notes"], [])
        self.assertEqual(summary[2]["label"], "기관(09:58:52)")
        self.assertEqual(summary[3]["label"], "개인(09:58:52)")

    def test_supply_history_payload_fetches_requested_date_only(self):
        client = object()
        snapshot = {
            "symbol": "005930",
            "requested_date": "20260529",
            "supply_signal": "관찰",
            "program_net_buy_qty": 210000,
            "program_net_buy_amt": 12000,
            "program_net_buy_amt_unit": "million_krw",
            "foreign_net_buy_qty": -160000,
            "foreign_net_buy_amt": -8000,
            "foreign_net_buy_amt_unit": "million_krw",
            "institution_net_buy_qty": 125000,
            "institution_net_buy_amt": 9200,
            "institution_net_buy_amt_unit": "million_krw",
            "individual_net_buy_qty": -64000,
            "individual_net_buy_amt": -1200,
            "individual_net_buy_amt_unit": "million_krw",
            "flow_freshness": {
                "program": {"source": "ka90013", "data_date": "20260529"},
                "foreign": {"source": "ka10059", "data_date": "20260529"},
                "institution": {"source": "ka10059", "data_date": "20260529"},
                "individual": {"source": "ka10059", "data_date": "20260529"},
            },
            "data_dates": {"ka90013": "20260529", "ka10059": "20260529"},
            "warnings": [],
        }
        with (
            patch("src.kr.kiwoom.client.build_kiwoom_data_client", return_value=client),
            patch("src.kr.flow.symbol_flow.build_krx_symbol_flow_snapshot_v2", return_value=snapshot) as flow_mock,
        ):
            payload = build_supply_history_payload("A005930", "2026-05-29")

        flow_mock.assert_called_once_with(client, "005930", as_of_date="20260529")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["symbol"], "005930")
        self.assertEqual(payload["as_of_date"], "20260529")
        self.assertEqual(payload["supply_summary"][0]["verdict"], "순매수")
        self.assertEqual(payload["supply_summary"][1]["verdict"], "순매도")
        self.assertEqual(payload["data_dates"]["ka10059"], "20260529")

    def test_supply_recent_payload_fetches_recent_krx_business_days(self):
        client = object()
        snapshot = {
            "symbol": "005930",
            "requested_date": "20260529",
            "supply_signal": "관찰",
            "program_net_buy_qty": 210000,
            "program_net_buy_amt": 12000,
            "program_net_buy_amt_unit": "million_krw",
            "foreign_net_buy_qty": -160000,
            "foreign_net_buy_amt": -8000,
            "foreign_net_buy_amt_unit": "million_krw",
            "institution_net_buy_qty": 125000,
            "institution_net_buy_amt": 9200,
            "institution_net_buy_amt_unit": "million_krw",
            "individual_net_buy_qty": -64000,
            "individual_net_buy_amt": -1200,
            "individual_net_buy_amt_unit": "million_krw",
            "flow_freshness": {
                "program": {"source": "ka90013", "data_date": "20260529"},
                "foreign": {"source": "ka10059", "data_date": "20260529"},
                "institution": {"source": "ka10059", "data_date": "20260529"},
                "individual": {"source": "ka10059", "data_date": "20260529"},
            },
            "data_dates": {"ka90013": "20260529", "ka10059": "20260529"},
            "warnings": [],
        }
        with (
            patch("src.web_ui._recent_krx_business_dates", return_value=["20260529", "20260528"]),
            patch("src.kr.kiwoom.client.build_kiwoom_data_client", return_value=client),
            patch("src.kr.flow.symbol_flow.build_krx_symbol_flow_snapshot_v2", return_value=snapshot) as flow_mock,
        ):
            payload = build_supply_recent_payload("005930")

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["symbol"], "005930")
        self.assertEqual(payload["dates"], ["20260529", "20260528"])
        self.assertEqual(len(payload["items"]), 2)
        self.assertEqual(payload["items"][0]["supply_summary"][0]["verdict"], "순매수")
        self.assertEqual(flow_mock.call_count, 2)
        self.assertEqual(flow_mock.call_args_list[0].kwargs["as_of_date"], "20260529")
        self.assertEqual(flow_mock.call_args_list[1].kwargs["as_of_date"], "20260528")

    def test_supply_recent_payload_keeps_previous_session_values_before_open(self):
        client = object()
        base_snapshot = {
            "symbol": "005930",
            "program_net_buy_qty": 210000,
            "program_net_buy_amt": 12000,
            "program_net_buy_amt_unit": "million_krw",
            "foreign_net_buy_qty": -160000,
            "foreign_net_buy_amt": -8000,
            "foreign_net_buy_amt_unit": "million_krw",
            "institution_net_buy_qty": 125000,
            "institution_net_buy_amt": 9200,
            "institution_net_buy_amt_unit": "million_krw",
            "individual_net_buy_qty": -64000,
            "individual_net_buy_amt": -1200,
            "individual_net_buy_amt_unit": "million_krw",
            "flow_freshness": {
                "program": {"source": "ka90013", "data_date": "20260601"},
                "foreign": {"source": "ka10059", "data_date": "20260601"},
                "institution": {"source": "ka10059", "data_date": "20260601"},
                "individual": {"source": "ka10059", "data_date": "20260601"},
            },
            "data_dates": {"ka90013_all_date": "20260601", "ka10059": "20260601", "ka10059_amount": "20260601"},
            "warnings": [],
        }
        preopen_snapshot = {
            **base_snapshot,
            "requested_date": "20260602",
            "previous_session_fallback": True,
            "warnings": ["장 시작 전이라 requested_date=20260602 대신 ka10059 수량 최신 완료 거래일 row=20260601를 사용"],
        }
        completed_snapshot = {
            **base_snapshot,
            "requested_date": "20260601",
            "previous_session_fallback": False,
        }
        with (
            patch("src.web_ui._recent_krx_business_dates", return_value=["20260602", "20260601"]),
            patch("src.kr.kiwoom.client.build_kiwoom_data_client", return_value=client),
            patch("src.kr.flow.symbol_flow.build_krx_symbol_flow_snapshot_v2", side_effect=[preopen_snapshot, completed_snapshot]) as flow_mock,
        ):
            payload = build_supply_recent_payload("005930")

        self.assertEqual(flow_mock.call_count, 2)
        self.assertNotIn("pending", payload["items"][0])
        self.assertTrue(payload["items"][0]["supply_summary"])
        self.assertEqual("+210,000주(+120억)", payload["items"][0]["supply_summary"][0]["display"])
        self.assertTrue(payload["items"][1]["supply_summary"])

    def test_supply_recent_payload_retries_dates_with_missing_cells(self):
        client = object()
        missing_snapshot = {
            "symbol": "005930",
            "requested_date": "20260529",
            "program_net_buy_qty": 210000,
            "program_net_buy_amt": 12000,
            "program_net_buy_amt_unit": "million_krw",
            "foreign_net_buy_qty": -160000,
            "foreign_net_buy_amt": -8000,
            "foreign_net_buy_amt_unit": "million_krw",
            "institution_net_buy_qty": 125000,
            "institution_net_buy_amt": 9200,
            "institution_net_buy_amt_unit": "million_krw",
            "individual_net_buy_amt": -1200,
            "individual_net_buy_amt_unit": "million_krw",
            "flow_freshness": {
                "program": {"source": "ka90013", "data_date": "20260529"},
                "foreign": {"source": "ka10059", "data_date": "20260529"},
                "institution": {"source": "ka10059", "data_date": "20260529"},
                "individual": {"source": "ka10059", "data_date": "20260529"},
            },
            "data_dates": {"ka90013": "20260529", "ka10059": "20260529"},
            "warnings": [],
        }
        complete_snapshot = {
            **missing_snapshot,
            "individual_net_buy_qty": -64000,
        }
        with (
            patch("src.web_ui._recent_krx_business_dates", return_value=["20260529"]),
            patch("src.web_ui.time.sleep") as sleep_mock,
            patch("src.kr.kiwoom.client.build_kiwoom_data_client", return_value=client),
            patch("src.kr.flow.symbol_flow.build_krx_symbol_flow_snapshot_v2", side_effect=[missing_snapshot, complete_snapshot]) as flow_mock,
        ):
            payload = build_supply_recent_payload("005930")

        self.assertEqual(flow_mock.call_count, 2)
        sleep_mock.assert_called_once()
        individual = payload["items"][0]["supply_summary"][3]
        self.assertEqual(individual["display"], "-64,000주(-12억)")
        self.assertNotIn("확인 필요", individual["display"])

    def test_recent_krx_business_dates_skip_known_holiday_and_backfill(self):
        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 6, 1, tzinfo=tz)

        with patch("src.web_ui.datetime", FixedDateTime):
            dates = web_ui._recent_krx_business_dates(14)

        self.assertNotIn("20260525", dates)
        self.assertIn("20260518", dates)
        self.assertEqual(len(dates), 10)
        self.assertFalse(web_ui._is_krx_business_date("20260525"))
        self.assertTrue(web_ui._is_krx_business_date("20260522"))

    def test_auto_mode_routes_symbol_language_to_agent_analysis(self):
        with patch("src.web_ui.build_response") as mocked:
            mocked.return_value = {
                "agent": "kr-trading-agents-ext",
                "mode": "krx_agent_analyze",
                "summary": "analyze",
                "symbols": ["005930"],
                "short_term_rule_summary": [],
                "kr_trading_agents_result": {"portfolio_decision": {}, "risk_review": {}, "evidence": {}},
            }

            build_ui_analysis({"query": "005930 전고점 돌파 괜찮아?"})

        request_payload = json.loads(mocked.call_args.args[0])
        self.assertEqual(request_payload["mode"], "krx_agent_analyze")
        self.assertEqual(request_payload["symbols"], ["005930"])
        self.assertEqual(request_payload["search_route"]["mode"], "krx_agent_analyze")

    def test_search_router_resolves_watchlist_alias_before_analysis(self):
        with patch("src.web_ui.build_response") as mocked:
            mocked.return_value = {
                "agent": "kr-trading-agents-ext",
                "mode": "krx_agent_analyze",
                "summary": "analyze",
                "symbols": ["012450"],
                "short_term_rule_summary": [],
                "kr_trading_agents_result": {"portfolio_decision": {}, "risk_review": {}, "evidence": {}},
            }

            payload = build_ui_analysis({"query": "한화에어로 어때?"})

        request_payload = json.loads(mocked.call_args.args[0])
        self.assertEqual(request_payload["mode"], "krx_agent_analyze")
        self.assertEqual(request_payload["symbols"], ["012450"])
        self.assertEqual(payload["search_route"]["symbols"], ["012450"])

    def test_stock_header_ignores_naver_realtime_quote(self):
        header = build_stock_header(
            {
                "symbols": ["005930"],
                "kr_trading_agents_result": {
                    "evidence": {
                        "symbol": "005930",
                        "flow_snapshot": {
                            "stocks": [
                                {
                                    "code": "005930",
                                    "name": "삼성전자",
                                    "basic": {"current_price": 307000, "change_pct": 2.68},
                                }
                            ]
                        },
                        "quote": {
                            "stockName": "삼성전자",
                            "marketStatus": "CLOSE",
                            "localTradedAt": "2026-05-27T15:30:00+09:00",
                            "closePrice": "307,000",
                            "fluctuationsRatio": "2.68",
                            "overMarketPriceInfo": {
                                "overMarketStatus": "OPEN",
                                "overPrice": "313,000",
                                "fluctuationsRatio": "4.68",
                                "localTradedAt": "2026-05-27T19:57:17+09:00",
                            },
                        },
                    }
                },
            }
        )

        self.assertEqual(header["price_display"], "307,000원")
        self.assertEqual(header["change_display"], "+2.68%")
        self.assertEqual(header["change_label"], "등락률")
        self.assertEqual(header["price_source"], "Kiwoom ka10001")
        self.assertEqual(header["price_basis"], "정규장")
        self.assertEqual(header["regular_close_display"], "")
        self.assertNotIn("Naver", header["meta"])

    def test_stock_header_prefers_kiwoom_sor_quote_over_naver(self):
        header = build_stock_header(
            {
                "symbols": ["005930"],
                "kr_trading_agents_result": {
                    "evidence": {
                        "symbol": "005930",
                        "kiwoom_quote": {
                            "best": {
                                "source": "kiwoom_rest",
                                "item": "005930_AL",
                                "venue": "SOR",
                                "name": "삼성전자",
                                "current_price": 313500,
                                "change_pct": 4.85,
                                "collected_at": "2026-05-27T20:05:00+09:00",
                            }
                        },
                        "quote": {
                            "stockName": "삼성전자",
                            "marketStatus": "CLOSE",
                            "closePrice": "307,000",
                            "overMarketPriceInfo": {
                                "overMarketStatus": "OPEN",
                                "overPrice": "313,000",
                                "fluctuationsRatio": "4.68",
                            },
                        },
                    }
                },
            }
        )

        self.assertEqual(header["price_display"], "313,500원")
        self.assertEqual(header["change_display"], "+4.85%")
        self.assertEqual(header["change_label"], "SOR 등락률")
        self.assertEqual(header["price_source"], "Kiwoom SOR")
        self.assertEqual(header["price_basis"], "SOR")

    def test_stock_header_normalizes_signed_kiwoom_price(self):
        header = build_stock_header(
            {
                "symbols": ["012450"],
                "kr_trading_agents_result": {
                    "evidence": {
                        "symbol": "012450",
                        "symbol_flow": {
                            "data_dates": {"ka10066": "current-session"},
                            "raw_evidence": {
                                "ka10066_qty_row": {
                                    "stk_cd": "012450",
                                    "stk_nm": "한화에어로스페이스",
                                    "cur_prc": "-1244000",
                                    "flu_rt": "-0.56",
                                }
                            },
                        },
                    }
                },
            }
        )

        self.assertEqual(header["name"], "한화에어로스페이스")
        self.assertEqual(header["price_display"], "1,244,000원")
        self.assertEqual(header["change_display"], "-0.56%")
        self.assertEqual(header["price_source"], "Kiwoom ka10066")

    def test_stock_header_preserves_zero_sor_change_pct(self):
        header = build_stock_header(
            {
                "symbols": ["012450"],
                "llm_trading_agents_result": {
                    "evidence": {
                        "symbol": "012450",
                        "name": "한화에어로스페이스",
                        "kiwoom_quote": {
                            "best": {
                                "venue": "SOR",
                                "current_price": 1251000,
                                "change_pct": 0.0,
                                "collected_at": "2026-05-28T10:15:02+09:00",
                            }
                        },
                        "symbol_flow": {
                            "raw_evidence": {
                                "ka10066_qty_row": {"cur_prc": "-1244000", "flu_rt": "-0.56"}
                            }
                        },
                    }
                },
            }
        )

        self.assertEqual(header["price_display"], "1,251,000원")
        self.assertEqual(header["change_display"], "+0.00%")
        self.assertEqual(header["price_source"], "Kiwoom SOR")

    def test_ui_graphite_theme_tokens(self):
        self.assertIn("--bg0: #0d1013;", HTML)
        self.assertIn("--panel: var(--bg1);", HTML)
        self.assertIn('body[data-theme="navy"]', HTML)
        self.assertIn('data-ui-theme="graphite"', HTML)
        self.assertIn("krStockAgent.uiTheme", HTML)
        self.assertNotIn("background-attachment: fixed", HTML)

    def test_html_wires_analyze_endpoint(self):
        self.assertIn("/api/analyze", HTML)
        self.assertIn("/api/analyze/job", HTML)
        self.assertIn("/api/analyze/cancel", HTML)
        self.assertIn("let activeAnalysisJobId = \"\";", HTML)
        self.assertIn("let activeAnalysisRunId = 0;", HTML)
        self.assertIn("function nextAnalysisRunId", HTML)
        self.assertIn("function isActiveAnalysis", HTML)
        self.assertIn("async function cancelActiveAnalysis", HTML)
        self.assertIn("activeAnalysisController.abort()", HTML)
        self.assertIn("client_session_id: analysisClientSessionId", HTML)
        self.assertIn("client_run_id: runId", HTML)
        self.assertNotIn("runBtn.disabled = true;", HTML)
        self.assertIn("/api/industry-flow", HTML)
        self.assertIn('id="industryFlowRows"', HTML)
        self.assertIn('data-industry-market="kospi"', HTML)
        self.assertIn('data-industry-unit="amount"', HTML)
        self.assertIn("function renderIndustryFlow", HTML)
        self.assertIn("function loadIndustryFlow", HTML)
        self.assertIn("async: true", HTML)
        self.assertIn("<h2>매매 기법</h2>", HTML)
        self.assertIn("<h2>수급</h2>", HTML)
        self.assertIn("supplyCards", HTML)
        self.assertIn("stockHeader", HTML)
        self.assertIn("stockPrice", HTML)
        self.assertIn("stockChange", HTML)
        self.assertNotIn('id="stockMeta"', HTML)  # SOR·시간 메타 줄 제거(헤더 컴팩트화)
        self.assertNotIn("판정은 조건 충족도 참고용이며 매수 지시가 아닙니다.", HTML)
        self.assertNotIn("좋음/나쁨은 리포트용", HTML)
        self.assertIn('class="strategy-rules-table"', HTML)
        self.assertIn(".strategy-rules-table { min-width: 1110px; table-layout: fixed; }", HTML)
        self.assertIn(".strategy-rules-table th, .strategy-rules-table td { word-break: keep-all; overflow-wrap: break-word; }", HTML)
        self.assertIn("function verdictBadgeText", HTML)
        self.assertIn('"나쁨": "미충족"', HTML)
        self.assertNotIn('id="minuteScope"', HTML)
        self.assertIn("chart_minute_scope", HTML)
        self.assertIn("chart_daily_scope", HTML)
        self.assertIn("chart_visible_count", HTML)
        self.assertIn("chart_venue", HTML)
        self.assertIn('let selectedChartVenue = "SOR"', HTML)
        self.assertIn("chartVenueValue", HTML)
        self.assertIn("function chartVisibleCountForFetch", HTML)
        self.assertIn("function chartNeedsMoreCandles", HTML)
        self.assertIn("visible_count=${encodeURIComponent(visibleCount)}", HTML)
        self.assertIn("pendingChartSyncPeriod", HTML)
        self.assertIn('chartNeedsMoreCandles("daily")', HTML)
        self.assertIn("pendingChartSyncPeriod = requestedPeriod", HTML)
        self.assertIn('id="chartVisible"', HTML)
        self.assertIn("--chart-toolbar-height:32px", HTML)
        self.assertIn("height:var(--chart-toolbar-height, 32px)", HTML)
        # 차트 툴바는 좁아지면 줄바꿈(클리핑 금지) — '지표' 등 버튼이 잘리지 않게.
        self.assertIn("flex-direction:row; flex-wrap:wrap", HTML)
        self.assertIn("overflow:visible; container-type:inline-size; --chart-toolbar-height:32px", HTML)
        self.assertNotIn("overflow-x:auto; overflow-y:visible; scrollbar-width:thin; --chart-toolbar-height:32px", HTML)
        self.assertIn("width:clamp(52px, 8cqw, 96px)", HTML)
        self.assertIn("width:clamp(70px, 8cqw, 88px)", HTML)
        self.assertIn("width:clamp(84px, 9cqw, 96px)", HTML)
        self.assertNotIn('id="marketIndexRefresh"', HTML)
        self.assertIn('id="chartVisibleMenuButton"', HTML)
        self.assertIn('id="chartVisibleOptions"', HTML)
        self.assertIn('data-visible-count="30"', HTML)
        self.assertIn('data-visible-count="60"', HTML)
        self.assertIn("봉 개수", HTML)
        self.assertIn('<option value="300" selected>300개</option>', HTML)
        self.assertIn('visibleCount: "300"', HTML)
        self.assertIn("zoomChartWheel", HTML)
        self.assertIn("beginChartPan", HTML)
        self.assertIn("function chartMaxVisibleForWidth", HTML)
        self.assertIn("function chartMaxVisibleForWidth(plotW, total)", HTML)
        self.assertIn("return defaultVisibleCount(total);", HTML)
        self.assertIn("ensureChartView(period, allCandles, plotW)", HTML)
        self.assertIn("function candleDateKey", HTML)
        self.assertIn("function drawChartDaySeparators", HTML)
        self.assertIn('state.period !== "minute"', HTML)
        self.assertIn("drawChartDaySeparators(ctx, candles", HTML)
        self.assertIn("function aggregateDisplayCandles", HTML)
        self.assertIn("function kiwoomCandleBodyWidth", HTML)
        self.assertIn("function kiwoomCandleMinBodyHeight", HTML)
        self.assertIn("function drawKiwoomCandleBody", HTML)
        self.assertIn("aggregateDisplayCandles(viewCandles, plotW, scaleX)", HTML)
        self.assertIn("displayGroupSize: display.groupSize", HTML)
        self.assertIn("panStep: step / Math.max(1, display.groupSize)", HTML)
        self.assertIn("pointer-events:none", HTML)
        self.assertNotIn("chart-watermark", HTML)
        self.assertIn('id="chartVolumeResize"', HTML)
        self.assertIn("chartVolumeRatio = 0.22", HTML)
        self.assertIn("function beginChartVolumeResize", HTML)
        self.assertIn("function updateChartVolumeResize", HTML)
        self.assertIn("updateChartVolumeResizeHandle(chartDrawState)", HTML)
        self.assertIn("left:14px; right:auto; top:48px", HTML)
        self.assertIn("const minBodyH = kiwoomCandleMinBodyHeight(step, scaleY)", HTML)
        self.assertIn("const bodyW = kiwoomCandleBodyWidth(step, 14, scaleX)", HTML)
        self.assertIn("const bodyW = kiwoomCandleBodyWidth(step, 10, scaleX)", HTML)
        self.assertIn("drawKiwoomCandleBody(ctx", HTML)
        self.assertNotIn("const minBodyH = 3", HTML)
        self.assertNotIn("rgba(239,68,68,.18)", HTML)
        self.assertIn("nextMinuteBucket", HTML)
        self.assertIn("minuteBucketGap", HTML)
        self.assertIn("appendLiveMinuteCandle", HTML)
        self.assertIn("gap > 5", HTML)
        self.assertIn("candle.high = Math.max(Number(candle.high) || price, price);", HTML)
        self.assertIn("candle.low = Math.min(Number(candle.low) || price, price);", HTML)
        self.assertNotIn("candles.length > 240", HTML)
        self.assertIn('visiblePreset === "custom"', HTML)
        for window in [3, 5, 10, 20, 50, 60, 120, 200, 244]:
            self.assertIn(f"chartMA{window}", HTML)
            self.assertIn(f"chartMAColor{window}", HTML)
            self.assertIn(f"marketIndexMAColor{window}", HTML)
        self.assertIn('id="chartMaMenuButton"', HTML)
        self.assertIn('id="chartMaOptions"', HTML)
        self.assertIn("function updateMaMenuText", HTML)
        self.assertIn("function setMaMenuOpen", HTML)
        self.assertIn("maWindows = [3, 5, 10, 20, 50, 60, 120, 200, 244]", HTML)
        self.assertIn("defaultMaWindows = new Set([5, 20, 60])", HTML)
        self.assertIn("defaultMaColors", HTML)
        self.assertIn("maColors", HTML)
        self.assertIn("function applyMaColor", HTML)
        self.assertIn("function collectMaColorState", HTML)
        self.assertIn("function restoreMaColorState", HTML)
        self.assertIn("maColor(windowSize)", HTML)
        self.assertIn('input.addEventListener("input", event => applyMaColor(windowSize, event.target.value))', HTML)
        self.assertIn("chartVolume", HTML)
        self.assertIn("chartCrosshair", HTML)
        self.assertIn("chartLogScale", HTML)
        self.assertLess(HTML.index('id="chartLogScale"'), HTML.index('id="chartPeriodSelect"'))
        self.assertLess(HTML.index('id="chartCrosshair"'), HTML.index('id="chartPeriodSelect"'))
        self.assertLess(HTML.index('id="chartVolume"'), HTML.index('id="chartPeriodSelect"'))
        self.assertIn("crosshair: true", HTML)
        self.assertIn("logScale: false", HTML)
        self.assertIn("useLogScale", HTML)
        self.assertIn("Math.log(value)", HTML)
        self.assertIn("Math.exp(axisValue)", HTML)
        self.assertIn("!chartSettings.crosshair", HTML)
        self.assertNotIn("<div>MA5 ${formatNumber(c.ma5)}", HTML)
        self.assertNotIn('id="chartMinuteScope"', HTML)
        self.assertIn('id="chartPeriodSelect"', HTML)
        self.assertIn('id="chartScopeSelect"', HTML)
        self.assertIn("chartPeriodOptions", HTML)
        self.assertIn("chartScopeOptions", HTML)
        self.assertIn("minuteScopes", HTML)
        self.assertIn("dailyScopes", HTML)
        self.assertIn("periodLabels = {minute: \"분\", daily: \"일\", weekly: \"주\", monthly: \"월\", yearly: \"년\"}", HTML)
        self.assertIn("`${scope}일`", HTML)
        self.assertIn("chartOptionValue", HTML)
        self.assertIn("selectChartPeriod", HTML)
        self.assertIn("selectChartScope", HTML)
        self.assertIn('$("chartPeriodSelect").addEventListener("change"', HTML)
        self.assertIn('$("chartScopeSelect").addEventListener("change"', HTML)
        self.assertNotIn("`${option.period}:${option.scope}`", HTML)
        self.assertNotIn('id="chartTabs"', HTML)
        self.assertNotIn("chart-tab", HTML)
        self.assertNotIn('id="chartRealtime"', HTML)
        self.assertNotIn("자동갱신", HTML)
        self.assertIn('id="chartCrosshair"', HTML)
        self.assertIn('id="chartLogScale"', HTML)
        self.assertIn("/api/chart", HTML)
        self.assertIn("/api/chart/tick", HTML)
        self.assertIn("fetchChartTick", HTML)
        self.assertIn("fetchChartSync", HTML)
        self.assertIn("applyLiveTick", HTML)
        self.assertIn("검색", HTML)
        self.assertIn('setStatus("분석 중")', HTML)
        self.assertIn("<h2>정리</h2>", HTML)
        self.assertIn("function briefSummaryHtml", HTML)
        self.assertIn('briefSummaryHtml(briefRows, brief)', HTML)
        self.assertIn('<select id="llmModel">', HTML)
        self.assertIn('value="gpt-5.5"', HTML)
        self.assertIn('value="gpt-5.4"', HTML)
        self.assertIn('value="gpt-5.4-mini"', HTML)
        self.assertIn('value="gpt-5.3-codex"', HTML)
        self.assertIn('value="gpt-5.3-codex-spark"', HTML)
        self.assertIn('value="gpt-5.2"', HTML)
        self.assertNotIn('value="custom"', HTML)
        self.assertNotIn('id="llmModelCustom"', HTML)
        self.assertIn('id="llmEffort"', HTML)
        self.assertIn("function selectedLlmModel", HTML)
        self.assertIn("function restoreLlmModel", HTML)
        self.assertNotIn("syncModelCustomVisibility", HTML)
        self.assertIn('llm_model: llmModel', HTML)
        self.assertIn('llm_reasoning_effort: llmEffort', HTML)
        self.assertIn('localStorage.setItem("krStockAgent.llmModel"', HTML)
        self.assertIn('localStorage.setItem("krStockAgent.llmEffort"', HTML)
        self.assertIn("state.krStockAgentTabSessionId", HTML)
        self.assertIn("history.replaceState", HTML)
        self.assertIn('window.krStockAgentTabSessionId = tabSessionId', HTML)
        self.assertIn('document.documentElement.dataset.tabSessionId = tabSessionId', HTML)
        self.assertIn('function tabStorageKey', HTML)
        self.assertIn('uiStateKey = tabStorageKey("krStockAgent.uiState.v1")', HTML)
        self.assertIn('snapshotDbName = "krStockAgent.uiSnapshot"', HTML)
        self.assertIn('analysisSnapshotKey = tabStorageKey("lastAnalysis")', HTML)
        self.assertIn("function collectUiState", HTML)
        self.assertNotIn('query: $("query").value', HTML)
        self.assertIn('$("query").value = "";', HTML)
        self.assertIn('delete restoredUiState.query', HTML)
        self.assertIn("function restoreUiState", HTML)
        self.assertIn("function saveAnalysisSnapshotNow", HTML)
        self.assertIn("function restoreAnalysisSnapshot", HTML)
        self.assertIn("compactChartForSnapshot", HTML)
        self.assertIn("raw, ...rest", HTML)
        self.assertIn('window.addEventListener("beforeunload", saveUiStateNow)', HTML)
        self.assertIn("restoreAnalysisSnapshot();", HTML)
        self.assertIn("<h2>에이전트 리서치</h2>", HTML)
        self.assertIn('id="agentSections"', HTML)
        self.assertIn('class="panel agent-research-panel"', HTML)
        self.assertIn("minmax(min(100%, 520px), 1fr)", HTML)
        self.assertIn("const visibleSectionLabels", HTML)
        self.assertIn("function stripLeadingSectionLabel", HTML)
        self.assertIn('agentSummaryHtml(agents, pending, section.label || section.id || "")', HTML)
        self.assertIn("const compactAgentGroups", HTML)
        self.assertIn("function compactAgentSections", HTML)
        self.assertIn('label: "뉴스/공시/심리"', HTML)
        self.assertIn('label: "테마/관련주"', HTML)
        self.assertIn('market_analyst: "시장/수급/차트"', HTML)
        self.assertIn('news_sentiment_analyst: "뉴스/공시/심리"', HTML)
        self.assertIn('theme_peer_analyst: "테마/관련주"', HTML)
        self.assertNotIn("세부 agent 보기", HTML)
        self.assertIn("function agentEvidenceDetail", HTML)
        self.assertNotIn("평균 신뢰도", HTML)
        self.assertNotIn("개 관점 ·", HTML)
        self.assertNotIn('class="agent-chip"', HTML)
        self.assertIn('id="relatedStocks"', HTML)
        self.assertIn('id="debatePanel"', HTML)
        self.assertIn('class="panel debate-panel-wrap"', HTML)
        self.assertIn("#debatePanel.decision-grid", HTML)
        self.assertIn("minmax(min(100%, 320px), 1fr)", HTML)
        self.assertIn('id="traderScenario"', HTML)
        self.assertIn('id="riskReviews"', HTML)
        self.assertNotIn('id="dataQuality"', HTML)
        self.assertNotIn("데이터 품질 / 실행 기록", HTML)
        self.assertIn("function renderAgentSections", HTML)
        self.assertIn("function renderRelatedStocks", HTML)
        self.assertIn("function renderDebate", HTML)
        self.assertIn("function renderTraderScenario", HTML)
        self.assertIn("function renderRiskReviews", HTML)
        self.assertNotIn("function renderDataQuality", HTML)
        self.assertIn("function detailHtml", HTML)
        self.assertIn("근거 / 리스크 / 미확인 보기", HTML)
        self.assertIn("관련주 맵", HTML)
        self.assertIn("related-stock-metrics", HTML)
        self.assertIn("function relatedPriceText", HTML)
        self.assertIn("function relatedSupplyItems", HTML)
        self.assertIn("function relatedNewsItems", HTML)
        self.assertIn("뉴스 보기", HTML)
        self.assertNotIn("관계 강도", HTML)
        self.assertNotIn("관계 근거 / 리스크 / 미확인 보기", HTML)
        self.assertIn("진입/손절/목표/비중 상세 보기", HTML)
        self.assertIn("차단 조건 / 주의 / 다음 확인 보기", HTML)
        self.assertIn('id="supplyHistoryPanel"', HTML)
        self.assertIn("최근 2주 수급 보기", HTML)
        self.assertIn("function loadSupplyHistory", HTML)
        self.assertIn("/api/supply/recent", HTML)
        self.assertIn("supplyHistoryInFlightKey", HTML)
        self.assertIn("최근 2주 수급 미리 조회 중", HTML)
        self.assertIn("if (currentSupplySymbol) loadSupplyHistory();", HTML)
        self.assertIn("currentSupplySymbol !== symbol", HTML)
        self.assertNotIn("최근 2주 수급을 열면 자동으로 조회합니다.", HTML)
        self.assertIn('class="supply-history-table-wrap"', HTML)
        self.assertIn("supplyHistoryLabels = [", HTML)
        self.assertIn("supply-history-table", HTML)
        self.assertIn("supplyHistoryCell(day, label)", HTML)
        self.assertIn(".supply-history-value.good { color:#fb7185; }", HTML)
        self.assertIn(".supply-history-value.bad { color:#60a5fa; }", HTML)
        self.assertIn("function supplyHistoryBaseLabel", HTML)
        self.assertIn("supplyHistoryBaseLabel(item.label) === label", HTML)
        self.assertIn("const head = supplyHistoryLabels.map(label", HTML)
        self.assertIn("const body = rows.map(day", HTML)
        self.assertIn("--supply-history-font", HTML)
        self.assertIn("function fitSupplyHistoryTable", HTML)
        self.assertIn("function scheduleSupplyHistoryFit", HTML)
        self.assertIn("new ResizeObserver(scheduleSupplyHistoryFit)", HTML)
        self.assertIn("supplyHistoryResizeObserver.observe($(\"supplyHistoryCards\"))", HTML)
        self.assertNotIn("supply-history-grid", HTML)
        self.assertNotIn("supply-day", HTML)
        self.assertNotIn('id="supplyHistoryDate"', HTML)
        self.assertNotIn('id="supplyHistoryLoad"', HTML)
        self.assertIn("renderAgentSections(data.agent_sections || [], pending)", HTML)
        self.assertIn("renderRelatedStocks(data.related_stocks || [], data.related_stock_caveats || [], pending)", HTML)
        # 매매 기법 표: 열 이름 정정(신뢰도→부합 점수) + 진짜 신뢰도(confidence) 병기 + best_for 표시.
        # 분류는 80%가 기법명의 1:1 축약 중복이라 열을 없애고 기법명 옆 태그로 강등(7열).
        self.assertIn("<th>부합 점수</th>", HTML)
        self.assertIn("<th>충족 신호</th>", HTML)
        self.assertIn("<th>리스크·다음 확인</th>", HTML)
        self.assertNotIn("<th>분류</th>", HTML)
        self.assertNotIn("<th>유형</th>", HTML)
        self.assertNotIn("<th>신뢰도</th>", HTML)
        self.assertNotIn("<th>현재 맞는 근거</th>", HTML)
        self.assertIn("신뢰 ${Math.round(conf * 100)}%", HTML)
        self.assertIn('class="rule-sub"', HTML)
        self.assertIn('class="rule-tag"', HTML)
        self.assertIn("다음 확인: ${item}", HTML)
        self.assertIn('colspan="7"', HTML)
        self.assertLess(HTML.index("<h2>정리</h2>"), HTML.rindex('<h2>수급</h2>'))
        self.assertIn('data-move-zone="summary-stack"', HTML)
        self.assertIn('data-move-id="brief-summary"', HTML)
        self.assertIn("cleanDisplayText", HTML)
        self.assertIn('listHtml(decision.evidence, {stripRefs: true, empty: pending ? "분석 중" : "없음"})', HTML)
        self.assertIn("function renderPending()", HTML)
        self.assertIn("renderPending();", HTML)
        self.assertIn('<section id="result">', HTML)
        self.assertNotIn('<section id="result" class="hidden">', HTML)
        self.assertIn('<section id="chartPanel" class="panel chart-panel resizable-box"', HTML)
        self.assertNotIn('<section id="chartPanel" class="panel chart-panel hidden">', HTML)
        self.assertIn('class="dashboard-layout"', HTML)
        self.assertIn('class="dashboard-main movable-zone"', HTML)
        self.assertIn('id="layoutResizeHandle"', HTML)
        self.assertIn('class="dashboard-side movable-zone"', HTML)
        self.assertIn('class="panel resizable-box"', HTML)
        self.assertIn('class="panel chart-panel resizable-box"', HTML)
        self.assertIn('class="card resizable-box resizable-card"', HTML)
        self.assertNotIn('class="agent-card resizable-box resizable-card"', HTML)
        self.assertIn('class="decision-card resizable-box resizable-card"', HTML)
        self.assertIn('class="supply-card ${escapeHtml(row.tone || "missing")} resizable-box resizable-card"', HTML)
        self.assertIn('data-resize-id="chart-panel"', HTML)
        self.assertIn('data-resize-id="summary-panel"', HTML)
        self.assertIn('data-resize-id="supply-${resizeAttr(row.label)}"', HTML)
        self.assertIn('krStockAgent.boxHeights', HTML)
        self.assertIn('krStockAgent.boxSizes', HTML)
        self.assertIn('.resizable-box.box-size-fixed:not(.chart-panel):not(.market-index-panel):not(.report-disclosure)', HTML)
        self.assertIn('.market-index-panel.box-size-fixed { height: auto !important; }', HTML)
        self.assertIn('function updateBoxFixedState', HTML)
        self.assertIn('function isAutoHeightBox', HTML)
        self.assertIn('function fitBoxSizeToContainer', HTML)
        self.assertIn('function fitAllBoxBounds', HTML)
        self.assertIn('max-width: 100%', HTML)
        self.assertIn('box.classList.toggle("box-size-fixed", hasFixedSize)', HTML)
        self.assertIn('function installResizableBoxes', HTML)
        self.assertIn('function boxResizeEdgeFromEvent', HTML)
        self.assertIn('function boxResizeCursor', HTML)
        self.assertIn('boxResizeHandleEdges', HTML)
        self.assertIn('box-resize-edge', HTML)
        self.assertIn('function beginBoxResize', HTML)
        self.assertIn('function updateBoxResize', HTML)
        self.assertIn('function resetBoxSize', HTML)
        self.assertIn('addEventListener("pointermove", updateBoxResize)', HTML)
        self.assertIn('addEventListener("pointerdown", beginBoxResize)', HTML)
        self.assertIn('edge-hover', HTML)
        self.assertIn('--box-resize-cursor', HTML)
        self.assertNotIn('box-resize-bar', HTML)
        self.assertIn('installResizableBoxes(resultBox)', HTML)
        self.assertIn('data-move-zone="dashboard-main"', HTML)
        self.assertIn('data-move-zone="dashboard-side"', HTML)
        self.assertIn('data-move-id="chart-panel"', HTML)
        self.assertIn('data-move-id="summary-panel"', HTML)
        self.assertIn('krStockAgent.boxOrder', HTML)
        self.assertIn('legacyBoxPositionsKey', HTML)
        self.assertIn('function gridSpanForWidth', HTML)
        self.assertIn('function applyBoxColumnSpan', HTML)
        self.assertIn('function isColumnFillBox', HTML)
        self.assertIn('function shouldInsertBefore', HTML)
        self.assertIn('writeBoxOrder(zone)', HTML)
        self.assertIn('boxDragIgnoreSelector', HTML)
        self.assertIn('function isBoxDragIgnoredTarget', HTML)
        self.assertNotIn('box-move-bar', HTML)
        self.assertIn('function installMovableZones', HTML)
        self.assertIn('function beginBoxMove', HTML)
        self.assertIn('function updateBoxMove', HTML)
        self.assertIn('addEventListener("pointermove", updateBoxMove)', HTML)
        self.assertIn('addEventListener("pointerdown", beginBoxMove)', HTML)
        self.assertIn('installMovableZones(resultBox)', HTML)
        self.assertIn('data-move-id="evidence-panel"', HTML)
        self.assertIn('data-move-id="risks-panel"', HTML)
        self.assertNotIn('data-move-zone="quick-read"', HTML)
        self.assertIn('class="panel report-disclosure resizable-box"', HTML)
        self.assertIn('--page-gutter: clamp(12px, 1.6vw, 28px)', HTML)
        self.assertIn('--workspace-max-width: 1760px', HTML)
        self.assertIn('--dashboard-side-width: clamp(340px, 28vw, 540px)', HTML)
        self.assertIn('width: 100%; max-width: var(--workspace-max-width)', HTML)
        self.assertNotIn('width: 100%; max-width: none', HTML)
        self.assertIn('.dashboard-main > .resizable-box', HTML)
        self.assertIn('.dashboard-side > .resizable-box { width: 100%; }', HTML)
        self.assertIn('grid-template-columns: minmax(300px, 520px) 220px 120px 108px 112px', HTML)
        self.assertIn('max-width: 1180px', HTML)
        self.assertIn('grid-template-columns: minmax(0, 1fr) 10px var(--dashboard-side-width)', HTML)
        self.assertIn('krStockAgent.dashboardSideWidth', HTML)
        self.assertIn('function beginDashboardResize', HTML)
        self.assertIn('function applyDashboardSideWidth', HTML)
        self.assertIn('fitAllBoxBounds(document.querySelector(".dashboard-layout") || document)', HTML)
        self.assertIn('renderMarketIndexCharts(marketIndexPayload)', HTML)
        self.assertIn('setPointerCapture', HTML)
        self.assertIn('addEventListener("pointermove", updateDashboardResize)', HTML)
        self.assertIn('addEventListener("dblclick", resetDashboardSideWidth)', HTML)
        self.assertIn('@media (max-width: 1060px)', HTML)
        self.assertIn('.layout-resize-handle { display: none; }', HTML)
        self.assertIn('.summary-panel .cards', HTML)
        self.assertIn('.dashboard-side .supply-grid', HTML)
        self.assertIn('position: sticky', HTML)
        self.assertIn('max-height: calc(100vh - 24px)', HTML)
        self.assertIn('overflow-x: hidden', HTML)
        self.assertIn('overflow: clip', HTML)
        self.assertIn("cleanDisplayText(row.entry", HTML)
        self.assertIn("cleanDisplayText(row.exit", HTML)
        self.assertNotIn("실행 상태", HTML)
        self.assertNotIn('id="action"', HTML)
        self.assertNotIn("기법 수", HTML)
        self.assertNotIn("ruleCount", HTML)
        self.assertIn('id="mode" type="hidden" value="auto"', HTML)
        self.assertIn('id="query" value=""', HTML)
        self.assertIn('<label for="query">검색</label>', HTML)
        self.assertIn('<input id="query" value="" />', HTML)
        self.assertIn("use_llm_router", HTML)
        self.assertNotIn("처리 방식", HTML)
        self.assertNotIn("분석 관점", HTML)
        self.assertNotIn("LLM 라우팅 후 원자료 수집", HTML)
        self.assertNotIn("주(금액) 기준", HTML)
        self.assertNotIn("추정금액", HTML)
        self.assertNotIn("routeText", HTML)
        self.assertNotIn("route.reason", HTML)
        self.assertNotIn('id="terminalSearch"', HTML)
        self.assertNotIn('class="huke-top-search"', HTML)
        self.assertNotIn('id="hukeDbLine"', HTML)
        self.assertNotIn("KDI 테마맵과 확정 일봉", HTML)
        self.assertNotIn("프로그램·외국인·기관·개인 순매수와 순매도", HTML)
        self.assertNotIn("종목발굴, 보유진단, 관심진단", HTML)
        self.assertNotIn("조건을 통과한 후보의 방향성", HTML)
        self.assertNotIn("상대강도, 추세, 유동성, 데이터 상태", HTML)
        self.assertNotIn("보통주와 우선주의 현재 괴리", HTML)
        self.assertNotIn("홈에서 실행한 KR Stock Agent 분석 결과", HTML)
        self.assertNotIn("자동 갱신, 화면 구성", HTML)
        self.assertNotIn("관점별 LLM 분석 결과", HTML)
        self.assertNotIn("상방 · 하방 · 1차 결론", HTML)
        self.assertNotIn("복사용 markdown", HTML)
        self.assertNotIn("프로그램 · 외국인 · 기관 · 개인", HTML)
        self.assertNotIn("주가 · 등락률 · 수급 · 뉴스", HTML)
        self.assertNotIn("브로커 실행은 별도 레이어", HTML)
        self.assertNotIn("공격 · 중립 · 보수 관점", HTML)
        self.assertNotIn('id="query" value="" placeholder=', HTML)
        self.assertNotIn("종목명·종목코드·조건 입력", HTML)
        self.assertNotIn("자연어로 입력", HTML)
        self.assertNotIn('id="horizon"', HTML)
        self.assertNotIn("3대 수급", HTML)
        self.assertNotIn("자연어 요청", HTML)
        self.assertNotIn("supply-note", HTML)
        self.assertNotIn("row.notes[0]", HTML)
        self.assertIn('id="marketIndexPanel"', HTML)
        self.assertIn('.market-index-panel { padding:0; overflow:hidden; background:#000; min-height:438px; }', HTML)
        self.assertIn('grid-template-columns:repeat(auto-fit, minmax(min(100%, 320px), 1fr))', HTML)
        self.assertIn('background:#000; min-height:372px', HTML)
        self.assertIn('.market-index-canvas-wrap { position:relative; height:var(--market-canvas-height); margin-top:8px; }', HTML)
        self.assertIn('id="kospiIndexChart"', HTML)
        self.assertIn('id="kosdaqIndexChart"', HTML)
        self.assertIn('id="nasdaqIndexChart"', HTML)
        self.assertIn('id="kospiIndexTooltip"', HTML)
        self.assertIn('id="kosdaqIndexTooltip"', HTML)
        self.assertIn('id="nasdaqIndexTooltip"', HTML)
        self.assertIn("NASDAQ:IXIC", HTML)
        self.assertIn('role="button" tabindex="0" aria-pressed="true" aria-label="코스피200 증시차트 설정"', HTML)
        self.assertIn("KR Stock Agent", HTML)
        self.assertNotIn("HukeStock", HTML)
        self.assertIn('id="brandHomeShortcut" class="huke-brand" type="button"', HTML)
        self.assertIn('id="hukeNav" class="huke-nav"', HTML)
        self.assertIn('data-terminal-draggable="true"', HTML)
        self.assertIn('const terminalTabOrderKey = "krStockAgent.terminalTabOrder"', HTML)
        self.assertIn("function applyTerminalTabOrder", HTML)
        self.assertIn("function saveTerminalTabOrder", HTML)
        self.assertIn("function updateTerminalTabDrag", HTML)
        self.assertIn('addEventListener("pointerdown"', HTML)
        self.assertIn('addEventListener("pointermove", updateTerminalTabDrag)', HTML)
        self.assertIn('id="hukeTerminal" class="huke-terminal hidden"', HTML)
        self.assertNotIn('id="terminalReturnBar"', HTML)
        self.assertNotIn('id="terminalActiveLabel"', HTML)
        self.assertNotIn('id="terminalHomeShortcut"', HTML)
        self.assertIn('id="legacyHome" class="terminal-home is-active" data-terminal-view="home"', HTML)
        self.assertIn('data-terminal-tab="home"', HTML)
        self.assertIn('data-terminal-tab="theme"', HTML)
        self.assertLess(HTML.index('data-terminal-tab="home"'), HTML.index('data-terminal-tab="theme"'))
        self.assertIn('justify-content:flex-start', HTML)
        self.assertIn('overflow:visible; flex-wrap:wrap', HTML)
        self.assertIn('data-terminal-tab="flow"', HTML)
        self.assertIn('data-terminal-tab="discovery"', HTML)
        self.assertIn('data-terminal-tab="chart"', HTML)
        self.assertIn('data-terminal-view="home"', HTML)
        self.assertIn('data-terminal-view="theme"', HTML)
        self.assertIn('data-terminal-view="flow"', HTML)
        self.assertIn('id="themeSectorGrid"', HTML)
        self.assertIn('id="themeList"', HTML)
        self.assertNotIn("전체 테마 요약", HTML)
        self.assertNotIn('id="themeTreemap"', HTML)
        self.assertNotIn('id="themeSnapshotBlock"', HTML)
        self.assertIn('id="themeRefreshButton"', HTML)
        self.assertIn('data-theme-view="map"', HTML)
        self.assertIn('data-theme-view="list"', HTML)
        self.assertIn('data-theme-view="both"', HTML)
        self.assertIn('data-theme-group="sector"', HTML)
        self.assertIn('data-theme-group="business"', HTML)
        self.assertIn('>대테마</button>', HTML)
        self.assertIn('>세부테마</button>', HTML)
        self.assertNotIn('data-theme-group="large"', HTML)
        self.assertNotIn('>대분류</button>', HTML)
        self.assertIn('data-theme-sort="hot"', HTML)
        self.assertIn('data-theme-sort="amount"', HTML)
        self.assertIn('data-theme-sort="pct"', HTML)
        self.assertIn('data-theme-sort="count"', HTML)
        self.assertIn('themeSort: "hot"', HTML)
        self.assertIn('function normalizeThemeSort', HTML)
        self.assertIn('function normalizeThemeGroup', HTML)
        self.assertIn('function themeHotScore', HTML)
        self.assertNotIn('["sector", "large", "business"].includes', HTML)
        self.assertIn('data-theme-size="amount20"', HTML)
        self.assertIn('data-theme-size="amountChange"', HTML)
        self.assertIn('data-theme-size="volumeChange"', HTML)
        self.assertIn('data-theme-color="relative"', HTML)
        self.assertIn('data-theme-color="newHigh"', HTML)
        self.assertIn('id="themeDetailTitle"', HTML)
        self.assertIn('id="themeDetailMeta"', HTML)
        self.assertIn('id="themeStockMap"', HTML)
        self.assertIn("function renderHukeThemeStocks", HTML)
        # 세부 종목맵: subtheme별 그룹 복원(단일 목록으로 되돌리지 않았음을 고정).
        self.assertIn("const themeLabelFromSubtheme", HTML)
        self.assertIn('const UNCLASSIFIED_LABEL = "미분류";', HTML)
        # 테마명 접두어 제거 로직(반도체/HBM -> HBM).
        self.assertIn("raw.startsWith(prefix) ? raw.slice(prefix.length) : raw", HTML)
        # 1종목 그룹은 미분류로 병합.
        self.assertIn("if (group.rows.length <= 1)", HTML)
        # 미분류는 항상 마지막.
        self.assertIn("if (unclassified.rows.length) groups.push(unclassified);", HTML)
        # 그룹 1개 이하 폴백은 라벨 없는 단일 목록 + multiGroup=false.
        self.assertIn("if (groups.length <= 1)", HTML)
        self.assertIn("multiGroup = false;", HTML)
        self.assertIn("multiGroup = true;", HTML)
        # '대표/주요'가 라벨 생성용 렌더 문자열로 재등장하지 않았음을 확인(주석은 허용).
        self.assertNotIn('label: "대표', HTML)
        self.assertNotIn('"대표/주요"', HTML)
        self.assertIn("function showThemeStockChart", HTML)
        self.assertIn("function setThemeStockChartLoading", HTML)
        self.assertIn("function themeStockInlineChartHtml", HTML)
        self.assertIn("function renderThemeStockInlineChart", HTML)
        self.assertIn("theme-stock-inline-chart", HTML)
        self.assertIn("grid-column:1 / -1; grid-row:span 3;", HTML)
        self.assertIn('class="theme-stock-inline-chart resizable-box"', HTML)
        self.assertIn('data-resize-id="theme-stock-inline-chart"', HTML)
        self.assertIn('id="themeChartLogScale"', HTML)
        self.assertIn('id="themeChartCrosshair"', HTML)
        self.assertIn('id="themeChartVolume"', HTML)
        self.assertIn('id="themeChartPeriodSelect"', HTML)
        self.assertIn('id="themeChartScopeSelect"', HTML)
        self.assertIn('id="themeChartMaMenuButton"', HTML)
        self.assertIn('id="themeChartVisibleOptions"', HTML)
        self.assertIn('id="themeStockInlineVolumeResize"', HTML)
        self.assertIn("function readThemeChartSettings", HTML)
        self.assertIn("function collectThemeChartSettingsState", HTML)
        self.assertIn("function selectThemeChartPeriod", HTML)
        self.assertIn("function selectThemeChartVisible", HTML)
        self.assertIn("function updateThemeStockInlineChartGridSpan", HTML)
        self.assertIn("chart: collectThemeChartSettingsState()", HTML)
        self.assertIn("themeChart.volumeRatio", HTML)
        self.assertIn('if (box.id === "themeStockInlineChartPanel"', HTML)
        self.assertIn('id="themeStockInlineChart"', HTML)
        self.assertIn('fetch(`/api/chart?symbol=${encodeURIComponent(code)}', HTML)
        self.assertIn('drawHukePreviewChart(state.row, "themeStockInlineChart", themeChartRangeValue(), themeChartPeriodValue()', HTML)
        self.assertIn("rowWithLivePreviewChart({code, name, chart: {}}", HTML)
        self.assertIn("themeChart: {code: \"\", name: \"\", loading: false, error: \"\", row: null, chart: null}", HTML)
        self.assertNotIn('$("chartPanel").scrollIntoView', HTML)
        self.assertIn("function refreshThemeQuoteRows", HTML)
        self.assertIn("function refreshThemeQuoteBatch", HTML)
        self.assertIn("function mergeThemeQuoteRows", HTML)
        self.assertIn("/api/theme-quotes/batch", HTML)
        self.assertIn("const themeQuoteHydratedKeys = new Set();", HTML)
        self.assertIn("function selectedThemeQuoteKeys", HTML)
        self.assertIn("function hydrateSelectedThemeQuotes", HTML)
        self.assertIn("시세 조회 중입니다.", HTML)
        self.assertIn("options.render !== false", HTML)
        # 최초 진입은 캐시 활용(forceFresh: false)으로 빠르게, 신선도는 realtime 폴링이 담당.
        self.assertIn("refreshSelectedThemeQuotes(themeMap, selected, sector, {forceFresh: false, render: false})", HTML)
        self.assertIn("const latestThemeMap = hukeState.payload?.theme_map || themeMap;", HTML)
        self.assertIn("mergeThemeQuoteRows(latestThemeMap, item.theme, item.rows)", HTML)
        self.assertIn('if (hukeState.selectedTheme === selected) {', HTML)
        self.assertNotIn('if (hukeState.tab === "theme" && hukeState.selectedTheme === selected) {', HTML)
        self.assertIn("new URLSearchParams({theme: themeName})", HTML)
        self.assertIn('params.set("refresh", "1")', HTML)
        self.assertIn("function refreshThemeRealtime", HTML)
        self.assertIn("let themeMapReloading = false;", HTML)
        self.assertIn("function displayedThemeQuoteKeys", HTML)
        self.assertIn("function refreshDisplayedThemeQuotes", HTML)
        self.assertIn("function renderThemeMapLoading", HTML)
        self.assertIn('renderThemeMapLoading("테마 실시간 시세 조회 중입니다.");', HTML)
        self.assertIn("function reloadThemeMapWithQuotes", HTML)
        self.assertIn("loadHukeTerminal({forceFresh: Boolean(options.forceFresh), render: false})", HTML)
        self.assertIn("await refreshDisplayedThemeQuotes(themeMap, {forceFresh: Boolean(options.forceFresh)})", HTML)
        self.assertIn('await reloadThemeMapWithQuotes({forceFresh: true});', HTML)
        # 등락률/거래대금(활성 테마) 60초, 전체 sweep+수급 5분으로 주기 분리.
        self.assertIn("const themeRealtimeIntervalMs = 60000", HTML)
        self.assertIn("const themeSweepIntervalMs = 300000", HTML)
        self.assertIn("function refreshThemeSweep", HTML)
        self.assertIn("if (!themeSweepTimer) themeSweepTimer = setInterval(refreshThemeSweep, themeSweepIntervalMs)", HTML)
        self.assertIn('themeSupplyLoadedTheme = "";  // 수급 캐시 무효화 후 현재 테마 재조회', HTML)
        self.assertIn("function themeLiveSectorRow", HTML)
        self.assertIn("quote_collected_at", HTML)
        self.assertIn("function themeDisplaySectors", HTML)
        self.assertIn("function renderThemeList", HTML)
        self.assertIn("function setThemeDisplay", HTML)
        self.assertIn("function selectHukeTheme", HTML)
        self.assertNotIn("refreshSelectedThemeQuotes(themeMap, selected, sector);", HTML)
        self.assertIn("ensureThemeRealtimeTimer();\n        refreshThemeRealtime({forceFresh: true});", HTML)
        self.assertNotIn("renderThemeMap(hukeState.payload?.theme_map || {});\n      refreshThemeRealtime({forceFresh: true});", HTML)
        self.assertIn('data-theme-name="${escapeHtml(row.name)}"', HTML)
        self.assertIn('data-theme-draggable="true" data-theme-name="${escapeHtml(row.name)}"', HTML)
        self.assertIn('const themeOrderKey = "krStockAgent.themeOrder"', HTML)
        self.assertIn('const themeSortKey = "krStockAgent.themeSort"', HTML)
        self.assertIn("function orderedThemeSectors", HTML)
        self.assertIn("function saveThemeOrderFromGrid", HTML)
        self.assertIn("function findThemePointerTarget", HTML)
        self.assertIn("function finishThemePointerDrag", HTML)
        self.assertIn('addEventListener("pointerdown"', HTML)
        self.assertIn('addEventListener("pointermove"', HTML)
        self.assertIn('addEventListener("dragstart"', HTML)
        self.assertIn('addEventListener("dragover"', HTML)
        self.assertIn('class="theme-stock-cell ${tone}${chartClass}"', HTML)
        self.assertIn(".theme-stock-cell strong { display:block; font-size:var(--fs-lg);", HTML)
        self.assertIn(".theme-stock-cell small { display:block; margin-top:6px; color:#e3e9f2; font-size:var(--fs-sm);", HTML)
        self.assertIn("const capText = hukeMarketCap(row.marketCap);", HTML)
        self.assertIn("const detail = capText ? `${price} · 시총 ${capText}` : price;", HTML)
        self.assertNotIn('const detail = `${code || "대표"} · ${price}`;', HTML)
        self.assertIn("const themeFlowInvestors", HTML)
        self.assertIn("function themeFlowRowByCodeMap", HTML)
        self.assertIn("function themeStockFlowHtml", HTML)
        self.assertIn("if (!flowRow?.flow_exact)", HTML)
        self.assertIn("수급 확인 필요", HTML)
        self.assertIn("function themeStockFlowAmountText", HTML)
        self.assertIn("function themeStockFlowText", HTML)
        self.assertIn("theme-stock-flow", HTML)
        self.assertIn("theme-stock-flow-segment", HTML)
        self.assertIn("theme-stock-flow-divider", HTML)
        # 라벨(프로그램/외국인/기관/개인)은 무채색, 값(~주(~억))만 방향별 색(매수 빨강/매도 파랑/0 회색).
        self.assertIn(".theme-stock-flow-segment .flow-label { color:#94a3b8; }", HTML)
        self.assertIn(".theme-stock-flow-segment.hot .flow-value { color:#f87171; }", HTML)
        self.assertIn(".theme-stock-flow-segment.cold .flow-value { color:#60a5fa; }", HTML)
        self.assertIn(".theme-stock-flow-segment.neutral .flow-value { color:#cbd5e1; }", HTML)
        self.assertIn('<span class="flow-label">', HTML)
        self.assertIn('<span class="flow-value">', HTML)
        self.assertNotIn("font-size:var(--fs-2xs); font-weight:800;", HTML)
        self.assertNotIn("수급 -", HTML)
        self.assertIn("font-size:var(--fs-2xs); font-weight:500;", HTML)
        self.assertIn("flowMetricAmountEok(metric, flowRow, key)", HTML)
        self.assertIn('return "금액 확인";', HTML)
        self.assertNotIn('return "-억";', HTML)
        self.assertIn('const qtyText = item.qty === null ? "-주" : hukeFormatSigned(item.qty, "주");', HTML)
        self.assertIn("`${item.fullLabel} ${qtyText}(${amountText})`", HTML)
        self.assertIn('["program", "프로그램"]', HTML)
        self.assertNotIn('["program", "프", "프로그램"]', HTML)
        self.assertNotIn("hukeFormatSignedCompact", HTML)
        self.assertNotIn(".theme-stock-flow-segment + .theme-stock-flow-segment::before", HTML)
        self.assertNotIn(".theme-stock-flow { display:grid; grid-template-columns:repeat(2, minmax(0, 1fr));", HTML)
        self.assertNotIn("border-radius:999px; padding:2px 4px; background:rgba(2,6,23,.34);", HTML)
        self.assertIn('id="flowRankRows"', HTML)
        self.assertIn('id="flowBadge"', HTML)
        self.assertIn('id="flowCacheLabel"', HTML)
        self.assertIn('id="flowSearch"', HTML)
        self.assertIn('data-flow-investor="program"', HTML)
        self.assertIn('data-flow-investor="foreign"', HTML)
        self.assertIn('data-flow-investor="institution"', HTML)
        self.assertIn('data-flow-investor="individual"', HTML)
        self.assertIn('data-flow-basis="quantity"', HTML)
        self.assertIn('data-flow-basis="amount"', HTML)
        # 표 컬럼 개편: 대비 제거 + 거래량·전일 거래량, 수급 컬럼은 선택 투자자에 따라 동적.
        self.assertIn('<th>거래량</th>', HTML)
        self.assertIn('<th>전일 거래량</th>', HTML)
        self.assertIn("flowHasNumber(metric.volume)", HTML)      # 거래량은 ka10059 metric에서
        self.assertIn("metric.prev_volume", HTML)
        self.assertNotIn('id="flowQuantityHead"', HTML)
        self.assertNotIn('id="flowTrendHead"', HTML)
        # 수급 컬럼 동적화: 콤보=합계+각 멤버, 단일=5주체(외국인/기관/개인/연기금/프로그램). + 거래대금 컬럼.
        self.assertIn("function flowSupplyColumns", HTML)
        self.assertIn("flowInvestorMeta[investor].label + \" 합계\"", HTML)  # 콤보 합계 컬럼
        self.assertIn('["foreign", "institution", "individual", "pension", "program"].map', HTML)  # 단일 5주체(개인 포함)
        self.assertIn('id="flowHeadRow"', HTML)                  # 동적 재구성 대상
        self.assertIn('<th>거래대금</th>', HTML)
        self.assertIn("metric.trade_value", HTML)                # 거래대금은 ka10059 acc_trde_prica
        self.assertNotIn('id="flowForeignHead"', HTML)
        self.assertNotIn('id="flowInstHead"', HTML)
        self.assertIn("function flowMetricQuantity", HTML)
        self.assertIn("function flowMetricAmountEok", HTML)
        self.assertIn("function flowFormatBasisValue", HTML)
        self.assertIn("function flowMetricRatio", HTML)
        self.assertIn("function activeFlowInvestor", HTML)
        self.assertIn("function activeFlowBasis", HTML)
        self.assertIn("function industryFlowValueText", HTML)
        self.assertIn('data-flow-period="1d"', HTML)
        self.assertIn('data-flow-period="120d"', HTML)
        # 250D는 ka10059가 ~100거래일만 줘서 120D와 사실상 동일(중복) → 제거.
        self.assertNotIn('data-flow-period="250d"', HTML)
        self.assertIn('data-flow-side="all"', HTML)
        self.assertIn('data-flow-sort="ratio"', HTML)
        self.assertIn("function filteredFlowRows", HTML)
        self.assertIn("function flowPeriodMetric", HTML)
        self.assertIn('id="preferredTotal"', HTML)
        self.assertIn('id="preferredCalculable"', HTML)
        self.assertIn('id="preferredExpanded"', HTML)
        self.assertIn('id="preferredMissing"', HTML)
        self.assertIn('id="preferredRows"', HTML)
        self.assertIn('id="preferredSearch"', HTML)
        self.assertIn('id="preferredSearch" placeholder="종목명/코드 검색"', HTML)
        self.assertNotIn('placeholder="삼성전자 / 005935"', HTML)
        self.assertIn('id="preferredShowMissing"', HTML)
        self.assertIn('id="preferredRefresh"', HTML)
        self.assertIn('data-preferred-filter="market"', HTML)
        self.assertIn('data-preferred-filter="sort"', HTML)
        self.assertIn('data-preferred-filter="quality"', HTML)
        self.assertIn('data-preferred-filter="spread"', HTML)
        self.assertIn('data-preferred-filter="value"', HTML)
        self.assertIn("function renderPreferredShares", HTML)
        self.assertIn("function preferredMatchesFilter", HTML)
        self.assertIn("data-preferred-analyze", HTML)
        self.assertIn('id="discoveryList"', HTML)
        self.assertIn('id="conditionBuilder"', HTML)
        self.assertIn('id="chartConditionResults"', HTML)
        self.assertIn('id="conditionPreviewChart"', HTML)
        self.assertIn('id="chartAnalyzed"', HTML)
        self.assertIn('id="chartAnalyzeHome"', HTML)
        self.assertIn('data-chart-filter="style"', HTML)
        self.assertIn('data-chart-operator="and"', HTML)
        self.assertIn("function chartConditionRows", HTML)
        self.assertIn("function chartConditionPeriod", HTML)
        self.assertIn("function chartRangeBars", HTML)
        self.assertIn("function chartConditionCandleAdjustment", HTML)
        self.assertIn("function aggregatePreviewCandlesToWeekly", HTML)
        self.assertIn("period=${encodeURIComponent(chartPeriod)}", HTML)
        self.assertIn("drawHukePreviewChart(active, \"conditionPreviewChart\", state.range, previewPeriod, {settings: chartAnalysisChartSettings})", HTML)
        self.assertIn("const discoveryPreviewChartCache = new Map()", HTML)
        self.assertIn("function loadDiscoveryPreviewChart", HTML)
        self.assertIn("function rowWithLivePreviewChart", HTML)
        self.assertIn("/api/chart?symbol=${encodeURIComponent(code)}", HTML)
        self.assertIn('loadDiscoveryPreviewChart(active, "hukePreviewChart"', HTML)
        self.assertIn('loadDiscoveryPreviewChart(active, "conditionPreviewChart"', HTML)
        self.assertIn("function activeChartConditionRow", HTML)
        self.assertIn("/api/huke-terminal", HTML)
        self.assertIn("function loadHukeTerminal", HTML)
        self.assertIn("renderHukeTerminal(data)", HTML)
        self.assertIn('const hukeState = {', HTML)
        self.assertIn('tab: "home"', HTML)
        self.assertIn('preferred: {market: "all"', HTML)
        self.assertIn('$("hukeTerminal").classList.toggle("hidden", hukeState.tab === "home")', HTML)
        self.assertNotIn("terminalReturnBar", HTML)
        self.assertNotIn("terminalActiveLabel", HTML)
        self.assertNotIn("현재 화면 ·", HTML)
        self.assertIn('$("brandHomeShortcut").addEventListener("click", () => hukeSetTab("home"))', HTML)
        self.assertIn(".market-index-card.is-active", HTML)
        self.assertIn('id="marketIndexLogScale"', HTML)
        self.assertIn('id="marketIndexCrosshair"', HTML)
        self.assertIn('id="marketIndexVolume"', HTML)
        self.assertIn('id="marketIndexMaMenuButton"', HTML)
        self.assertIn('id="marketIndexVisibleMenuButton"', HTML)
        self.assertIn('id="marketIndexVisible"', HTML)
        self.assertIn('data-market-visible-count="30"', HTML)
        self.assertIn('data-market-visible-count="60"', HTML)
        self.assertNotIn('id="marketIndexReset"', HTML)
        self.assertNotIn('id="marketIndexTargetSelect"', HTML)
        self.assertIn('id="marketIndexPeriodSelect"', HTML)
        self.assertIn('id="marketIndexScopeSelect"', HTML)
        self.assertIn('id="marketIndexIntervalSelect"', HTML)
        self.assertIn('value="1m">1분봉</option>', HTML)
        self.assertIn('value="5m">5분봉</option>', HTML)
        self.assertIn('value="15m">15분봉</option>', HTML)
        self.assertIn('value="60m">60분봉</option>', HTML)
        self.assertIn('value="1wk">주봉</option>', HTML)
        self.assertIn('value="1mo">월봉</option>', HTML)
        self.assertIn("/api/market-chart", HTML)
        self.assertIn("marketIndexIntervalOptions", HTML)
        self.assertIn("marketIndexPeriodOptions", HTML)
        self.assertIn("marketIndexSettingsById", HTML)
        self.assertIn("activeMarketIndexId", HTML)
        self.assertIn("function syncMarketIndexControls", HTML)
        self.assertIn("function updateActiveMarketIndexCard", HTML)
        self.assertIn('card.addEventListener("click", () => setActiveMarketIndexId(id))', HTML)
        self.assertIn('canvas.addEventListener("mousedown", event => {', HTML)
        self.assertIn("function collectMarketIndexSettingsState", HTML)
        self.assertIn("marketIndexFetchPlans", HTML)
        self.assertIn("marketIndexCacheKey", HTML)
        self.assertIn("function readMarketIndexCache", HTML)
        self.assertIn("function writeMarketIndexCacheEntry", HTML)
        self.assertIn("function renderCachedMarketIndexCharts", HTML)
        self.assertIn("function buildMarketIndexPayloadFromResponses", HTML)
        self.assertIn("이전 증시 차트 보여주는 중", HTML)
        self.assertIn("marketIndexAutoRefreshMs = 1000", HTML)
        self.assertIn("marketIndexSyncRefreshMs = 15000", HTML)
        self.assertIn("marketIndexTickTimer", HTML)
        self.assertIn("marketIndexTickInFlight", HTML)
        self.assertIn("marketIndexTickWarned", HTML)
        self.assertIn("function marketIndexShouldAutoRefresh", HTML)
        self.assertIn("function fetchMarketIndexTick", HTML)
        self.assertIn("function applyMarketIndexTickPayload", HTML)
        self.assertIn("function applyMarketIndexTickItem", HTML)
        self.assertIn("/api/market-chart/tick", HTML)
        self.assertIn("function refreshMarketIndexChartsNow", HTML)
        self.assertIn("function startMarketIndexAutoRefresh", HTML)
        self.assertIn('params.set("fresh", "1")', HTML)
        self.assertIn("setInterval(fetchMarketIndexTick, marketIndexAutoRefreshMs)", HTML)
        self.assertIn("setInterval(refreshMarketIndexChartsNow, marketIndexSyncRefreshMs)", HTML)
        self.assertIn('document.addEventListener("visibilitychange"', HTML)
        self.assertIn("startMarketIndexAutoRefresh()", HTML)
        self.assertIn("loadMarketIndexCharts({forceFresh: true, quiet: true})", HTML)
        self.assertIn("marketIndexRangeForInterval", HTML)
        self.assertIn("marketIndexSettings", HTML)
        self.assertIn("readMarketIndexSettings", HTML)
        self.assertIn("selectMarketIndexVisible", HTML)
        self.assertIn("marketIndexMovingAverage", HTML)
        self.assertIn("function marketIndexMaxVisibleForWidth", HTML)
        self.assertIn("function marketIndexMaxVisibleForWidth(plotW, total, id = activeMarketIndexId)", HTML)
        self.assertIn("return marketIndexDefaultVisibleCount(total, id);", HTML)
        self.assertIn("clampMarketIndexView(view, total, plotW, id)", HTML)
        self.assertIn("marketIndexMaxVisibleForWidth(plotW, total, id)", HTML)
        self.assertIn("ensureMarketIndexView(id, allCandles, plotW)", HTML)
        self.assertIn("function drawMarketIndexChart", HTML)
        self.assertIn("function updateMarketIndexCrosshair", HTML)
        self.assertIn("function zoomMarketIndexWheel", HTML)
        self.assertIn("addEventListener(\"wheel\", event => zoomMarketIndexWheel(event, id), {passive: false})", HTML)
        self.assertNotIn("function drawMarketIndexLine", HTML)
        self.assertIn("function setupCanvasPixels", HTML)
        self.assertIn("ctx.imageSmoothingEnabled = false", HTML)
        self.assertIn("const bodyX = crispRect(x - bodyW / 2, scaleX)", HTML)
        self.assertIn("ctx.fillRect(bodyX, bodyY, bodyWidth, bodyHeight)", HTML)
        self.assertIn("settings.logScale", HTML)
        self.assertIn("settings.volume", HTML)
        self.assertIn("marketIndexSettingsFor(id).crosshair", HTML)
        self.assertIn("data-market-visible-count", HTML)
        self.assertIn('["30", "60", "120", "240", "300", "600", "all"]', HTML)
        self.assertIn("marketIndexMA60", HTML)
        self.assertIn("거래량 ${formatVolume(candle.volume)}", HTML)
        self.assertIn("function loadMarketIndexCharts", HTML)

    def test_price_chart_lwc_migration_wired_with_canvas_fallback(self):
        # Phase 1: 메인 priceChart를 TradingView Lightweight Charts로 이관하되 캔버스 폴백을 유지한다.
        # CDN 스크립트 태그 존재 (오프라인/차단 시 window.LightweightCharts 미정의 → 폴백)
        self.assertIn("cdn.jsdelivr.net/npm/lightweight-charts@4", HTML)
        self.assertIn("lightweight-charts.standalone.production.js", HTML)
        # LWC 컨테이너 + 크로스헤어 레전드 오버레이 존재 (기존 canvas#priceChart는 폴백용으로 보존)
        self.assertIn('id="priceChartLwc"', HTML)
        self.assertIn('id="priceChartLwcLegend"', HTML)
        self.assertIn('<canvas id="priceChart"></canvas>', HTML)
        self.assertIn("function drawChart", HTML)
        # 폴백 가드: window.LightweightCharts 미로드 또는 렌더 실패 시 캔버스로 복귀
        self.assertIn("window.LightweightCharts", HTML)
        self.assertIn("function lwcAvailable", HTML)
        self.assertIn("function renderPriceLwc", HTML)
        self.assertIn("restoreCanvasChartVisibility", HTML)
        self.assertIn("lwcDisabled = true", HTML)
        # drawChart 진입점에서 LWC 우선, 실패 시 캔버스 폴백
        self.assertLess(HTML.index("function drawChart(period)"), HTML.index("restoreCanvasChartVisibility();\n      const item = chartPayload.periods"))
        # 캔들 series (한국장 관례: 상승 빨강/하락 파랑) + 거래량 + 크로스헤어 구독
        self.assertIn("addCandlestickSeries", HTML)
        self.assertIn("addHistogramSeries", HTML)
        self.assertIn("subscribeCrosshairMove", HTML)
        # 분봉=UNIX 초, 일봉 이상=business day 변환 규칙
        self.assertIn("Date.UTC(y, mo - 1, d, h, mi, s)", HTML)
        self.assertIn("function lwcTimeForCandle", HTML)

    def test_build_market_index_chart_payload_parses_tradingview_index_charts(self):
        requested: list[tuple[str, str, int, str]] = []

        def fake_fetcher(*, symbol: str, interval: str, count: int, range_: str) -> dict[str, object]:
            requested.append((symbol, interval, count, range_))
            if symbol == "KRX:KOSPI200":
                close_base = 100.0
            elif symbol == "KRX:KOSDAQ150":
                close_base = 700.0
            else:
                close_base = 16000.0
            return {
                "symbol_meta": {
                    "exchange": "KRX",
                    "session": "regular",
                    "currency_code": "KRW",
                },
                "quote_meta": {"v": {"prev_close_price": close_base, "currency_code": "KRW", "exchange": "KRX"}},
                "series": [
                    {"i": 0, "v": [1780000000, close_base, close_base + 3, close_base - 2, close_base + 1, 1000]},
                    {"i": 1, "v": [1780086400, close_base + 1, close_base + 4, close_base - 1, close_base + 2, 2000]},
                ],
            }

        payload = build_market_index_chart_payload(range_="bad-range", interval="bad-interval", fetcher=fake_fetcher)

        self.assertEqual(payload["source"], "tradingview_chart")
        self.assertEqual(payload["range"], "6mo")
        self.assertEqual(payload["interval"], "1d")
        self.assertEqual([item["id"] for item in payload["items"]], ["kospi", "kosdaq", "nasdaq"])
        self.assertEqual([item["label"] for item in payload["items"]], ["코스피200", "코스닥150", "나스닥"])
        self.assertEqual([item["symbol"] for item in payload["items"]], ["KRX:KOSPI200", "KRX:KOSDAQ150", "NASDAQ:IXIC"])
        self.assertEqual(payload["warnings"], [])
        self.assertEqual(requested[0], ("KRX:KOSPI200", "D", 180, "6mo"))
        self.assertEqual(requested[1], ("KRX:KOSDAQ150", "D", 180, "6mo"))
        self.assertEqual(requested[2], ("NASDAQ:IXIC", "D", 180, "6mo"))
        self.assertEqual(payload["items"][0]["summary"]["close"], 102.0)
        self.assertEqual(payload["items"][0]["summary"]["change_pct"], 0.99)
        self.assertEqual(payload["items"][0]["summary"]["candle_count"], 2)
        self.assertEqual(payload["items"][1]["summary"]["close"], 702.0)
        self.assertEqual(payload["items"][2]["summary"]["close"], 16002.0)

        requested.clear()
        monthly_payload = build_market_index_chart_payload(range_="2y", interval="1mo", fetcher=fake_fetcher)
        self.assertEqual(monthly_payload["range"], "2y")
        self.assertEqual(monthly_payload["interval"], "1mo")
        self.assertTrue(all(item[1] == "M" for item in requested))

        monthly = web_ui._aggregate_index_chart_to_monthly(
            {
                "symbol": "KRX:KOSPI200",
                "exchange": "KRX",
                "candles": [
                    {"time": "20260504", "open": 100, "high": 110, "low": 90, "close": 105, "volume": 10},
                    {"time": "20260511", "open": 106, "high": 112, "low": 101, "close": 108, "volume": 20},
                    {"time": "20260601", "open": 120, "high": 130, "low": 118, "close": 125, "volume": None},
                ],
                "summary": {},
            }
        )
        self.assertEqual(monthly["aggregation"], "weekly_to_monthly")
        self.assertEqual([candle["time"] for candle in monthly["candles"]], ["202605", "202606"])
        self.assertEqual(monthly["candles"][0]["open"], 100)
        self.assertEqual(monthly["candles"][0]["high"], 112)
        self.assertEqual(monthly["candles"][0]["low"], 90)
        self.assertEqual(monthly["candles"][0]["close"], 108)
        self.assertEqual(monthly["candles"][0]["volume"], 30)
        self.assertEqual(monthly["summary"]["latest_label"], "26/06")
        self.assertEqual(monthly["summary"]["previous_close"], 108)

        requested.clear()
        minute_payload = build_market_index_chart_payload(range_="1d", interval="1m", fetcher=fake_fetcher)
        self.assertEqual(minute_payload["range"], "1d")
        self.assertEqual(minute_payload["interval"], "1m")
        self.assertTrue(all(item[1] == "1" for item in requested))
        self.assertEqual(len(minute_payload["items"][0]["candles"][0]["time"]), 12)

    def test_build_market_index_tick_payload_parses_tradingview_quotes(self):
        def fake_fetcher(*, symbols: list[str]) -> dict[str, object]:
            rows: dict[str, object] = {}
            for idx, symbol in enumerate(symbols):
                base = 100.0 + idx * 1000
                rows[symbol] = {
                    "n": symbol,
                    "s": "ok",
                    "v": {
                        "lp": base + 2.25,
                        "prev_close_price": base,
                        "ch": 2.25,
                        "chp": 2.25,
                        "lp_time": 1780000000 + idx,
                        "volume": 1234 + idx,
                        "exchange": "KRX" if symbol.startswith("KRX:") else "NASDAQ",
                        "currency_code": "KRW" if symbol.startswith("KRX:") else "USD",
                        "open_price": base + 1,
                    },
                }
            return rows

        payload = build_market_index_tick_payload(fetcher=fake_fetcher)

        self.assertEqual(payload["source"], "tradingview_quote")
        self.assertEqual([item["id"] for item in payload["items"]], ["kospi", "kosdaq", "nasdaq"])
        self.assertEqual([item["symbol"] for item in payload["items"]], ["KRX:KOSPI200", "KRX:KOSDAQ150", "NASDAQ:IXIC"])
        self.assertEqual(payload["warnings"], [])
        self.assertEqual(payload["items"][0]["summary"]["close"], 102.25)
        self.assertEqual(payload["items"][0]["summary"]["previous_close"], 100.0)
        self.assertEqual(payload["items"][0]["summary"]["volume"], 1234)
        self.assertEqual(len(payload["items"][0]["summary"]["latest_time"]), 12)
        self.assertEqual(payload["items"][2]["currency"], "USD")

    def test_market_index_tick_cached_returns_empty_fallback_when_quote_and_cache_fail(self):
        with web_ui._MARKET_INDEX_TICK_LOCK:
            web_ui._MARKET_INDEX_TICK_CACHE.clear()
        with web_ui._MARKET_INDEX_CACHE_LOCK:
            web_ui._MARKET_INDEX_CACHE.clear()

        with (
            patch("src.web_ui._read_market_index_disk_cache", return_value={}),
            patch("src.web_ui.build_market_index_tick_payload", side_effect=EOFError("closed")),
        ):
            payload = web_ui.build_market_index_tick_payload_cached()

        self.assertEqual(payload["source"], "tradingview_quote_unavailable")
        self.assertEqual(payload["cache"]["fallback"], "empty")
        self.assertEqual(len(payload["items"]), len(web_ui.MARKET_INDEX_SPECS))
        self.assertTrue(payload["warnings"])

    def test_build_chart_live_payload_can_fetch_tick_without_llm_analysis(self):
        chart_bundle = {
            "source": "kiwoom_chart",
            "symbol": "005930",
            "minute_scope": "1",
            "default_period": "minute",
            "periods": {
                "minute": {
                    "api_id": "ka10080",
                    "label": "1분봉",
                    "status": "ok",
                    "row_count": 1,
                    "collected_at": "2026-05-28T14:30:00+09:00",
                    "summary": {"close": 295000},
                    "candles": [{"time": "20260528143000", "label": "05/28 14:30", "open": 294000, "high": 295000, "low": 294000, "close": 295000, "volume": 100}],
                }
            },
            "collected_at": "2026-05-28T14:30:00+09:00",
        }
        quote_bundle = {
            "source": "kiwoom_venue_quote",
            "symbol": "005930",
            "best": {
                "source_type": "ka10001",
                "symbol": "005930",
                "item": "005930_AL",
                "venue": "SOR",
                "name": "삼성전자",
                "current_price": 295000,
                "change_pct": -3.91,
                "collected_at": "2026-05-28T14:30:01+09:00",
                "raw_basic": {"trde_qty": "42813337"},
            },
            "warnings": [],
        }
        with (
            patch("src.kr.kiwoom.client.build_kiwoom_data_client", return_value=object()),
            patch("src.kr.kiwoom.charts.fetch_kiwoom_chart_bundle", return_value=chart_bundle) as chart_mock,
            patch("src.kr.kiwoom.quotes.fetch_kiwoom_venue_quote_bundle", return_value=quote_bundle) as quote_mock,
        ):
            payload = build_chart_live_payload("005930", minute_scope="1", chart_visible_count="600")

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["minute_scope"], "1")
        self.assertEqual(payload["daily_scope"], "1")
        self.assertEqual(payload["chart_venue"], "SOR")
        self.assertEqual(payload["chart_visible_count"], "600")
        self.assertEqual(payload["chart"]["periods"]["minute"]["label"], "1분봉")
        self.assertEqual(payload["tick"]["current_price"], 295000)
        self.assertEqual(payload["tick"]["venue"], "SOR")
        self.assertEqual(payload["tick"]["accumulated_volume"], 42813337)
        chart_mock.assert_called_once()
        self.assertEqual(chart_mock.call_args.kwargs["daily_scope"], "1")
        self.assertEqual(chart_mock.call_args.kwargs["chart_venue"], "SOR")
        self.assertEqual(chart_mock.call_args.kwargs["max_candles"], "600")
        quote_mock.assert_called_once()
        self.assertEqual(quote_mock.call_args.kwargs["venues"], ("SOR",))

    def test_build_chart_live_payload_passes_daily_scope_for_daily_period(self):
        chart_bundle = {
            "source": "kiwoom_chart",
            "symbol": "005930",
            "minute_scope": "5",
            "daily_scope": "3",
            "default_period": "daily",
            "periods": {
                "daily": {
                    "api_id": "ka10081",
                    "label": "3일봉",
                    "scope": "3",
                    "status": "ok",
                    "row_count": 3,
                    "collected_at": "2026-05-28T14:30:00+09:00",
                    "summary": {"close": 295000},
                    "candles": [{"time": "20260528", "label": "05/26~05/28", "open": 290000, "high": 300000, "low": 280000, "close": 295000, "volume": 1000}],
                }
            },
            "collected_at": "2026-05-28T14:30:00+09:00",
        }
        quote_bundle = {
            "source": "kiwoom_venue_quote",
            "symbol": "005930",
            "best": {"symbol": "005930", "venue": "SOR", "current_price": 295000, "collected_at": "2026-05-28T14:30:01+09:00"},
            "warnings": [],
        }
        with (
            patch("src.kr.kiwoom.client.build_kiwoom_data_client", return_value=object()),
            patch("src.kr.kiwoom.charts.fetch_kiwoom_chart_bundle", return_value=chart_bundle) as chart_mock,
            patch("src.kr.kiwoom.quotes.fetch_kiwoom_venue_quote_bundle", return_value=quote_bundle),
        ):
            payload = build_chart_live_payload("005930", period="daily", daily_scope="3", chart_venue="NXT")

        self.assertEqual(payload["daily_scope"], "3")
        self.assertEqual(payload["chart_venue"], "NXT")
        self.assertEqual(payload["period"], "daily")
        self.assertEqual(payload["chart"]["periods"]["daily"]["label"], "3일봉")
        self.assertEqual(chart_mock.call_args.kwargs["periods"], ("daily",))
        self.assertEqual(chart_mock.call_args.kwargs["daily_scope"], "3")
        self.assertEqual(chart_mock.call_args.kwargs["chart_venue"], "NXT")

    def test_async_analysis_job_returns_partial_then_result(self):
        evidence = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))

        job = start_ui_analysis_job(
            {
                "query": "005930",
                "symbols": ["005930"],
                "mode": "krx_agent_analyze",
                "analysis_engine": "legacy",
                "evidence": evidence,
                "use_llm_router": False,
                "use_live_symbol_search": False,
            }
        )

        self.assertIn("job_id", job)
        self.assertIn("partial", job)
        deadline = time.time() + 5
        state = job
        while time.time() < deadline:
            state = get_ui_analysis_job(job["job_id"]) or {}
            if state.get("status") in {"done", "error"}:
                break
            time.sleep(0.05)
        self.assertEqual(state.get("status"), "done")
        self.assertEqual(state["result"]["stock_header"]["symbol"], "005930")
        self.assertEqual(state["result"]["stock_header"]["price_display"], "73,500원")

    def test_cancel_ui_analysis_job_marks_active_job_without_losing_partial(self):
        job_id = "unit-cancel-job"
        with web_ui._JOBS_LOCK:
            web_ui._JOBS[job_id] = {
                "job_id": job_id,
                "status": "queued",
                "message": "분석 대기 중",
                "partial": {"is_partial": True, "job_status": "queued", "summary": "preview"},
                "created_at": time.time(),
                "updated_at": time.time(),
            }

        canceled = cancel_ui_analysis_job(job_id)

        assert canceled is not None
        self.assertEqual(canceled["status"], "canceled")
        self.assertTrue(canceled["cancel_requested"])
        self.assertEqual(canceled["message"], "분석 취소됨")
        self.assertEqual(canceled["partial"]["job_status"], "canceled")
        web_ui._set_job(job_id, status="done", message="", result={"ok": True})
        stored = get_ui_analysis_job(job_id)
        assert stored is not None
        self.assertEqual(stored["status"], "canceled")

    def test_cancel_ui_analysis_job_returns_none_for_missing_job(self):
        self.assertIsNone(cancel_ui_analysis_job("missing-job"))

    def test_invalid_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            build_ui_analysis({"query": "삼성", "mode": "bad"})


if __name__ == "__main__":
    unittest.main()
