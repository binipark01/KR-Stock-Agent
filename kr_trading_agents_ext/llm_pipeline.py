from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from typing import Any, Callable, Mapping

from .evidence_normalizer import build_feature_hints, evidence_to_plain, normalize_evidence
from .llm_agents import (
    run_bear_researcher,
    run_bull_researcher,
    run_data_quality_analyst,
    run_flow_analyst,
    run_news_analyst,
    run_portfolio_manager,
    run_research_manager,
    run_risk_manager,
    run_strategy_analyst,
    run_technical_analyst,
    run_theme_analyst,
    run_trader,
)
from .llm_client import LLMCallError, LLMClient, build_default_llm_client
from .llm_schemas import LLMOutputError, SCAN_SCHEMA, claim_text, verdict_to_korean
from .schemas import AnalysisConfig, EvidenceBundle

KST = timezone(timedelta(hours=9))


def _now_kst() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def _max_workers() -> int:
    try:
        return max(1, min(8, int(os.environ.get("KR_TRADING_AGENTS_LLM_MAX_WORKERS") or 6)))
    except ValueError:
        return 6


def _run_named_tasks(tasks: dict[str, Any]) -> dict[str, Any]:
    workers = _max_workers()
    if workers <= 1 or len(tasks) <= 1:
        return {name: fn() for name, fn in tasks.items()}
    results: dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=min(workers, len(tasks))) as executor:
        future_to_name = {executor.submit(fn): name for name, fn in tasks.items()}
        for future in as_completed(future_to_name):
            name = future_to_name[future]
            results[name] = future.result()
    return results


def _normalize_final_rating(portfolio: dict[str, Any]) -> None:
    text = str(portfolio.get("final_rating") or "").strip()
    mapping = {
        "watch": "관망",
        "buy_watch": "조건부 관찰",
        "buy": "조건부 관찰",
        "avoid": "회피",
        "not_enough_data": "자료부족",
        "n/a": "자료부족",
    }
    lowered = text.lower().replace(" ", "_")
    if lowered in mapping:
        portfolio["final_rating"] = mapping[lowered]


def _risk_level_from_reports(reports: list[dict[str, Any]]) -> str:
    order = {"unknown": 0, "low": 1, "medium": 2, "high": 3}
    chosen = "unknown"
    for report in reports:
        level = str(report.get("risk_level") or "unknown")
        if order.get(level, 0) > order.get(chosen, 0):
            chosen = level
    return chosen


def _plain_claims(items: list[Any]) -> list[str]:
    return [claim_text(item) for item in items if claim_text(item)]


def _public_llm_error(error: str) -> str:
    text = str(error or "").strip()
    if not text:
        return "LLM 호출이 중단되었습니다."
    lowered = text.lower()
    if "timeout" in lowered:
        return "LLM 호출 시간이 초과되었습니다."
    if "returncode" in lowered or "openai codex" in lowered or "session id" in lowered:
        return "LLM 호출이 중단되었습니다."
    if len(text) > 140 or "\n" in text or "system_rules" in text or "payload" in text:
        return "LLM 호출이 중단되었습니다."
    return text


def _llm_failure_claim(agent: str, error: str) -> dict[str, Any]:
    return {
        "claim": f"{agent} 분석 실패: {_public_llm_error(error)}",
        "source_refs": [],
        "severity": "medium",
        "unknown": True,
    }


def _analyst_unavailable(agent: str, error: str) -> dict[str, Any]:
    return {
        "agent": agent,
        "stance": "unknown",
        "confidence": 0.0,
        "summary": f"{agent} 결과를 받지 못해 해당 관점은 자료부족으로 처리했습니다.",
        "key_evidence": [],
        "risks": [_llm_failure_claim(agent, error)],
        "unknowns": [f"{agent} 재시도 필요"],
    }


def _strategy_unavailable(error: str) -> dict[str, Any]:
    return {
        "report": _analyst_unavailable("strategy_analyst", error),
        "strategy_assessments": [],
    }


def _debate_unavailable(role: str, error: str) -> dict[str, Any]:
    return {
        "role": role,
        "thesis": f"{role} 관점 분석을 받지 못해 판단에서 제외했습니다.",
        "support": [],
        "challenges": [_llm_failure_claim(f"{role}_researcher", error)],
        "confidence": 0.0,
    }


def _research_unavailable(error: str) -> dict[str, Any]:
    return {
        "rating": "not_enough_data",
        "confidence": 0.0,
        "thesis": "일부 LLM 분석 실패로 최종 리서치 판단은 보류합니다.",
        "key_evidence": [],
        "key_risks": [_llm_failure_claim("research_manager", error)],
        "conflicts": ["LLM 분석 일부 실패"],
        "required_checks": ["LLM 재시도", "원자료 수집 상태 확인"],
    }


