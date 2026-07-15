from __future__ import annotations

import json

from kr_trading_agents_ext.llm_agents.strategy import run_strategy_analyst
from kr_trading_agents_ext.llm_agents.strategy_specialists import canonical_strategy_names
from kr_trading_agents_ext.llm_client import FakeLLMClient
from kr_trading_agents_ext.tests.strategy_routing_fixtures import (
    EXPECTED_STRATEGY_AGENT_ORDER,
    EXPECTED_STRATEGY_AGENTS,
    STRATEGY_EVIDENCE,
    capture_strategy_prompts,
    strategy_response,
)


def test_strategy_coordinator_runs_relevant_family_agents_with_sanitized_payloads() -> None:
    feature_hints = {
        "strategy_checklists": [
            {
                "name": "돌파 매매",
                "category": "technical",
                "entry_template": "전고점 돌파 유지",
                "exit_template": "돌파 가격 재이탈",
                "data_refs": ["raw_sections.technical", "market.trading_value"],
            },
            {
                "name": "동시호가 매매",
                "category": "after_hours",
                "entry_template": "15:20 이후 비정상 급락 확인",
                "exit_template": "다음 날 장초반 반등 실패",
                "data_refs": ["raw_sections.after_hours_context"],
            },
            {
                "name": "짝꿍매매",
                "category": "theme",
                "entry_template": "대장주 상한가권에서 후속주 확인",
                "exit_template": "대장주 이탈 또는 테마 약화",
                "data_refs": ["raw_sections.theme_context"],
            },
        ],
        "short_term_checklists": [],
        "rule_reports": [{"label": "strategy_rule_report", "summary": "룰 결론"}],
    }

    prompts, result = capture_strategy_prompts(feature_hints)

    assert set(prompts) == EXPECTED_STRATEGY_AGENTS
    assert result["report"]["agent"] == "strategy_analyst"
    assert result["_executed_agents"] == EXPECTED_STRATEGY_AGENT_ORDER
    assert [row["strategy_name"] for row in result["strategy_assessments"]] == canonical_strategy_names()
    assert "strategy_risk_guard_analyst" not in prompts
    for decoded in prompts.values():
        hints = decoded["payload"]["feature_hints"]
        assert set(hints) == {"strategy_library", "strategy_specialist_brief"}
        dumped = json.dumps(hints, ensure_ascii=False)
        assert "legacy_check_score" not in dumped
        assert "observed_good" not in dumped
        assert "observed_bad_or_missing" not in dumped
        assert "rule_reports" not in dumped

    breakout_hints = prompts["strategy_breakout_analyst"]["payload"]["feature_hints"]
    flow_hints = prompts["strategy_flow_analyst"]["payload"]["feature_hints"]
    pair_hints = prompts["strategy_pair_trade_analyst"]["payload"]["feature_hints"]
    assert "가격만 보지 말고 시황, 재료, 거래대금, 수급" in json.dumps(breakout_hints, ensure_ascii=False)
    assert "장중 변화와 장 막판 유지" in json.dumps(flow_hints, ensure_ascii=False)
    assert "짝꿍 종목 자체보다 대장주 움직임이 우선" in json.dumps(pair_hints, ensure_ascii=False)


