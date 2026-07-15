from __future__ import annotations

from typing import Any

from .strategy_specialists import canonical_strategy_names, strategy_specialist_agent_name


def merge_strategy_assessments(
    briefs: list[dict[str, Any]],
    outputs: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    rows_by_name: dict[str, dict[str, Any]] = {}
    expected_names = _expected_strategy_names(briefs)
    for brief in briefs:
        agent = agent_for_brief(brief)
        output = outputs.get(agent) or {}
        allowed_names = _brief_strategy_names(brief)
        accepted_for_brief: set[str] = set()
        for row in output.get("strategy_assessments") or []:
            name = str(row.get("strategy_name") or "").strip()
            if not name:
                continue
            if name not in allowed_names:
                continue
            if name in accepted_for_brief or name in rows_by_name:
                continue
            rows_by_name[name] = row
            accepted_for_brief.add(name)
    return [rows_by_name.get(name) or missing_strategy_assessment(name) for name in expected_names]


def agent_for_brief(brief: dict[str, Any]) -> str:
    agent = str(brief.get("agent") or "").strip()
    if agent:
        return agent
    return strategy_specialist_agent_name(str(brief["technique_id"]))


def first_strategy_name(brief: dict[str, Any]) -> str:
    names = brief.get("strategy_names") or []
    if names:
        return str(names[0])
    return str(brief.get("label") or brief.get("technique_id") or "매매기법")


def fallback_strategy_assessment() -> dict[str, Any]:
    return {
        "strategy_name": "전략 판정 불가",
        "verdict": "not_enough_data",
        "confidence": 0.0,
        "why_good": [],
        "why_bad_or_missing": [
            {
                "claim": "관련 매매기법 LLM 결과가 없어 전략표를 자료부족으로 처리했습니다.",
                "source_refs": [],
                "severity": "high",
                "unknown": True,
            }
        ],
        "entry_condition": "원자료와 기법 판단을 보강하기 전에는 신규 진입 조건을 설정하지 않음",
        "stop_condition": "자료부족 상태에서는 신규 진입 보류",
        "must_check_next": ["전략 판단에 필요한 원자료 수집 상태와 LLM 기법 호출 상태 확인"],
    }


def missing_strategy_assessment(strategy_name: str) -> dict[str, Any]:
    return {
        "strategy_name": strategy_name,
        "verdict": "not_enough_data",
        "confidence": 0.0,
        "why_good": [],
        "why_bad_or_missing": [
            {
                "claim": f"{strategy_name} 기법은 전담 에이전트가 충분한 원자료 기반 판단을 반환하지 않아 자료부족으로 처리했습니다.",
                "source_refs": [],
                "severity": "medium",
                "unknown": True,
            }
        ],
        "entry_condition": "해당 기법의 원자료 조건이 확인되기 전까지 신규 진입 보류",
        "stop_condition": "자료부족 또는 핵심 조건 미충족",
        "must_check_next": [f"{strategy_name}에 필요한 원자료와 실시간 조건 재확인"],
    }


def _brief_strategy_names(brief: dict[str, Any]) -> set[str]:
    return {str(name).strip() for name in brief.get("strategy_names") or [] if str(name).strip()}


def _expected_strategy_names(briefs: list[dict[str, Any]]) -> list[str]:
    canonical_names = canonical_strategy_names()
    brief_names = {
        str(name).strip()
        for brief in briefs
        for name in brief.get("strategy_names") or []
        if str(name).strip()
    }
    return [name for name in canonical_names if name in brief_names]

