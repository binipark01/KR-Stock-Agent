from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_theme_analyst(client: LLMClient, normalized: dict[str, Any]) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="theme_analyst",
        task="테마, 대장주성, 시장/섹터 확산 여부를 해석한다. 테마 원자료가 부족하면 이를 명확히 말한다.",
        payload={"evidence": normalized},
        schema=ANALYST_SCHEMA,
    )
