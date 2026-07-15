from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Final

from ..llm_client import LLMCallError, LLMClient
from ..llm_schemas import LLMOutputError, STRATEGY_SPECIALIST_SCHEMA
from .common import invoke_agent
from .strategy_merge import agent_for_brief, fallback_strategy_assessment, first_strategy_name, merge_strategy_assessments
from .strategy_report import coordinator_report, public_llm_error
from .strategy_specialists import (
    build_strategy_library,
    build_strategy_library_for_technique,
    build_strategy_specialist_briefs,
)

STRATEGY_MAX_WORKERS_ENV: Final = "KR_TRADING_AGENTS_STRATEGY_MAX_WORKERS"
DEFAULT_STRATEGY_MAX_WORKERS: Final = 4
STRATEGY_SPECIALIST_TIMEOUT: Final = 240
PRIVATE_EXECUTED_AGENTS_KEY: Final = "_executed_agents"
PRIVATE_LLM_FAILURES_KEY: Final = "_llm_failures"


def run_strategy_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    strategy_library = build_strategy_library(feature_hints)
    briefs = _selected_specialist_briefs(feature_hints)
    outputs, failures = _run_strategy_specialists(client, normalized, feature_hints, briefs)
    strategy_assessments = merge_strategy_assessments(briefs, outputs)
    if not strategy_assessments:
        strategy_assessments = [fallback_strategy_assessment()]

    executed_agents = [agent_for_brief(brief) for brief in briefs]
    report = coordinator_report(
        briefs=briefs,
        strategy_assessments=strategy_assessments,
        failures=failures,
        duplicate_risks=[],
        strategy_library=strategy_library,
    )
    return {
        "report": report,
        "strategy_assessments": strategy_assessments,
        PRIVATE_EXECUTED_AGENTS_KEY: executed_agents,
        PRIVATE_LLM_FAILURES_KEY: failures,
    }


def _selected_specialist_briefs(feature_hints: dict[str, Any]) -> list[dict[str, Any]]:
    return build_strategy_specialist_briefs(feature_hints)


def _invoke_strategy_specialist(
    client: LLMClient,
    normalized: dict[str, Any],
    feature_hints: dict[str, Any],
    brief: dict[str, Any],
) -> dict[str, Any]:
    technique_id = str(brief["technique_id"])
    technique_name = first_strategy_name(brief)
    agent = agent_for_brief(brief)
    return invoke_agent(
        client,
        agent=agent,
        task=(
            f"{technique_name} 전담 에이전트로 이 종목이 좋은지/관망인지/나쁜지 판단한다. "
            "strategy_library는 이 기법에서 사용할 기법명과 확인할 원자료 경로 목록일 뿐이다. "
            "strategy_specialist_brief의 focus, session_window, required_data_refs를 먼저 점검한다. "
            "strategy_library에 있는 단일 name에 대해 정확히 하나의 strategy_assessment를 작성한다. "
            "점수/트리거/룰 결론 없이 LLM이 원자료와 source_refs로 직접 판정한다. "
            "strategy_name에는 기법명만 쓰고 근거·조건 문장을 섞지 않는다. "
            "해당 기법에 필요한 원자료가 부족하면 not_enough_data 또는 bad를 사용한다."
        ),
        payload={
            "evidence": normalized,
            "feature_hints": {
                "strategy_library": build_strategy_library_for_technique(feature_hints, technique_id),
                "strategy_specialist_brief": brief,
            },
        },
        schema=STRATEGY_SPECIALIST_SCHEMA,
        timeout=STRATEGY_SPECIALIST_TIMEOUT,
    )


def _run_strategy_specialists(
    client: LLMClient,
    normalized: dict[str, Any],
    feature_hints: dict[str, Any],
    briefs: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    workers = _strategy_max_workers(len(briefs))
    if workers <= 1 or len(briefs) <= 1:
        return _run_strategy_specialists_serial(client, normalized, feature_hints, briefs)

    outputs: dict[str, dict[str, Any]] = {}
    failures: list[dict[str, str]] = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        future_to_agent = {
            executor.submit(_invoke_strategy_specialist, client, normalized, feature_hints, brief): agent_for_brief(brief)
            for brief in briefs
        }
        for future in as_completed(future_to_agent):
            agent = future_to_agent[future]
            try:
                outputs[agent] = future.result()
            except (LLMCallError, LLMOutputError) as exc:
                failures.append({"agent": agent, "error": public_llm_error(f"{type(exc).__name__}: {exc}")})
    return outputs, failures


def _run_strategy_specialists_serial(
    client: LLMClient,
    normalized: dict[str, Any],
    feature_hints: dict[str, Any],
    briefs: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    outputs: dict[str, dict[str, Any]] = {}
    failures: list[dict[str, str]] = []
    for brief in briefs:
        agent = agent_for_brief(brief)
        try:
            outputs[agent] = _invoke_strategy_specialist(client, normalized, feature_hints, brief)
        except (LLMCallError, LLMOutputError) as exc:
            failures.append({"agent": agent, "error": public_llm_error(f"{type(exc).__name__}: {exc}")})
    return outputs, failures


def _strategy_max_workers(selected_count: int) -> int:
    configured = _env_int(STRATEGY_MAX_WORKERS_ENV, DEFAULT_STRATEGY_MAX_WORKERS)
    global_limit = _env_int("KR_TRADING_AGENTS_LLM_MAX_WORKERS", 6)
    return max(1, min(selected_count, configured, global_limit, 8))


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name) or default))
    except ValueError:
        return default
