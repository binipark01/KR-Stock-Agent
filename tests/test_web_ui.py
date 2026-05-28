from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from src.web_ui import HTML, build_chart_live_payload, build_stock_header, build_supply_summary, build_ui_analysis, get_ui_analysis_job, project_ui_response, start_ui_analysis_job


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
        self.assertEqual(rule["group"], "가격 돌파")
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
        self.assertIn("REST", " ".join(summary[1]["notes"]))
        self.assertEqual(summary[2]["label"], "기관(09:58:52)")
        self.assertEqual(summary[3]["label"], "개인(09:58:52)")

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
        self.assertIn('<option value="300" selected>300개</option>', HTML)
        self.assertIn('visibleCount: "300"', HTML)
        self.assertIn("zoomChartWheel", HTML)
        self.assertIn("beginChartPan", HTML)
        self.assertIn("pointer-events:none", HTML)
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
        self.assertIn("maWindows = [3, 5, 10, 20, 50, 60, 120, 200, 244]", HTML)
        self.assertIn("defaultMaWindows = new Set([5, 20, 60])", HTML)
        self.assertIn("maColors", HTML)
        self.assertIn("chartVolume", HTML)
        self.assertIn("chartCrosshair", HTML)
        self.assertIn("crosshair: true", HTML)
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
        self.assertIn('id="chartRealtime"', HTML)
        self.assertIn('id="chartCrosshair"', HTML)
        self.assertIn("/api/chart", HTML)
        self.assertIn("/api/chart/tick", HTML)
        self.assertIn("fetchChartTick", HTML)
        self.assertIn("fetchChartSync", HTML)
        self.assertIn("applyLiveTick", HTML)
        self.assertIn("검색", HTML)
        self.assertIn('setStatus("분석 중")', HTML)
        self.assertIn("<h2>정리</h2>", HTML)
        self.assertIn("<th>유형</th>", HTML)
        self.assertIn("<th>현재 맞는 근거</th>", HTML)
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
        self.assertIn("supply-note", HTML)
        self.assertIn("row.notes[0]", HTML)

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

    def test_invalid_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            build_ui_analysis({"query": "삼성", "mode": "bad"})


if __name__ == "__main__":
    unittest.main()

