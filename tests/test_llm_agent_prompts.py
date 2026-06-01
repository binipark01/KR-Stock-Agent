from __future__ import annotations

import json

from kr_trading_agents_ext.llm_agents.after_hours import run_after_hours_analyst
from kr_trading_agents_ext.llm_agents.catalyst import run_catalyst_analyst
from kr_trading_agents_ext.llm_agents.consolidated import run_market_analyst, run_news_sentiment_analyst, run_theme_peer_analyst
from kr_trading_agents_ext.llm_agents.flow import run_flow_analyst
from kr_trading_agents_ext.llm_agents.common import AGENT_SYSTEM_PROMPTS, build_prompt
from kr_trading_agents_ext.llm_agents.disclosure import run_disclosure_analyst
from kr_trading_agents_ext.llm_agents.fundamental import run_fundamental_analyst
from kr_trading_agents_ext.llm_agents.liquidity import run_liquidity_analyst
from kr_trading_agents_ext.llm_agents.memory import run_memory_analyst
from kr_trading_agents_ext.llm_agents.overhang import run_overhang_analyst
from kr_trading_agents_ext.llm_agents.related_stock import run_related_stock_analyst
from kr_trading_agents_ext.llm_agents.relative_strength import run_relative_strength_analyst
from kr_trading_agents_ext.llm_agents.strategy import run_strategy_analyst
from kr_trading_agents_ext.llm_agents.technical import run_technical_analyst
from kr_trading_agents_ext.llm_client import FakeLLMClient


def test_kr_role_prompts_cover_risk_and_candidate_agents() -> None:
    required = {
        "market_analyst",
        "news_sentiment_analyst",
        "theme_peer_analyst",
        "flow_analyst",
        "technical_analyst",
        "strategy_analyst",
        "risk_aggressive",
        "risk_neutral",
        "risk_conservative",
        "portfolio_manager",
        "candidate_scan_manager",
        "related_stock_analyst",
    }

    for agent in required:
        assert AGENT_SYSTEM_PROMPTS[agent]
        assert all(isinstance(line, str) and line.strip() for line in AGENT_SYSTEM_PROMPTS[agent])


def test_korean_comments_are_not_in_llm_prompt_payload() -> None:
    prompt = build_prompt(agent="portfolio_manager", task="테스트", payload={"evidence": {}})
    decoded = json.loads(prompt)

    assert "한국어 주석" not in prompt
    assert "source_refs" in " ".join(decoded["role_prompt"])
    assert "All user-facing string values inside the JSON must be written in Korean" in decoded["output"]


def test_common_prompt_is_not_limited_to_day_or_swing_trading() -> None:
    prompt = build_prompt(agent="strategy_analyst", task="테스트", payload={"evidence": {}})

    assert "Do not limit the conclusion to day trading or swing trading" in prompt
    assert "medium-term" in prompt
    assert "long-term" in prompt


def test_related_stock_prompt_treats_theme_universe_as_advisory() -> None:
    prompt = build_prompt(agent="related_stock_analyst", task="테스트", payload={"evidence": {}})

    assert "advisory candidate map" in prompt
    assert "decide independently" in prompt
    assert "avoid copying the full universe list" in prompt


def test_consolidated_agents_receive_grouped_inputs_without_rule_reports() -> None:
    prompts: dict[str, str] = {}

    def analyst_report(agent: str) -> dict:
        return {
            "agent": agent,
            "stance": "neutral",
            "confidence": 0.5,
            "summary": "통합 관점에서 원자료를 확인했습니다.",
            "key_evidence": [{"claim": "원자료가 제공됨", "source_refs": ["raw_sections"], "strength": "medium"}],
            "risks": [{"claim": "추가 확인 필요", "source_refs": ["raw_sections"], "severity": "medium", "unknown": False}],
            "unknowns": [],
        }

    def responder(agent: str, prompt: str, schema: dict) -> dict:
        prompts[agent] = prompt
        if agent == "theme_peer_analyst":
            return {"report": analyst_report(agent), "related_stocks": [], "caveats": []}
        return analyst_report(agent)

    normalized = {"facts": [], "raw_sections": {"technical": {"current_price": 1000}, "market_context": {"kospi": 1.2}}}
    feature_hints = {
        "flow_inputs": {"actors": [{"actor": "program"}]},
        "domain_contexts": {
            "liquidity": {"trading_value": 1_000_000_000},
            "relative_strength": {"symbol_change_pct": 2.3},
            "after_hours": {"status": "not_collected"},
            "disclosure": {"latest_titles": ["공시 후보"]},
            "catalyst": {"latest_titles": ["뉴스 후보"]},
            "overhang": {"events": ["CB"]},
            "theme": {"tags": ["반도체"]},
            "related_stock": {"items": [{"symbol": "000660", "name": "SK하이닉스"}]},
        },
        "rule_reports": [{"label": "legacy_rule_report"}],
        "domain_checklists": {"flow": [{"name": "수급 룰"}]},
    }

    client = FakeLLMClient(responder)
    run_market_analyst(client, normalized, feature_hints)
    run_news_sentiment_analyst(client, normalized, feature_hints)
    run_theme_peer_analyst(client, normalized, feature_hints)

    for agent, prompt in prompts.items():
        decoded = json.loads(prompt)
        hints = decoded["payload"].get("feature_hints") or {}
        assert "rule_reports" not in hints, agent
        assert "domain_checklists" not in hints, agent
    assert "flow_inputs" in json.loads(prompts["market_analyst"])["payload"]["feature_hints"]
    assert "disclosure_inputs" in json.loads(prompts["news_sentiment_analyst"])["payload"]["feature_hints"]
    assert "related_stock_inputs" in json.loads(prompts["theme_peer_analyst"])["payload"]["feature_hints"]


