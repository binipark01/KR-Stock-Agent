from __future__ import annotations

from ..schemas import EvidenceBundle, PortfolioDecision, ResearchDecision, RiskReview, TradePlan
from ..scoring import rating_from_score


def _downgrade_for_risk(decision: ResearchDecision, risk: RiskReview) -> str:
    adjusted_score = max(-100, min(100, decision.score + risk.score_adjustment))
    if risk.blockers:
        return "회피"
    return rating_from_score(adjusted_score)


def build_portfolio_decision(
    evidence: EvidenceBundle,
    decision: ResearchDecision,
    trade_plan: TradePlan,
    risk: RiskReview,
) -> PortfolioDecision:
    final_rating = _downgrade_for_risk(decision, risk)
    if final_rating in {"매수", "비중확대"} and decision.confidence >= 0.55 and risk.risk_level == "low":
        final_action = trade_plan.action
    elif final_rating == "회피":
        final_action = "avoid"
    else:
        final_action = "watch"

    name = f" {evidence.name}" if evidence.name else ""
    summary = f"{evidence.symbol}{name}: {decision.rating} 의견에서 리스크 조정 후 {final_rating}로 정리."
    evidence_lines = decision.key_points[:6]
    risk_lines = (risk.blockers + risk.cautions + decision.unresolved)[:8]
    next_steps = [
        trade_plan.entry_zone,
        trade_plan.invalidation,
        "주문 실행은 이 확장 모듈 범위 밖이며, 본 결과는 리포트 전용 판단으로 사용",
    ]
    return PortfolioDecision(
        final_rating=final_rating,
        final_action=final_action,
        summary=summary,
        evidence=evidence_lines,
        risks=risk_lines,
        next_steps=next_steps,
    )

