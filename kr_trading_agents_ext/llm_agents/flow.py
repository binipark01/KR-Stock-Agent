from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_flow_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="flow_analyst",
        task="프로그램/외국인/기관/개인 수급과 거래대금 지속성을 해석한다. 코드 점수표를 복사하지 말고 원자료 source_refs 기반으로 판단한다.",
        payload={"evidence": normalized, "feature_hints": {"flow_related": feature_hints.get("strategy_checklists", [])[:4]}},
        schema=ANALYST_SCHEMA,
    )
