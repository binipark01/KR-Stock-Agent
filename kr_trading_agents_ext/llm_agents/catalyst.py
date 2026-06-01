from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_catalyst_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    domain_contexts = feature_hints.get("domain_contexts") if isinstance(feature_hints, dict) else {}
    return invoke_agent(
        client,
        agent="catalyst_analyst",
        task=(
            "뉴스/공시/정책/수주/실적 재료의 질, 지속성, 선반영 가능성, 부정 재료 여부를 판단한다. 제목만 있으면 제목 근거라고 표시하고 원문 확인 필요사항을 unknowns에 둔다."
        ),
        payload={
            "evidence": normalized,
            "feature_hints": {
                "catalyst_inputs": (domain_contexts or {}).get("catalyst"),
            },
        },
        schema=ANALYST_SCHEMA,
    )
