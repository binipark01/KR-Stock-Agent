from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_disclosure_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    domain_contexts = feature_hints.get("domain_contexts") if isinstance(feature_hints, dict) else {}
    return invoke_agent(
        client,
        agent="disclosure_analyst",
        task=(
            "공시/DART/뉴스성 공시 후보를 보고 유상증자, CB/BW, 감사, 거래정지, 상장폐지, 소송, 최대주주 변경 같은 진입 차단 리스크와 확인할 공시를 source_refs 기반으로 판단한다."
        ),
        payload={
            "evidence": normalized,
            "feature_hints": {
                "disclosure_inputs": (domain_contexts or {}).get("disclosure"),
            },
        },
        schema=ANALYST_SCHEMA,
    )
