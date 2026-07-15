from __future__ import annotations

import json

from kr_trading_agents_ext.llm_agents.strategy import run_strategy_analyst
from kr_trading_agents_ext.llm_agents.strategy_specialists import canonical_strategy_names
from kr_trading_agents_ext.llm_client import FakeLLMClient, LLMCallError
from kr_trading_agents_ext.tests.strategy_routing_fixtures import (
    EXPECTED_STRATEGY_AGENTS,
    STRATEGY_EVIDENCE,
    strategy_response,
)


def test_strategy_coordinator_excludes_wrong_canonical_name_from_agent() -> None:
    def responder(agent: str, prompt: str, schema: dict) -> dict:
        if agent == "strategy_flow_analyst":
            return strategy_response(agent, strategy_name="돌파 매매")
        return strategy_response(agent)

    result = run_strategy_analyst(FakeLLMClient(responder), STRATEGY_EVIDENCE, {"strategy_checklists": [], "short_term_checklists": []})

    assert [row["strategy_name"] for row in result["strategy_assessments"]] == canonical_strategy_names()
    flow_row = next(row for row in result["strategy_assessments"] if row["strategy_name"] == "수급 매매")
    assert flow_row["verdict"] == "not_enough_data"
    breakout_row = next(row for row in result["strategy_assessments"] if row["strategy_name"] == "돌파 매매")
    assert breakout_row["verdict"] == "watch"
    report_risks = [risk["claim"] for risk in result["report"]["risks"]]
    assert all("담당한 기법명이 아니어서 표에서는 제외" not in claim for claim in report_risks)
    assert any("수급 매매 기법은 전담 에이전트가 충분한" in claim for claim in report_risks)


def test_strategy_coordinator_rejects_multiple_rows_from_one_technique_agent() -> None:
    def responder(agent: str, prompt: str, schema: dict) -> dict:
        response = strategy_response(agent)
        if agent == "strategy_flow_analyst":
            duplicate = strategy_response(agent)["strategy_assessments"][0]
            duplicate["confidence"] = 0.99
            response["strategy_assessments"].append(duplicate)
        return response

    result = run_strategy_analyst(FakeLLMClient(responder), STRATEGY_EVIDENCE, {"strategy_checklists": [], "short_term_checklists": []})

    assert [row["strategy_name"] for row in result["strategy_assessments"]] == canonical_strategy_names()
    flow_rows = [row for row in result["strategy_assessments"] if row["strategy_name"] == "수급 매매"]
    assert len(flow_rows) == 1
    assert flow_rows[0]["verdict"] == "not_enough_data"
    assert result["_llm_failures"] == [
        {"agent": "strategy_flow_analyst", "error": "LLMOutputError: strategy_flow_analyst.strategy_assessments: expected at most 1 items"}
    ]


def test_strategy_coordinator_preserves_canonical_order_when_middle_agent_fails() -> None:
    prompts: dict[str, str] = {}

    def responder(agent: str, prompt: str, schema: dict) -> dict:
        prompts[agent] = prompt
        if agent == "strategy_flow_analyst":
            raise LLMCallError("timeout")
        return strategy_response(agent)

    result = run_strategy_analyst(FakeLLMClient(responder), STRATEGY_EVIDENCE, {"strategy_checklists": [], "short_term_checklists": []})

    names = canonical_strategy_names()
    rows = result["strategy_assessments"]
    assert set(prompts) == EXPECTED_STRATEGY_AGENTS
    assert [row["strategy_name"] for row in rows] == names
    assert rows[2]["strategy_name"] == names[2]
    assert rows[2]["verdict"] == "not_enough_data"
    assert result["_llm_failures"] == [{"agent": "strategy_flow_analyst", "error": "LLM 호출 시간이 초과되었습니다."}]
    report = result["report"]
    dumped_report = json.dumps(report, ensure_ascii=False)
    assert "LLM 결과를 받지 못해" not in dumped_report
    assert "strategy_flow_analyst 재시도 필요" not in dumped_report
    assert "일부 기법 1개는 LLM 결과를 받지 못했습니다" not in dumped_report
    assert any("수급 매매 기법은 전담 에이전트가 충분한" in risk["claim"] for risk in report["risks"])


def test_strategy_coordinator_rejects_wrong_canonical_name_from_specialist() -> None:
    prompts: dict[str, str] = {}
    names = canonical_strategy_names()

    def responder(agent: str, prompt: str, schema: dict) -> dict:
        prompts[agent] = prompt
        if agent == "strategy_flow_analyst":
            return strategy_response(agent, strategy_name=names[3])
        return strategy_response(agent)

    result = run_strategy_analyst(FakeLLMClient(responder), STRATEGY_EVIDENCE, {"strategy_checklists": [], "short_term_checklists": []})

    rows = result["strategy_assessments"]
    assert [row["strategy_name"] for row in rows] == names
    assert rows[2]["strategy_name"] == names[2]
    assert rows[2]["verdict"] == "not_enough_data"
    assert rows[3]["strategy_name"] == names[3]
    assert rows[3]["verdict"] == "watch"


def test_strategy_specialist_schema_rejects_multiple_assessment_rows() -> None:
    prompts: dict[str, str] = {}
    names = canonical_strategy_names()

    def responder(agent: str, prompt: str, schema: dict) -> dict:
        prompts[agent] = prompt
        response = strategy_response(agent)
        if agent == "strategy_flow_analyst":
            response["strategy_assessments"].append(
                {
                    **response["strategy_assessments"][0],
                    "strategy_name": names[3],
                }
            )
        return response

    result = run_strategy_analyst(FakeLLMClient(responder), STRATEGY_EVIDENCE, {"strategy_checklists": [], "short_term_checklists": []})

    rows = result["strategy_assessments"]
    assert set(prompts) == EXPECTED_STRATEGY_AGENTS
    assert rows[2]["strategy_name"] == names[2]
    assert rows[2]["verdict"] == "not_enough_data"
    assert result["_llm_failures"][0]["agent"] == "strategy_flow_analyst"


def test_strategy_failure_messages_redact_short_secret_values() -> None:
    def responder(agent: str, prompt: str, schema: dict) -> dict:
        if agent == "strategy_flow_analyst":
            raise LLMCallError("OPENAI_API_KEY=sk-test-secret")
        return strategy_response(agent)

    result = run_strategy_analyst(FakeLLMClient(responder), STRATEGY_EVIDENCE, {"strategy_checklists": [], "short_term_checklists": []})

    dumped = json.dumps(result["_llm_failures"], ensure_ascii=False)
    assert "sk-test-secret" not in dumped
    assert "OPENAI_API_KEY" not in dumped


def test_strategy_coordinator_returns_fallback_row_when_family_calls_fail() -> None:
    prompts: dict[str, str] = {}

    def responder(agent: str, prompt: str, schema: dict) -> dict:
        prompts[agent] = prompt
        raise LLMCallError("timeout")

    result = run_strategy_analyst(FakeLLMClient(responder), STRATEGY_EVIDENCE, {"strategy_checklists": [], "short_term_checklists": []})

    assert set(prompts) == EXPECTED_STRATEGY_AGENTS
    assert [row["strategy_name"] for row in result["strategy_assessments"]] == canonical_strategy_names()
    assert all(row["verdict"] == "not_enough_data" for row in result["strategy_assessments"])
    assert len(result["_llm_failures"]) == 9
