from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_data_quality_analyst(client: LLMClient, normalized: dict[str, Any]) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="data_quality_analyst",
        task=(
            "수집 시각, source_trace, missing, warnings를 검토해 판단 신뢰도를 제한해야 할 데이터 품질 이슈를 정리한다. "
            "raw_sections.technical이 비어 있지 않으면 technical 전체 공백이라고 쓰지 말고 known_gaps 항목만 부족하다고 쓴다. "
            "theme_context/rankings/condition_result가 scope/status/notes를 가진 보조 context면 빈 섹션이 아니라 제한된 보조 context라고 쓴다."
        ),
        payload={"evidence": normalized},
        schema=ANALYST_SCHEMA,
    )
