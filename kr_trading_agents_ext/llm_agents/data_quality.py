from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_data_quality_analyst(client: LLMClient, normalized: dict[str, Any]) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="data_quality_analyst",
        task="수집 시각, source_trace, missing, warnings를 검토해 판단 신뢰도를 제한해야 할 데이터 품질 이슈를 정리한다.",
        payload={"evidence": normalized},
        schema=ANALYST_SCHEMA,
    )
