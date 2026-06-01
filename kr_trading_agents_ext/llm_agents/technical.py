from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_technical_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    technical_inputs = (normalized.get("raw_sections") or {}).get("technical", {})
    return invoke_agent(
        client,
        agent="technical_analyst",
        task=(
            "가격/거래량/변동성/차트 원자료를 해석한다. technical_inputs는 차트 입력값을 모아둔 자료일 뿐이며 "
            "전략 점수나 룰 결론을 사용하지 말고 source_refs 기반으로 직접 판단한다."
        ),
        payload={"evidence": normalized, "feature_hints": {"technical_inputs": technical_inputs}},
        schema=ANALYST_SCHEMA,
    )