def test_strategy_family_selection_preserves_late_specialist_family_when_limit_is_reached() -> None:
    generic_items = [
        {
            "name": f"수급 후보 {index}",
            "category": "flow",
            "entry_template": "수급 유지",
            "exit_template": "수급 이탈",
            "data_refs": ["flow.foreign.qty"],
        }
        for index in range(20)
    ]
    feature_hints = {
        "strategy_checklists": [
            *generic_items,
            {
                "name": "짝꿍매매",
                "category": "theme",
                "entry_template": "대장주와 후속주 동시 확인",
                "exit_template": "대장주 이탈",
                "data_refs": ["raw_sections.theme_context"],
            },
            {
                "name": "동시호가 매매",
                "category": "auction",
                "entry_template": "패시브 왜곡 확인",
                "exit_template": "다음 날 장초반 반응 실패",
                "data_refs": ["raw_sections.after_hours_context"],
            },
        ],
        "short_term_checklists": [],
    }

    prompts, _ = capture_strategy_prompts(feature_hints)

    assert set(prompts) == EXPECTED_STRATEGY_AGENTS
    flow_library = prompts["strategy_flow_analyst"]["payload"]["feature_hints"]["strategy_library"]
    assert len(flow_library) == 1
    assert flow_library[0]["name"] == "수급 매매"
    assert prompts["strategy_early_theme_analyst"]["payload"]["feature_hints"]["strategy_library"][0]["name"] == "시세 초입 매매"
    assert prompts["strategy_pair_trade_analyst"]["payload"]["feature_hints"]["strategy_library"][0]["name"] == "짝꿍 매매"
    assert prompts["strategy_closing_bet_analyst"]["payload"]["feature_hints"]["strategy_library"][0]["name"] == "종가베팅 매매"


def test_strategy_flow_specialist_includes_product_aware_flow_context() -> None:
    prompts, _ = capture_strategy_prompts({"strategy_checklists": [], "short_term_checklists": []})

    flow_prompt = prompts["strategy_flow_analyst"]
    flow_text = json.dumps(flow_prompt, ensure_ascii=False)
    for expected in ("ETF", "ETN", "LP", "NAV", "IOPV", "SPAC", "preferred"):
        assert expected in flow_text


def test_strategy_coordinator_uses_canonical_technique_rows_without_legacy_hints() -> None:
    prompts, result = capture_strategy_prompts({"strategy_checklists": [], "short_term_checklists": []})

    assert set(prompts) == EXPECTED_STRATEGY_AGENTS
    assert [row["strategy_name"] for row in result["strategy_assessments"]] == canonical_strategy_names()
    assert "strategy_risk_guard_analyst" not in prompts


def test_strategy_coordinator_does_not_create_agent_for_caution_document() -> None:
    feature_hints = {
        "strategy_checklists": [
            {
                "name": "포지션 관리 및 금지 매매",
                "category": "position_management",
                "entry_template": "신규 진입 중단",
                "exit_template": "추매 금지",
                "data_refs": ["risk.blockers"],
            }
        ],
        "short_term_checklists": [],
    }

    prompts, result = capture_strategy_prompts(feature_hints)

    names = [row["strategy_name"] for row in result["strategy_assessments"]]
    assert "strategy_risk_guard_analyst" not in prompts
    assert "포지션 관리 및 금지 매매" not in names
    assert names == canonical_strategy_names()


def test_strategy_coordinator_excludes_noncanonical_strategy_names_from_table() -> None:
    prompts: dict[str, str] = {}

    def responder(agent: str, prompt: str, schema: dict) -> dict:
        prompts[agent] = prompt
        return strategy_response(agent, strategy_name="중복 전략")

    result = run_strategy_analyst(
        FakeLLMClient(responder),
        STRATEGY_EVIDENCE,
        {
            "strategy_checklists": [
                {"name": "돌파 매매", "category": "technical", "entry_template": "돌파", "exit_template": "이탈", "data_refs": ["raw_sections.technical"]},
                {"name": "VI 매매", "category": "vi", "entry_template": "VI", "exit_template": "풀림", "data_refs": ["raw_sections.technical"]},
            ],
            "short_term_checklists": [],
        },
    )

    assert "strategy_breakout_analyst" in prompts
    assert [row["strategy_name"] for row in result["strategy_assessments"]] == canonical_strategy_names()
    report_risks = [risk["claim"] for risk in result["report"]["risks"]]
    assert all("담당한 기법명이 아니어서 표에서는 제외" not in claim for claim in report_risks)
    assert any("전담 에이전트가 충분한 원자료 기반 판단을 반환하지 않아" in claim for claim in report_risks)
