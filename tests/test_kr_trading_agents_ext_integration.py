from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.main import build_response
from src.request_modes import infer_mode
from kr_trading_agents_ext.adapters import evidence_from_json
from kr_trading_agents_ext.pipeline import run_analysis
from kr_trading_agents_ext.llm_client import FakeLLMClient
from kr_trading_agents_ext.tests.test_llm_pipeline import fake_responses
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
        self.assertEqual(len(payload["kr_trading_agents_result"]["strategy_signals"]), 15)
        self.assertEqual(len(payload["kr_trading_agents_result"]["manjoo_strategy_signals"]), 12)
        self.assertIn("단기 매매기법 매칭", payload["markdown"])
        self.assertIn("| 기법 | 판정 | 점수 | 좋은 기준근거 | 나쁜/부족 근거 | 진입 기준 | 무효/청산 |", payload["markdown"])
        self.assertEqual(len(payload["short_term_rule_summary"]), 12)
        self.assertIn("verdict", payload["short_term_rule_summary"][0])
        self.assertIn("good_reasons", payload["short_term_rule_summary"][0])
        self.assertIn("bad_or_missing_reasons", payload["short_term_rule_summary"][0])
        self.assertTrue(any("단기 매매기법별 기준근거" in item for item in payload["focus"]))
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
        self.assertEqual(payload["short_term_rule_summary"][0]["score"], "0.64")
        self.assertIn("KR LLM TradingAgents", payload["markdown"])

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
            self.assertIsNotNone(cached)
            self.assertEqual(cached["evidence"]["symbol"], "005930")


if __name__ == "__main__":
    unittest.main()
