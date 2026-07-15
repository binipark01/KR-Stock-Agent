from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Mapping

from .adapters import build_evidence_from_sources, build_live_evidence
from .formatters import result_to_dict, result_to_markdown, signal_reason_text, signal_verdict
from .llm import maybe_enrich_with_llm
from .llm_client import CodexCLIClient
from .llm_pipeline import llm_result_to_markdown, run_llm_analysis, run_llm_candidate_scan, strategy_group_label, strategy_rows as llm_strategy_rows
from .pipeline import run_analysis
from .scanner import run_candidate_scan
from .schemas import AnalysisConfig, EvidenceBundle
from .storage import load_cached_result, save_result


def _bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _analysis_engine(payload: Mapping[str, Any], runtime_context: Mapping[str, Any]) -> str:
    raw = (
        payload.get("analysis_engine")
        or runtime_context.get("analysis_engine")
        or os.environ.get("KR_TRADING_AGENTS_ANALYSIS_ENGINE")
        or "llm"
    )
    engine = str(raw).strip().lower()
    return "legacy" if engine in {"legacy", "rule", "rules", "code"} else "llm"


_LLM_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{1,79}$")


def _safe_llm_model(value: Any) -> str:
    text = str(value or "").strip()
    return text if _LLM_MODEL_RE.match(text) else ""


