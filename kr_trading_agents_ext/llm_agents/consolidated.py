from __future__ import annotations

from typing import Any

from ..llm_client import LLMClient
from ..llm_schemas import ANALYST_SCHEMA, MARKET_ANALYST_SCHEMA, RELATED_STOCK_SCHEMA
from .common import invoke_agent


def _domain_contexts(feature_hints: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(feature_hints, dict):
        return {}
    value = feature_hints.get("domain_contexts")
    return value if isinstance(value, dict) else {}


def run_market_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    raw_sections = normalized.get("raw_sections") or {}
    domains = _domain_contexts(feature_hints)
    return invoke_agent(
        client,
        agent="market_analyst",
        task=(
            "가격, 거래량, 외국인/기관/프로그램/개인 수급, 유동성, 상대강도, 시장/매크로, "
            "시간외 힌트를 하나의 시장 관점으로 종합한다. 원자료와 source_refs 기준으로만 판단한다."
        ),
        payload={
            "evidence": normalized,
            "feature_hints": {
                "flow_inputs": feature_hints.get("flow_inputs"),
                "technical_inputs": raw_sections.get("technical", {}),
                "market_context": raw_sections.get("market_context") or raw_sections.get("global_macro_context"),
                "liquidity_inputs": domains.get("liquidity"),
                "relative_strength_inputs": domains.get("relative_strength"),
                "after_hours_inputs": domains.get("after_hours"),
            },
        },
        schema=MARKET_ANALYST_SCHEMA,
    )


def run_news_sentiment_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    domains = _domain_contexts(feature_hints)
    return invoke_agent(
        client,
        agent="news_sentiment_analyst",
        task=(
            "뉴스, 공시, 재료, 정책/섹터 이벤트, 오버행과 심리 리스크를 하나의 이벤트 관점으로 종합한다. "
            "헤드라인 수준과 확인된 공시를 분리하고, 확인되지 않은 영향은 unknowns에 둔다."
        ),
        payload={
            "evidence": normalized,
            "feature_hints": {
                "disclosure_inputs": domains.get("disclosure"),
                "catalyst_inputs": domains.get("catalyst"),
                "overhang_inputs": domains.get("overhang"),
            },
        },
        schema=ANALYST_SCHEMA,
    )


def run_theme_peer_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    domains = _domain_contexts(feature_hints)
    return invoke_agent(
        client,
        agent="theme_peer_analyst",
        task=(
            "테마, 섹터, 관련주 후보를 함께 보고 현재 종목이 주도주인지 후발주인지, "
            "관련 후보 중 의미 있는 비교 대상이 있는지 선별한다. 관련주는 매수 추천이 아니라 정보 지도다."
        ),
        payload={
            "evidence": normalized,
            "decision_policy": {
                "theme_universe_role": "advisory_candidate_map_only",
                "selection_style": "curated_when_evidence_supports_it",
                "may_omit_candidates": True,
            },
            "feature_hints": {
                "theme_inputs": domains.get("theme"),
                "related_stock_inputs": domains.get("related_stock", {}),
            },
        },
        schema=RELATED_STOCK_SCHEMA,
    )


def run_fundamentals_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    domains = _domain_contexts(feature_hints)
    return invoke_agent(
        client,
        agent="fundamental_analyst",
        task=(
            "실적, 재무, 밸류에이션, 사업 품질을 보되 데이터 품질과 이전 판단 기록도 신뢰도 제한 요인으로 함께 점검한다. "
            "단기 거래와 중장기 품질을 분리해서 판단한다."
        ),
        payload={
            "evidence": normalized,
            "feature_hints": {
                "fundamental_inputs": domains.get("fundamental"),
                "data_quality_inputs": {
                    "warnings": normalized.get("warnings"),
                    "source_trace": normalized.get("source_trace"),
                    "raw_sections_present": sorted((normalized.get("raw_sections") or {}).keys()),
                },
                "memory_inputs": domains.get("memory"),
            },
        },
        schema=ANALYST_SCHEMA,
    )
