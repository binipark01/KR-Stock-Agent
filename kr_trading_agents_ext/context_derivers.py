from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from .schemas import EvidenceBundle, to_plain
from .utils import contains_any, find_first_number, flatten_text, to_number

BAD_CATALYST_KEYWORDS = ["유증", "유상증자", "전환사채", "CB", "BW", "감자", "횡령", "배임", "소송", "거래정지", "관리종목", "상장폐지", "감사의견", "적자", "리콜"]
GOOD_CATALYST_KEYWORDS = ["수주", "공급계약", "계약", "실적", "영업이익", "흑자", "승인", "임상", "정책", "정부", "AI", "반도체", "방산", "전력", "조선", "자사주", "배당", "합병"]
OVERHANG_KEYWORDS = ["보호예수", "의무보유", "전환사채", "CB", "BW", "전환청구권", "신주인수권", "유상증자", "신주상장", "대량보유", "최대주주", "주요주주", "매도"]


def _first_mapping(*values: Any) -> dict[str, Any]:
    for value in values:
        if isinstance(value, Mapping) and value:
            return dict(value)
    return {}


def _first_stock(flow_snapshot: Mapping[str, Any]) -> dict[str, Any]:
    for stock in flow_snapshot.get("stocks") or []:
        if isinstance(stock, Mapping):
            return dict(stock)
    return {}


def _best_quote(evidence: EvidenceBundle) -> dict[str, Any]:
    quote = evidence.kiwoom_quote if isinstance(evidence.kiwoom_quote, Mapping) else {}
    best = quote.get("best") if isinstance(quote.get("best"), Mapping) else {}
    if best:
        return dict(best)
    for item in quote.get("quotes") or []:
        if isinstance(item, Mapping):
            return dict(item)
    return {}


def _orderbook(evidence: EvidenceBundle) -> dict[str, Any]:
    best = _best_quote(evidence)
    stock = _first_stock(evidence.flow_snapshot if isinstance(evidence.flow_snapshot, Mapping) else {})
    return _first_mapping(
        best.get("orderbook"),
        stock.get("orderbook"),
        (evidence.technical or {}).get("orderbook") if isinstance(evidence.technical, Mapping) else {},
        (evidence.flow_snapshot or {}).get("orderbook") if isinstance(evidence.flow_snapshot, Mapping) else {},
    )


def _price(evidence: EvidenceBundle) -> float | None:
    best = _best_quote(evidence)
    return to_number(best.get("current_price")) or find_first_number(evidence.technical, ["current_price", "price", "cur_prc"])


def derive_liquidity_context(evidence: EvidenceBundle) -> dict[str, Any]:
    orderbook = _orderbook(evidence)
    best_ask = to_number(orderbook.get("best_ask") or orderbook.get("ask_price_1"))
    best_bid = to_number(orderbook.get("best_bid") or orderbook.get("bid_price_1"))
    ask_volume = to_number(orderbook.get("best_ask_volume") or orderbook.get("ask_volume") or orderbook.get("ask_volume_1"))
    bid_volume = to_number(orderbook.get("best_bid_volume") or orderbook.get("bid_volume") or orderbook.get("bid_volume_1"))
    trading_value = find_first_number({"technical": evidence.technical, "flow_snapshot": evidence.flow_snapshot, "rankings": evidence.rankings}, ["trading_value", "accumulated_trading_value", "acc_trde_prica", "거래대금"])
    volume = find_first_number({"technical": evidence.technical, "flow_snapshot": evidence.flow_snapshot}, ["volume", "trde_qty", "거래량"])
    price = _price(evidence)
    spread_pct = None
    if best_ask and best_bid and price:
        spread_pct = round((best_ask - best_bid) / price * 100, 3)
    bid_ask_ratio = None
    if ask_volume and ask_volume > 0 and bid_volume is not None:
        bid_ask_ratio = round(bid_volume / ask_volume, 3)
    flags: list[str] = []
    if trading_value is None:
        flags.append("거래대금 원자료 부족")
    elif trading_value < 5_000_000_000:
        flags.append("거래대금 50억 미만: 체결 난이도 높음")
    elif trading_value >= 30_000_000_000:
        flags.append("거래대금 300억 이상: 유동성 양호")
    if spread_pct is not None and spread_pct > 0.5:
        flags.append(f"호가 스프레드 큼({spread_pct:.3f}%)")
    if bid_ask_ratio is not None:
        if bid_ask_ratio >= 1.5:
            flags.append(f"매수잔량 우위({bid_ask_ratio:.2f}배)")
        elif bid_ask_ratio <= 0.67:
            flags.append(f"매도잔량 우위({bid_ask_ratio:.2f}배)")
    status = "ok" if any(v is not None for v in [trading_value, volume, spread_pct, bid_ask_ratio]) else "insufficient_inputs"
    return {
        "status": status,
        "source": "derived:liquidity_context",
        "price": price,
        "volume": volume,
        "trading_value": trading_value,
        "best_ask": best_ask,
        "best_bid": best_bid,
        "ask_volume": ask_volume,
        "bid_volume": bid_volume,
        "spread_pct": spread_pct,
        "bid_ask_ratio": bid_ask_ratio,
        "executable_hint": "liquid" if trading_value and trading_value >= 30_000_000_000 and (spread_pct is None or spread_pct <= 0.3) else "needs_caution",
        "flags": flags,
        "collected_at": evidence.collected_at,
    }


