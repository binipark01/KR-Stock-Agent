from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA
from .common import invoke_agent


def run_macro_market_analyst(client: LLMClient, normalized: dict[str, Any]) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="macro_market_analyst",
        task=(
            "한국장 전체 시장 환경과 해외/매크로 환경을 함께 해석한다. 코스피/코스닥 지수 방향, 업종 지수, "
            "업종별 투자자 수급, 프로그램/시장 수급 context가 종목 판단에 우호적인지 불리한지 판단한다. "
            "추가로 미국 주요지수, 나스닥 선물, 나스닥, S&P500, 다우, 미국 반도체 proxy, 원/달러, 미국 10년물, WTI, VIX가 "
            "국장 risk-on/risk-off와 해당 종목 테마에 어떤 영향을 주는지 분리한다. "
            "시장 또는 해외/매크로 context가 없거나 부분 수집이면 이를 리스크/unknowns로 명확히 분리한다."
        ),
        payload={"evidence": normalized},
        schema=ANALYST_SCHEMA,
    )