def _trader_unavailable(error: str) -> dict[str, Any]:
    return {
        "action": "not_enough_data",
        "entry_plan": "LLM 시나리오 생성 실패로 신규 접근 조건을 제시하지 않습니다.",
        "stop_loss": "판단 보류",
        "target_logic": "판단 보류",
        "position_size_logic": "판단 보류",
        "not_order_instruction": True,
        "error": _public_llm_error(error),
    }


def _risk_unavailable(role: str, error: str) -> dict[str, Any]:
    return {
        "role": role,
        "risk_level": "unknown",
        "blockers": ["LLM 리스크 검토 실패"],
        "cautions": [_llm_failure_claim(f"risk_{role}", error)],
        "required_checks": ["리스크 검토 재시도"],
        "confidence": 0.0,
    }


def _fallback_summary(evidence: dict[str, Any]) -> str:
    symbol = evidence.get("symbol") or "해당 종목"
    name = evidence.get("name") or symbol
    return (
        f"{name}은 원자료 수집은 되었지만 LLM 분석 일부가 중단되어 최종 판단을 확정하지 않는다. "
        "가격 기준과 수급 방향은 화면의 수급/주가 영역에서 분리해 확인하고, 기술지표·뉴스·공시 확인 전 주문 지시는 배제한다."
    )


def _portfolio_unavailable(evidence: dict[str, Any], error: str) -> dict[str, Any]:
    return {
        "final_action": "not_enough_data",
        "final_rating": "판단불가",
        "headline": "LLM 판단 보류",
        "summary": _fallback_summary(evidence),
        "core_evidence": [],
        "core_risks": [_llm_failure_claim("portfolio_manager", error)],
        "strategy_table": [],
        "data_quality": {
            "missing": ["LLM 최종 판단"],
            "warnings": [_public_llm_error(error)],
            "notes": ["내부 오류 전문은 UI에 노출하지 않음"],
            "llm_error": _public_llm_error(error),
            "risk_level": "unknown",
        },
        "next_checks": ["LLM 재시도", "원자료 수집 상태 확인"],
        "confidence": 0.0,
    }


def _safe_task(
    name: str,
    fn: Callable[[], dict[str, Any]],
    fallback: Callable[[str], dict[str, Any]],
    failures: list[dict[str, str]],
) -> Callable[[], dict[str, Any]]:
    def run() -> dict[str, Any]:
        try:
            return fn()
        except (LLMCallError, LLMOutputError) as exc:
            message = f"{type(exc).__name__}: {exc}"
            failures.append({"agent": name, "error": _public_llm_error(message)})
            return fallback(message)

    return run


