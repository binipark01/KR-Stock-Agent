from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_flow_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="flow_analyst",
        task="프로그램/외국인/기관/개인 수급과 거래대금 지속성을 해석한다. flow_inputs는 원자료를 actor별로 표준화한 입력표일 뿐이며, 결론은 LLM이 source_refs 기반으로 직접 판단한다.",
        payload={
            "evidence": normalized,
            "feature_hints": {
                "flow_inputs": feature_hints.get("flow_inputs"),
            },
        },
        schema=ANALYST_SCHEMA,
    )
