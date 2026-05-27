from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_news_analyst(client: LLMClient, normalized: dict[str, Any]) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="news_analyst",
        task="뉴스/공시성 재료를 해석한다. 제목만 있으면 제목 근거임을 표시하고, 공시 확인이 필요하면 unknowns에 넣는다.",
        payload={"evidence": normalized},
        schema=ANALYST_SCHEMA,
    )
