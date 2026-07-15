from __future__ import annotations

from typing import Any, Final

from .strategy_probe_fixtures import AGENT_STRATEGY_NAMES

QUALITY_PASS_SCORE: Final = 85
GENERIC_PHRASES: Final = (
    "문서 기준 확인 항목",
    "문서 핵심 조건",
    "핵심 조건 훼손",
    "자료부족",
    "원자료가 동시에 맞을 때",
)
TECHNIQUE_KEYWORDS: Final = {
    "종가베팅 매매": ("종가", "장 막판", "시간외", "갭"),
    "시세 초입 매매": ("초입", "신규 재료", "대장주", "후속주"),
    "수급 매매": ("외국인", "기관", "프로그램", "순매수", "ETF", "ETN", "NAV", "IOPV", "LP"),
    "돌파 매매": ("돌파", "전고점", "거래대금", "라운드"),
    "짝꿍 매매": ("짝꿍", "대장주", "후속주", "상한가"),
    "동시호가 매매": ("동시호가", "15:20", "가격 왜곡", "정상화"),
    "특수 이벤트 및 상황별 매매": ("이벤트", "일정", "수급 왜곡", "재료"),
    "시가 베팅 및 오전장 매매": ("시가", "장전", "예상체결", "오전장"),
    "투매 잡기 및 해지 테마 매매": ("투매", "악재", "반등", "지지선"),
}


def evaluate_strategy_probe_quality(scenario: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    case_results: list[dict[str, Any]] = []
    failures: list[str] = []
    scores: list[int] = []
    for case in cases:
        case_quality = _evaluate_case(scenario, case)
        case_results.append(case_quality)
        scores.append(int(case_quality["score"]))
        failures.extend(str(item) for item in case_quality["failures"])
    score = round(sum(scores) / len(scores)) if scores else 0
    return {"passed": score >= QUALITY_PASS_SCORE and not failures, "score": score, "failures": failures, "cases": case_results}


def _evaluate_case(scenario: str, case: dict[str, Any]) -> dict[str, Any]:
    rows = [row for row in case.get("rows") or [] if isinstance(row, dict)]
    failures: list[str] = []
    row_scores: list[int] = []
    for row in rows:
        row_quality = _evaluate_row(scenario, row)
        row_scores.append(int(row_quality["score"]))
        failures.extend(f"{case.get('case_id')}:{item}" for item in row_quality["failures"])
    score = round(sum(row_scores) / len(row_scores)) if row_scores else 0
    return {"case_id": case.get("case_id"), "passed": score >= QUALITY_PASS_SCORE and not failures, "score": score, "failures": failures}


def _evaluate_row(scenario: str, row: dict[str, Any]) -> dict[str, Any]:
    failures: list[str] = []
    strategy_name = str(row.get("strategy_name") or "")
    text = _row_text(row)
    score = 100
    if strategy_name not in set(AGENT_STRATEGY_NAMES.values()):
        score -= 25
        failures.append(f"{strategy_name}:unknown_strategy")
    if scenario == "edge" and row.get("verdict") != "not_enough_data":
        score -= 25
        failures.append(f"{strategy_name}:edge_verdict")
    if _has_generic_text(text):
        score -= 25
        failures.append(f"{strategy_name}:generic_template")
    if not _has_technique_keyword(strategy_name, text):
        score -= 25
        failures.append(f"{strategy_name}:missing_technique_terms")
    if not _has_specific_source_refs(row):
        score -= 20
        failures.append(f"{strategy_name}:weak_source_refs")
    if not _has_actionable_conditions(row):
        score -= 20
        failures.append(f"{strategy_name}:weak_conditions")
    if not _has_specific_checks(row):
        score -= 15
        failures.append(f"{strategy_name}:weak_must_check_next")
    return {"strategy_name": strategy_name, "score": max(0, score), "failures": failures}


def _row_text(row: dict[str, Any]) -> str:
    parts = [str(row.get("entry_condition") or ""), str(row.get("stop_condition") or "")]
    parts.extend(str(item) for item in row.get("must_check_next") or [])
    for key in ("why_good", "why_bad_or_missing"):
        for item in row.get(key) or []:
            if isinstance(item, dict):
                parts.append(str(item.get("claim") or ""))
    return " ".join(parts)


def _has_generic_text(text: str) -> bool:
    return any(phrase in text for phrase in GENERIC_PHRASES)


def _has_technique_keyword(strategy_name: str, text: str) -> bool:
    return any(keyword in text for keyword in TECHNIQUE_KEYWORDS.get(strategy_name, ()))


def _has_specific_source_refs(row: dict[str, Any]) -> bool:
    refs: list[str] = []
    for key in ("why_good", "why_bad_or_missing"):
        for item in row.get(key) or []:
            if isinstance(item, dict):
                refs.extend(str(ref) for ref in item.get("source_refs") or [])
    return any(ref and ref != "raw_sections" and "." in ref for ref in refs)


def _has_actionable_conditions(row: dict[str, Any]) -> bool:
    entry = str(row.get("entry_condition") or "")
    stop = str(row.get("stop_condition") or "")
    return len(entry) >= 18 and len(stop) >= 12 and not _has_generic_text(f"{entry} {stop}")


def _has_specific_checks(row: dict[str, Any]) -> bool:
    checks = [str(item) for item in row.get("must_check_next") or []]
    unique_checks = {item for item in checks if len(item) >= 5}
    return len(unique_checks) >= 3 and not {"실시간 수급", "거래대금", "가격 유지"}.issuperset(unique_checks)
