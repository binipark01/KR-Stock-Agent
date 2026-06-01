from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_liquidity_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    domain_contexts = feature_hints.get("domain_contexts") if isinstance(feature_hints, dict) else {}
    return invoke_agent(
        client,
        agent="liquidity_analyst",
        task=(
            "거래대금, 거래량, 호가 스프레드, 매수/매도 잔량, 체결 가능성을 보고 실제로 접근 가능한 종목인지 판단한다. 얇은 호가나 거래대금 부족은 리스크로 분리한다."
        ),
        payload={
            "evidence": normalized,
            "feature_hints": {
                "liquidity_inputs": (domain_contexts or {}).get("liquidity"),
            },
        },
        schema=ANALYST_SCHEMA,
    )
