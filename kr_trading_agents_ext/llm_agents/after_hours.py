from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_after_hours_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    domain_contexts = feature_hints.get("domain_contexts") if isinstance(feature_hints, dict) else {}
    return invoke_agent(
        client,
        agent="after_hours_analyst",
        task=(
            "시간외 단일가, 장전/장후 힌트, 종가/시초가 시나리오를 보고 다음 거래일 갭 리스크와 확인해야 할 조건을 판단한다. 미수집이면 미수집이라고 명확히 쓴다."
        ),
        payload={
            "evidence": normalized,
            "feature_hints": {
                "after_hours_inputs": (domain_contexts or {}).get("after_hours"),
            },
        },
        schema=ANALYST_SCHEMA,
    )
