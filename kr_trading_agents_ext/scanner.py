from __future__ import annotations

from typing import Any, Mapping

from .pipeline import run_analysis
from .schemas import AnalysisConfig, EvidenceBundle

RATING_ORDER = {"매수": 5, "비중확대": 4, "관망": 3, "비중축소": 2, "회피": 1}


def candidate_to_evidence(candidate: Mapping[str, Any], *, collected_at: str | None = None) -> EvidenceBundle:
    metrics = dict(candidate.get("metrics") or {})
    symbol = str(candidate.get("code") or candidate.get("symbol") or "").strip()
    name = candidate.get("name")
    signal_text = " / ".join(str(item) for item in candidate.get("signals") or [])
    return EvidenceBundle(
        symbol=symbol,
        name=str(name) if name else None,
        collected_at=collected_at,
        symbol_flow={
            "institution_net_buy_qty": metrics.get("institution_net_buy_quantity"),
            "institution_net_buy_amt": metrics.get("institution_net_buy_amount"),
            "foreign_net_buy_qty": metrics.get("foreign_net_buy_quantity"),
            "foreign_net_buy_amt": metrics.get("foreign_net_buy_amount"),
            "program_net_buy_qty": metrics.get("program_net_buy_quantity"),
            "program_net_buy_amt": metrics.get("program_net_buy_amount"),
            "supply_signal": signal_text,
        },
        flow_snapshot={
            "current_price": metrics.get("current_price"),
            "change_pct": metrics.get("change_pct"),
            "trading_value": metrics.get("trading_value"),
        },
        condition_result={
            "score": candidate.get("score"),
            "label": candidate.get("judgment"),
            "passed": bool((candidate.get("score") or 0) > 0),
        },
        technical={
            "pct_change": metrics.get("change_pct"),
            "close": metrics.get("current_price"),
        },
        warnings=list(candidate.get("warnings") or []),
        source_trace=["rank_scan:candidate"],
    )


def run_candidate_scan(candidates: list[Mapping[str, Any]], *, config: AnalysisConfig | None = None, limit: int = 10, collected_at: str | None = None) -> dict[str, Any]:
    config = config or AnalysisConfig()
    rows = []
    for candidate in candidates[:limit]:
        evidence = candidate_to_evidence(candidate, collected_at=collected_at)
        if not evidence.symbol:
            continue
        result = run_analysis(evidence, config=config)
        rows.append(
            {
                "symbol": evidence.symbol,
                "name": evidence.name,
                "final_rating": result.portfolio_decision.final_rating,
                "final_action": result.portfolio_decision.final_action,
                "research_score": result.research_decision.score,
                "risk_level": result.risk_review.risk_level,
                "summary": result.portfolio_decision.summary,
                "evidence": result.portfolio_decision.evidence[:4],
                "risks": result.portfolio_decision.risks[:4],
            }
        )
    rows.sort(key=lambda row: (RATING_ORDER.get(row["final_rating"], 0), row["research_score"]), reverse=True)
    return {
        "mode": "krx_agent_scan",
        "candidate_count": len(rows),
        "rows": rows,
        "caveats": [
            "랭킹 기반 후보 분석은 개별 종목 live 수급보다 약한 근거다.",
            "상위 후보는 krx_agent_analyze로 개별 재확인해야 한다.",
        ],
    }
