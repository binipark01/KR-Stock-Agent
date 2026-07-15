from __future__ import annotations

import copy
from pathlib import Path
from typing import TypeAlias

JsonScalar: TypeAlias = str | int | float | bool | None
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]
JsonObject: TypeAlias = dict[str, JsonValue]

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "sample_evidence.json"


def claim(text: str, *refs: str, strength: str = "medium") -> JsonObject:
    return {"claim": text, "source_refs": list(refs) or ["identity.symbol"], "strength": strength}


def risk(text: str, *refs: str, severity: str = "medium") -> JsonObject:
    return {"claim": text, "source_refs": list(refs), "severity": severity, "unknown": not bool(refs)}


def analyst(agent: str, summary: str, stance: str = "neutral") -> JsonObject:
    return {
        "agent": agent,
        "stance": stance,
        "confidence": 0.67,
        "summary": summary,
        "key_evidence": [claim(summary, "identity.symbol")],
        "risks": [risk("추가 실시간 확인 필요", "market.trading_value")],
        "unknowns": ["공시 원문 확인 필요"],
    }


def _technique_row(name: str, ref: str) -> JsonObject:
    return {
        "strategy_name": name,
        "verdict": "not_enough_data",
        "confidence": 0.35,
        "why_good": [],
        "why_bad_or_missing": [risk("기법 원자료 추가 확인 필요", ref)],
        "entry_condition": "필요 원자료 확인 전 관망",
        "stop_condition": "자료부족 상태에서는 신규 진입 보류",
        "must_check_next": ["관련 원자료 보강"],
    }


def _strategy_response(agent: str, rows: list[JsonObject]) -> JsonObject:
    return {
        "report": analyst(agent, "기법군 전담 에이전트가 원자료로 매매기법을 재판단", "neutral"),
        "strategy_assessments": copy.deepcopy(rows),
    }


def _strategy_assessments() -> list[JsonObject]:
    return [
        {
            "strategy_name": "돌파 매매",
            "verdict": "watch",
            "confidence": 0.64,
            "why_good": [claim("거래대금과 가격 흐름이 돌파 관찰권", "market.trading_value", "technical.pct_change")],
            "why_bad_or_missing": [risk("돌파 후 유지 확인은 아직 부족", "technical.breakout")],
            "entry_condition": "전고점 재돌파 후 거래대금 유지 시 관찰",
            "stop_condition": "돌파 가격 재이탈 또는 프로그램 순매도 확대",
            "must_check_next": ["실시간 고점 유지", "프로그램 수급 반전 여부"],
        },
        {
            "strategy_name": "수급 매매",
            "verdict": "good",
            "confidence": 0.72,
            "why_good": [claim("외국인/기관/프로그램 수급을 함께 확인", "flow.foreign.qty", "flow.institution.qty", "flow.program.qty")],
            "why_bad_or_missing": [risk("수급 값의 수집 시각 차이 확인 필요", "flow.program.qty")],
            "entry_condition": "수급 2주체 이상 순매수 유지 시 분할 관찰",
            "stop_condition": "핵심 수급 2주체 이상 순매도 전환",
            "must_check_next": ["개인 수급 반대 방향 확인"],
        },
    ]


