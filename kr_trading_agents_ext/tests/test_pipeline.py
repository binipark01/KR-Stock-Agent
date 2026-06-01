from __future__ import annotations

import json
from pathlib import Path

from kr_trading_agents_ext.adapters import evidence_from_json
from kr_trading_agents_ext.formatters import result_to_dict, result_to_markdown
from kr_trading_agents_ext.pipeline import run_analysis, run_from_mapping


FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "sample_evidence.json"


def test_sample_pipeline_runs_to_portfolio_decision() -> None:
    evidence = evidence_from_json(FIXTURE)
    result = run_analysis(evidence)

    assert result.evidence.symbol == "005930"
    assert len(result.analyst_reports) == 7
    assert len(result.strategy_signals) == 18
    assert len(result.manjoo_strategy_signals) == 12
    assert result.research_decision.rating in {"매수", "비중확대", "관망", "비중축소", "회피"}
    assert result.portfolio_decision.final_action in {"buy_watch", "watch_to_buy", "watch", "avoid"}
    assert "주문 실행" in result.portfolio_decision.next_steps[-1]


def test_markdown_contains_key_sections() -> None:
    result = run_analysis(evidence_from_json(FIXTURE))
    markdown = result_to_markdown(result)

    assert "# KR TradingAgents 분석 리포트" in markdown
    assert "## 최종 판단" in markdown
    assert "## 에이전트별 판단" in markdown
    assert "## 매매기법 매칭" in markdown
    assert "## 매매 기법" in markdown
    assert "| 유형 | 기법 | 판정 | 점수 | 현재 맞는 근거 | 부족/리스크 | 확인할 진입 기준 | 무효/청산 기준 |" in markdown
    assert any(verdict in markdown for verdict in {"좋음", "일부 좋음", "주의", "나쁨", "자료부족"})
    assert "## 매매 시나리오" in markdown


def test_negative_risk_downgrades_decision() -> None:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
    payload["news"] = [{"title": "대규모 유증과 전환사채 발행 우려"}]
    payload["symbol_flow"]["institution_net_buy_qty"] = -200000
    payload["symbol_flow"]["program_net_buy_amt"] = -45000000000
    payload["warnings"] = ["데이터 기준일 불일치"]

    result = run_from_mapping(payload)

    assert result.risk_review.risk_level in {"medium", "high"}
    assert result.portfolio_decision.final_action in {"watch", "avoid"}
    assert any("유증" in risk or "순매도" in risk for risk in result.portfolio_decision.risks)


def test_result_to_dict_is_json_serializable() -> None:
    result = run_analysis(evidence_from_json(FIXTURE))
    dumped = json.dumps(result_to_dict(result), ensure_ascii=False)
    assert "삼성전자" in dumped


def test_all_kr_trading_strategies_are_evaluated() -> None:
    result = run_analysis(evidence_from_json(FIXTURE))
    names = {signal.name for signal in result.strategy_signals}

    assert names == {
        "수급 추종",
        "테마/대장주",
        "거래대금 돌파",
        "눌림목",
        "장초반 시가 돌파",
        "종가베팅",
        "시간외 단일가",
        "VI 변동성",
        "상한가 따라잡기",
        "낙폭과대 반등",
        "뉴스/공시 모멘텀",
        "실적/컨센서스",
        "ETF/섹터 로테이션",
        "호가/스캘핑",
        "신규상장/공모주",
        "가치/배당",
        "장기 품질",
        "업황/사이클 회복",
    }


def test_value_and_long_term_strategies_use_fundamental_context() -> None:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
    payload["fundamental_context"] = {
        "per": 8.4,
        "pbr": 0.86,
        "dividend_yield": 3.8,
        "roe": 12.5,
        "debt_ratio_pct": 72.0,
        "operating_profit": 10_000_000_000,
        "net_income": 7_500_000_000,
        "operating_margin": 11.4,
        "research_report_count": 3,
    }

    result = run_from_mapping(payload)
    value = next(signal for signal in result.strategy_signals if signal.name == "가치/배당")
    quality = next(signal for signal in result.strategy_signals if signal.name == "장기 품질")

    assert value.score > 30
    assert any("배당수익률" in trigger for trigger in value.triggers)
    assert quality.score > 30
    assert any("영업이익 흑자" in trigger for trigger in quality.triggers)


def test_cyclical_recovery_strategy_uses_sector_and_relative_strength() -> None:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
    payload["news"] = [{"title": "조선 업황 회복과 수주 증가 기대"}]
    payload["fundamental_context"] = {"operating_profit": 12_000_000_000, "operating_profit_growth": 28.5}
    payload["theme_context"] = {"theme_name": "조선", "breadth": 4}
    payload["relative_strength_context"] = {"market_gap_pctp": 2.4}

    result = run_from_mapping(payload)
    cycle = next(signal for signal in result.strategy_signals if signal.name == "업황/사이클 회복")

    assert cycle.score >= 40
    assert any("업황/사이클 키워드" in trigger for trigger in cycle.triggers)
    assert any("시장 대비 강함" in trigger for trigger in cycle.triggers)


def test_all_manjoo_strategies_are_evaluated() -> None:
    result = run_analysis(evidence_from_json(FIXTURE))
    names = {signal.name for signal in result.manjoo_strategy_signals}

    assert names == {
        "종목선정 필터",
        "시장상태/비중조절",
        "장전 뉴스/관심종목",
        "주도테마/당일 주도주",
        "짝꿍매매",
        "상따/시간외 갭",
        "빠른호가/VI 실행환경",
        "돌파/라운드피겨",
        "낙주/낙폭과대",
        "종가베팅",
        "신규상장 관심",
        "광기 필터",
    }


def test_manjoo_pair_trade_scores_followup_when_leader_is_near_limit_up() -> None:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
    payload["theme_context"].update(
        {
            "theme_name": "로봇",
            "theme_rank": 2,
            "leader_pct_change": 27.8,
            "leader_upper_limit": True,
            "breadth": 5,
        }
    )
    payload["technical"]["pct_change"] = 12.0

    result = run_from_mapping(payload)
    pair = next(signal for signal in result.manjoo_strategy_signals if signal.name == "짝꿍매매")

    assert pair.score >= 55
    assert any("후속주 후보" in trigger for trigger in pair.triggers)
    assert any("대장주 25~29%" in trigger for trigger in pair.triggers)


def test_manjoo_market_regime_uses_kosdaq_turnover_thresholds() -> None:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
    payload["rankings"] = {"kosdaq_trading_value": 12.5}

    result = run_from_mapping(payload)
    regime = next(signal for signal in result.manjoo_strategy_signals if signal.name == "시장상태/비중조절")

    assert regime.score >= 20
    assert any("거래대금 활발" in trigger for trigger in regime.triggers)


def test_vi_strategy_does_not_match_raw_evidence_key_only() -> None:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
    payload["technical"] = {"pct_change": 2.0}
    payload["symbol_flow"]["raw_evidence"] = {"ka10009": {"return_msg": "정상"}}

    result = run_from_mapping(payload)
    vi = next(signal for signal in result.strategy_signals if signal.name == "VI 변동성")

    assert not any("VI 신호" in trigger for trigger in vi.triggers)

