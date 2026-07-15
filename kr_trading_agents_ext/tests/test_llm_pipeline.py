from __future__ import annotations

import json

from kr_trading_agents_ext.adapters import evidence_from_json
from kr_trading_agents_ext.llm_client import FakeLLMClient, LLMCallError
from kr_trading_agents_ext.llm_pipeline import _max_workers, run_llm_analysis, run_llm_candidate_scan
from kr_trading_agents_ext.tests.llm_fixtures import FIXTURE, JsonObject, claim, fake_responses, risk


def test_llm_pipeline_uses_llm_outputs_not_legacy_scores() -> None:
    evidence = evidence_from_json(FIXTURE)
    client = FakeLLMClient(fake_responses())

    result = run_llm_analysis(evidence, llm_client=client)

    assert result["status"] == "ok"
    assert result["engine"] == "llm"
    assert result["portfolio_decision"]["final_action"] == "watch"
    assert result["portfolio_decision"]["core_evidence"][0]["source_refs"]
    assert "score" not in result["research_decision"]
    assert "legacy_check_score" in result["feature_hints"]["short_term_checklists"][0]
    assert set(client.calls) >= {
        "market_analyst",
        "theme_peer_analyst",
        "strategy_closing_bet_analyst",
        "strategy_flow_analyst",
        "strategy_breakout_analyst",
        "strategy_pair_trade_analyst",
        "strategy_opening_bet_analyst",
        "portfolio_manager",
    }
    assert "strategy_analyst" not in client.calls
    assert "strategy_analyst" in result["llm_trace"]
    assert "strategy_closing_bet_analyst" in result["llm_trace"]
    assert "strategy_breakout_analyst" in result["llm_trace"]
    assert len(result["strategy_table"]) == 9
    assert len(result["portfolio_decision"]["strategy_table"]) == 9
    assert {row["strategy_name"] for row in result["strategy_table"]} >= {"종가베팅 매매", "수급 매매", "돌파 매매", "짝꿍 매매", "시가 베팅 및 오전장 매매"}
    assert "flow_analyst" not in client.calls
    assert "related_stock_analyst" not in client.calls
    assert client.calls.count("portfolio_manager") == 1
    assert result["related_stocks"][0]["symbol"] == "000660"
    assert result["related_stock_caveats"][0]
    assert result["agent_sections"][0]["id"] == "market"
    assert result["agent_sections"][0]["coverage"]["present"] == 1
    theme_section = next(section for section in result["agent_sections"] if section["id"] == "theme_peer")
    assert theme_section["coverage"] == {"expected": 1, "present": 1, "missing": []}
    assert result["debate"]["bull"]["thesis"]
    assert result["trader_scenario"]["action"] == "watch"
    assert result["risk_reviews"][0]["role"] == "aggressive"
    assert result["data_quality"]["risk_level"] == "medium"


def test_portfolio_summary_prompt_is_ui_comment_style() -> None:
    prompts: dict[str, str] = {}
    responses = fake_responses()

    def responder(agent: str, prompt: str, schema: JsonObject) -> JsonObject:
        prompts[agent] = prompt
        response = responses[agent]
        assert isinstance(response, dict)
        return response

    run_llm_analysis(evidence_from_json(FIXTURE), llm_client=FakeLLMClient(responder))

    portfolio_prompt = prompts["portfolio_manager"]
    assert "summary는 UI의 '정리' 문단" in portfolio_prompt
    assert "source_refs, JSON path, 목록형 나열을 넣지 말고" in portfolio_prompt
    assert "SOR 기준 가격, 수급 방향, 기술 확인 가능/부족 지점" in portfolio_prompt
    assert "실행은 별도 레이어" in portfolio_prompt
    assert "빈 섹션이라고 쓰지 않는다" in portfolio_prompt


def test_llm_default_worker_count_is_six_for_parallel_agents(monkeypatch) -> None:
    monkeypatch.delenv("KR_TRADING_AGENTS_LLM_MAX_WORKERS", raising=False)

    assert _max_workers() == 6


def test_llm_failure_is_explicit_not_legacy_disguised() -> None:
    evidence = evidence_from_json(FIXTURE)
    responses: dict[str, JsonObject | LLMCallError] = {}
    responses.update(fake_responses())
    responses["market_analyst"] = LLMCallError("timeout")
    client = FakeLLMClient(responses)

    result = run_llm_analysis(evidence, llm_client=client)

    assert result["status"] == "partial"
    assert result["portfolio_decision"]["final_action"] == "watch"
    assert result["llm_failures"] == [{"agent": "market_analyst", "error": "LLM 호출 시간이 초과되었습니다."}]
    assert result["analyst_reports"][0]["stance"] == "unknown"
    assert "legacy" not in result
    dumped = json.dumps(result, ensure_ascii=False)
    assert "OpenAI Codex" not in dumped
    assert "system_rules" not in dumped


def test_llm_failure_redacts_sensitive_error_text() -> None:
    evidence = evidence_from_json(FIXTURE)
    responses: dict[str, JsonObject | LLMCallError] = {}
    responses.update(fake_responses())
    responses["market_analyst"] = LLMCallError("OPENAI_API_KEY=sk-hidden")
    responses["news_sentiment_analyst"] = LLMCallError("sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz1234567890")
    responses["theme_peer_analyst"] = LLMCallError(r"C:\Users\PSB\workspace\sample.json")
    responses["strategy_flow_analyst"] = LLMCallError("KIWOOM_APPKEY=flow-hidden")
    client = FakeLLMClient(responses)

    result = run_llm_analysis(evidence, llm_client=client)

    assert result["status"] == "partial"
    assert {"agent": "market_analyst", "error": "LLM 호출이 중단되었습니다."} in result["llm_failures"]
    assert {"agent": "news_sentiment_analyst", "error": "LLM 호출이 중단되었습니다."} in result["llm_failures"]
    assert {"agent": "theme_peer_analyst", "error": "LLM 호출이 중단되었습니다."} in result["llm_failures"]
    assert {"agent": "strategy_flow_analyst", "error": "LLM 호출이 중단되었습니다."} in result["llm_failures"]
    dumped = json.dumps(result, ensure_ascii=False)
    assert "sk-hidden" not in dumped
    assert "sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz1234567890" not in dumped
    assert r"C:\Users\PSB\workspace\sample.json" not in dumped
    assert "flow-hidden" not in dumped
    assert "OPENAI_API_KEY" not in dumped
    assert "KIWOOM_APPKEY" not in dumped


def test_llm_candidate_scan_is_single_llm_decision() -> None:
    client = FakeLLMClient(
        {
            "candidate_scan_manager": {
                "rows": [
                    {
                        "symbol": "005930",
                        "name": "삼성전자",
                        "final_action": "watch",
                        "summary": "거래대금과 수급이 있어 관찰",
                        "evidence": [claim("기관 수급 후보", "candidate.1.metrics")],
                        "risks": [risk("개별 live 재확인 필요", "candidate.1.metrics")],
                        "confidence": 0.6,
                    }
                ],
                "caveats": ["후보 스캔은 개별 분석보다 약한 근거"],
            }
        }
    )

    scan = run_llm_candidate_scan(
        [
            {
                "code": "005930",
                "name": "삼성전자",
                "signals": ["기관 순매수"],
                "metrics": {"institution_net_buy_quantity": 100000},
            }
        ],
        llm_client=client,
    )

    assert scan["engine"] == "llm"
    assert scan["candidate_count"] == 1
    assert scan["rows"][0]["symbol"] == "005930"
    assert client.calls == ["candidate_scan_manager"]
