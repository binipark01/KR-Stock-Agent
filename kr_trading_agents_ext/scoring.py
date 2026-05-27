from __future__ import annotations

from .schemas import AnalystReport


REPORT_WEIGHTS: dict[str, float] = {
    "flow_analyst": 1.45,
    "news_analyst": 1.05,
    "theme_analyst": 1.15,
    "condition_analyst": 1.0,
    "technical_analyst": 0.85,
    "strategy_analyst": 1.25,
}


def weighted_score(reports: list[AnalystReport]) -> int:
    if not reports:
        return 0
    total = 0.0
    weight_sum = 0.0
    for report in reports:
        weight = REPORT_WEIGHTS.get(report.agent, 1.0)
        total += report.score * weight * max(report.confidence, 0.1)
        weight_sum += weight * max(report.confidence, 0.1)
    if weight_sum == 0:
        return 0
    return int(round(total / weight_sum))


def rating_from_score(score: int) -> str:
    if score >= 45:
        return "매수"
    if score >= 20:
        return "비중확대"
    if score > -15:
        return "관망"
    if score > -35:
        return "비중축소"
    return "회피"


def confidence_from_reports(reports: list[AnalystReport]) -> float:
    if not reports:
        return 0.2
    weighted = sum(r.confidence * (1 + min(abs(r.score), 60) / 100) for r in reports)
    return round(max(0.2, min(0.9, weighted / len(reports))), 2)
