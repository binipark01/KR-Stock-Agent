from __future__ import annotations

from ..schemas import AnalystReport, DebateReport


def build_bear_case(reports: list[AnalystReport]) -> DebateReport:
    risks = [item for report in reports for item in report.risks]
    weak_points = [report.summary for report in reports if report.score < 0]
    score_delta = sum(min(0, r.score) for r in reports) // max(1, len(reports))
    if risks:
        thesis = "매도/경계 측 논리는 데이터 공백, 수급 이탈, 과열 가능성을 우선 확인해야 한다고 본다."
    else:
        thesis = "매도/경계 측의 명확한 반대 근거는 제한적이나 추격매수 리스크는 남아 있다."
    return DebateReport(
        role="bear_researcher",
        thesis=thesis,
        support=risks[:8],
        challenges=weak_points[:5],
        score_delta=int(score_delta),
    )