def fake_responses() -> dict[str, JsonObject]:
    strategy_assessments = _strategy_assessments()
    return {
        "market_analyst": {
            **analyst("market_analyst", "수급, 가격, 거래대금은 관찰권이나 실시간 확인이 필요", "bullish"),
            "market_gate": {
                "state": "neutral",
                "reasons": ["거래대금 원자료와 수급은 관찰권이나 추가 확인 필요"],
            },
        },
        "news_sentiment_analyst": analyst("news_sentiment_analyst", "뉴스와 공시는 모멘텀 보조이나 원문 확인이 필요", "neutral"),
        "theme_peer_analyst": {
            "report": analyst("theme_peer_analyst", "관련주는 반도체/HBM 테마 공유 후보 중심", "neutral"),
            "related_stocks": [
                {
                    "symbol": "000660",
                    "name": "SK하이닉스",
                    "relationship": "same_theme",
                    "relation_strength": "high",
                    "summary": "반도체/HBM 테마를 공유하는 관련 후보입니다.",
                    "why_related": [claim("반도체/HBM 테마를 공유", "raw_sections.related_stock_context.items")],
                    "risks": [risk("개별 수급, 공시, 차트는 별도 확인 필요", "raw_sections.related_stock_context.items")],
                    "info_gaps": ["관련주의 실시간 수급과 공시는 아직 독립 분석하지 않음"],
                }
            ],
            "caveats": ["관련주는 정보 지도이며 매수 우선순위가 아닙니다."],
        },
        "flow_analyst": analyst("flow_analyst", "수급은 우호적이나 시각 확인이 필요", "bullish"),
        "macro_market_analyst": analyst("macro_market_analyst", "시장 전체 환경은 부분 확인이라 watch 기준이 필요", "neutral"),
        "news_analyst": analyst("news_analyst", "뉴스는 모멘텀 보조 수준", "neutral"),
        "disclosure_analyst": analyst("disclosure_analyst", "공시 위험은 추가 확인 필요", "neutral"),
        "catalyst_analyst": analyst("catalyst_analyst", "재료는 보조 모멘텀이나 원문 확인 필요", "neutral"),
        "relative_strength_analyst": analyst("relative_strength_analyst", "시장 대비 상대강도는 중립", "neutral"),
        "liquidity_analyst": analyst("liquidity_analyst", "거래대금과 호가를 확인해야 한다", "neutral"),
        "after_hours_analyst": analyst("after_hours_analyst", "시간외 데이터는 확인 필요", "unknown"),
        "fundamental_analyst": analyst("fundamental_analyst", "실적/재무는 보조 확인 단계", "neutral"),
        "overhang_analyst": analyst("overhang_analyst", "오버행 위험은 공시 확인 전 확정 불가", "neutral"),
        "memory_analyst": analyst("memory_analyst", "이전 판단 기록은 참고 수준", "neutral"),
        "theme_analyst": analyst("theme_analyst", "테마 확산은 일부 확인", "neutral"),
        "related_stock_analyst": {
            "report": analyst("related_stock_analyst", "관련주는 반도체/HBM 테마 공유 후보 중심", "neutral"),
            "related_stocks": [
                {
                    "symbol": "000660",
                    "name": "SK하이닉스",
                    "relationship": "same_theme",
                    "relation_strength": "high",
                    "summary": "반도체/HBM 테마를 공유하는 관련 후보입니다.",
                    "why_related": [claim("반도체/HBM 테마를 공유", "raw_sections.related_stock_context.items")],
                    "risks": [risk("개별 수급·공시·차트는 별도 확인 필요", "raw_sections.related_stock_context.items")],
                    "info_gaps": ["관련주의 실시간 수급과 공시는 아직 독립 분석하지 않음"],
                }
            ],
            "caveats": ["관련주는 후보 맵이며 매수 우선순위가 아닙니다."],
        },
        "technical_analyst": analyst("technical_analyst", "가격은 돌파 관찰권", "bullish"),
        "data_quality_analyst": analyst("data_quality_analyst", "데이터 품질은 사용 가능하나 공시 확인 필요", "neutral"),
        "strategy_closing_bet_analyst": _strategy_response("strategy_closing_bet_analyst", [_technique_row("종가베팅 매매", "raw_sections.after_hours_context")]),
        "strategy_early_theme_analyst": _strategy_response("strategy_early_theme_analyst", [_technique_row("시세 초입 매매", "raw_sections.theme_context")]),
        "strategy_flow_analyst": _strategy_response("strategy_flow_analyst", [strategy_assessments[1]]),
        "strategy_breakout_analyst": _strategy_response("strategy_breakout_analyst", [strategy_assessments[0]]),
        "strategy_pair_trade_analyst": _strategy_response("strategy_pair_trade_analyst", [_technique_row("짝꿍 매매", "raw_sections.theme_context")]),
        "strategy_closing_auction_analyst": _strategy_response("strategy_closing_auction_analyst", [_technique_row("동시호가 매매", "raw_sections.after_hours_context")]),
        "strategy_event_timing_analyst": _strategy_response("strategy_event_timing_analyst", [_technique_row("특수 이벤트 및 상황별 매매", "raw_sections.news")]),
        "strategy_opening_bet_analyst": _strategy_response("strategy_opening_bet_analyst", [_technique_row("시가 베팅 및 오전장 매매", "raw_sections.news")]),
        "strategy_rebound_hedge_analyst": _strategy_response("strategy_rebound_hedge_analyst", [_technique_row("투매 잡기 및 해지 테마 매매", "raw_sections.technical")]),
        "strategy_analyst": {
            "report": analyst("strategy_analyst", "단기 기법은 수급추종과 돌파 관찰 우위", "bullish"),
            "strategy_assessments": copy.deepcopy(strategy_assessments),
        },
        "bull_researcher": {
            "role": "bull",
            "thesis": "수급과 거래대금이 유지되면 조건부 접근 논리가 있다.",
            "support": [claim("수급 동반 확인", "flow.foreign.qty", "flow.institution.qty")],
            "challenges": [risk("돌파 유지 확인 부족", "technical.breakout")],
            "confidence": 0.63,
        },
        "bear_researcher": {
            "role": "bear",
            "thesis": "뉴스/공시 확인과 수급 반전 리스크가 남아 있다.",
            "support": [claim("리스크 점검 필요", "news.1.title")],
            "challenges": [risk("실시간 수급 반전 가능", "flow.program.qty")],
            "confidence": 0.61,
        },
        "research_manager": {
            "rating": "watch",
            "confidence": 0.66,
            "thesis": "조건부 관찰은 가능하지만 돌파 확인 전 추격은 제한한다.",
            "key_evidence": [claim("수급과 거래대금이 관찰 근거", "flow.foreign.qty", "market.trading_value")],
            "key_risks": [risk("돌파 유지와 공시 확인 부족", "technical.breakout", "news.1.title")],
            "conflicts": ["수급은 우호적이나 뉴스 확정성은 낮음"],
            "required_checks": ["SOR 가격 확인"],
        },
        "trader": {
            "action": "watch",
            "entry_plan": "전고점 재돌파와 수급 유지 동시 확인 시만 관찰",
            "stop_loss": "전일 고점 재이탈 또는 프로그램 순매도 확대",
            "target_logic": "직전 매물대까지 단기 관찰",
            "position_size_logic": "확인 전 0%, 확인 후 소액",
            "not_order_instruction": True,
            "no_position_gate": {
                "triggered": False,
                "reasons": ["무포지션 조건은 현재 fixture에서 직접 트리거되지 않음"],
            },
        },
        "risk_aggressive": {
            "role": "aggressive",
            "risk_level": "medium",
            "blockers": [],
            "cautions": [risk("돌파 실패 시 손절 빠르게 필요", "technical.breakout")],
            "required_checks": ["체결강도 유지"],
            "confidence": 0.6,
        },
        "risk_neutral": {
            "role": "neutral",
            "risk_level": "medium",
            "blockers": [],
            "cautions": [risk("뉴스 원문 확인 전 확정 판단 금지", "news.1.title")],
            "required_checks": ["뉴스 원문 확인"],
            "confidence": 0.65,
        },
        "risk_conservative": {
            "role": "conservative",
            "risk_level": "medium",
            "blockers": [],
            "cautions": [risk("수급 반전 시 관망", "flow.program.qty")],
            "required_checks": ["외국인/기관 수급 유지"],
            "confidence": 0.7,
        },
        "portfolio_manager": {
            "final_action": "watch",
            "final_rating": "관망",
            "headline": "수급 기반 관찰, 돌파 확인 전 추격 금지",
            "summary": "LLM 에이전트들은 수급과 거래대금을 근거로 관찰은 가능하나 돌파 유지와 뉴스 확인이 필요하다고 정리했다.",
            "core_evidence": [claim("수급과 거래대금이 관찰 근거", "flow.foreign.qty", "flow.institution.qty", "market.trading_value")],
            "core_risks": [risk("돌파 유지 확인 부족", "technical.breakout")],
            "strategy_table": copy.deepcopy(strategy_assessments),
            "data_quality": {"missing": [], "warnings": [], "notes": ["fixture 기반"], "llm_error": "", "risk_level": "medium"},
            "next_checks": ["실시간 SOR 가격 확인", "프로그램 수급 유지 확인"],
            "confidence": 0.67,
        },
    }