def _safe_reasoning_effort(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in {"minimal", "low", "medium", "high"} else ""


def _llm_client_from_payload(payload: Mapping[str, Any], runtime_context: Mapping[str, Any]) -> Any | None:
    if runtime_context.get("llm_client") is not None:
        return runtime_context.get("llm_client")
    model = _safe_llm_model(payload.get("llm_model") or payload.get("model") or runtime_context.get("llm_model"))
    reasoning_effort = _safe_reasoning_effort(
        payload.get("llm_reasoning_effort")
        or payload.get("reasoning_effort")
        or runtime_context.get("llm_reasoning_effort")
    )
    if model or reasoning_effort:
        return CodexCLIClient(model=model or None, reasoning_effort=reasoning_effort or None)
    return None


def _llm_model_label(payload: Mapping[str, Any], runtime_context: Mapping[str, Any]) -> str:
    return _safe_llm_model(payload.get("llm_model") or payload.get("model") or runtime_context.get("llm_model")) or os.environ.get("KR_TRADING_AGENTS_LLM_MODEL", "gpt-5.5")


def _llm_reasoning_effort_label(payload: Mapping[str, Any], runtime_context: Mapping[str, Any]) -> str:
    return _safe_reasoning_effort(
        payload.get("llm_reasoning_effort")
        or payload.get("reasoning_effort")
        or runtime_context.get("llm_reasoning_effort")
    ) or os.environ.get("KR_TRADING_AGENTS_LLM_REASONING_EFFORT", "low")


def _claim_text(item: Any) -> str:
    if isinstance(item, Mapping):
        claim = str(item.get("claim") or "").strip()
        refs = [str(ref) for ref in item.get("source_refs") or [] if str(ref).strip()]
        return f"{claim} [{', '.join(refs[:3])}]" if refs else claim
    return str(item or "").strip()


def _gate_reason_text(gate: Mapping[str, Any]) -> str:
    reasons = gate.get("reasons")
    if not isinstance(reasons, list):
        return "사유 없음"
    text = ", ".join(str(item).strip() for item in reasons if str(item).strip())
    return text or "사유 없음"


def _append_llm_gate_focus(focus: list[str], llm_result: Mapping[str, Any]) -> None:
    for report in llm_result.get("analyst_reports") or []:
        if not isinstance(report, Mapping):
            continue
        gate = report.get("market_gate")
        if report.get("agent") == "market_analyst" and isinstance(gate, Mapping):
            focus.append(f"- 시황 게이트: {gate.get('state', 'unknown')} / {_gate_reason_text(gate)}")
            break
    trader = llm_result.get("trader_decision") or llm_result.get("trader_scenario") or {}
    if isinstance(trader, Mapping) and isinstance(trader.get("no_position_gate"), Mapping):
        gate = trader["no_position_gate"]
        state = "발동" if gate.get("triggered") else "미발동"
        focus.append(f"- 무포지션 게이트: {state} / {_gate_reason_text(gate)}")


def _save_llm_result(result: dict[str, Any], markdown: str, *, report_dir: str | Path | None = None, horizon: str | None = None) -> dict[str, str]:
    from .storage import DEFAULT_REPORT_DIR, report_stem

    evidence = result.get("evidence") or {}
    symbol = str(evidence.get("symbol") or "unknown")
    root = Path(report_dir) if report_dir else DEFAULT_REPORT_DIR
    root.mkdir(parents=True, exist_ok=True)
    stem = report_stem(symbol, evidence.get("as_of_date"), f"{horizon or 'default'}_llm")
    json_path = root / f"{stem}.json"
    md_path = root / f"{stem}.md"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(markdown, encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}


def _config_from_payload(payload: Mapping[str, Any], runtime_context: Mapping[str, Any] | None = None, *, default_horizon: str = "swing") -> AnalysisConfig:
    runtime_context = runtime_context or {}
    return AnalysisConfig(
        horizon=str(payload.get("horizon") or runtime_context.get("horizon") or default_horizon),
        risk_profile=str(payload.get("risk_profile") or runtime_context.get("risk_profile") or "normal"),
        max_news=int(payload.get("max_news") or runtime_context.get("max_news") or 8),
        min_confidence_for_buy=float(payload.get("min_confidence_for_buy") or runtime_context.get("min_confidence_for_buy") or 0.55),
        allow_order_actions=False,
    )


def _focus_from_markdown(markdown: str, limit: int = 18) -> list[str]:
    lines: list[str] = []
    for raw in markdown.splitlines():
        line = raw.strip()
        if not line or line.startswith("# ") or line.startswith("| ---"):
            continue
        if line.startswith("## ") or line.startswith("- ") or line.startswith("| "):
            lines.append(line)
        if len(lines) >= limit:
            break
    return lines


def _short_term_rule_rows(result) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for signal in result.manjoo_strategy_signals:
        rows.append(
            {
                "group": strategy_group_label(signal.name),
                "name": signal.name,
                "verdict": signal_verdict(signal),
                "score": signal.score,
                "confidence": signal.confidence,
                "best_for": getattr(signal, "best_for", ""),
                "good_reasons": signal.triggers[:4],
                "bad_or_missing_reasons": signal.risks[:4],
                "entry": signal.entry,
                "exit": signal.exit,
            }
        )
    return rows


def _short_term_focus(result) -> list[str]:
    lines = ["## 매매 기법"]
    for signal in result.manjoo_strategy_signals:
        good = signal_reason_text(signal.triggers[:2], empty="좋은 근거 부족")
        bad = signal_reason_text(signal.risks[:2], empty="없음")
        lines.append(f"- {signal.name}: {signal_verdict(signal)}({signal.score}) / 좋음={good} / 나쁨·부족={bad}")
    return lines


def build_agent_response(
    mode: str,
    payload: dict[str, Any],
    runtime_context: dict[str, Any],
    request_text: str,
    symbols: list[str],
    ) -> dict[str, Any]:
    analysis_engine = _analysis_engine(payload, runtime_context)
    config = _config_from_payload(payload, runtime_context, default_horizon="auto" if analysis_engine == "llm" else "swing")
    llm_client = _llm_client_from_payload(payload, runtime_context)
    llm_model = _llm_model_label(payload, runtime_context)
    llm_reasoning_effort = _llm_reasoning_effort_label(payload, runtime_context)
    if mode == "krx_agent_scan":
        candidates = payload.get("trade_candidates") or runtime_context.get("trade_candidates") or payload.get("candidates") or runtime_context.get("candidates")
        rank_scan = payload.get("krx_flow_rank_scan") or runtime_context.get("krx_flow_rank_scan")
        scan_warnings: list[str] = []
        if candidates is None and rank_scan is None:
            try:
                from src.kr.flow.kiwoom import build_krx_flow_rank_scan
            except Exception:
                from kr.flow.kiwoom import build_krx_flow_rank_scan
            try:
                rank_scan = build_krx_flow_rank_scan(collected_at=payload.get("collected_at") or runtime_context.get("collected_at"))
            except Exception as exc:  # pragma: no cover - 외부 API/환경 의존
                scan_warnings.append(f"live rank_scan 실패: {type(exc).__name__}: {str(exc)[:160]}")
        if candidates is None and rank_scan:
            try:
                from src.kr.flow.kiwoom import build_krx_flow_trade_candidates
            except Exception:
                from kr.flow.kiwoom import build_krx_flow_trade_candidates
            candidates = build_krx_flow_trade_candidates(rank_scan)
        if candidates is None:
            candidates = []
        collected_at = payload.get("collected_at") or runtime_context.get("collected_at")
        if not collected_at and isinstance(rank_scan, Mapping):
            collected_at = rank_scan.get("collected_at")
        candidate_items = [item for item in candidates if isinstance(item, Mapping)]
        if analysis_engine == "llm":
            scan = run_llm_candidate_scan(
                candidate_items,
                config=config,
                llm_client=llm_client,
                limit=int(payload.get("limit") or runtime_context.get("limit") or 10),
                user_request=request_text,
            )
        else:
            scan = run_candidate_scan(
                candidate_items,
                config=config,
                limit=int(payload.get("limit") or runtime_context.get("limit") or 10),
                collected_at=collected_at,
            )
        rows = scan.get("rows") or []
        if scan_warnings:
            scan.setdefault("caveats", []).extend(scan_warnings)
        if analysis_engine == "llm":
            focus = [
                f"{idx}. {row.get('name') or row.get('symbol')}({row.get('symbol')}) {row.get('final_action')} / {_claim_text((row.get('evidence') or [''])[0])}"
                for idx, row in enumerate(rows[:10], 1)
            ] or ["LLM 후보 스캔 결과가 없거나 생성에 실패했습니다."]
        else:
            focus = [
                f"{idx}. {row.get('name') or row.get('symbol')}({row.get('symbol')}) {row.get('final_rating')} / {row.get('final_action')} / score={row.get('research_score')} / risk={row.get('risk_level')}"
                for idx, row in enumerate(rows[:10], 1)
            ] or ["분석 가능한 후보가 없습니다. rank_scan 또는 trade_candidates를 제공해야 합니다."]
        return {
            "agent": "kr-trading-agents-ext",
            "mode": mode,
            "summary": f"KR TradingAgents 후보 스캔({analysis_engine}): {len(rows)}개 후보 분석",
            "symbols": [row.get("symbol") for row in rows if row.get("symbol")],
            "llm_model": llm_model if analysis_engine == "llm" else "",
            "llm_reasoning_effort": llm_reasoning_effort if analysis_engine == "llm" else "",
            "focus": focus,
            "next_actions": ["상위 후보는 krx_agent_analyze로 개별 live 수급/뉴스를 재확인"],
            "features": ["kr_trading_agents_ext", f"{analysis_engine}_candidate_scan", "rank_scan_adapter"],
            "kr_trading_agents_scan": scan,
        }

    symbol = (payload.get("symbol") or (payload.get("symbols") or symbols or [None])[0])
    use_cache = _bool(payload.get("use_cache") or runtime_context.get("use_cache"), default=False)
    save = _bool(payload.get("save") or runtime_context.get("save_report"), default=False)
    report_dir = payload.get("report_dir") or runtime_context.get("report_dir")

    if use_cache and symbol:
        cached = load_cached_result(str(symbol), as_of_date=payload.get("as_of_date"), horizon=config.horizon, report_dir=report_dir)
        if cached:
            return {
                "agent": "kr-trading-agents-ext",
                "mode": mode,
                "summary": f"{symbol} 캐시 리포트 사용: {cached.get('portfolio_decision', {}).get('final_rating')}",
                "symbols": [str(symbol)],
                "focus": ["캐시 리포트를 반환했습니다.", f"horizon={config.horizon}"],
                "next_actions": ["새 데이터가 필요하면 use_cache=false로 실행"],
                "features": ["kr_trading_agents_ext", "cache"],
                "kr_trading_agents_result": cached,
            }

    evidence = build_evidence_from_sources(payload, runtime_context, symbols=symbols)
    if evidence is None:
        if not symbol:
            raise ValueError("krx_agent mode requires symbol/symbols or evidence")
        include_global_macro = _bool(
            payload.get("include_global_macro")
            or runtime_context.get("include_global_macro")
            or os.environ.get("KR_TRADING_AGENTS_INCLUDE_GLOBAL_MACRO"),
            default=False,
        )
        evidence = build_live_evidence(str(symbol), max_news=config.max_news, include_global_macro=include_global_macro)

    if analysis_engine == "llm":
        llm_result = run_llm_analysis(evidence, config=config, llm_client=llm_client, user_request=request_text)
        markdown = llm_result_to_markdown(llm_result)
        paths = _save_llm_result(llm_result, markdown, report_dir=report_dir, horizon=config.horizon) if save else {}
        decision = llm_result.get("portfolio_decision") or {}
        table = decision.get("strategy_table") or llm_result.get("strategy_table") or []
        short_term_summary = llm_strategy_rows(table)
        focus = [
            f"## LLM-first 분석 상태: {llm_result.get('status')}",
            *[f"- 근거: {_claim_text(item)}" for item in (decision.get("core_evidence") or [])[:4]],
            *[f"- 리스크: {_claim_text(item)}" for item in (decision.get("core_risks") or [])[:4]],
        ]
        if not focus[1:]:
            focus.append(decision.get("summary") or "LLM 판단 결과 없음")
        _append_llm_gate_focus(focus, llm_result)
        response = {
            "agent": "kr-trading-agents-ext",
            "mode": mode,
            "summary": f"{evidence.symbol} KR LLM TradingAgents 최종 판단: {decision.get('final_rating')} / {decision.get('final_action')}",
            "symbols": [evidence.symbol],
            "llm_model": llm_model,
            "llm_reasoning_effort": llm_reasoning_effort,
            "focus": focus,
            "next_actions": decision.get("next_checks") or ["LLM 결과와 원자료 재확인"],
            "features": [
                "kr_trading_agents_ext",
                "llm_first_analysis",
                "llm_market_analyst",
                "llm_news_sentiment_analyst",
                "llm_theme_peer_analyst",
                "llm_fundamental_analyst",
                "llm_strategy_analyst",
                "llm_bull_bear_debate",
                "llm_risk_managers",
                "llm_portfolio_manager",
            ],
            "markdown": markdown,
            "report_paths": paths,
            "short_term_rule_summary": short_term_summary,
            "llm_trading_agents_result": llm_result,
        }
        if getattr(evidence, "global_macro_context", None):
            response["features"].insert(3, "global_macro_context")
        if _bool(payload.get("include_legacy_debug") or runtime_context.get("include_legacy_debug"), default=False):
            legacy = run_analysis(evidence, config=config)
            response["kr_trading_agents_result"] = result_to_dict(legacy)
        return response

    result = run_analysis(evidence, config=config)
    if _bool(payload.get("use_llm") or runtime_context.get("use_llm"), default=False):
        result.llm_commentary = maybe_enrich_with_llm(result)

    markdown = result_to_markdown(result)
    paths = save_result(result, report_dir=report_dir, horizon=config.horizon) if save else {}
    decision = result.portfolio_decision
    short_term_rule_summary = _short_term_rule_rows(result)
    return {
        "agent": "kr-trading-agents-ext",
        "mode": mode,
        "summary": f"{evidence.symbol} KR TradingAgents legacy 최종 판단: {decision.final_rating} / {decision.final_action}",
        "symbols": [evidence.symbol],
        "focus": [*_focus_from_markdown(markdown, limit=10), *_short_term_focus(result)],
        "next_actions": decision.next_steps,
        "features": [
            "kr_trading_agents_ext",
            "legacy_rule_pipeline",
            "flow_analyst",
            "news_analyst",
            "theme_analyst",
            "condition_analyst",
            "technical_analyst",
            "strategy_analyst",
            "short_term_rule_analyst",
            "bull_bear_debate",
            "risk_manager",
            "portfolio_manager",
        ],
        "markdown": markdown,
        "report_paths": paths,
        "short_term_rule_summary": short_term_rule_summary,
        "kr_trading_agents_result": result_to_dict(result),
    }
