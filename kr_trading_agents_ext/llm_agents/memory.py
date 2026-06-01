from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_memory_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    domain_contexts = feature_hints.get("domain_contexts") if isinstance(feature_hints, dict) else {}
    return invoke_agent(
        client,
        agent="memory_analyst",
        task=(
            "이전 저장 리포트와 현재 원자료를 비교해 같은 실수를 반복할 위험, 판단 변화, 추적 필요사항을 정리한다. 이전 기록이 없으면 없다고 쓰고 현재 판단을 과장하지 않는다."
        ),
        payload={
            "evidence": normalized,
            "feature_hints": {
                "memory_inputs": (domain_contexts or {}).get("memory"),
            },
        },
        schema=ANALYST_SCHEMA,
    )
