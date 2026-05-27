from __future__ import annotations

from ..schemas import AnalystReport, EvidenceBundle
from ..utils import confidence_from_counts, find_first_number, find_first_text, push_limited, stance_from_score


def analyze_condition(evidence: EvidenceBundle) -> AnalystReport:
    data = evidence.condition_result
    score = 0
    facts: list[str] = []
    risks: list[str] = []
    refs: list[str] = []

    passed_text = find_first_text(data, ["passed", "통과"])
    excluded_text = find_first_text(data, ["excluded", "제외"])
    label = find_first_text(data, ["label", "판정", "signal"])
    condition_score = find_first_number(data, ["score", "점수"])

    if condition_score is not None:
        refs.append("condition_score")
        if condition_score > 0:
            score += min(25, int(condition_score))
            facts.append(f"조건검색 점수 양호({condition_score:.0f})")
        elif condition_score < 0:
            score += max(-25, int(condition_score))
            risks.append(f"조건검색 점수 부정적({condition_score:.0f})")

    if passed_text is not None:
        refs.append("condition_passed")
        if passed_text.lower() in {"true", "1", "yes"} or "통과" in passed_text:
            score += 15
            facts.append("조건검색 필터 통과")
        elif passed_text.lower() in {"false", "0", "no"}:
            score -= 12
            risks.append("조건검색 필터 미통과")

    if excluded_text is not None:
        refs.append("condition_excluded")
        if excluded_text.lower() in {"true", "1", "yes"} or "제외" in excluded_text:
            score -= 25
            risks.append("제외 조건에 해당")

    if label:
        refs.append("condition_label")
        facts.append(f"조건검색 라벨: {label}")
        if any(word in label for word in ["제외", "위험", "주의"]):
            score -= 12
        if any(word in label for word in ["강", "통과", "우수"]):
            score += 8

    if not data:
        risks.append("조건검색 결과가 없어 유동성/과열 필터 확인이 제한됨")

    score = int(max(-100, min(100, score)))
    summary = "조건검색 관점 양호" if score > 10 else "조건검색 리스크 있음" if score < -10 else "조건검색 관점 중립"
    return AnalystReport(
        agent="condition_analyst",
        stance=stance_from_score(score),
        score=score,
        confidence=confidence_from_counts(len(facts), len(risks), base=0.32),
        summary=summary,
        evidence=facts,
        risks=risks,
        data_refs=refs or ["condition_result"],
    )
