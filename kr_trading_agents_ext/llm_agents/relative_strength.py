from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_relative_strength_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    domain_contexts = feature_hints.get("domain_contexts") if isinstance(feature_hints, dict) else {}
    return invoke_agent(
        client,
        agent="relative_strength_analyst",
        task=(
            "종목 등락률을 코스피/코스닥/업종/테마/글로벌 위험선호와 비교해 시장 대비 강한지 약한지 판단한다. 강하면 추세 근거, 약하면 회피 근거로 분리한다."
        ),
        payload={
            "evidence": normalized,
            "feature_hints": {
                "relative_strength_inputs": (domain_contexts or {}).get("relative_strength"),
            },
        },
        schema=ANALYST_SCHEMA,
    )
