from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from src.web_ui import HTML, build_stock_header, build_supply_summary, build_ui_analysis, get_ui_analysis_job, project_ui_response, start_ui_analysis_job


FIXTURE = Path(__file__).resolve().parents[1] / "kr_trading_agents_ext" / "fixtures" / "sample_evidence.json"


class WebUITests(unittest.TestCase):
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

        payload = project_ui_response(raw)

        self.assertEqual(payload["analysis_engine"], "llm")
        self.assertEqual(payload["llm_status"], "ok")
        self.assertEqual(payload["decision"]["evidence"], ["수급 확인 [flow.foreign.qty]"])
        self.assertEqual(payload["decision"]["risk_level"], "medium")
        self.assertEqual(payload["stock_header"]["symbol"], "005930")
        rule = payload["short_term_rule_summary"][0]
        self.assertEqual(rule["good_reasons"], ["거래대금 확인"])
        self.assertEqual(rule["bad_or_missing_reasons"], ["돌파 유지 부족"])
        self.assertNotIn("market.trading_value", json.dumps(rule, ensure_ascii=False))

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

            build_ui_analysis({"query": "삼성전기 단타 관점"})

        request_payload = json.loads(response_mock.call_args.args[0])
        self.assertEqual(request_payload["request"], "삼성전기 단타 관점")
        self.assertEqual(request_payload["analysis_engine"], "llm")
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

    def test_html_wires_analyze_endpoint(self):
        self.assertIn("/api/analyze", HTML)
        self.assertIn("/api/analyze/job", HTML)
        self.assertIn("async: true", HTML)
        self.assertIn("단기 매매기법별 기준근거", HTML)
        self.assertIn("<h2>수급</h2>", HTML)
        self.assertIn("supplyCards", HTML)
        self.assertIn("stockHeader", HTML)
        self.assertIn("stockPrice", HTML)
        self.assertIn("stockChange", HTML)
        self.assertIn("stockMeta", HTML)
        self.assertIn("검색", HTML)
        self.assertIn('setStatus("분석 중")', HTML)
        self.assertIn("<h2>정리</h2>", HTML)
        self.assertLess(HTML.index('<h2>수급</h2>'), HTML.index("<h2>정리</h2>"))
        self.assertIn("cleanDisplayText", HTML)
        self.assertIn('listHtml(decision.evidence, {stripRefs: true, empty: pending ? "분석 중" : "없음"})', HTML)
        self.assertIn("function renderPending()", HTML)
        self.assertIn("renderPending();", HTML)
        self.assertIn('<section id="result">', HTML)
        self.assertNotIn('<section id="result" class="hidden">', HTML)
        self.assertIn("cleanDisplayText(row.entry", HTML)
        self.assertIn("cleanDisplayText(row.exit", HTML)
        self.assertNotIn("실행 상태", HTML)
        self.assertNotIn('id="action"', HTML)
        self.assertNotIn("기법 수", HTML)
        self.assertNotIn("ruleCount", HTML)
        self.assertIn('id="mode" type="hidden" value="auto"', HTML)
        self.assertIn('id="query" value=""', HTML)
        self.assertIn("use_llm_router", HTML)
        self.assertNotIn("처리 방식", HTML)
        self.assertNotIn("분석 관점", HTML)
        self.assertNotIn("LLM 라우팅 후 원자료 수집", HTML)
        self.assertNotIn("주(금액) 기준", HTML)
        self.assertNotIn("추정금액", HTML)
        self.assertNotIn("routeText", HTML)
        self.assertNotIn("route.reason", HTML)
        self.assertNotIn("placeholder=", HTML)
        self.assertNotIn("종목명·종목코드·조건 입력", HTML)
        self.assertNotIn("자연어로 입력", HTML)
        self.assertNotIn('id="horizon"', HTML)
        self.assertNotIn("3대 수급", HTML)
        self.assertNotIn("자연어 요청", HTML)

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

    def test_invalid_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            build_ui_analysis({"query": "삼성", "mode": "bad"})


if __name__ == "__main__":
    unittest.main()

