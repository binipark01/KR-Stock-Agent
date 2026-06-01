from __future__ import annotations

from typing import Any

from ..llm_client import LLMClient
from ..llm_schemas import RELATED_STOCK_SCHEMA
from .common import invoke_agent


def run_related_stock_analyst(
    client: LLMClient,
    normalized: dict[str, Any],
    feature_hints: dict[str, Any],
) -> dict[str, Any]:
    domain_contexts = feature_hints.get("domain_contexts") if isinstance(feature_hints, dict) else {}
    return invoke_agent(
        client,
        agent="related_stock_analyst",
        task="테마 유니버스 후보를 참고자료로만 사용해 현재 종목과 의미 있게 관련된 후보를 독립적으로 선별하고, 관계 강도와 정보 공백을 판단한다.",
        payload={
            "evidence": normalized,
            "decision_policy": {
                "theme_universe_role": "advisory_candidate_map_only",
                "selection_style": "curated_when_evidence_supports_it",
                "may_omit_candidates": True,
            },
            "feature_hints": {
                "related_stock_inputs": (domain_contexts or {}).get("related_stock", {}),
            },
        },
        schema=RELATED_STOCK_SCHEMA,
    )
