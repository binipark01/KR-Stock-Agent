from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any

from .manjoo_strategies import evaluate_manjoo_strategies
from .schemas import AnalysisConfig, EvidenceBundle, to_plain
from .strategies import evaluate_strategies
from .utils import find_first_number


def _compact(value: Any, *, depth: int = 0, max_list: int = 8) -> Any:
    if is_dataclass(value):
        value = asdict(value)
    if isinstance(value, dict):
        if depth >= 4:
            return {str(k): _compact(v, depth=depth + 1, max_list=max_list) for k, v in list(value.items())[:12] if v not in (None, "", [], {})}
        return {str(k): _compact(v, depth=depth + 1, max_list=max_list) for k, v in value.items() if v not in (None, "", [], {})}
    if isinstance(value, list):
        return [_compact(item, depth=depth + 1, max_list=max_list) for item in value[:max_list]]
    return value


def _add_fact(facts: list[dict[str, Any]], fact_id: str, label: str, value: Any, *, source: str, freshness: str | None = None) -> None:
    if value in (None, "", [], {}):
        return
    facts.append({"id": fact_id, "label": label, "value": value, "source": source, "freshness": freshness or "unknown"})


def normalize_evidence(evidence: EvidenceBundle, config: AnalysisConfig | None = None, user_request: str | None = None) -> dict[str, Any]:
    """LLM이 볼 compact evidence와 source_refs 가능한 fact index를 만든다."""

    config = config or AnalysisConfig()
    facts: list[dict[str, Any]] = []
    kiwoom_best = evidence.kiwoom_quote.get("best") if isinstance(evidence.kiwoom_quote.get("best"), dict) else {}
    _add_fact(facts, "identity.symbol", "종목코드", evidence.symbol, source="request")
    _add_fact(facts, "identity.name", "종목명", evidence.name, source="request")
    _add_fact(facts, "data.as_of_date", "기준일", evidence.as_of_date, source="adapter", freshness=evidence.collected_at)
    _add_fact(facts, "data.collected_at", "수집시각", evidence.collected_at, source="adapter", freshness=evidence.collected_at)
    _add_fact(facts, "quote.kiwoom.sor_price", "Kiwoom SOR 현재가", kiwoom_best.get("current_price"), source="kiwoom:sor_quote", freshness=kiwoom_best.get("collected_at"))
    _add_fact(facts, "quote.kiwoom.sor_change_pct", "Kiwoom SOR 등락률", kiwoom_best.get("change_pct"), source="kiwoom:sor_quote", freshness=kiwoom_best.get("collected_at"))

    sf = evidence.symbol_flow if isinstance(evidence.symbol_flow, dict) else {}
    sf_freshness = sf.get("collected_at") or evidence.collected_at
    flow_freshness = sf.get("flow_freshness") if isinstance(sf.get("flow_freshness"), dict) else {}

    def _flow_time(key: str) -> str | None:
        meta = flow_freshness.get(key) if isinstance(flow_freshness.get(key), dict) else {}
        return meta.get("time") or meta.get("collected_at") or meta.get("data_date") or sf_freshness

    _add_fact(facts, "flow.program.qty", "프로그램 순매수 수량", sf.get("program_net_buy_qty"), source="kiwoom:symbol_flow", freshness=_flow_time("program"))
    _add_fact(facts, "flow.program.amount", "프로그램 순매수 금액", sf.get("program_net_buy_amt"), source="kiwoom:symbol_flow", freshness=_flow_time("program"))
    _add_fact(facts, "flow.foreign.qty", "외국인 순매수 수량", sf.get("foreign_net_buy_qty"), source="kiwoom:symbol_flow", freshness=_flow_time("foreign"))
    _add_fact(facts, "flow.foreign.amount", "외국인 순매수 금액", sf.get("foreign_net_buy_amt"), source="kiwoom:symbol_flow", freshness=_flow_time("foreign"))
    _add_fact(facts, "flow.institution.qty", "기관 순매수 수량", sf.get("institution_net_buy_qty"), source="kiwoom:symbol_flow", freshness=_flow_time("institution"))
    _add_fact(facts, "flow.institution.amount", "기관 순매수 금액", sf.get("institution_net_buy_amt"), source="kiwoom:symbol_flow", freshness=_flow_time("institution"))
    _add_fact(facts, "flow.individual.qty", "개인 순매수 수량", sf.get("individual_net_buy_qty"), source="kiwoom:symbol_flow", freshness=_flow_time("individual"))
    _add_fact(facts, "flow.individual.amount", "개인 순매수 금액", sf.get("individual_net_buy_amt"), source="kiwoom:symbol_flow", freshness=_flow_time("individual"))

    market_data = {
        "flow_snapshot": evidence.flow_snapshot,
        "symbol_flow": evidence.symbol_flow,
        "technical": evidence.technical,
        "rankings": evidence.rankings,
    }
    _add_fact(facts, "market.trading_value", "거래대금", find_first_number(market_data, ["trading_value", "accumulated_trading_value", "accumulatedTradingValue", "거래대금"]), source="kiwoom", freshness=evidence.collected_at)
    _add_fact(facts, "market.volume", "거래량", find_first_number(market_data, ["volume", "trde_qty", "거래량"]), source="kiwoom", freshness=evidence.collected_at)
    _add_fact(facts, "technical.pct_change", "등락률", find_first_number(market_data, ["pct_change", "change_pct", "fluctuationsRatio"]), source="technical/kiwoom", freshness=evidence.collected_at)
    _add_fact(facts, "technical.day_range_position_pct", "당일 가격 위치", find_first_number(market_data, ["day_range_position_pct", "close_position_pct"]), source="technical/kiwoom", freshness=evidence.collected_at)
    _add_fact(facts, "technical.round_figure_distance_pct", "라운드피겨 거리", find_first_number(market_data, ["round_figure_distance_pct"]), source="technical/kiwoom", freshness=evidence.collected_at)
    _add_fact(facts, "technical.ma20_gap", "20일선 이격", find_first_number(market_data, ["ma20_gap", "20일선이격"]), source="technical", freshness=evidence.collected_at)
    _add_fact(facts, "technical.breakout", "돌파 신호", find_first_number(market_data, ["breakout", "high_breakout", "전고점돌파"]), source="technical", freshness=evidence.collected_at)

    for idx, item in enumerate(evidence.news[: config.max_news], 1):
        if isinstance(item, dict):
            title = item.get("title") or item.get("name")
            _add_fact(facts, f"news.{idx}.title", f"뉴스 {idx}", title, source=str(item.get("source") or "news"), freshness=str(item.get("datetime") or item.get("date") or ""))

    missing = []
    if not evidence.news:
        missing.append("news")
    if not evidence.symbol_flow:
        missing.append("symbol_flow")
    if not evidence.kiwoom_quote:
        missing.append("kiwoom_quote")
    if not evidence.technical:
        missing.append("technical")

    return {
        "symbol": evidence.symbol,
        "name": evidence.name,
        "horizon": config.horizon,
        "risk_profile": config.risk_profile,
        "user_request": user_request or "",
        "as_of_date": evidence.as_of_date,
        "collected_at": evidence.collected_at,
        "price_policy": {
            "primary_price": "quote.kiwoom.sor_price",
            "primary_basis": "Kiwoom SOR",
            "rule": "현재가/등락률 판단은 Kiwoom SOR를 우선하고, ka10066/ka90008 가격은 수급 TR 참조값으로만 사용한다.",
        },
        "facts": facts,
        "raw_sections": {
            "flow_snapshot": _compact(evidence.flow_snapshot),
            "symbol_flow": _compact(evidence.symbol_flow),
            "kiwoom_quote": _compact(evidence.kiwoom_quote),
            "quote": {},
            "news": _compact(evidence.news, max_list=config.max_news),
            "theme_context": _compact(evidence.theme_context),
            "condition_result": _compact(evidence.condition_result),
            "technical": _compact(evidence.technical),
            "integration": _compact(evidence.integration, max_list=5),
            "rankings": _compact(evidence.rankings, max_list=5),
        },
        "missing": missing,
        "warnings": list(evidence.warnings),
        "source_trace": list(evidence.source_trace),
    }


def build_feature_hints(evidence: EvidenceBundle) -> dict[str, Any]:
    """기존 rule은 판단자가 아니라 LLM용 체크리스트/관찰값으로만 제공한다."""

    strategy_signals = evaluate_strategies(evidence)
    short_term_signals = evaluate_manjoo_strategies(evidence)

    def convert(signal: Any) -> dict[str, Any]:
        return {
            "name": signal.name,
            "category": signal.category,
            "legacy_check_score": signal.score,
            "legacy_confidence": signal.confidence,
            "observed_good": list(signal.triggers),
            "observed_bad_or_missing": list(signal.risks),
            "entry_template": signal.entry,
            "exit_template": signal.exit,
            "data_refs": list(signal.data_refs),
        }

    return {
        "note": "이 값들은 LLM 판단 보조용 체크리스트다. 최종 근거/리스크/판단은 LLM이 source_refs 기반으로 다시 작성해야 한다.",
        "strategy_checklists": [convert(item) for item in strategy_signals],
        "short_term_checklists": [convert(item) for item in short_term_signals],
    }


def evidence_to_plain(evidence: EvidenceBundle) -> dict[str, Any]:
    return to_plain(evidence)
