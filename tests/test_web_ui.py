from __future__ import annotations

import json
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import src.web_ui as web_ui
from src.web_ui import HTML, build_chart_live_payload, build_stock_header, build_supply_history_payload, build_supply_recent_payload, build_supply_summary, build_ui_analysis, cancel_ui_analysis_job, get_ui_analysis_job, project_ui_response, start_ui_analysis_job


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
        self.assertEqual(payload["related_stock_caveats"], ["관련주는 후보 맵입니다."])
        self.assertEqual(payload["llm_trace"], ["flow_analyst", "portfolio_manager"])
        rule = payload["short_term_rule_summary"][0]
        self.assertEqual(rule["group"], "가격 돌파")
        self.assertEqual(rule["good_reasons"], ["거래대금 확인"])
        self.assertEqual(rule["bad_or_missing_reasons"], ["돌파 유지 부족"])
        self.assertNotIn("market.trading_value", json.dumps(rule, ensure_ascii=False))

    def test_llm_ui_does_not_expose_raw_related_universe_without_agent_judgment(self):
        evidence = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
        evidence["related_stock_context"] = {
            "status": "ok",
            "source": "config/krx_theme_universe.json",
            "items": [
                {
                    "symbol": "000660",
                    "code": "000660",
                    "name": "SK하이닉스",
                    "relationship": "same_theme",
                    "relation_strength": "high",
                }
            ],
            "notes": ["원본 테마 유니버스 후보"],
        }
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

        payload = project_ui_response(raw)

        self.assertEqual(payload["analysis_engine"], "llm")
        self.assertEqual(payload["related_stocks"], [])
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
            "flow_freshness": {
                "program": {"source": "ka90013", "data_date": "20260529"},
                "foreign": {"source": "ka10059", "data_date": "20260529"},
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
            "flow_freshness": {
                "program": {"source": "ka90013", "data_date": "20260529"},
                "foreign": {"source": "ka10059", "data_date": "20260529"},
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

    def test_html_wires_analyze_endpoint(self):
        self.assertIn("/api/analyze", HTML)
        self.assertIn("/api/analyze/job", HTML)
        self.assertIn("async: true", HTML)
        self.assertIn("<h2>매매 기법</h2>", HTML)
        self.assertIn("<h2>수급</h2>", HTML)
        self.assertIn("supplyCards", HTML)
        self.assertIn("stockHeader", HTML)
        self.assertIn("stockPrice", HTML)
        self.assertIn("stockChange", HTML)
        self.assertIn("stockMeta", HTML)
        self.assertNotIn('id="minuteScope"', HTML)
        self.assertIn("chart_minute_scope", HTML)
        self.assertIn("chart_daily_scope", HTML)
        self.assertIn("chart_venue", HTML)
        self.assertIn('let selectedChartVenue = "SOR"', HTML)
        self.assertIn("chartVenueValue", HTML)
        self.assertIn('id="chartVisible"', HTML)
        self.assertIn("--chart-toolbar-height:32px", HTML)
        self.assertIn("height:var(--chart-toolbar-height, 32px)", HTML)
        self.assertIn('id="chartVisibleMenuButton"', HTML)
        self.assertIn('id="chartVisibleOptions"', HTML)
        self.assertIn("차트 표시", HTML)
        self.assertIn('<option value="300" selected>300개</option>', HTML)
        self.assertIn('visibleCount: "300"', HTML)
        self.assertIn("zoomChartWheel", HTML)
        self.assertIn("beginChartPan", HTML)
        self.assertIn("pointer-events:none", HTML)
        self.assertNotIn("chart-watermark", HTML)
        self.assertIn('id="chartVolumeResize"', HTML)
        self.assertIn("chartVolumeRatio = 0.22", HTML)
        self.assertIn("function beginChartVolumeResize", HTML)
        self.assertIn("function updateChartVolumeResize", HTML)
        self.assertIn("updateChartVolumeResizeHandle(chartDrawState)", HTML)
        self.assertIn("left:14px; right:auto; top:48px", HTML)
        self.assertIn("const minBodyH = 3", HTML)
        self.assertIn("ctx.fillStyle = color;", HTML)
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
        self.assertIn('id="chartMaMenuButton"', HTML)
        self.assertIn('id="chartMaOptions"', HTML)
        self.assertIn("function updateMaMenuText", HTML)
        self.assertIn("function setMaMenuOpen", HTML)
        self.assertIn("maWindows = [3, 5, 10, 20, 50, 60, 120, 200, 244]", HTML)
        self.assertIn("defaultMaWindows = new Set([5, 20, 60])", HTML)
        self.assertIn("maColors", HTML)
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
        self.assertIn('uiStateKey = "krStockAgent.uiState.v1"', HTML)
        self.assertIn('snapshotDbName = "krStockAgent.uiSnapshot"', HTML)
        self.assertIn("function collectUiState", HTML)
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
        self.assertIn('id="dataQuality"', HTML)
        self.assertIn("function renderAgentSections", HTML)
        self.assertIn("function renderRelatedStocks", HTML)
        self.assertIn("function renderDebate", HTML)
        self.assertIn("function renderTraderScenario", HTML)
        self.assertIn("function renderRiskReviews", HTML)
        self.assertIn("function renderDataQuality", HTML)
        self.assertIn("function detailHtml", HTML)
        self.assertIn("근거 / 리스크 / 미확인 보기", HTML)
        self.assertIn("관련주 맵", HTML)
        self.assertIn("관계 근거 / 리스크 / 미확인 보기", HTML)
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
        self.assertIn("<th>유형</th>", HTML)
        self.assertIn("<th>현재 맞는 근거</th>", HTML)
        self.assertLess(HTML.index("<h2>정리</h2>"), HTML.index('<h2>수급</h2>'))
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
        self.assertIn('.resizable-box.box-size-fixed:not(.chart-panel):not(.report-disclosure)', HTML)
        self.assertIn('function updateBoxFixedState', HTML)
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
        self.assertIn('class="quick-read-grid movable-zone"', HTML)
        self.assertIn('class="panel report-disclosure resizable-box"', HTML)
        self.assertIn('--page-gutter: clamp(12px, 1.6vw, 28px)', HTML)
        self.assertIn('--dashboard-side-width: clamp(340px, 28vw, 540px)', HTML)
        self.assertIn('width: 100%; max-width: none', HTML)
        self.assertIn('grid-template-columns: minmax(300px, 520px) 220px 120px 108px 112px', HTML)
        self.assertIn('max-width: 1180px', HTML)
        self.assertIn('grid-template-columns: minmax(0, 1fr) 10px var(--dashboard-side-width)', HTML)
        self.assertIn('krStockAgent.dashboardSideWidth', HTML)
        self.assertIn('function beginDashboardResize', HTML)
        self.assertIn('function applyDashboardSideWidth', HTML)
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
        self.assertNotIn("supply-note", HTML)
        self.assertNotIn("row.notes[0]", HTML)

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
            payload = build_chart_live_payload("005930", minute_scope="1")

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["minute_scope"], "1")
        self.assertEqual(payload["daily_scope"], "1")
        self.assertEqual(payload["chart_venue"], "SOR")
        self.assertEqual(payload["chart"]["periods"]["minute"]["label"], "1분봉")
        self.assertEqual(payload["tick"]["current_price"], 295000)
        self.assertEqual(payload["tick"]["venue"], "SOR")
        self.assertEqual(payload["tick"]["accumulated_volume"], 42813337)
        chart_mock.assert_called_once()
        self.assertEqual(chart_mock.call_args.kwargs["daily_scope"], "1")
        self.assertEqual(chart_mock.call_args.kwargs["chart_venue"], "SOR")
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

        self.assertIsNotNone(canceled)
        self.assertEqual(canceled["status"], "canceled")
        self.assertTrue(canceled["cancel_requested"])
        self.assertEqual(canceled["message"], "분석 취소됨")
        self.assertEqual(canceled["partial"]["job_status"], "canceled")
        web_ui._set_job(job_id, status="done", message="", result={"ok": True})
        self.assertEqual(get_ui_analysis_job(job_id)["status"], "canceled")

    def test_cancel_ui_analysis_job_returns_none_for_missing_job(self):
        self.assertIsNone(cancel_ui_analysis_job("missing-job"))

    def test_invalid_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            build_ui_analysis({"query": "삼성", "mode": "bad"})


if __name__ == "__main__":
    unittest.main()

