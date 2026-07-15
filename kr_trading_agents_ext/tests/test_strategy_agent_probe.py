from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from subprocess import run
from typing import TypeAlias

ProbeAgentMap: TypeAlias = dict[str, dict[str, object]]


EXPECTED_AGENT_NAMES = {
    "strategy_closing_bet_analyst",
    "strategy_early_theme_analyst",
    "strategy_flow_analyst",
    "strategy_breakout_analyst",
    "strategy_pair_trade_analyst",
    "strategy_closing_auction_analyst",
    "strategy_event_timing_analyst",
    "strategy_opening_bet_analyst",
    "strategy_rebound_hedge_analyst",
}

EXPECTED_STRATEGY_NAMES = {
    "strategy_closing_bet_analyst": "종가베팅 매매",
    "strategy_early_theme_analyst": "시세 초입 매매",
    "strategy_flow_analyst": "수급 매매",
    "strategy_breakout_analyst": "돌파 매매",
    "strategy_pair_trade_analyst": "짝꿍 매매",
    "strategy_closing_auction_analyst": "동시호가 매매",
    "strategy_event_timing_analyst": "특수 이벤트 및 상황별 매매",
    "strategy_opening_bet_analyst": "시가 베팅 및 오전장 매매",
    "strategy_rebound_hedge_analyst": "투매 잡기 및 해지 테마 매매",
}

def _run_strategy_probe(scenario: str) -> dict[str, object]:
    from kr_trading_agents_ext.llm_agents.strategy_probe import run_strategy_probe

    return run_strategy_probe(scenario)


def _probe_agents(result: dict[str, object]) -> ProbeAgentMap:
    raw_agents = result["agents"]
    assert isinstance(raw_agents, dict)
    agents: ProbeAgentMap = {}
    for key, value in raw_agents.items():
        assert isinstance(key, str)
        assert isinstance(value, dict)
        details: dict[str, object] = {}
        for detail_key, detail_value in value.items():
            assert isinstance(detail_key, str)
            details[detail_key] = detail_value
        agents[key] = details
    return agents


def _string_items(value: object) -> set[str]:
    assert isinstance(value, Iterable)
    return {item for item in value if isinstance(item, str)}


def _dict_value(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return {str(key): item for key, item in value.items()}


def _list_value(value: object) -> list[object]:
    assert isinstance(value, list)
    return list(value)


def _score_value(value: object) -> float:
    assert isinstance(value, int | float)
    return float(value)


def test_strategy_probe_runs_three_queries_per_agent_and_keeps_names() -> None:
    # Given: 9 canonical strategy specialists and a happy probe scenario.
    expected_names = EXPECTED_STRATEGY_NAMES

    # When: the deterministic probe runs three query cases.
    result = _run_strategy_probe("happy")

    # Then: every specialist is called three times and only keeps its own strategy row.
    assert result["scenario"] == "happy"
    assert result["agent_count"] == 9
    assert result["total_calls"] == 27
    assert result["table_counts"] == [9, 9, 9]
    assert result["failures"] == []
    quality = _dict_value(result["quality"])
    assert quality["passed"] is True
    assert _score_value(quality["score"]) >= 85
    assert quality["failures"] == []
    cases = _list_value(result["cases"])
    assert len(cases) == 3
    for case in cases:
        case_details = _dict_value(case)
        case_quality = _dict_value(case_details["quality"])
        assert case_quality["passed"] is True
        assert _score_value(case_quality["score"]) >= 85
        assert len(_list_value(case_details["rows"])) == 9
    agents = _probe_agents(result)
    assert set(agents) == EXPECTED_AGENT_NAMES
    for agent_name, agent_result in agents.items():
        assert agent_result["call_count"] == 3
        assert agent_result["strategy_names"] == [expected_names[agent_name]]


def test_strategy_probe_edge_queries_force_not_enough_data() -> None:
    # Given: sparse edge query cases that should not support a positive technique call.
    expected_names = EXPECTED_STRATEGY_NAMES

    # When: the deterministic probe runs the edge scenario.
    result = _run_strategy_probe("edge")

    # Then: all agent assessments are data-limited and still score as useful output.
    assert result["scenario"] == "edge"
    assert result["agent_count"] == 9
    assert result["total_calls"] == 27
    assert result["table_counts"] == [9, 9, 9]
    assert result["failures"] == []
    quality = _dict_value(result["quality"])
    assert quality["passed"] is True
    assert _score_value(quality["score"]) >= 85
    assert quality["failures"] == []
    agents = _probe_agents(result)
    for agent_name, agent_result in agents.items():
        assert agent_result["call_count"] == 3
        assert agent_result["strategy_names"] == [expected_names[agent_name]]
        assert agent_result["verdicts"] == ["not_enough_data"]


def test_strategy_probe_mixed_hints_keep_canonical_strategy_rows(tmp_path: Path) -> None:
    # Given: noisy hints containing non-strategy rows alongside strategy hints.
    expected_names = set(EXPECTED_STRATEGY_NAMES.values())

    # When: the deterministic probe and CLI run the mixed-hints scenario.
    result = _run_strategy_probe("mixed")
    output_path = tmp_path / "mixed.json"
    cli_result = run(
        [
            "python",
            "scripts/strategy_agent_probe.py",
            "--scenario",
            "mixed",
            "--output",
            str(output_path),
        ],
        capture_output=True,
        check=False,
        text=True,
    )

    # Then: only canonical strategy rows remain and CLI writes quality-scored JSON.
    assert result["scenario"] == "mixed"
    assert result["agent_count"] == 9
    assert result["total_calls"] == 27
    assert result["table_counts"] == [9, 9, 9]
    assert result["failures"] == []
    quality = _dict_value(result["quality"])
    assert quality["passed"] is True
    assert _score_value(quality["score"]) >= 85
    assert quality["failures"] == []
    agents = _probe_agents(result)
    for agent_result in agents.values():
        assert _string_items(agent_result["strategy_names"]) <= expected_names

    assert cli_result.returncode == 0
    assert "scenario=mixed" in cli_result.stdout
    assert "quality_passed=True" in cli_result.stdout
    assert "failures=0" in cli_result.stdout
    assert json.loads(output_path.read_text(encoding="utf-8"))["scenario"] == "mixed"


def test_strategy_probe_quality_rejects_generic_template_rows() -> None:
    # Given: a generic row that looks structurally valid but does not judge the actual technique.
    from kr_trading_agents_ext.llm_agents.strategy_probe_quality import evaluate_strategy_probe_quality

    rows = [
        {
            "strategy_name": "돌파 매매",
            "verdict": "watch",
            "confidence": 0.6,
            "why_good": [{"claim": "문서 기준 확인 항목을 점검했습니다.", "source_refs": ["raw_sections"], "strength": "medium"}],
            "why_bad_or_missing": [{"claim": "충분한 원자료가 없으면 관망합니다.", "source_refs": ["raw_sections"], "severity": "medium", "unknown": False}],
            "entry_condition": "문서 핵심 조건과 원자료가 동시에 맞을 때만 관찰",
            "stop_condition": "핵심 조건 훼손 또는 자료부족",
            "must_check_next": ["실시간 수급", "거래대금", "가격 유지"],
        }
    ]

    # When: the quality evaluator scores it.
    quality = evaluate_strategy_probe_quality("happy", [{"case_id": "generic", "rows": rows}])

    # Then: it fails because the row is template-like rather than technique-specific.
    assert quality["passed"] is False
    assert _score_value(quality["score"]) < 85
    assert any("generic" in item for item in quality["failures"])