def _news_items(evidence: EvidenceBundle) -> list[dict[str, Any]]:
    return [dict(item) for item in evidence.news if isinstance(item, Mapping)]


def derive_catalyst_context(evidence: EvidenceBundle) -> dict[str, Any]:
    news = _news_items(evidence)
    disclosure = evidence.disclosure_context if isinstance(evidence.disclosure_context, Mapping) else {}
    text = flatten_text({"news": news, "disclosure": disclosure})
    good = contains_any(text, GOOD_CATALYST_KEYWORDS)
    bad = contains_any(text, BAD_CATALYST_KEYWORDS)
    titles = [str(item.get("title") or item.get("name") or item.get("report_nm") or "").strip() for item in news]
    titles += [str(title) for title in disclosure.get("latest_titles") or []]
    sentiment = "negative" if bad and len(bad) >= len(good) else "positive" if good else "unknown"
    return {
        "status": "ok" if text.strip() else "insufficient_inputs",
        "source": "derived:catalyst_context",
        "sentiment_hint": sentiment,
        "positive_keywords": good[:12],
        "negative_keywords": bad[:12],
        "latest_titles": [title for title in titles if title][:10],
        "disclosure_catalysts": list(disclosure.get("catalysts") or [])[:8],
        "notes": ["뉴스 제목/공시명 기반 재료 후보이며 원문 확인 전 확정 재료로 보지 않음"],
        "collected_at": evidence.collected_at,
    }


def derive_disclosure_context(evidence: EvidenceBundle) -> dict[str, Any]:
    try:
        from src.kr.disclosure.opendart import summarize_disclosures
    except Exception:
        summarize_disclosures = None
    existing = evidence.disclosure_context if isinstance(evidence.disclosure_context, Mapping) else {}
    if existing and existing.get("status") not in {"api_key_missing"}:
        return dict(existing)
    pseudo_items: list[dict[str, Any]] = []
    for item in _news_items(evidence):
        title = item.get("title") or item.get("name")
        if title and contains_any(str(title), [*BAD_CATALYST_KEYWORDS, *OVERHANG_KEYWORDS, *GOOD_CATALYST_KEYWORDS]):
            pseudo_items.append({"report_nm": title, "rcept_dt": item.get("date") or item.get("datetime"), "corp_name": evidence.name, "stock_code": evidence.symbol})
    if summarize_disclosures:
        summary = summarize_disclosures(pseudo_items, source="derived:news_titles_as_disclosure_candidates")
    else:
        summary = {"items": pseudo_items, "risk_flags": [], "latest_titles": [str(item.get("report_nm")) for item in pseudo_items], "status": "ok" if pseudo_items else "insufficient_inputs"}
    summary.setdefault("notes", []).append("DART 원문 공시가 없으면 뉴스 제목에서 공시성 키워드만 보조 추출")
    summary.setdefault("collected_at", evidence.collected_at)
    return summary


def derive_overhang_context(evidence: EvidenceBundle) -> dict[str, Any]:
    existing = evidence.overhang_context if isinstance(evidence.overhang_context, Mapping) else {}
    if existing and existing.get("status") not in {"api_key_missing"}:
        return dict(existing)
    disclosure = derive_disclosure_context(evidence)
    text = flatten_text({"disclosure": disclosure, "news": evidence.news, "integration": evidence.integration})
    hits = contains_any(text, OVERHANG_KEYWORDS)
    events = list(disclosure.get("overhang_events") or [])
    flags = [flag for flag in disclosure.get("risk_flags") or [] if contains_any(str(flag), OVERHANG_KEYWORDS)]
    if hits and not flags:
        flags = [f"{hit} 키워드 확인" for hit in hits]
    return {
        "status": "ok" if hits or events else "no_overhang_signal",
        "source": "derived:overhang_context",
        "keywords": hits,
        "events": events[:12],
        "flags": list(dict.fromkeys(flags))[:12],
        "severity": "medium" if hits or events else "low",
        "collected_at": evidence.collected_at,
    }