def strategy_rows(strategy_table: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in strategy_table:
        confidence = item.get("confidence")
        name = item.get("strategy_name") or item.get("name")
        rows.append(
            {
                "group": strategy_group_label(str(name or "")),
                "name": name,
                "verdict": verdict_to_korean(str(item.get("verdict") or "")),
                "confidence": confidence,
                "score": f"{float(confidence):.2f}" if isinstance(confidence, (int, float)) else "-",
                "good_reasons": _plain_claims(item.get("why_good") or []),
                "bad_or_missing_reasons": _plain_claims(item.get("why_bad_or_missing") or []),
                "entry": item.get("entry_condition") or "-",
                "exit": item.get("stop_condition") or "-",
                "must_check_next": list(item.get("must_check_next") or []),
            }
        )
    return rows


def strategy_group_label(name: str) -> str:
    text = str(name or "")
    if any(keyword in text for keyword in ["전고점", "신고가", "라운드", "돌파"]):
        return "가격 돌파"
    if "종목선정" in text or "필터" in text:
        return "기본 필터"
    if "시장상태" in text or "비중" in text:
        return "시장 환경"
    if "장전" in text or "뉴스" in text or "관심종목" in text:
        return "뉴스"
    if "수급" in text:
        return "수급"
    if "테마" in text or "주도" in text or "짝꿍" in text:
        return "테마"
    if "눌림" in text:
        return "눌림"
    if "종가" in text or "시간외" in text:
        return "종가/시간외"
    if "VI" in text or "상따" in text or "상한가" in text or "광기" in text:
        return "급등/VI"
    if "호가" in text or "체결" in text:
        return "호가/체결"
    if "낙폭" in text or "낙주" in text or "반등" in text:
        return "반등"
    if "신규상장" in text or "공모주" in text:
        return "신규상장"
    return "기타"


def llm_result_to_markdown(result: dict[str, Any]) -> str:
    evidence = result.get("evidence") or {}
    portfolio = result.get("portfolio_decision") or {}
    lines: list[str] = []
    title_name = f" {evidence.get('name')}" if evidence.get("name") else ""
    lines.append(f"# KR LLM TradingAgents 분석 리포트: {evidence.get('symbol')}{title_name}")
    lines.append("")
    lines.append(f"- 엔진: {result.get('engine', 'llm')}")
    lines.append(f"- 상태: {result.get('status')}")
    if result.get("generated_at"):
        lines.append(f"- 생성시각: {result['generated_at']}")
    if evidence.get("source_trace"):
        lines.append(f"- 출처: {', '.join(evidence.get('source_trace') or [])}")
    if evidence.get("warnings"):
        lines.append("")
        lines.append("## 수집 경고")
        for warning in evidence.get("warnings") or []:
            lines.append(f"- {warning}")

    lines.append("")
    lines.append("## 최종 판단")
    lines.append(f"- 최종 등급: **{portfolio.get('final_rating', '판단불가')}**")
    lines.append(f"- 실행 상태: **{portfolio.get('final_action', 'not_enough_data')}**")
    lines.append(f"- 신뢰도: {portfolio.get('confidence', 0):.2f}" if isinstance(portfolio.get("confidence"), (int, float)) else "- 신뢰도: 확인불가")
    lines.append(f"- 요약: {portfolio.get('summary') or portfolio.get('headline') or '요약 없음'}")

    lines.append("")
    lines.append("## 핵심 근거")
    for text in _plain_claims(portfolio.get("core_evidence") or []):
        lines.append(f"- {text}")
    if not portfolio.get("core_evidence"):
        lines.append("- 없음")

    lines.append("")
    lines.append("## 핵심 리스크")
    for text in _plain_claims(portfolio.get("core_risks") or []):
        lines.append(f"- {text}")
    if not portfolio.get("core_risks"):
        lines.append("- 없음")

    lines.append("")
    lines.append("## LLM 에이전트별 판단")
    lines.append("| Agent | Stance | Confidence | Summary |")
    lines.append("| --- | --- | ---: | --- |")
    for report in result.get("analyst_reports") or []:
        confidence = report.get("confidence")
        confidence_text = f"{confidence:.2f}" if isinstance(confidence, (int, float)) else "-"
        lines.append(f"| {report.get('agent')} | {report.get('stance')} | {confidence_text} | {str(report.get('summary') or '').replace('|', '/')} |")

    lines.append("")
    lines.append("## 매매 기법")
    lines.append("| 유형 | 기법 | 판정 | 신뢰도 | 현재 맞는 근거 | 부족/리스크 | 확인할 진입 기준 | 무효/청산 기준 |")
    lines.append("| --- | --- | --- | ---: | --- | --- | --- | --- |")
    for row in strategy_rows(portfolio.get("strategy_table") or result.get("strategy_table") or []):
        good = ", ".join(row["good_reasons"][:4]) or "확인 부족"
        bad = ", ".join(row["bad_or_missing_reasons"][:4]) or "없음"
        lines.append(
            f"| {row.get('group')} | {row.get('name')} | {row.get('verdict')} | {row.get('score')} | "
            f"{good.replace('|', '/')} | {bad.replace('|', '/')} | "
            f"{str(row.get('entry') or '-').replace('|', '/')} | {str(row.get('exit') or '-').replace('|', '/')} |"
        )

    lines.append("")
    lines.append("## Bull / Bear 토론")
    lines.append(f"- Bull: {(result.get('bull_case') or {}).get('thesis', '없음')}")
    lines.append(f"- Bear: {(result.get('bear_case') or {}).get('thesis', '없음')}")

    lines.append("")
    lines.append("## 매매 시나리오")
    trader = result.get("trader_decision") or {}
    lines.append(f"- Action: {trader.get('action', 'not_enough_data')}")
    lines.append(f"- Entry: {trader.get('entry_plan', '-')}")
    lines.append(f"- Stop: {trader.get('stop_loss', '-')}")
    lines.append(f"- Target: {trader.get('target_logic', '-')}")
    lines.append(f"- Position: {trader.get('position_size_logic', '-')}")

    lines.append("")
    lines.append("## 다음 확인")
    for item in portfolio.get("next_checks") or []:
        lines.append(f"- {item}")
    if not portfolio.get("next_checks"):
        lines.append("- 데이터 재확인")

    lines.append("")
    lines.append("## 주의")
    lines.append("이 리포트는 정보 정리/조건부 판단용이며 주문 실행 지시가 아니다.")
    return "\n".join(lines).strip() + "\n"


def unavailable_result(evidence: EvidenceBundle, error: str, *, stage: str = "llm") -> dict[str, Any]:
    plain_evidence = evidence_to_plain(evidence)
    public_error = _public_llm_error(error)
    return {
        "status": "llm_unavailable",
        "engine": "llm",
        "stage": stage,
        "error": public_error,
        "generated_at": _now_kst(),
        "evidence": plain_evidence,
        "analyst_reports": [],
        "strategy_table": [],
        "bull_case": {},
        "bear_case": {},
        "research_decision": {},
        "trader_decision": {},
        "risk_reports": [],
        "portfolio_decision": {
            "final_action": "not_enough_data",
            "final_rating": "판단불가",
            "headline": "LLM 판단 보류",
            "summary": _fallback_summary(plain_evidence),
            "core_evidence": [],
            "core_risks": [_llm_failure_claim(stage, error)],
            "strategy_table": [],
            "data_quality": {
                "missing": ["LLM 최종 판단"],
                "warnings": [public_error],
                "notes": ["내부 오류 전문은 UI에 노출하지 않음"],
                "llm_error": public_error,
                "risk_level": "unknown",
            },
            "next_checks": ["LLM 재시도", "원자료 수집 상태 확인"],
            "confidence": 0.0,
        },
    }


def run_llm_analysis(evidence: EvidenceBundle, config: AnalysisConfig | None = None, llm_client: LLMClient | None = None, user_request: str | None = None) -> dict[str, Any]:
    """TradingAgents식 LLM-first 분석 파이프라인.

    기존 rule 함수는 feature_hints만 제공하고, 최종 판단/근거/리스크/전략 판정은 LLM structured output에서 나온다.
    """

    config = config or AnalysisConfig()
    client = build_default_llm_client(llm_client)
    normalized = normalize_evidence(evidence, config=config, user_request=user_request)
    feature_hints = build_feature_hints(evidence)
    trace: list[str] = []
    llm_failures: list[dict[str, str]] = []
    try:
        analyst_tasks = {
            "flow_analyst": _safe_task("flow_analyst", lambda: run_flow_analyst(client, normalized, feature_hints), lambda error: _analyst_unavailable("flow_analyst", error), llm_failures),
            "news_analyst": _safe_task("news_analyst", lambda: run_news_analyst(client, normalized), lambda error: _analyst_unavailable("news_analyst", error), llm_failures),
            "theme_analyst": _safe_task("theme_analyst", lambda: run_theme_analyst(client, normalized), lambda error: _analyst_unavailable("theme_analyst", error), llm_failures),
            "technical_analyst": _safe_task("technical_analyst", lambda: run_technical_analyst(client, normalized, feature_hints), lambda error: _analyst_unavailable("technical_analyst", error), llm_failures),
            "data_quality_analyst": _safe_task("data_quality_analyst", lambda: run_data_quality_analyst(client, normalized), lambda error: _analyst_unavailable("data_quality_analyst", error), llm_failures),
            "strategy_analyst": _safe_task("strategy_analyst", lambda: run_strategy_analyst(client, normalized, feature_hints), _strategy_unavailable, llm_failures),
        }
        analyst_outputs = _run_named_tasks(analyst_tasks)
        trace.extend(["flow_analyst", "news_analyst", "theme_analyst", "technical_analyst", "data_quality_analyst", "strategy_analyst"])
        strategy_bundle = analyst_outputs["strategy_analyst"]
        analyst_reports = [
            analyst_outputs["flow_analyst"],
            analyst_outputs["news_analyst"],
            analyst_outputs["theme_analyst"],
            analyst_outputs["technical_analyst"],
            analyst_outputs["data_quality_analyst"],
            strategy_bundle["report"],
        ]
        strategy_table = list(strategy_bundle.get("strategy_assessments") or [])

        debate_outputs = _run_named_tasks(
            {
                "bull_researcher": _safe_task("bull_researcher", lambda: run_bull_researcher(client, analyst_reports, strategy_table), lambda error: _debate_unavailable("bull", error), llm_failures),
                "bear_researcher": _safe_task("bear_researcher", lambda: run_bear_researcher(client, analyst_reports, strategy_table), lambda error: _debate_unavailable("bear", error), llm_failures),
            }
        )
        bull = debate_outputs["bull_researcher"]
        bear = debate_outputs["bear_researcher"]
        trace.extend(["bull_researcher", "bear_researcher"])
        try:
            research = run_research_manager(client, analyst_reports, strategy_table, bull, bear)
        except (LLMCallError, LLMOutputError) as exc:
            message = f"{type(exc).__name__}: {exc}"
            llm_failures.append({"agent": "research_manager", "error": _public_llm_error(message)})
            research = _research_unavailable(message)
        trace.append("research_manager")
        try:
            trader = run_trader(client, research, analyst_reports, strategy_table)
        except (LLMCallError, LLMOutputError) as exc:
            message = f"{type(exc).__name__}: {exc}"
            llm_failures.append({"agent": "trader", "error": _public_llm_error(message)})
            trader = _trader_unavailable(message)
        trace.append("trader")
        risk_outputs = _run_named_tasks(
            {
                "risk_aggressive": _safe_task("risk_aggressive", lambda: run_risk_manager(client, "aggressive", research, trader, analyst_reports), lambda error: _risk_unavailable("aggressive", error), llm_failures),
                "risk_neutral": _safe_task("risk_neutral", lambda: run_risk_manager(client, "neutral", research, trader, analyst_reports), lambda error: _risk_unavailable("neutral", error), llm_failures),
                "risk_conservative": _safe_task("risk_conservative", lambda: run_risk_manager(client, "conservative", research, trader, analyst_reports), lambda error: _risk_unavailable("conservative", error), llm_failures),
            }
        )
        risks = [risk_outputs["risk_aggressive"], risk_outputs["risk_neutral"], risk_outputs["risk_conservative"]]
        trace.extend(["risk_aggressive", "risk_neutral", "risk_conservative"])
        try:
            portfolio = run_portfolio_manager(client, normalized, analyst_reports, strategy_table, bull, bear, research, trader, risks)
        except (LLMCallError, LLMOutputError) as exc:
            message = f"{type(exc).__name__}: {exc}"
            llm_failures.append({"agent": "portfolio_manager", "error": _public_llm_error(message)})
            portfolio = _portfolio_unavailable(evidence_to_plain(evidence), message)
        _normalize_final_rating(portfolio)
        trace.append("portfolio_manager")

        # Portfolio가 전략표를 축약하면 strategy analyst의 표를 유지한다.
        if not portfolio.get("strategy_table"):
            portfolio["strategy_table"] = strategy_table
        return {
            "status": "partial" if llm_failures else "ok",
            "engine": "llm",
            "generated_at": _now_kst(),
            "evidence": evidence_to_plain(evidence),
            "normalized_evidence": normalized,
            "feature_hints": feature_hints,
            "analyst_reports": analyst_reports,
            "strategy_table": strategy_table,
            "bull_case": bull,
            "bear_case": bear,
            "research_decision": research,
            "trader_decision": trader,
            "risk_reports": risks,
            "risk_level": _risk_level_from_reports(risks),
            "portfolio_decision": portfolio,
            "llm_trace": trace,
            "llm_failures": llm_failures,
        }
    except (LLMCallError, LLMOutputError, KeyError, TypeError, ValueError) as exc:
        return unavailable_result(evidence, f"{type(exc).__name__}: {exc}", stage=trace[-1] if trace else "startup")


def run_llm_candidate_scan(candidates: list[Mapping[str, Any]], *, config: AnalysisConfig | None = None, llm_client: LLMClient | None = None, limit: int = 10, user_request: str | None = None) -> dict[str, Any]:
    """후보 스캔도 LLM이 최종 정렬/요약하게 하는 단일 호출 경로."""

    client = build_default_llm_client(llm_client)
    payload = {
        "task": "한국장 후보 목록을 보고 단기 관찰 우선순위를 정리한다. 후보 metrics/signals만 근거로 사용한다.",
        "horizon": (config or AnalysisConfig()).horizon,
        "user_request": user_request or "",
        "candidates": [dict(item) for item in candidates[:limit]],
    }
    prompt = json.dumps({"agent": "candidate_scan_manager", "payload": payload, "output": "JSON only"}, ensure_ascii=False, indent=2)
    try:
        result = client.invoke_json(agent="candidate_scan_manager", prompt=prompt, schema=SCAN_SCHEMA, timeout=240)
        return {"mode": "krx_agent_scan", "engine": "llm", "candidate_count": len(result.get("rows") or []), **result}
    except (LLMCallError, LLMOutputError) as exc:
        return {"mode": "krx_agent_scan", "engine": "llm", "status": "llm_unavailable", "rows": [], "candidate_count": 0, "caveats": [f"LLM 후보 스캔 실패: {type(exc).__name__}: {exc}"]}
