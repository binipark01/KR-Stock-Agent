from __future__ import annotations

from ..schemas import AnalystReport, EvidenceBundle
from ..utils import confidence_from_counts, find_first_number, find_first_text, push_limited, stance_from_score


def analyze_theme(evidence: EvidenceBundle) -> AnalystReport:
    data = evidence.theme_context
    score = 0
    facts: list[str] = []
    risks: list[str] = []
    refs: list[str] = []

    theme_name = find_first_text(data, ["theme", "theme_name", "테마", "name"])
    leader_rank = find_first_number(data, ["leader_rank", "rank", "순위"])
    leader_score = find_first_number(data, ["leader_score", "대장", "score"])
    money_flow_score = find_first_number(data, ["money_flow_score", "flow_score", "수급점수"])
    breadth = find_first_number(data, ["breadth", "상승종목", "participation"])

    if theme_name:
        refs.append("theme_name")
        facts.append(f"관련 테마: {theme_name}")

    if leader_rank is not None:
        refs.append("leader_rank")
        if leader_rank <= 3:
            score += 18
            facts.append(f"테마 내 상위권 대장 후보(rank {leader_rank:.0f})")
        elif leader_rank > 10:
            score -= 8
            risks.append(f"테마 내 주도주 순위가 낮음(rank {leader_rank:.0f})")

    if leader_score is not None:
        refs.append("leader_score")
        if leader_score >= 12:
            score += 16
            facts.append(f"대장주 점수 양호({leader_score:.1f})")
        elif leader_score <= 0:
            score -= 10
            risks.append(f"대장주 점수 약함({leader_score:.1f})")

    if money_flow_score is not None:
        refs.append("money_flow_score")
        if money_flow_score >= 10:
            score += 14
            facts.append(f"테마 자금 유입 점수 양호({money_flow_score:.1f})")
        elif money_flow_score < 0:
            score -= 14
            risks.append(f"테마 자금 흐름 약화({money_flow_score:.1f})")

    if breadth is not None:
        refs.append("theme_breadth")
        if breadth >= 4:
            score += 8
            facts.append(f"테마 내 확산 확인({breadth:.0f}개 이상 상승/참여)")
        elif breadth <= 1:
            score -= 6
            risks.append("테마 확산이 약해 단일 종목성 움직임 가능")

    if not data:
        risks.append("테마/대장주 원자료가 없어 국장 순환매 맥락 확인이 제한됨")

    score = int(max(-100, min(100, score)))
    summary = "테마 주도력 양호" if score > 12 else "테마 약화 또는 확인 필요" if score < -12 else "테마 영향은 중립"
    return AnalystReport(
        agent="theme_analyst",
        stance=stance_from_score(score),
        score=score,
        confidence=confidence_from_counts(len(facts), len(risks), base=0.28),
        summary=summary,
        evidence=facts,
        risks=risks,
        data_refs=refs or ["theme_context"],
    )
