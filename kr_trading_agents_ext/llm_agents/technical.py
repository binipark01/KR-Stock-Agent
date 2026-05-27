from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_technical_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="technical_analyst",
        task="가격 위치, 전고점/신고가/라운드피겨/이동평균/거래대금 관점으로 단기 기술 상태를 해석한다.",
        payload={"evidence": normalized, "feature_hints": {"technical_related": feature_hints.get("strategy_checklists", [])[:8]}},
        schema=ANALYST_SCHEMA,
    )
