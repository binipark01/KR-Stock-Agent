from __future__ import annotations

from ..schemas import AnalystReport, DebateReport, ResearchDecision
from ..scoring import confidence_from_reports, rating_from_score, weighted_score


def build_research_decision(
    reports: list[AnalystReport],
    bull_case: DebateReport,
    bear_case: DebateReport,
) -> ResearchDecision:
    base_score = weighted_score(reports)
    debate_adjustment = int((bull_case.score_delta + bear_case.score_delta) * 0.35)
    score = max(-100, min(100, base_score + debate_adjustment))
    rating = rating_from_score(score)
    positives = [item for report in reports for item in report.evidence][:6]
    risks = [item for report in reports for item in report.risks][:6]
    if rating in {"매수", "비중확대"}:
        thesis = "핵심 근거가 확인되어 조건부 접근이 가능하다."
    elif rating == "관망":
        thesis = "상승/하락 근거가 혼재되어 추가 확인 후 접근이 적절하다."
    else:
        thesis = "리스크 또는 근거 부족이 우세해 보수적 대응이 적절하다."
    return ResearchDecision(
        rating=rating,
        score=score,
        confidence=confidence_from_reports(reports),
        thesis=thesis,
        key_points=positives,
        unresolved=risks,
    )
