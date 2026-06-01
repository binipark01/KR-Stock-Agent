from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_fundamental_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    domain_contexts = feature_hints.get("domain_contexts") if isinstance(feature_hints, dict) else {}
    return invoke_agent(
        client,
        agent="fundamental_analyst",
        task=(
            "실적, 재무, 밸류에이션, 컨센서스, 리서치 수집 상태를 보고 기업 체력이 단기 매매 판단을 지지하는지 또는 막는지 판단한다."
        ),
        payload={
            "evidence": normalized,
            "feature_hints": {
                "fundamental_inputs": (domain_contexts or {}).get("fundamental"),
            },
        },
        schema=ANALYST_SCHEMA,
    )
