from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import PORTFOLIO_SCHEMA, RESEARCH_SCHEMA, RISK_REVIEW_SCHEMA, TRADER_SCHEMA
from .common import invoke_agent


def run_research_manager(
    client: LLMClient,
    analyst_reports: list[dict[str, Any]],
    strategy_table: list[dict[str, Any]],
    bull_case: dict[str, Any],
    bear_case: dict[str, Any],
) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="research_manager",
        task="분석가 보고서와 bull/bear 토론을 종합해 buy_watch/watch/avoid/not_enough_data 중 하나를 선택한다. 충돌점과 필수 확인사항을 명시한다.",
        payload={"analyst_reports": analyst_reports, "strategy_table": strategy_table, "bull_case": bull_case, "bear_case": bear_case},
        schema=RESEARCH_SCHEMA,
    )


def run_trader(client: LLMClient, research: dict[str, Any], analyst_reports: list[dict[str, Any]], strategy_table: list[dict[str, Any]]) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="trader",
        task="조건부 매매 시나리오와 의사결정 계획을 작성한다. 진입/손절/목표/비중은 근거 기반 조건문으로 쓰고, 브로커 주문이 실행된 것처럼 표현하지 않는다.",
        payload={"research": research, "analyst_reports": analyst_reports, "strategy_table": strategy_table},
        schema=TRADER_SCHEMA,
    )


def run_risk_manager(
    client: LLMClient,
    role: str,
    research: dict[str, Any],
    trader: dict[str, Any],
    analyst_reports: list[dict[str, Any]],
) -> dict[str, Any]:
    task_by_role = {
        "aggressive": "공격적 관점에서 감수 가능한 리스크와 빠른 무효화 조건을 검토한다.",
        "neutral": "중립 관점에서 데이터 충돌, 수급 반전, 뉴스 확인 필요성을 검토한다.",
        "conservative": "보수적 관점에서 신규 진입을 막아야 할 차단 리스크를 우선 검토한다.",
    }
    return invoke_agent(
        client,
        agent=f"risk_{role}",
        task=task_by_role[role],
        payload={"role": role, "research": research, "trader": trader, "analyst_reports": analyst_reports},
        schema=RISK_REVIEW_SCHEMA,
    )


def run_portfolio_manager(
    client: LLMClient,
    normalized: dict[str, Any],
    analyst_reports: list[dict[str, Any]],
    strategy_table: list[dict[str, Any]],
    bull_case: dict[str, Any],
    bear_case: dict[str, Any],
    research: dict[str, Any],
    trader: dict[str, Any],
    risk_reports: list[dict[str, Any]],
) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="portfolio_manager",
        task=(
            "최종 UI에 보여줄 판단을 만든다. final_action은 watch/buy_watch/avoid/not_enough_data 중 하나다. "
            "summary는 UI의 '정리' 문단에 그대로 표시되므로 2~4문장의 자연어 코멘트로 쓴다. "
            "summary에는 source_refs, JSON path, 목록형 나열을 넣지 말고 SOR 기준 가격, 수급 방향, 기술 확인 가능/부족 지점, 실행은 별도 레이어라는 점을 한 문단으로 종합한다. "
            "raw_sections.technical, theme_context, rankings, condition_result에 값이 들어 있으면 빈 섹션이라고 쓰지 않는다. "
            "이동평균·VWAP·대장주 순위처럼 실제로 없는 하위 항목만 부족하다고 분리한다. "
            "core_evidence/core_risks/strategy_table은 반드시 source_refs 기반이어야 한다. 브로커 주문이 실행됐다고 쓰지 않는다."
        ),
        payload={
            "evidence": normalized,
            "analyst_reports": analyst_reports,
            "strategy_table": strategy_table,
            "bull_case": bull_case,
            "bear_case": bear_case,
            "research": research,
            "trader": trader,
            "risk_reports": risk_reports,
        },
        schema=PORTFOLIO_SCHEMA,
        timeout=240,
    )
