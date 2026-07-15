from __future__ import annotations

from kr_trading_agents_ext.adapters import evidence_from_json
from kr_trading_agents_ext.llm_client import FakeLLMClient, LLMCallError
from kr_trading_agents_ext.llm_pipeline import llm_result_to_markdown, run_llm_analysis, strategy_rows
from kr_trading_agents_ext.tests.llm_fixtures import FIXTURE, JsonObject, fake_responses


def test_llm_strategy_rows_have_source_backed_reasons() -> None:
    evidence = evidence_from_json(FIXTURE)
    result = run_llm_analysis(evidence, llm_client=FakeLLMClient(fake_responses()))

    rows = strategy_rows(result["portfolio_decision"]["strategy_table"])

    assert len(rows) == 9
    assert [row["name"] for row in rows][:5] == ["종가베팅 매매", "시세 초입 매매", "수급 매매", "돌파 매매", "짝꿍 매매"]
    breakout = next(row for row in rows if row["name"] == "돌파 매매")
    assert breakout["verdict"] in {"좋음", "관망", "나쁨", "자료부족"}
    assert breakout["group"] == "가격 돌파"
    assert "[" in breakout["good_reasons"][0]
    assert breakout["score"] == "0.64"


def test_llm_result_markdown_contains_llm_sections() -> None:
    result = run_llm_analysis(evidence_from_json(FIXTURE), llm_client=FakeLLMClient(fake_responses()))
    markdown = llm_result_to_markdown(result)

    assert "KR LLM TradingAgents 분석 리포트" in markdown
    assert "## LLM 에이전트별 판단" in markdown
    assert "## 관련주 맵" in markdown
    assert "SK하이닉스" in markdown
    assert "## 매매 기법" in markdown
    assert "복합 세팅" not in markdown
    assert "조합 렌즈" not in markdown
    assert "돌파 매매" in markdown
    assert "종가베팅 매매" in markdown


def test_strategy_family_partial_failure_keeps_successful_strategy_rows() -> None:
    evidence = evidence_from_json(FIXTURE)
    responses: dict[str, JsonObject | LLMCallError] = {}
    responses.update(fake_responses())
    responses["strategy_flow_analyst"] = LLMCallError("timeout")
    client = FakeLLMClient(responses)

    result = run_llm_analysis(evidence, llm_client=client)

    assert result["status"] == "partial"
    assert {"agent": "strategy_flow_analyst", "error": "LLM 호출 시간이 초과되었습니다."} in result["llm_failures"]
    assert [row["strategy_name"] for row in result["strategy_table"]] == [
        "종가베팅 매매",
        "시세 초입 매매",
        "수급 매매",
        "돌파 매매",
        "짝꿍 매매",
        "동시호가 매매",
        "특수 이벤트 및 상황별 매매",
        "시가 베팅 및 오전장 매매",
        "투매 잡기 및 해지 테마 매매",
    ]
    names = {row["strategy_name"] for row in result["strategy_table"]}
    assert "돌파 매매" in names
    assert "수급 매매" in names
    flow_row = next(row for row in result["strategy_table"] if row["strategy_name"] == "수급 매매")
    assert flow_row["verdict"] == "not_enough_data"
    assert "strategy_breakout_analyst" in result["llm_trace"]
    assert "strategy_flow_analyst" in result["llm_trace"]