def test_flow_analyst_receives_flow_inputs_without_rule_conclusion() -> None:
    prompts: dict[str, str] = {}

    def responder(agent: str, prompt: str, schema: dict) -> dict:
        prompts[agent] = prompt
        return {
            "agent": "flow_analyst",
            "stance": "neutral",
            "confidence": 0.5,
            "summary": "수급 입력표와 원자료를 함께 확인해야 합니다.",
            "key_evidence": [{"claim": "수급 입력표가 제공됨", "source_refs": ["raw_sections.flow_inputs"], "strength": "medium"}],
            "risks": [{"claim": "입력표는 결론값이 아니므로 해석이 필요함", "source_refs": ["raw_sections.symbol_flow"], "severity": "medium", "unknown": False}],
            "unknowns": [],
        }

    run_flow_analyst(
        FakeLLMClient(responder),
        {"facts": [], "raw_sections": {"flow_inputs": {"actors": [{"actor": "program", "net_buy_side": "buy"}]}}},
        {
            "flow_inputs": {"actors": [{"actor": "program", "net_buy_side": "buy"}]},
            "domain_checklists": {"flow": [{"name": "수급 추종"}]},
            "rule_reports": [{"label": "flow_rule_report", "summary": "보조"}],
        },
    )

    prompt = prompts["flow_analyst"]
    decoded = json.loads(prompt)
    assert "flow_inputs" in prompt
    assert "normalized input table" in " ".join(decoded["role_prompt"])
    assert "flow_quality" not in decoded["payload"]["feature_hints"]
    assert "flow_checklists" not in decoded["payload"]["feature_hints"]
    assert decoded["payload"]["feature_hints"]["flow_inputs"]["actors"][0]["actor"] == "program"


def test_common_prompt_uses_market_session_context_silently_for_flow_freshness() -> None:
    prompt = build_prompt(agent="flow_analyst", task="테스트", payload={"evidence": {}})

    assert "market_session_context" in prompt
    assert "latest_completed_trading_day_ok" in prompt
    assert "internal freshness guard" in prompt
    assert "do not surface requested_date/data_date explanations" in prompt


