from __future__ import annotations

from typing import Mapping, Any

from .analysts import analyze_condition, analyze_flow, analyze_news, analyze_technical, analyze_theme
from .manjoo_strategies import analyze_manjoo_strategy, evaluate_manjoo_strategies
from .managers import build_portfolio_decision, build_research_decision, build_risk_review
from .researchers import build_bear_case, build_bull_case
from .schemas import AnalysisConfig, AnalysisResult, EvidenceBundle
from .strategies import analyze_strategy, evaluate_strategies
from .trader import build_trade_plan


def run_analysis(evidence: EvidenceBundle, config: AnalysisConfig | None = None) -> AnalysisResult:
    """한국장 TradingAgents식 파이프라인을 실행한다.

    기존 코드에 영향을 주지 않기 위해 이 함수는 전달된 EvidenceBundle만 해석한다.
    외부 API 호출이 필요하면 adapters.build_live_evidence를 명시적으로 먼저 호출한다.
    """

    config = config or AnalysisConfig()
    strategy_signals = evaluate_strategies(evidence)
    manjoo_strategy_signals = evaluate_manjoo_strategies(evidence)
    analyst_reports = [
        analyze_flow(evidence),
        analyze_news(evidence),
        analyze_theme(evidence),
        analyze_condition(evidence),
        analyze_technical(evidence),
        analyze_strategy(evidence, strategy_signals),
        analyze_manjoo_strategy(evidence, manjoo_strategy_signals),
    ]
    bull_case = build_bull_case(analyst_reports)
    bear_case = build_bear_case(analyst_reports)
    research_decision = build_research_decision(analyst_reports, bull_case, bear_case)
    risk_review = build_risk_review(evidence, analyst_reports, research_decision)
    trade_plan = build_trade_plan(research_decision, risk_review, config)
    portfolio_decision = build_portfolio_decision(evidence, research_decision, trade_plan, risk_review)
    return AnalysisResult(
        evidence=evidence,
        analyst_reports=analyst_reports,
        strategy_signals=strategy_signals,
        bull_case=bull_case,
        bear_case=bear_case,
        research_decision=research_decision,
        trade_plan=trade_plan,
        risk_review=risk_review,
        portfolio_decision=portfolio_decision,
        manjoo_strategy_signals=manjoo_strategy_signals,
    )


def run_from_mapping(payload: Mapping[str, Any], config: AnalysisConfig | None = None) -> AnalysisResult:
    return run_analysis(EvidenceBundle.from_mapping(payload), config=config)