def derive_fundamental_context(evidence: EvidenceBundle) -> dict[str, Any]:
    existing = evidence.fundamental_context if isinstance(evidence.fundamental_context, Mapping) else {}
    if existing and existing.get("status") not in {"api_key_missing"}:
        return dict(existing)
    integration = evidence.integration if isinstance(evidence.integration, Mapping) else {}
    best = _best_quote(evidence)
    raw_basic = best.get("raw_basic") if isinstance(best.get("raw_basic"), Mapping) else {}
    consensus = integration.get("consensusInfo") if isinstance(integration.get("consensusInfo"), Mapping) else {}
    researches = integration.get("researches") or integration.get("researchReports") or []
    metrics: dict[str, Any] = {}
    for key, candidates in {
        "market_cap": ["market_cap", "시가총액", "mac"],
        "per": ["per", "PER"],
        "pbr": ["pbr", "PBR"],
        "eps": ["eps", "EPS"],
        "roe": ["roe", "ROE"],
        "target_upside_pct": ["target_upside", "목표가괴리율", "upside"],
    }.items():
        value = find_first_number({"integration": integration, "basic": raw_basic, "consensus": consensus}, candidates)
        if value is not None:
            metrics[key] = value
    if isinstance(researches, list):
        metrics["research_report_count"] = len(researches)
    status = "ok" if metrics or consensus or researches else "insufficient_inputs"
    return {
        "status": status,
        "source": "derived:fundamental_context",
        "metrics": metrics,
        "consensus": consensus,
        "research_count": len(researches) if isinstance(researches, list) else 0,
        "notes": ["Kiwoom 기본정보/외부 통합 필드/DART 재무 요약이 있으면 함께 사용"],
        "collected_at": evidence.collected_at,
    }


def derive_relative_strength_context(evidence: EvidenceBundle) -> dict[str, Any]:
    existing = evidence.relative_strength_context if isinstance(evidence.relative_strength_context, Mapping) else {}
    if existing:
        return dict(existing)
    pct = find_first_number({"technical": evidence.technical, "kiwoom_quote": evidence.kiwoom_quote}, ["change_pct", "flu_rt", "pct_change"])
    indices = (evidence.market_context or {}).get("indices") if isinstance(evidence.market_context, Mapping) else {}
    kospi = indices.get("kospi") if isinstance(indices, Mapping) and isinstance(indices.get("kospi"), Mapping) else {}
    kosdaq = indices.get("kosdaq") if isinstance(indices, Mapping) and isinstance(indices.get("kosdaq"), Mapping) else {}
    kospi_pct = to_number(kospi.get("change_pct"))
    kosdaq_pct = to_number(kosdaq.get("change_pct"))
    market_ref = kosdaq_pct if kosdaq_pct is not None else kospi_pct
    market_gap = round(pct - market_ref, 3) if pct is not None and market_ref is not None else None
    theme = evidence.theme_context if isinstance(evidence.theme_context, Mapping) else {}
    rankings = evidence.rankings if isinstance(evidence.rankings, Mapping) else {}
    flags: list[str] = []
    if market_gap is not None:
        if market_gap >= 2:
            flags.append(f"시장 대비 강함(+{market_gap:.2f}%p)")
        elif market_gap <= -2:
            flags.append(f"시장 대비 약함({market_gap:.2f}%p)")
    if theme.get("leader_status"):
        flags.append(f"테마 위치: {theme.get('leader_status')}")
    return {
        "status": "ok" if pct is not None or market_gap is not None or theme else "insufficient_inputs",
        "source": "derived:relative_strength_context",
        "symbol_change_pct": pct,
        "kospi_change_pct": kospi_pct,
        "kosdaq_change_pct": kosdaq_pct,
        "market_gap_pctp": market_gap,
        "theme_name": theme.get("theme_name"),
        "theme_rank_hint": theme.get("rank") or find_first_number(rankings, ["rank", "leader_rank"]),
        "flags": flags,
        "collected_at": evidence.collected_at,
    }


