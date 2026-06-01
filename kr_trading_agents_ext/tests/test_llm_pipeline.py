
from __future__ import annotations

import copy
import json
from pathlib import Path

from kr_trading_agents_ext.adapters import evidence_from_json
from kr_trading_agents_ext.llm_client import CodexCLIClient, FakeLLMClient, LLMCallError
from kr_trading_agents_ext.llm_pipeline import _max_workers, llm_result_to_markdown, run_llm_analysis, run_llm_candidate_scan, strategy_rows

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "sample_evidence.json"


def claim(text: str, *refs: str, strength: str = "medium") -> dict:
    return {"claim": text, "source_refs": list(refs) or ["identity.symbol"], "strength": strength}


def risk(text: str, *refs: str, severity: str = "medium") -> dict:
    return {"claim": text, "source_refs": list(refs), "severity": severity, "unknown": not bool(refs)}


def analyst(agent: str, summary: str, stance: str = "neutral") -> dict:
    return {
        "agent": agent,
        "stance": stance,
        "confidence": 0.67,
        "summary": summary,
        "key_evidence": [claim(summary, "identity.symbol")],
        "risks": [risk("추가 실시간 확인 필요", "market.trading_value")],
        "unknowns": ["공시 원문 확인 필요"],
    }


def fake_responses() -> dict:
    strategy_assessments = [
        {
            "strategy_name": "전고점 돌파",
            "verdict": "watch",
            "confidence": 0.64,
            "why_good": [claim("거래대금과 가격 흐름이 돌파 관찰권", "market.trading_value", "technical.pct_change")],
            "why_bad_or_missing": [risk("돌파 후 유지 확인은 아직 부족", "technical.breakout")],
            "entry_condition": "전고점 재돌파 후 거래대금 유지 시 관찰",
            "stop_condition": "돌파 가격 재이탈 또는 프로그램 순매도 확대",
            "must_check_next": ["실시간 고점 유지", "프로그램 수급 반전 여부"],
        },
        {
            "strategy_name": "수급 추종",
            "verdict": "good",
            "confidence": 0.72,
            "why_good": [claim("외국인/기관/프로그램 수급을 함께 확인", "flow.foreign.qty", "flow.institution.qty", "flow.program.qty")],
            "why_bad_or_missing": [risk("수급 값의 수집 시각 차이 확인 필요", "flow.program.qty")],
            "entry_condition": "수급 2주체 이상 순매수 유지 시 분할 관찰",
            "stop_condition": "핵심 수급 2주체 이상 순매도 전환",
            "must_check_next": ["개인 수급 반대 방향 확인"],
        },
    ]
    responses = {
        "market_analyst": analyst("market_analyst", "수급, 가격, 거래대금은 관찰권이나 실시간 확인이 필요", "bullish"),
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
    return responses


def test_llm_pipeline_uses_llm_outputs_not_legacy_scores() -> None:
    evidence = evidence_from_json(FIXTURE)
    client = FakeLLMClient(fake_responses())

    result = run_llm_analysis(evidence, llm_client=client)

    assert result["status"] == "ok"
    assert result["engine"] == "llm"
    assert result["portfolio_decision"]["final_action"] == "watch"
    assert result["portfolio_decision"]["core_evidence"][0]["source_refs"]
    assert "score" not in result["research_decision"]
    assert "legacy_check_score" in result["feature_hints"]["short_term_checklists"][0]
    assert set(client.calls) >= {"market_analyst", "theme_peer_analyst", "strategy_analyst", "portfolio_manager"}
    assert "flow_analyst" not in client.calls
    assert "related_stock_analyst" not in client.calls
    assert client.calls.count("portfolio_manager") == 1
    assert result["related_stocks"][0]["symbol"] == "000660"
    assert result["related_stock_caveats"][0]
    assert result["agent_sections"][0]["id"] == "market"
    assert result["agent_sections"][0]["coverage"]["present"] == 1
    theme_section = next(section for section in result["agent_sections"] if section["id"] == "theme_peer")
    assert theme_section["coverage"] == {"expected": 1, "present": 1, "missing": []}
    assert result["debate"]["bull"]["thesis"]
    assert result["trader_scenario"]["action"] == "watch"
    assert result["risk_reviews"][0]["role"] == "aggressive"
    assert result["data_quality"]["risk_level"] == "medium"


def test_portfolio_summary_prompt_is_ui_comment_style() -> None:
    prompts: dict[str, str] = {}
    responses = fake_responses()

    def responder(agent: str, prompt: str, schema: dict) -> dict:
        prompts[agent] = prompt
        return copy.deepcopy(responses[agent])

    run_llm_analysis(evidence_from_json(FIXTURE), llm_client=FakeLLMClient(responder))

    portfolio_prompt = prompts["portfolio_manager"]
    assert "summary는 UI의 '정리' 문단" in portfolio_prompt
    assert "source_refs, JSON path, 목록형 나열을 넣지 말고" in portfolio_prompt
    assert "SOR 기준 가격, 수급 방향, 기술 확인 가능/부족 지점" in portfolio_prompt
    assert "실행은 별도 레이어" in portfolio_prompt
    assert "빈 섹션이라고 쓰지 않는다" in portfolio_prompt


def test_llm_default_worker_count_is_six_for_parallel_agents(monkeypatch) -> None:
    monkeypatch.delenv("KR_TRADING_AGENTS_LLM_MAX_WORKERS", raising=False)

    assert _max_workers() == 6


def test_codex_cli_defaults_to_fast_frontier_settings(monkeypatch) -> None:
    monkeypatch.delenv("KR_TRADING_AGENTS_LLM_MODEL", raising=False)
    monkeypatch.delenv("KR_TRADING_AGENTS_LLM_REASONING_EFFORT", raising=False)
    monkeypatch.delenv("KR_TRADING_AGENTS_LLM_SPEED", raising=False)
    monkeypatch.delenv("KR_TRADING_AGENTS_LLM_SERVICE_TIER", raising=False)

    client = CodexCLIClient()
    command, use_shell = client._build_command("schema.json")

    assert client.model == "gpt-5.5"
    assert client.reasoning_effort == "low"
    assert client.service_tier == "priority"
    assert 'model_reasoning_effort=\\"low\\"' in command
    assert 'service_tier=\\"priority\\"' in command


def test_codex_cli_speed_can_be_disabled(monkeypatch) -> None:
    monkeypatch.setenv("KR_TRADING_AGENTS_LLM_SPEED", "off")
    monkeypatch.delenv("KR_TRADING_AGENTS_LLM_SERVICE_TIER", raising=False)

    client = CodexCLIClient()
    command, _ = client._build_command("schema.json")

    assert client.service_tier is None
    assert "service_tier" not in command


def test_llm_strategy_rows_have_source_backed_reasons() -> None:
    evidence = evidence_from_json(FIXTURE)
    result = run_llm_analysis(evidence, llm_client=FakeLLMClient(fake_responses()))

    rows = strategy_rows(result["portfolio_decision"]["strategy_table"])

    assert rows[0]["verdict"] in {"좋음", "관망", "나쁨", "자료부족"}
    assert rows[0]["group"] == "가격 돌파"
    assert "[" in rows[0]["good_reasons"][0]
    assert rows[0]["score"] == "0.64"


def test_llm_result_markdown_contains_llm_sections() -> None:
    result = run_llm_analysis(evidence_from_json(FIXTURE), llm_client=FakeLLMClient(fake_responses()))
    markdown = llm_result_to_markdown(result)

    assert "KR LLM TradingAgents 분석 리포트" in markdown
    assert "## LLM 에이전트별 판단" in markdown
    assert "## 관련주 맵" in markdown
    assert "SK하이닉스" in markdown
    assert "## 매매 기법" in markdown
    assert "전고점 돌파" in markdown


def test_llm_failure_is_explicit_not_legacy_disguised() -> None:
    evidence = evidence_from_json(FIXTURE)
    responses = fake_responses()
    responses["market_analyst"] = LLMCallError("timeout")
    client = FakeLLMClient(responses)

    result = run_llm_analysis(evidence, llm_client=client)

    assert result["status"] == "partial"
    assert result["portfolio_decision"]["final_action"] == "watch"
    assert result["llm_failures"] == [{"agent": "market_analyst", "error": "LLM 호출 시간이 초과되었습니다."}]
    assert result["analyst_reports"][0]["stance"] == "unknown"
    assert "legacy" not in result
    dumped = json.dumps(result, ensure_ascii=False)
    assert "OpenAI Codex" not in dumped
    assert "system_rules" not in dumped


def test_llm_candidate_scan_is_single_llm_decision() -> None:
    client = FakeLLMClient(
        {
            "candidate_scan_manager": {
                "rows": [
                    {
                        "symbol": "005930",
                        "name": "삼성전자",
                        "final_action": "watch",
                        "summary": "거래대금과 수급이 있어 관찰",
                        "evidence": [claim("기관 수급 후보", "candidate.1.metrics")],
                        "risks": [risk("개별 live 재확인 필요", "candidate.1.metrics")],
                        "confidence": 0.6,
                    }
                ],
                "caveats": ["후보 스캔은 개별 분석보다 약한 근거"],
            }
        }
    )

    scan = run_llm_candidate_scan(
        [
            {
                "code": "005930",
                "name": "삼성전자",
                "signals": ["기관 순매수"],
                "metrics": {"institution_net_buy_quantity": 100000},
            }
        ],
        llm_client=client,
    )

    assert scan["engine"] == "llm"
    assert scan["candidate_count"] == 1
    assert scan["rows"][0]["symbol"] == "005930"
    assert client.calls == ["candidate_scan_manager"]
