from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import STRATEGY_ANALYST_SCHEMA
from .common import invoke_agent


def run_strategy_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="strategy_analyst",
        task=(
            "매매 기법별로 이 종목이 좋은지/관망인지/나쁜지 판단한다. "
            "기존 rule 점수는 참고 체크리스트일 뿐 최종 판정 근거로 그대로 쓰지 않는다. "
            "strategy_name에는 기법명만 쓰고 근거·조건 문장을 섞지 않는다. "
            "전고점 돌파, 신고가/라운드피겨, 수급추종, 테마주도, 눌림목, 종가베팅, VI/상따, 낙폭과대 등을 source_refs 기반으로 평가한다."
        ),
        payload={"evidence": normalized, "feature_hints": feature_hints},
        schema=STRATEGY_ANALYST_SCHEMA,
        timeout=240,
    )
