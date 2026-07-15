from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.main import build_response
from src.request_modes import infer_mode
from kr_trading_agents_ext.adapters import build_evidence_from_sources, evidence_from_json
from kr_trading_agents_ext.evidence_normalizer import normalize_evidence
from kr_trading_agents_ext.llm_pipeline import llm_result_to_markdown, strategy_rows
from kr_trading_agents_ext.mode_adapter import _llm_client_from_payload
from kr_trading_agents_ext.pipeline import run_analysis
from kr_trading_agents_ext.llm_client import FakeLLMClient
from kr_trading_agents_ext.tests.llm_fixtures import fake_responses
from kr_trading_agents_ext.storage import load_cached_result, save_result


FIXTURE = Path(__file__).resolve().parents[1] / "kr_trading_agents_ext" / "fixtures" / "sample_evidence.json"


class KrTradingAgentsExtIntegrationTests(unittest.TestCase):
    def test_infer_mode_routes_agent_analysis_korean(self):
        self.assertEqual(infer_mode("국장 005930 트레이딩에이전트 전체 분석"), "krx_agent_analyze")
        self.assertEqual(infer_mode("국장 수급 랭킹 에이전트 후보 분석"), "krx_agent_scan")

    def test_symbol_only_request_defaults_to_agent_analysis(self):
        payload = build_response(
            "삼성",
            runtime_context={
                "evidence": json.loads(FIXTURE.read_text(encoding="utf-8-sig")),
                "analysis_engine": "legacy",
            },
        )

        self.assertEqual(payload["mode"], "krx_agent_analyze")
        self.assertEqual(payload["symbols"], ["005930"])
        self.assertEqual(len(payload["short_term_rule_summary"]), 12)

    def test_main_build_response_uses_explicit_evidence_without_live_api(self):
        evidence = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
        payload = build_response(
            json.dumps({"mode": "krx_agent_analyze", "analysis_engine": "legacy", "evidence": evidence}, ensure_ascii=False),
            runtime_context={},
        )

        self.assertEqual(payload["mode"], "krx_agent_analyze")
        self.assertEqual(payload["symbols"], ["005930"])
        self.assertIn(payload["kr_trading_agents_result"]["portfolio_decision"]["final_action"], {"buy_watch", "watch_to_buy", "watch", "avoid"})
        self.assertEqual(len(payload["kr_trading_agents_result"]["strategy_signals"]), 18)
        self.assertEqual(len(payload["kr_trading_agents_result"]["manjoo_strategy_signals"]), 12)
        self.assertIn("## 매매 기법", payload["markdown"])
        self.assertIn("| 유형 | 기법 | 판정 | 점수 | 현재 맞는 근거 | 부족/리스크 | 확인할 진입 기준 | 무효/청산 기준 |", payload["markdown"])
        self.assertEqual(len(payload["short_term_rule_summary"]), 12)
        self.assertIn("verdict", payload["short_term_rule_summary"][0])
        self.assertIn("good_reasons", payload["short_term_rule_summary"][0])
        self.assertIn("bad_or_missing_reasons", payload["short_term_rule_summary"][0])
        self.assertTrue(any("## 매매 기법" in item for item in payload["focus"]))
        self.assertIn("markdown", payload)


    def test_main_build_response_llm_first_with_fake_client(self):
        evidence = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
        payload = build_response(
            json.dumps({"mode": "krx_agent_analyze", "analysis_engine": "llm", "evidence": evidence}, ensure_ascii=False),
            runtime_context={"llm_client": FakeLLMClient(fake_responses())},
        )

        self.assertEqual(payload["mode"], "krx_agent_analyze")
        self.assertEqual(payload["symbols"], ["005930"])
        self.assertIn("llm_trading_agents_result", payload)
        self.assertNotIn("kr_trading_agents_result", payload)
        self.assertEqual(payload["llm_trading_agents_result"]["status"], "ok")
        self.assertEqual(payload["llm_trading_agents_result"]["related_stocks"][0]["symbol"], "000660")
        self.assertIn("llm_theme_peer_analyst", payload["features"])
        market_report = payload["llm_trading_agents_result"]["analyst_reports"][0]
        self.assertEqual(market_report["market_gate"]["state"], "neutral")
        self.assertTrue(market_report["market_gate"]["reasons"])
        self.assertFalse(payload["llm_trading_agents_result"]["trader_scenario"]["no_position_gate"]["triggered"])
        self.assertIn("시황 게이트", "\n".join(payload["focus"]))
        self.assertIn("무포지션 게이트", payload["markdown"])
        strategy_rows = {row["name"]: row for row in payload["short_term_rule_summary"]}
        self.assertEqual(len(strategy_rows), 9)
        self.assertNotIn("포지션 관리 및 금지 매매", strategy_rows)
        self.assertIn("종가베팅 매매", strategy_rows)
        self.assertIn("시가 베팅 및 오전장 매매", strategy_rows)
        self.assertEqual(strategy_rows["돌파 매매"]["score"], "0.64")
        self.assertIn("KR LLM TradingAgents", payload["markdown"])

    def test_legacy_cached_reports_without_new_gate_fields_still_render(self):
        report_dir = Path(__file__).resolve().parents[1] / "data" / "reports" / "kr_trading_agents_ext"
        report_paths = sorted(report_dir.glob("*.json"))

        self.assertTrue(report_paths)
        for path in report_paths:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            table = (data.get("portfolio_decision") or {}).get("strategy_table") or data.get("strategy_table") or []
            rows = strategy_rows(table)
            markdown = llm_result_to_markdown(data)

            self.assertIsInstance(rows, list)
            self.assertIn("KR LLM TradingAgents", markdown)

    def test_payload_llm_model_builds_codex_client_override(self):
        client = _llm_client_from_payload({"llm_model": "gpt-5.3-codex-spark", "llm_reasoning_effort": "medium"}, {})

        if client is None:
            self.fail("llm client should be created")
        self.assertEqual(client.model, "gpt-5.3-codex-spark")
        self.assertEqual(client.reasoning_effort, "medium")

    def test_payload_llm_reasoning_effort_is_reported(self):
        evidence = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
        payload = build_response(
            json.dumps(
                {
                    "mode": "krx_agent_analyze",
                    "analysis_engine": "llm",
                    "evidence": evidence,
                    "llm_reasoning_effort": "high",
                },
                ensure_ascii=False,
            ),
            runtime_context={"llm_client": FakeLLMClient(fake_responses())},
        )

        self.assertEqual(payload["llm_reasoning_effort"], "high")

    def test_adapter_derives_non_empty_context_for_live_like_sources(self):
        evidence = build_evidence_from_sources(
            {
                "symbol": "012450",
                "name": "한화에어로스페이스",
                "krx_symbol_flow_snapshot_v2": {
                    "symbol": "012450",
                    "requested_date": "20260528",
                    "collected_at": "2026-05-28T10:15:00+09:00",
                    "foreign_net_buy_qty": 37125,
                    "institution_net_buy_qty": -23499,
                    "program_net_buy_qty": -34825,
                    "individual_net_buy_qty": 2100,
                    "raw_evidence": {
                        "ka10066_qty_row": {"stk_cd": "012450", "stk_nm": "한화에어로스페이스", "cur_prc": "-1244000", "flu_rt": "-0.56"},
                        "ka90008_row": {"cur_prc": "1244000", "tm": "101500"},
                    },
                },
                "kiwoom_quote": {
                    "best": {
                        "venue": "SOR",
                        "name": "한화에어로스페이스",
                        "current_price": 1251000,
                        "change_pct": 0.0,
                        "open_price": 1276000,
                        "high_price": 1304000,
                        "low_price": 1242000,
                        "base_price": 1251000,
                        "collected_at": "2026-05-28T10:15:02+09:00",
                    },
                    "collected_at": "2026-05-28T10:15:02+09:00",
                },
                "news": [{"title": "방산 수출 협력 기대", "source": "news"}],
            },
            {},
            symbols=["012450"],
        )

        assert evidence is not None
        self.assertEqual(evidence.as_of_date, "20260528")
        self.assertEqual(evidence.collected_at, "2026-05-28T10:15:02+09:00")
        self.assertEqual(evidence.technical["price_basis"], "SOR")
        self.assertEqual(evidence.technical["current_price"], 1251000)
        self.assertEqual(evidence.technical["change_pct"], 0.0)
        self.assertIn("방산", json.dumps(evidence.theme_context, ensure_ascii=False))
        self.assertTrue(evidence.related_stock_context.get("items"))
        self.assertIn("related_stock_context", normalize_evidence(evidence)["raw_sections"])
        self.assertEqual(evidence.condition_result["scope"], "single_symbol_derived")
        self.assertEqual(evidence.rankings["scope"], "single_symbol_context")

        normalized = normalize_evidence(evidence)
        self.assertNotIn("technical", normalized["missing"])
        flow_fact = next(item for item in normalized["facts"] if item["id"] == "flow.foreign.qty")
        self.assertEqual(flow_fact["freshness"], "2026-05-28T10:15:00+09:00")
        self.assertEqual(normalized["price_policy"]["primary_basis"], "Kiwoom SOR")

    def test_explicit_evidence_is_augmented_before_llm_input(self):
        explicit = {
            "symbol": "000880",
            "name": "한화",
            "source_trace": ["kiwoom:symbol_flow_v2", "naver:realtime_quote", "naver:mobile_stock_news"],
            "symbol_flow": {
                "symbol": "000880",
                "requested_date": "20260528",
                "collected_at": "2026-05-28T15:46:00+09:00",
                "foreign_net_buy_qty": 31670,
                "institution_net_buy_qty": 643,
                "program_net_buy_qty": 3938,
                "individual_net_buy_qty": -66160,
                "warnings": ["기관 순매수 643주는 materiality threshold 10000주 미만이라 수급 양호 근거로 사용하지 않음"],
            },
            "kiwoom_quote": {
                "best": {
                    "venue": "SOR",
                    "current_price": 150800,
                    "change_pct": 1.75,
                    "high_price": 160700,
                    "low_price": 148000,
                    "base_price": 148200,
                    "collected_at": "2026-05-28T15:46:02+09:00",
                },
                "collected_at": "2026-05-28T15:46:02+09:00",
            },
            "news": [{"title": "방산 계열 수주 기대", "source": "news"}],
            "technical": {},
            "theme_context": {},
            "rankings": {},
            "condition_result": {},
        }
        evidence = build_evidence_from_sources({"evidence": explicit}, {})

        assert evidence is not None
        normalized = normalize_evidence(evidence)
        self.assertNotIn("technical", normalized["missing"])
        self.assertNotIn("naver:realtime_quote", normalized["source_trace"])
        self.assertEqual(normalized["raw_sections"]["technical"]["current_price"], 150800)
        self.assertTrue(normalized["raw_sections"]["theme_context"])
        self.assertTrue(normalized["raw_sections"]["rankings"])
        self.assertTrue(normalized["raw_sections"]["condition_result"])
        self.assertTrue(normalized["raw_sections"]["related_stock_context"])
        self.assertEqual(normalized["facts"][0]["id"], "identity.symbol")

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "evidence.json"
            path.write_text(json.dumps(explicit, ensure_ascii=False), encoding="utf-8")
            normalized_from_file = normalize_evidence(evidence_from_json(path))
        self.assertNotIn("technical", normalized_from_file["missing"])
        self.assertNotIn("naver:realtime_quote", normalized_from_file["source_trace"])

    def test_agent_scan_uses_runtime_candidates(self):
        payload = build_response(
            json.dumps(
                {
                    "mode": "krx_agent_scan",
                    "analysis_engine": "legacy",
                    "trade_candidates": [
                        {
                            "code": "005930",
                            "name": "삼성전자",
                            "score": 45,
                            "judgment": "수급 후보",
                            "signals": ["기관 순매수", "프로그램 순매수"],
                            "metrics": {
                                "institution_net_buy_quantity": 100000,
                                "foreign_net_buy_quantity": 50000,
                                "program_net_buy_amount": 25000000000,
                                "trading_value": 900000000000,
                                "change_pct": 2.4,
                                "current_price": 73500,
                            },
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            runtime_context={},
        )

        self.assertEqual(payload["mode"], "krx_agent_scan")
        self.assertEqual(payload["symbols"], ["005930"])
        self.assertEqual(payload["kr_trading_agents_scan"]["candidate_count"], 1)

    def test_storage_round_trip(self):
        result = run_analysis(evidence_from_json(FIXTURE))
        with tempfile.TemporaryDirectory() as tmp:
            paths = save_result(result, report_dir=tmp, horizon="swing")
            self.assertTrue(Path(paths["json"]).exists())
            self.assertTrue(Path(paths["markdown"]).exists())
            cached = load_cached_result("005930", as_of_date="2026-05-27", horizon="swing", report_dir=tmp)
            if cached is None:
                self.fail("cached result should exist")
            self.assertEqual(cached["evidence"]["symbol"], "005930")


if __name__ == "__main__":
    unittest.main()
