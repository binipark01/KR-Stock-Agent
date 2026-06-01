from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_overhang_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    domain_contexts = feature_hints.get("domain_contexts") if isinstance(feature_hints, dict) else {}
    return invoke_agent(
        client,
        agent="overhang_analyst",
        task=(
            "CB/BW, 유상증자, 보호예수 해제, 대주주/주요주주 물량, 신주상장 같은 오버행 리스크가 신규 진입을 막을 정도인지 판단한다."
        ),
        payload={
            "evidence": normalized,
            "feature_hints": {
                "overhang_inputs": (domain_contexts or {}).get("overhang"),
            },
        },
        schema=ANALYST_SCHEMA,
    )
