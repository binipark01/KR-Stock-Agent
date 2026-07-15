from __future__ import annotations

import json

from kr_trading_agents_ext.llm_agents.strategy import run_strategy_analyst
from kr_trading_agents_ext.llm_client import FakeLLMClient

EXPECTED_STRATEGY_AGENTS = {
    "strategy_closing_bet_analyst",
    "strategy_early_theme_analyst",
    "strategy_flow_analyst",
    "strategy_breakout_analyst",
    "strategy_pair_trade_analyst",
    "strategy_closing_auction_analyst",
    "strategy_event_timing_analyst",
    "strategy_opening_bet_analyst",
    "strategy_rebound_hedge_analyst",
}

EXPECTED_STRATEGY_AGENT_ORDER = [
    "strategy_closing_bet_analyst",
    "strategy_early_theme_analyst",
    "strategy_flow_analyst",
    "strategy_breakout_analyst",
    "strategy_pair_trade_analyst",
    "strategy_closing_auction_analyst",
    "strategy_event_timing_analyst",
    "strategy_opening_bet_analyst",
    "strategy_rebound_hedge_analyst",
]

STRATEGY_EVIDENCE = {"facts": [], "raw_sections": {"technical": {"current_price": 1000}}}


def _claim(text: str, ref: str) -> dict:
    return {"claim": text, "source_refs": [ref], "strength": "medium"}


def _risk(text: str, ref: str) -> dict:
    return {"claim": text, "source_refs": [ref], "severity": "medium", "unknown": False}


def strategy_response(agent: str, strategy_name: str | None = None) -> dict:
    name = strategy_name or {
        "strategy_closing_bet_analyst": "종가베팅 매매",
        "strategy_early_theme_analyst": "시세 초입 매매",
        "strategy_breakout_analyst": "돌파 매매",
        "strategy_flow_analyst": "수급 매매",
        "strategy_pair_trade_analyst": "짝꿍 매매",
        "strategy_closing_auction_analyst": "동시호가 매매",
        "strategy_event_timing_analyst": "특수 이벤트 및 상황별 매매",
        "strategy_opening_bet_analyst": "시가 베팅 및 오전장 매매",
        "strategy_rebound_hedge_analyst": "투매 잡기 및 해지 테마 매매",
    }.get(agent, "전략 점검")
    return {
        "report": {
            "agent": agent,
            "stance": "neutral",
            "confidence": 0.5,
            "summary": "전략 조정자가 기법군을 나눠 원자료로 다시 판단했습니다.",
            "key_evidence": [_claim("원자료 기반 판단", "raw_sections.technical")],
            "risks": [_risk("추가 확인 필요", "raw_sections.technical")],
            "unknowns": [],
        },
        "strategy_assessments": [
            {
                "strategy_name": name,
                "verdict": "watch",
                "confidence": 0.5,
                "why_good": [_claim("돌파 후보 원자료 확인", "raw_sections.technical")],
                "why_bad_or_missing": [_risk("돌파 유지 확인 부족", "raw_sections.technical")],
                "entry_condition": "돌파 유지 확인 시 관찰",
                "stop_condition": "돌파 가격 재이탈",
                "must_check_next": ["거래대금 유지"],
            }
        ],
    }


def capture_strategy_prompts(feature_hints: dict) -> tuple[dict[str, dict], dict]:
    prompts: dict[str, str] = {}

    def responder(agent: str, prompt: str, schema: dict) -> dict:
        prompts[agent] = prompt
        return strategy_response(agent)

    result = run_strategy_analyst(FakeLLMClient(responder), STRATEGY_EVIDENCE, feature_hints)
    return {agent: json.loads(prompt) for agent, prompt in prompts.items()}, result
