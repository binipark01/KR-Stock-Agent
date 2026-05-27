from __future__ import annotations

from ..schemas import AnalystReport, DebateReport


def build_bull_case(reports: list[AnalystReport]) -> DebateReport:
    positives = [item for report in reports if report.score > 0 for item in report.evidence]
    counter_risks = [item for report in reports if report.score < 0 for item in report.risks]
    score_delta = sum(max(0, r.score) for r in reports) // max(1, len(reports))
    if positives:
        thesis = "매수 측 논리는 수급/재료/테마 중 확인된 강점을 근거로 접근 여지를 본다."
    else:
        thesis = "매수 측에서도 아직 강한 우위 근거는 부족하다."
    return DebateReport(
        role="bull_researcher",
        thesis=thesis,
        support=positives[:8],
        challenges=counter_risks[:5],
        score_delta=int(score_delta),
    )
