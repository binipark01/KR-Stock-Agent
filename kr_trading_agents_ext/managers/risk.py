from __future__ import annotations

from ..schemas import AnalystReport, EvidenceBundle, ResearchDecision, RiskReview


SEVERE_KEYWORDS = ["거래정지", "관리종목", "횡령", "감자", "상장폐지", "데이터 클라이언트 생성 실패"]
HIGH_RISK_KEYWORDS = ["유증", "전환사채", "CB", "BW", "과열", "급등", "상한가", "순매도", "실패", "부족"]


def build_risk_review(evidence: EvidenceBundle, reports: list[AnalystReport], decision: ResearchDecision) -> RiskReview:
    all_risks = list(evidence.warnings)
    for report in reports:
        all_risks.extend(report.risks)

    blockers: list[str] = []
    cautions: list[str] = []
    for risk in all_risks:
        if any(keyword in risk for keyword in SEVERE_KEYWORDS):
            if risk not in blockers:
                blockers.append(risk)
        elif any(keyword in risk for keyword in HIGH_RISK_KEYWORDS):
            if risk not in cautions:
                cautions.append(risk)

    if blockers:
        level = "high"
        adjustment = -30
    elif len(cautions) >= 4 or decision.score < -20:
        level = "high"
        adjustment = -18
    elif len(cautions) >= 2 or decision.score < 10:
        level = "medium"
        adjustment = -8
    else:
        level = "low"
        adjustment = 0

    required_checks = [
        "데이터 기준일과 장중/장마감 상태 확인",
        "거래대금 지속 여부 확인",
        "프로그램/외국인/기관 수급 반전 여부 확인",
    ]
    if evidence.news:
        required_checks.append("뉴스 원문과 공시 여부 교차확인")
    else:
        required_checks.append("최근 뉴스/공시 공백 여부 확인")

    return RiskReview(
        risk_level=level,
        score_adjustment=adjustment,
        blockers=blockers[:5],
        cautions=cautions[:8],
        required_checks=required_checks,
    )