def test_information_agents_receive_inputs_not_rule_reports_or_checklists() -> None:
    prompts: dict[str, str] = {}

    def analyst_report(agent: str) -> dict:
        return {
            "agent": agent,
            "stance": "neutral",
            "confidence": 0.5,
            "summary": "원자료 입력을 확인했습니다.",
            "key_evidence": [{"claim": "입력 원자료가 제공됨", "source_refs": ["raw_sections"], "strength": "medium"}],
            "risks": [{"claim": "추가 확인이 필요함", "source_refs": ["data"], "severity": "medium", "unknown": False}],
            "unknowns": [],
        }

    def responder(agent: str, prompt: str, schema: dict) -> dict:
        prompts[agent] = prompt
        if agent == "related_stock_analyst":
            return {"report": analyst_report(agent), "related_stocks": [], "caveats": []}
        return analyst_report(agent)

    normalized = {
        "facts": [],
        "raw_sections": {
            "technical": {"current_price": 1000, "volume": 12000},
            "related_stock_context": {"items": [{"symbol": "000001", "name": "관련후보"}]},
        },
    }
    feature_hints = {
        "strategy_checklists": [{"name": "룰 기반 전략 후보"}],
        "domain_contexts": {
            "disclosure": {"latest_titles": ["공시 후보"]},
            "catalyst": {"latest_titles": ["뉴스 후보"]},
            "liquidity": {"trading_value": 1_000_000_000},
            "fundamental": {"metrics": {"per": 12}},
            "overhang": {"events": ["CB"]},
            "relative_strength": {"symbol_change_pct": 2.3},
            "after_hours": {"change_pct": 1.1},
            "memory": {"status": "none"},
            "related_stock": {"items": [{"symbol": "000001", "name": "관련후보"}]},
        },
        "domain_checklists": {
            "disclosure": [{"name": "공시 위험 룰"}],
            "catalyst": [{"name": "재료 룰"}],
            "liquidity": [{"name": "유동성 룰"}],
            "fundamental": [{"name": "재무 룰"}],
            "overhang": [{"name": "오버행 룰"}],
            "relative_strength": [{"name": "상대강도 룰"}],
            "after_hours": [{"name": "시간외 룰"}],
            "memory": [{"name": "메모리 룰"}],
            "related_stock": [{"name": "관련주 룰"}],
        },
        "rule_reports": [{"label": "legacy_rule_report", "summary": "LLM 전에 만든 결론"}],
    }
    client = FakeLLMClient(responder)

    runners = [
        run_technical_analyst,
        run_disclosure_analyst,
        run_catalyst_analyst,
        run_liquidity_analyst,
        run_fundamental_analyst,
        run_overhang_analyst,
        run_relative_strength_analyst,
        run_after_hours_analyst,
        run_memory_analyst,
        run_related_stock_analyst,
    ]
    for runner in runners:
        runner(client, normalized, feature_hints)

    for agent, prompt in prompts.items():
        decoded = json.loads(prompt)
        hints = decoded["payload"].get("feature_hints") or {}
        assert "rule_reports" not in hints, agent
        assert "domain_checklists" not in hints, agent
        assert "related_stock_checklists" not in hints, agent
        assert "technical_related" not in hints, agent

    assert json.loads(prompts["technical_analyst"])["payload"]["feature_hints"] == {
        "technical_inputs": {"current_price": 1000, "volume": 12000}
    }
    assert "related_stock_inputs" in json.loads(prompts["related_stock_analyst"])["payload"]["feature_hints"]


def test_strategy_analyst_receives_strategy_library_without_legacy_rule_conclusions() -> None:
    prompts: dict[str, str] = {}

    def responder(agent: str, prompt: str, schema: dict) -> dict:
        prompts[agent] = prompt
        return {
            "report": {
                "agent": agent,
                "stance": "neutral",
                "confidence": 0.5,
                "summary": "전략 후보를 원자료로 다시 판단했습니다.",
                "key_evidence": [{"claim": "원자료 기반 판단", "source_refs": ["raw_sections.technical"], "strength": "medium"}],
                "risks": [{"claim": "확인 필요", "source_refs": ["raw_sections.technical"], "severity": "medium", "unknown": False}],
                "unknowns": [],
            },
            "strategy_assessments": [
                {
                    "strategy_name": "전고점 돌파",
                    "verdict": "watch",
                    "confidence": 0.5,
                    "why_good": [{"claim": "가격 원자료 확인", "source_refs": ["raw_sections.technical"], "strength": "medium"}],
                    "why_bad_or_missing": [
                        {"claim": "돌파 확인 부족", "source_refs": ["raw_sections.technical"], "severity": "medium", "unknown": False}
                    ],
                    "entry_condition": "전고점 재확인 시 관찰",
                    "stop_condition": "돌파 실패 시 제외",
                    "must_check_next": ["거래대금 유지"],
                }
            ],
        }

    run_strategy_analyst(
        FakeLLMClient(responder),
        {"facts": [], "raw_sections": {"technical": {"current_price": 1000}}},
        {
            "strategy_checklists": [
                {
                    "name": "전고점 돌파",
                    "category": "technical",
                    "legacy_check_score": 90,
                    "legacy_confidence": 0.9,
                    "observed_good": ["전고점 돌파 룰 충족"],
                    "observed_bad_or_missing": ["없음"],
                    "entry_template": "전고점 재돌파",
                    "exit_template": "전고점 이탈",
                    "data_refs": ["raw_sections.technical"],
                }
            ],
            "short_term_checklists": [],
            "domain_checklists": {"technical": [{"name": "기술 룰"}]},
            "rule_reports": [{"label": "strategy_rule_report", "summary": "룰 결론"}],
        },
    )

    decoded = json.loads(prompts["strategy_analyst"])
    hints = decoded["payload"]["feature_hints"]
    assert set(hints) == {"strategy_library"}
    assert hints["strategy_library"][0] == {
        "name": "전고점 돌파",
        "category": "technical",
        "entry_template": "전고점 재돌파",
        "exit_template": "전고점 이탈",
        "data_refs": ["raw_sections.technical"],
    }
    assert "legacy_check_score" not in json.dumps(hints, ensure_ascii=False)
    assert "observed_good" not in json.dumps(hints, ensure_ascii=False)
    assert "rule_reports" not in json.dumps(hints, ensure_ascii=False)