def derive_after_hours_context(evidence: EvidenceBundle) -> dict[str, Any]:
    existing = evidence.after_hours_context if isinstance(evidence.after_hours_context, Mapping) else {}
    if existing:
        return dict(existing)
    data = {"technical": evidence.technical, "flow_snapshot": evidence.flow_snapshot, "symbol_flow": evidence.symbol_flow, "rankings": evidence.rankings, "integration": evidence.integration}
    price = find_first_number(data, ["after_hours_price", "afterhour_price", "시간외단일가", "시간외가격", "krxAfterSingleClose"])
    pct = find_first_number(data, ["after_hours_change_pct", "afterhour_pct", "시간외등락률"])
    volume = find_first_number(data, ["after_hours_volume", "afterhour_volume", "시간외거래량"])
    return {
        "status": "ok" if any(v is not None for v in [price, pct, volume]) else "not_collected",
        "source": "derived:after_hours_context",
        "after_hours_price": price,
        "after_hours_change_pct": pct,
        "after_hours_volume": volume,
        "notes": ["시간외 필드는 payload/Toss/Kiwoom 파생값이 있을 때 사용; 기본 Kiwoom 경로에서는 미수집일 수 있음"],
        "collected_at": evidence.collected_at,
    }


def derive_memory_context(evidence: EvidenceBundle, *, report_dir: str | Path | None = None) -> dict[str, Any]:
    existing = evidence.memory_context if isinstance(evidence.memory_context, Mapping) else {}
    if existing:
        return dict(existing)
    try:
        from .storage import DEFAULT_REPORT_DIR
    except Exception:
        DEFAULT_REPORT_DIR = Path("data/reports/kr_trading_agents_ext")
    root = Path(report_dir) if report_dir else DEFAULT_REPORT_DIR
    if not root.exists():
        return {"status": "no_history", "source": "local:report_cache", "previous": None}
    matches = sorted(root.glob(f"{evidence.symbol}_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not matches:
        return {"status": "no_history", "source": "local:report_cache", "previous": None}
    for path in matches[:5]:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        decision = data.get("portfolio_decision") or {}
        if not decision and data.get("llm_trading_agents_result"):
            decision = (data.get("llm_trading_agents_result") or {}).get("portfolio_decision") or {}
        return {
            "status": "ok",
            "source": "local:report_cache",
            "previous": {
                "path": str(path),
                "final_action": decision.get("final_action"),
                "final_rating": decision.get("final_rating"),
                "summary": decision.get("summary"),
                "confidence": decision.get("confidence"),
            },
            "notes": ["이전 저장 리포트와 현재 판단이 충돌하는지 LLM이 확인"],
        }
    return {"status": "unreadable_history", "source": "local:report_cache", "previous": None}


def ensure_derived_contexts(evidence: EvidenceBundle) -> tuple[EvidenceBundle, list[str]]:
    added: list[str] = []
    if _needs_context_derivation(evidence.disclosure_context):
        evidence.disclosure_context = derive_disclosure_context(evidence)
        if evidence.disclosure_context:
            added.append("derived:disclosure_context")
    if not evidence.liquidity_context:
        evidence.liquidity_context = derive_liquidity_context(evidence)
        if evidence.liquidity_context:
            added.append("derived:liquidity_context")
    if not evidence.catalyst_context:
        evidence.catalyst_context = derive_catalyst_context(evidence)
        if evidence.catalyst_context:
            added.append("derived:catalyst_context")
    if _needs_context_derivation(evidence.fundamental_context):
        evidence.fundamental_context = derive_fundamental_context(evidence)
        if evidence.fundamental_context:
            added.append("derived:fundamental_context")
    if _needs_context_derivation(evidence.overhang_context):
        evidence.overhang_context = derive_overhang_context(evidence)
        if evidence.overhang_context:
            added.append("derived:overhang_context")
    if not evidence.relative_strength_context:
        evidence.relative_strength_context = derive_relative_strength_context(evidence)
        if evidence.relative_strength_context:
            added.append("derived:relative_strength_context")
    if not evidence.after_hours_context:
        evidence.after_hours_context = derive_after_hours_context(evidence)
        if evidence.after_hours_context:
            added.append("derived:after_hours_context")
    if not evidence.memory_context:
        evidence.memory_context = derive_memory_context(evidence)
        if evidence.memory_context:
            added.append("derived:memory_context")
    return evidence, added


def _needs_context_derivation(value: Any, *, placeholder_statuses: set[str] | None = None) -> bool:
    if not value:
        return True
    if not isinstance(value, Mapping):
        return True
    status = str(value.get("status") or "").strip()
    return status in (placeholder_statuses or {"api_key_missing"})


def report_to_hint(report: Any) -> dict[str, Any]:
    data = to_plain(report)
    return {
        "agent": data.get("agent"),
        "stance": data.get("stance"),
        "legacy_rule_score": data.get("score"),
        "legacy_confidence": data.get("confidence"),
        "summary": data.get("summary"),
        "observed_good": list(data.get("evidence") or [])[:8],
        "observed_bad_or_missing": list(data.get("risks") or [])[:8],
        "data_refs": list(data.get("data_refs") or [])[:8],
    }
