from __future__ import annotations

import json
from typing import Any

from ..llm_client import LLMClient
from .strategy import run_strategy_analyst
from .strategy_probe_fixtures import AGENT_STRATEGY_NAMES, output_for_agent, probe_cases
from .strategy_probe_quality import evaluate_strategy_probe_quality

class StrategyProbeClient(LLMClient):
    def __init__(self, scenario: str) -> None:
        self.scenario = scenario
        self.calls: list[str] = []

    def invoke_json(self, *, agent: str, prompt: str, schema: dict[str, Any], timeout: int | None = None) -> dict[str, Any]:
        _ = prompt, schema, timeout
        self.calls.append(agent)
        return output_for_agent(agent, self.scenario)


class RecordingLLMClient(LLMClient):
    def __init__(self, inner: LLMClient) -> None:
        self.inner = inner
        self.calls: list[str] = []

    def invoke_json(self, *, agent: str, prompt: str, schema: dict[str, Any], timeout: int | None = None) -> dict[str, Any]:
        self.calls.append(agent)
        return self.inner.invoke_json(agent=agent, prompt=prompt, schema=schema, timeout=timeout)


def run_strategy_probe(scenario: str, client: LLMClient | None = None) -> dict[str, Any]:
    if scenario not in {"happy", "edge", "mixed"}:
        raise ValueError(f"unknown strategy probe scenario: {scenario}")
    probe_client = RecordingLLMClient(client) if client is not None else StrategyProbeClient(scenario)
    table_counts: list[int] = []
    output_chunks: list[str] = []
    cases: list[dict[str, Any]] = []
    for case in probe_cases(scenario):
        result = run_strategy_analyst(probe_client, case.normalized, case.feature_hints)
        rows = list(result.get("strategy_assessments") or [])
        table_counts.append(len(rows))
        output_chunks.append(json.dumps(result, ensure_ascii=False))
        case_result: dict[str, Any] = {"case_id": case.case_id, "rows": rows}
        case_result["quality"] = evaluate_strategy_probe_quality(scenario, [case_result])
        cases.append(case_result)
    calls = list(getattr(probe_client, "calls", []))
    agents = _summarize_agents(calls, output_chunks)
    quality = evaluate_strategy_probe_quality(scenario, cases)
    failures = _probe_failures(scenario, table_counts, agents, quality)
    return {
        "scenario": scenario,
        "agent_count": len(agents),
        "total_calls": len(calls),
        "table_counts": table_counts,
        "agents": agents,
        "cases": cases,
        "quality": quality,
        "failures": failures,
    }


def _summarize_agents(calls: list[str], output_chunks: list[str]) -> dict[str, dict[str, Any]]:
    agents: dict[str, dict[str, Any]] = {}
    for agent in AGENT_STRATEGY_NAMES:
        strategy_name = AGENT_STRATEGY_NAMES[agent]
        verdicts = _verdicts_for(strategy_name, output_chunks)
        agents[agent] = {
            "call_count": calls.count(agent),
            "strategy_names": [strategy_name] if verdicts else [],
            "verdicts": sorted(set(verdicts)),
        }
    return agents


def _verdicts_for(strategy_name: str, output_chunks: list[str]) -> list[str]:
    verdicts: list[str] = []
    for chunk in output_chunks:
        data = json.loads(chunk)
        for row in data.get("strategy_assessments") or []:
            if row.get("strategy_name") == strategy_name:
                verdicts.append(str(row.get("verdict") or ""))
    return verdicts


def _probe_failures(
    scenario: str,
    table_counts: list[int],
    agents: dict[str, dict[str, Any]],
    quality: dict[str, Any],
) -> list[str]:
    failures: list[str] = []
    if len(agents) != 9:
        failures.append("agent_count")
    if any(count != 9 for count in table_counts):
        failures.append("table_counts")
    for agent, details in agents.items():
        if details["call_count"] != 3:
            failures.append(f"{agent}:call_count")
        if details["strategy_names"] != [AGENT_STRATEGY_NAMES[agent]]:
            failures.append(f"{agent}:strategy_name")
        if scenario == "edge" and details["verdicts"] != ["not_enough_data"]:
            failures.append(f"{agent}:edge_verdict")
    if not quality.get("passed"):
        failures.append("output_quality")
    return failures
