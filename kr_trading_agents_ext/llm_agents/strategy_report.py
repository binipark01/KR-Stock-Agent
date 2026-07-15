from __future__ import annotations

from typing import Any

from .common import has_sensitive_text


def coordinator_report(
    *,
    briefs: list[dict[str, Any]],
    strategy_assessments: list[dict[str, Any]],
    failures: list[dict[str, str]],
    duplicate_risks: list[dict[str, Any]],
    strategy_library: list[dict[str, Any]],
) -> dict[str, Any]:
    labels = [str(brief.get("label") or brief.get("family") or "") for brief in briefs]
    key_evidence = _first_claims(strategy_assessments)[:5]
    if not key_evidence:
        key_evidence = [
            {
                "claim": "관련 매매기법을 원자료 기준으로 점검했지만 강한 긍정 근거는 부족합니다.",
                "source_refs": ["raw_sections"],
                "strength": "low",
            }
        ]
    risks = [
        *_first_risks(strategy_assessments),
        *duplicate_risks,
    ][:8]
    if not risks:
        risks = [
            {
                "claim": "기법별 판단은 조건부 시나리오이며 실시간 가격, 수급, 재료 확인이 필요합니다.",
                "source_refs": ["raw_sections"],
                "severity": "medium",
                "unknown": False,
            }
        ]
    return {
        "agent": "strategy_analyst",
        "stance": _coordinator_stance(strategy_assessments, failures),
        "confidence": _coordinator_confidence(strategy_assessments, failures),
        "summary": _coordinator_summary(labels, strategy_assessments, strategy_library, failures),
        "key_evidence": key_evidence,
        "risks": risks,
        "unknowns": _coordinator_unknowns(failures, strategy_assessments),
    }


def public_llm_error(error: str) -> str:
    text = str(error or "").strip()
    lowered = text.lower()
    if not text:
        return "LLM 호출이 중단되었습니다."
    if has_sensitive_text(text):
        return "LLM 호출이 중단되었습니다."
    if "timeout" in lowered:
        return "LLM 호출 시간이 초과되었습니다."
    if "returncode" in lowered or "openai codex" in lowered or "session id" in lowered:
        return "LLM 호출이 중단되었습니다."
    if len(text) > 140 or "\n" in text or "system_rules" in text or "payload" in text:
        return "LLM 호출이 중단되었습니다."
    return text


def _first_claims(strategy_assessments: list[dict[str, Any]], *, limit: int = 5) -> list[dict[str, Any]]:
    claims: list[dict[str, Any]] = []
    for row in strategy_assessments:
        for item in row.get("why_good") or []:
            if isinstance(item, dict) and item.get("source_refs"):
                claims.append(item)
            if len(claims) >= limit:
                return claims
    return claims


def _first_risks(strategy_assessments: list[dict[str, Any]], *, limit: int = 5) -> list[dict[str, Any]]:
    risks: list[dict[str, Any]] = []
    for row in strategy_assessments:
        for item in row.get("why_bad_or_missing") or []:
            if isinstance(item, dict):
                risks.append(item)
            if len(risks) >= limit:
                return risks
    return risks


def _failure_risk(item: dict[str, str]) -> dict[str, Any]:
    agent = item.get("agent") or "strategy_specialist"
    error = item.get("error") or "LLM 호출이 중단되었습니다."
    return {
        "claim": f"{agent} 결과를 받지 못해 해당 기법은 자료부족으로 처리했습니다: {error}",
        "source_refs": [],
        "severity": "medium",
        "unknown": True,
    }


def _coordinator_stance(strategy_assessments: list[dict[str, Any]], failures: list[dict[str, str]]) -> str:
    good = sum(1 for row in strategy_assessments if row.get("verdict") == "good")
    bad = sum(1 for row in strategy_assessments if row.get("verdict") == "bad")
    useful = sum(1 for row in strategy_assessments if row.get("verdict") in {"good", "watch"})
    if good:
        return "bullish"
    if bad > useful and not failures:
        return "bearish"
    if not useful and failures:
        return "unknown"
    return "neutral"


def _coordinator_confidence(strategy_assessments: list[dict[str, Any]], failures: list[dict[str, str]]) -> float:
    values = [float(row.get("confidence") or 0.0) for row in strategy_assessments]
    if not values:
        return 0.0
    penalty = 0.85 if failures else 1.0
    return round(max(0.0, min(1.0, sum(values) / len(values) * penalty)), 2)


def _coordinator_summary(
    labels: list[str],
    strategy_assessments: list[dict[str, Any]],
    strategy_library: list[dict[str, Any]],
    failures: list[dict[str, str]],
) -> str:
    usable = [
        str(row.get("strategy_name") or "")
        for row in strategy_assessments
        if row.get("verdict") in {"good", "watch"}
    ]
    prefix = "우세/관찰 기법: " + ", ".join(usable[:3]) if usable else "매매기법은 관망 또는 자료보강 우위"
    label_text = ", ".join(label for label in labels if label) or "문서 기반 매매기법"
    _ = failures
    return (
        f"{prefix}. 실행 기법: {label_text}. "
        f"후보 기법 {len(strategy_library)}개를 원자료 기준으로 재판단했습니다."
    )


def _coordinator_unknowns(
    failures: list[dict[str, str]],
    strategy_assessments: list[dict[str, Any]],
) -> list[str]:
    _ = failures
    unknowns: list[str] = []
    for row in strategy_assessments:
        for item in row.get("must_check_next") or []:
            text = str(item or "").strip()
            if text and text not in unknowns:
                unknowns.append(text)
            if len(unknowns) >= 8:
                return unknowns
    return unknowns[:8]
