from __future__ import annotations

from ..schemas import AnalystReport, EvidenceBundle
from ..utils import confidence_from_counts, find_first_number, pct_label, push_limited, stance_from_score


def analyze_technical(evidence: EvidenceBundle) -> AnalystReport:
    data = {"technical": evidence.technical, "flow_snapshot": evidence.flow_snapshot}
    score = 0
    facts: list[str] = []
    risks: list[str] = []
    refs: list[str] = []

    pct_change = find_first_number(data, ["pct_change", "change_pct", "등락률"])
    close = find_first_number(data, ["close", "current_price", "현재가"])
    ma20_gap = find_first_number(data, ["ma20_gap", "20일선이격", "ma_20_gap"])
    volatility = find_first_number(data, ["volatility", "변동성"])

    if close is not None:
        refs.append("price")
        facts.append(f"현재가/종가 기준값 확인({close:,.0f})")

    if pct_change is not None:
        refs.append("pct_change")
        if 1 <= pct_change <= 12:
            score += 12
            facts.append(f"상승 모멘텀 확인({pct_label(pct_change)})")
        elif pct_change > 18:
            score -= 12
            risks.append(f"단기 과열 가능성({pct_label(pct_change)})")
        elif pct_change < -4:
            score -= 10
            risks.append(f"가격 약세({pct_label(pct_change)})")

    if ma20_gap is not None:
        refs.append("ma20_gap")
        if -3 <= ma20_gap <= 10:
            score += 8
            facts.append(f"20일선 이격 부담 제한({pct_label(ma20_gap)})")
        elif ma20_gap > 20:
            score -= 10
            risks.append(f"20일선 이격 과열({pct_label(ma20_gap)})")

    if volatility is not None:
        refs.append("volatility")
        if volatility > 8:
            score -= 8
            risks.append(f"변동성 확대({pct_label(volatility)})")

    if not refs:
        risks.append("차트/지표 원자료가 없어 기술적 판단은 보류")

    score = int(max(-100, min(100, score)))
    summary = "기술적 위치 양호" if score > 10 else "기술적 부담 있음" if score < -10 else "기술적 판단은 중립"
    return AnalystReport(
        agent="technical_analyst",
        stance=stance_from_score(score),
        score=score,
        confidence=confidence_from_counts(len(facts), len(risks), base=0.24),
        summary=summary,
        evidence=facts,
        risks=risks,
        data_refs=refs or ["technical"],
    )
