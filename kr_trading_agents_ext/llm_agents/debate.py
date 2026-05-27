from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import DEBATE_SCHEMA
from .common import invoke_agent


def run_bull_researcher(client: LLMClient, analyst_reports: list[dict[str, Any]], strategy_table: list[dict[str, Any]]) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="bull_researcher",
        task="강세 관점에서 접근 가능한 논리를 만들되, 과장하지 말고 analyst_reports의 source_refs가 있는 근거만 사용한다.",
        payload={"analyst_reports": analyst_reports, "strategy_table": strategy_table},
        schema=DEBATE_SCHEMA,
    )


def run_bear_researcher(client: LLMClient, analyst_reports: list[dict[str, Any]], strategy_table: list[dict[str, Any]]) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="bear_researcher",
        task="약세/회피 관점에서 핵심 리스크와 반대 논리를 만든다. 데이터 공백도 리스크로 다룬다.",
        payload={"analyst_reports": analyst_reports, "strategy_table": strategy_table},
        schema=DEBATE_SCHEMA,
    )
