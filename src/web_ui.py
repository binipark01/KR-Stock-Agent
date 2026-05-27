from __future__ import annotations

import argparse
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

try:
    from .main import build_response
    from .kr.search_router import resolve_search_route
except ImportError:  # direct script execution
    from main import build_response
    from kr.search_router import resolve_search_route


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18765
JOB_TTL_SECONDS = 60 * 30
JOB_POLL_INTERVAL_SECONDS = 1.0

_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()


def _json_default(value: Any) -> str:
    return str(value)


def _json_dumps(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, default=_json_default).encode("utf-8")


def _bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _to_number(value: Any) -> float | None:
    if value in (None, "", [], {}):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    text = text.replace("%", "").replace("원", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _first_number(*values: Any) -> float | None:
    for value in values:
        number = _to_number(value)
        if number is not None:
            return number
    return None


def _to_price_number(value: Any) -> float | None:
    number = _to_number(value)
    if number is None:
        return None
    number = abs(number)
    return number if number > 0 else None


def _first_price_number(*values: Any) -> float | None:
    for value in values:
        number = _to_price_number(value)
        if number is not None:
            return number
    return None


def _format_qty(value: float | None) -> str:
    if value is None:
        return "확인 필요"
    return f"{value:+,.0f}주"


def _format_won(value: float | None) -> str | None:
    if value is None:
        return None
    abs_value = abs(value)
    if abs_value >= 100_000_000:
        return f"{value / 100_000_000:+,.0f}억"
    if abs_value >= 10_000:
        return f"{value / 10_000:+,.0f}만"
    return f"{value:+,.0f}원"


def _amount_to_won(value: float | None, *, unit: str = "won") -> float | None:
    if value is None:
        return None
    if unit == "million_krw":
        return value * 1_000_000
    if unit == "thousand_krw":
        return value * 1_000
    return value


def _format_supply_display(qty: float | None, amount_won: float | None, *, estimated: bool = False) -> str:
    qty_text = _format_qty(qty)
    amount_text = _format_won(amount_won)
    if amount_text:
        prefix = "약 " if estimated else ""
        return f"{qty_text}({prefix}{amount_text})"
    return f"{qty_text}(금액 확인 필요)"


def _flow_verdict(value: float | None) -> tuple[str, str]:
    if value is None:
        return "확인 필요", "missing"
    if value > 0:
        return "순매수", "good"
    if value < 0:
        return "순매도", "bad"
    return "확인 필요", "missing"


def _current_price(evidence: dict[str, Any], source: dict[str, Any]) -> float | None:
    direct = _first_price_number(
        source.get("current_price"),
        source.get("closePrice"),
        source.get("close"),
        source.get("price"),
        source.get("현재가"),
    )
    if direct:
        return direct
    kiwoom_quote = evidence.get("kiwoom_quote") if isinstance(evidence.get("kiwoom_quote"), dict) else {}
    best = kiwoom_quote.get("best") if isinstance(kiwoom_quote.get("best"), dict) else {}
    price = _first_price_number(best.get("current_price"), best.get("cur_prc"), best.get("price"))
    if price:
        return price
    flow_snapshot = evidence.get("flow_snapshot") if isinstance(evidence.get("flow_snapshot"), dict) else {}
    for stock in flow_snapshot.get("stocks") or []:
        if not isinstance(stock, dict):
            continue
        basic = stock.get("basic") if isinstance(stock.get("basic"), dict) else {}
        price = _first_price_number(basic.get("current_price"), basic.get("closePrice"), stock.get("current_price"), stock.get("price"))
        if price:
            return price
    return None



def _first_text(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _first_stock(evidence: dict[str, Any]) -> dict[str, Any]:
    flow_snapshot = evidence.get("flow_snapshot") if isinstance(evidence.get("flow_snapshot"), dict) else {}
    for stock in flow_snapshot.get("stocks") or []:
        if isinstance(stock, dict):
            return stock
    return {}


def _format_price(value: float | None) -> str:
    if value is None:
        return "주가 확인 필요"
    return f"{abs(value):,.0f}원"


def _format_pct(value: float | None) -> str:
    if value is None:
        return "등락률 확인 필요"
    return f"{value:+.2f}%"


def _price_candidate(
    price: Any,
    *,
    source: str,
    basis: str,
    change_pct: Any = None,
    time: Any = None,
    regular_close: Any = None,
    priority: int = 100,
) -> dict[str, Any] | None:
    normalized_price = _to_price_number(price)
    if normalized_price is None:
        return None
    normalized_regular_close = _to_price_number(regular_close)
    return {
        "price": normalized_price,
        "source": source,
        "basis": basis,
        "change_pct": _to_number(change_pct),
        "time": str(time or ""),
        "regular_close": normalized_regular_close,
        "priority": priority,
    }


def _kiwoom_venue_quote_candidate(kiwoom_quote: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(kiwoom_quote, dict) or not kiwoom_quote:
        return None
    best = kiwoom_quote.get("best") if isinstance(kiwoom_quote.get("best"), dict) else {}
    if not best:
        quotes = kiwoom_quote.get("quotes")
        if isinstance(quotes, list):
            best = next((item for item in quotes if isinstance(item, dict) and item.get("current_price") is not None), {})
    if not best:
        return None
    basis = "SOR"
    return _price_candidate(
        best.get("current_price") or best.get("cur_prc") or best.get("price"),
        source="Kiwoom SOR",
        basis=basis,
        change_pct=best.get("change_pct") or best.get("flu_rt"),
        time=best.get("collected_at") or kiwoom_quote.get("collected_at"),
        priority=0,
    )


def _stock_header_price_candidate(
    evidence: dict[str, Any],
    basic: dict[str, Any],
    stock: dict[str, Any],
) -> dict[str, Any] | None:
    kiwoom_quote = evidence.get("kiwoom_quote") if isinstance(evidence.get("kiwoom_quote"), dict) else {}
    symbol_flow = evidence.get("symbol_flow") if isinstance(evidence.get("symbol_flow"), dict) else {}
    raw_evidence = symbol_flow.get("raw_evidence") if isinstance(symbol_flow.get("raw_evidence"), dict) else {}
    data_dates = symbol_flow.get("data_dates") if isinstance(symbol_flow.get("data_dates"), dict) else {}
    ka10066_row = raw_evidence.get("ka10066_qty_row") if isinstance(raw_evidence.get("ka10066_qty_row"), dict) else {}
    ka90008_row = raw_evidence.get("ka90008_row") if isinstance(raw_evidence.get("ka90008_row"), dict) else {}

    candidates = [
        _kiwoom_venue_quote_candidate(kiwoom_quote),
        _price_candidate(
            ka10066_row.get("cur_prc"),
            source="Kiwoom ka10066",
            basis="현재 세션",
            change_pct=ka10066_row.get("flu_rt"),
            time=data_dates.get("ka10066") or symbol_flow.get("collected_at"),
            priority=10,
        ),
        _price_candidate(
            ka90008_row.get("cur_prc"),
            source="Kiwoom ka90008",
            basis="프로그램 기준가",
            change_pct=ka90008_row.get("flu_rt"),
            time=ka90008_row.get("tm") or symbol_flow.get("program_time"),
            priority=20,
        ),
        _price_candidate(
            basic.get("current_price") or basic.get("closePrice") or stock.get("current_price") or stock.get("price"),
            source="Kiwoom ka10001",
            basis="정규장",
            change_pct=basic.get("change_pct") or basic.get("pct_change") or stock.get("change_pct") or stock.get("pct_change"),
            time=evidence.get("collected_at"),
            priority=30,
        ),
    ]
    valid = [candidate for candidate in candidates if candidate]
    if not valid:
        return None
    return sorted(valid, key=lambda item: item["priority"])[0]


def _header_meta(candidate: dict[str, Any] | None) -> str:
    if not candidate:
        return ""
    parts = [candidate.get("source") or "", candidate.get("basis") or ""]
    time_text = candidate.get("time") or ""
    if time_text:
        parts.append(f"기준 {time_text}")
    regular_close = candidate.get("regular_close")
    price = candidate.get("price")
    if regular_close is not None and price is not None and abs(regular_close - price) >= 1:
        parts.append(f"정규종가 {_format_price(regular_close)}")
    return " · ".join(part for part in parts if part)


def build_stock_header(raw: dict[str, Any]) -> dict[str, Any]:
    _, result = _agent_result(raw)
    evidence = result.get("evidence") if isinstance(result.get("evidence"), dict) else {}
    stock = _first_stock(evidence)
    basic = stock.get("basic") if isinstance(stock.get("basic"), dict) else {}
    technical = evidence.get("technical") if isinstance(evidence.get("technical"), dict) else {}
    symbol_flow = evidence.get("symbol_flow") if isinstance(evidence.get("symbol_flow"), dict) else {}
    kiwoom_quote = evidence.get("kiwoom_quote") if isinstance(evidence.get("kiwoom_quote"), dict) else {}
    raw_evidence = symbol_flow.get("raw_evidence") if isinstance(symbol_flow.get("raw_evidence"), dict) else {}
    ka10066_row = raw_evidence.get("ka10066_qty_row") if isinstance(raw_evidence.get("ka10066_qty_row"), dict) else {}

    symbols = raw.get("symbols") or []
    symbol = _first_text(evidence.get("symbol"), stock.get("symbol"), stock.get("code"), symbols[0] if symbols else "")
    name = _first_text(
        evidence.get("name"),
        stock.get("name"),
        basic.get("name"),
        symbol_flow.get("name"),
        (kiwoom_quote.get("best") or {}).get("name") if isinstance(kiwoom_quote.get("best"), dict) else None,
        ka10066_row.get("stk_nm"),
        symbol,
    )
    price_candidate = _stock_header_price_candidate(evidence, basic, stock)
    price = price_candidate.get("price") if price_candidate else _first_price_number(evidence.get("current_price"), evidence.get("price"))
    change_pct = price_candidate.get("change_pct") if price_candidate else None
    if change_pct is None:
        change_pct = _first_number(
            evidence.get("change_pct"),
            evidence.get("pct_change"),
            basic.get("change_pct"),
            basic.get("pct_change"),
            stock.get("change_pct"),
            stock.get("pct_change"),
            technical.get("pct_change"),
            technical.get("change_pct"),
        )

    tone = "neutral"
    if change_pct is not None:
        tone = "good" if change_pct > 0 else "bad" if change_pct < 0 else "neutral"
    price_basis = price_candidate.get("basis") if price_candidate else ""
    change_label = f"{price_basis} 등락률" if price_basis == "SOR" else "등락률"

    return {
        "symbol": symbol,
        "name": name,
        "price": price,
        "price_display": _format_price(price),
        "change_pct": change_pct,
        "change_display": _format_pct(change_pct),
        "change_label": change_label,
        "tone": tone,
        "price_source": price_candidate.get("source") if price_candidate else "",
        "price_basis": price_basis,
        "price_time": price_candidate.get("time") if price_candidate else "",
        "regular_close": price_candidate.get("regular_close") if price_candidate else None,
        "regular_close_display": _format_price(price_candidate.get("regular_close")) if price_candidate and price_candidate.get("regular_close") is not None else "",
        "meta": _header_meta(price_candidate),
    }


def _format_time_label(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) == 6:
        return f"{digits[:2]}:{digits[2:4]}:{digits[4:6]}"
    if len(digits) == 4:
        return f"{digits[:2]}:{digits[2:4]}"
    return text

def _supply_item(
    label: str,
    qty: float | None,
    *,
    amount: float | None = None,
    amount_unit: str = "won",
    estimate_price: float | None = None,
    time: Any = None,
    zero_is_missing: bool = False,
) -> dict[str, Any]:
    raw_qty = qty
    notes: list[str] = []
    if zero_is_missing and qty == 0:
        qty = None
        notes.append("원자료 0 → 재확인 필요")
    amount_won = _amount_to_won(amount, unit=amount_unit)
    estimated = False
    if amount_won is None and qty not in (None, 0) and estimate_price:
        amount_won = qty * estimate_price
        estimated = True
    verdict, tone = _flow_verdict(qty)
    time_text = _format_time_label(time)
    display_label = f"{label}({time_text})" if time_text else label
    return {
        "label": display_label,
        "verdict": verdict,
        "tone": tone,
        "qty": qty,
        "raw_qty": raw_qty,
        "amount": amount_won,
        "amount_estimated": estimated,
        "time": str(time or ""),
        "notes": notes,
        "display": _format_supply_display(qty, amount_won, estimated=estimated),
    }


def build_supply_summary(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    symbol_flow = evidence.get("symbol_flow") if isinstance(evidence.get("symbol_flow"), dict) else {}
    flow_snapshot = evidence.get("flow_snapshot") if isinstance(evidence.get("flow_snapshot"), dict) else {}
    source = {**flow_snapshot, **symbol_flow}
    raw_evidence = source.get("raw_evidence") if isinstance(source.get("raw_evidence"), dict) else {}
    program_qty = _first_number(source.get("program_net_buy_qty"), source.get("program"), source.get("프로그램"))
    program_amt = _first_number(source.get("program_net_buy_amt"), source.get("program_net_buy_amount"))
    program_amount_unit = str(source.get("program_net_buy_amt_unit") or ("million_krw" if "ka90008_row" in raw_evidence else "won"))
    foreign_qty = _first_number(source.get("foreign_net_buy_qty"), source.get("foreignerPureBuyQuant"), source.get("foreign"), source.get("외국인"))
    foreign_amt = _first_number(source.get("foreign_net_buy_amt"), source.get("foreign_net_buy_amount"))
    foreign_amount_unit = str(source.get("foreign_net_buy_amt_unit") or ("million_krw" if "ka10066_amt_row" in raw_evidence else "won"))
    institution_qty = _first_number(source.get("institution_net_buy_qty"), source.get("organPureBuyQuant"), source.get("institution"), source.get("기관"))
    institution_amt = _first_number(source.get("institution_net_buy_amt"), source.get("institution_net_buy_amount"))
    institution_amount_unit = str(source.get("institution_net_buy_amt_unit") or ("million_krw" if "ka10066_amt_row" in raw_evidence else "won"))
    individual_qty = _first_number(source.get("individual_net_buy_qty"), source.get("individualPureBuyQuant"), source.get("individual"), source.get("ind_invsr"), source.get("개인"))
    individual_amt = _first_number(source.get("individual_net_buy_amt"), source.get("individual_net_buy_amount"), source.get("individualPureBuyAmount"))
    individual_amount_unit = str(source.get("individual_net_buy_amt_unit") or ("million_krw" if "ka10066_amt_row" in raw_evidence else "won"))
    price = _current_price(evidence, source)
    return [
        _supply_item("프로그램", program_qty, amount=program_amt, amount_unit=program_amount_unit, estimate_price=price, time=source.get("program_time")),
        _supply_item("외국인", foreign_qty, amount=foreign_amt, amount_unit=foreign_amount_unit, estimate_price=price, zero_is_missing=True),
        _supply_item("기관", institution_qty, amount=institution_amt, amount_unit=institution_amount_unit, estimate_price=price),
        _supply_item("개인", individual_qty, amount=individual_amt, amount_unit=individual_amount_unit, estimate_price=price),
    ]


def _explicit_symbols_from_body(body: dict[str, Any]) -> list[str]:
    explicit = body.get("symbols")
    if isinstance(explicit, list):
        return [str(item).strip() for item in explicit if str(item).strip()]
    symbol = str(body.get("symbol") or "").strip()
    return [symbol] if symbol else []


def _prepare_ui_request(body: dict[str, Any], runtime_context: dict[str, Any] | None = None) -> dict[str, Any]:
    runtime_context = runtime_context or {}
    query = str(body.get("query") or body.get("request") or "").strip()
    mode = str(body.get("mode") or "auto").strip()
    if mode not in {"auto", "krx_agent_analyze", "krx_agent_scan"}:
        raise ValueError("지원하지 않는 mode입니다.")
    if not query and not body.get("symbol") and not body.get("symbols"):
        raise ValueError("검색어, 종목명, 또는 6자리 종목코드를 입력해야 합니다.")

    route = resolve_search_route(
        query,
        provided_symbols=_explicit_symbols_from_body(body),
        mode=mode,
        runtime_context=runtime_context,
        use_live_lookup=_bool(body.get("use_live_symbol_search"), default=True),
        use_llm_router=body.get("use_llm_router"),
    )
    symbols = list(route.get("symbols") or [])
    selected_mode = route.get("mode") if mode == "auto" else mode
    if mode == "auto" and not selected_mode:
        raise ValueError("검색 결과에서 종목을 찾지 못했습니다. 종목명/6자리 코드를 더 정확히 입력하세요.")

    request_payload: dict[str, Any] = {
        "request": query or "국장 에이전트 분석",
        "risk_profile": body.get("risk_profile") or "normal",
        "max_news": int(body.get("max_news") or 8),
        "use_cache": _bool(body.get("use_cache"), default=False),
        "save": _bool(body.get("save"), default=False),
        "analysis_engine": body.get("analysis_engine") or "llm",
    }
    if body.get("horizon"):
        request_payload["horizon"] = body.get("horizon")
    if selected_mode:
        request_payload["mode"] = selected_mode
    request_payload["search_route"] = route
    if symbols:
        request_payload["symbols"] = symbols
    if body.get("evidence"):
        request_payload["evidence"] = body["evidence"]

    return {
        "query": query,
        "mode": mode,
        "selected_mode": selected_mode,
        "route": route,
        "symbols": symbols,
        "request_payload": request_payload,
    }


def _run_prepared_ui_analysis(prepared: dict[str, Any], runtime_context: dict[str, Any] | None = None) -> dict[str, Any]:
    runtime_context = runtime_context or {}
    request_payload = dict(prepared["request_payload"])
    selected_mode = prepared.get("selected_mode")
    symbols = list(prepared.get("symbols") or [])
    route = prepared.get("route") or {}
    raw = build_response(
        json.dumps(request_payload, ensure_ascii=False),
        runtime_context=runtime_context,
        explicit_mode=selected_mode,
    )
    projected = project_ui_response(raw)
    projected["search_route"] = route
    if symbols and not projected.get("symbols"):
        projected["symbols"] = symbols
    return projected


def build_ui_analysis(body: dict[str, Any], runtime_context: dict[str, Any] | None = None) -> dict[str, Any]:
    """웹 UI 검색어를 기존 agent 응답 형태로 변환한다."""

    prepared = _prepare_ui_request(body, runtime_context)
    return _run_prepared_ui_analysis(prepared, runtime_context)


def _agent_result(raw: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    llm_result = raw.get("llm_trading_agents_result") if isinstance(raw.get("llm_trading_agents_result"), dict) else {}
    if llm_result:
        return "llm", llm_result
    legacy = raw.get("kr_trading_agents_result") if isinstance(raw.get("kr_trading_agents_result"), dict) else {}
    return "legacy", legacy


def _claim_display(item: Any) -> str:
    if isinstance(item, dict):
        claim = str(item.get("claim") or "").strip()
        refs = [str(ref) for ref in item.get("source_refs") or [] if str(ref).strip()]
        return f"{claim} [{', '.join(refs[:3])}]" if refs else claim
    return str(item or "").strip()


_SOURCE_REF_RE = re.compile(r"\s*\[[^\]\n]*\.[^\]\n]*\]\s*")


def _clean_display_text(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("claim") or value.get("text") or ""
    return _SOURCE_REF_RE.sub(" ", str(value or "")).strip()


def _clean_display_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    return [text for item in values if (text := _clean_display_text(item))]


def _clean_rule_rows(rows: Any) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    result: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        result.append(
            {
                **row,
                "good_reasons": _clean_display_list(row.get("good_reasons")),
                "bad_or_missing_reasons": _clean_display_list(row.get("bad_or_missing_reasons")),
                "entry": _clean_display_text(row.get("entry")) or "-",
                "exit": _clean_display_text(row.get("exit")) or "-",
                "must_check_next": _clean_display_list(row.get("must_check_next")),
            }
        )
    return result


def _clean_visible_markdown(markdown: Any) -> str:
    return _SOURCE_REF_RE.sub(" ", str(markdown or "")).strip()


def project_ui_response(raw: dict[str, Any]) -> dict[str, Any]:
    engine, result = _agent_result(raw)
    decision = result.get("portfolio_decision") or {}
    risk = result.get("risk_review") or {}
    evidence = result.get("evidence") or {}
    supply_summary = build_supply_summary(evidence) if evidence else []

    if engine == "llm":
        evidence_lines = [_claim_display(item) for item in decision.get("core_evidence") or []]
        risk_lines = [_claim_display(item) for item in decision.get("core_risks") or []]
        next_steps = decision.get("next_checks") or raw.get("next_actions") or []
        risk_level = result.get("risk_level") or (decision.get("data_quality") or {}).get("risk_level")
    else:
        evidence_lines = decision.get("evidence") or []
        risk_lines = decision.get("risks") or []
        next_steps = decision.get("next_steps") or raw.get("next_actions") or []
        risk_level = risk.get("risk_level")

    return {
        "agent": raw.get("agent"),
        "mode": raw.get("mode"),
        "analysis_engine": engine,
        "llm_status": result.get("status") if engine == "llm" else None,
        "summary": raw.get("summary"),
        "symbols": raw.get("symbols") or [],
        "name": evidence.get("name"),
        "stock_header": build_stock_header(raw),
        "decision": {
            "final_rating": decision.get("final_rating"),
            "final_action": decision.get("final_action"),
            "summary": decision.get("summary") or decision.get("headline"),
            "evidence": evidence_lines,
            "risks": risk_lines,
            "next_steps": next_steps,
            "risk_level": risk_level,
        },
        "supply_summary": supply_summary,
        "short_term_rule_summary": _clean_rule_rows(raw.get("short_term_rule_summary") or []),
        "focus": raw.get("focus") or [],
        "markdown": _clean_visible_markdown(raw.get("markdown") or ""),
        "report_paths": raw.get("report_paths") or {},
        "scan": raw.get("kr_trading_agents_scan"),
        "search_route": raw.get("search_route"),
    }


def _route_symbol_name(route: dict[str, Any], symbol: str) -> str:
    for item in route.get("candidates") or []:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or item.get("symbol") or "").strip()
        if code == symbol:
            return str(item.get("name") or "").strip()
    return ""


def _preview_response(prepared: dict[str, Any], *, status: str, message: str, evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    symbols = list(prepared.get("symbols") or [])
    symbol = str((evidence or {}).get("symbol") or (symbols[0] if symbols else "")).strip()
    route = prepared.get("route") or {}
    preview_evidence = dict(evidence or {})
    if symbol:
        preview_evidence.setdefault("symbol", symbol)
        preview_evidence.setdefault("name", _route_symbol_name(route, symbol) or symbol)
    raw = {
        "agent": "kr-trading-agents-ext",
        "mode": prepared.get("selected_mode"),
        "summary": message,
        "symbols": [symbol] if symbol else symbols,
        "short_term_rule_summary": [],
        "search_route": route,
        "llm_trading_agents_result": {
            "status": status,
            "risk_level": "-",
            "evidence": preview_evidence,
            "portfolio_decision": {
                "final_rating": "분석 중",
                "final_action": "watch",
                "summary": message,
                "core_evidence": [],
                "core_risks": [],
                "next_checks": [],
            },
        },
    }
    projected = project_ui_response(raw)
    projected["is_partial"] = True
    projected["job_status"] = status
    projected["search_route"] = route
    return projected


def _prune_jobs(now: float | None = None) -> None:
    now = now or time.time()
    with _JOBS_LOCK:
        old_ids = [job_id for job_id, job in _JOBS.items() if now - float(job.get("updated_at") or now) > JOB_TTL_SECONDS]
        for job_id in old_ids:
            _JOBS.pop(job_id, None)


def _set_job(job_id: str, **updates: Any) -> None:
    with _JOBS_LOCK:
        job = _JOBS.setdefault(job_id, {})
        job.update(updates)
        job["updated_at"] = time.time()


def get_ui_analysis_job(job_id: str) -> dict[str, Any] | None:
    _prune_jobs()
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        return dict(job) if job else None


def _evidence_to_plain(evidence: Any) -> dict[str, Any]:
    try:
        from kr_trading_agents_ext.evidence_normalizer import evidence_to_plain

        plain = evidence_to_plain(evidence)
        return dict(plain) if isinstance(plain, dict) else {}
    except Exception:
        return {}


def _run_analysis_job(job_id: str, prepared: dict[str, Any], runtime_context: dict[str, Any]) -> None:
    try:
        request_payload = dict(prepared["request_payload"])
        symbols = list(prepared.get("symbols") or [])
        selected_mode = prepared.get("selected_mode")
        _set_job(job_id, status="collecting", message="원자료 수집 중", partial=_preview_response(prepared, status="collecting", message="원자료 수집 중"))

        if selected_mode == "krx_agent_analyze":
            try:
                from kr_trading_agents_ext.adapters import build_evidence_from_sources, build_live_evidence

                evidence = build_evidence_from_sources(request_payload, runtime_context, symbols=symbols)
                if evidence is None and symbols:
                    evidence = build_live_evidence(str(symbols[0]), max_news=int(request_payload.get("max_news") or 8))
                if evidence is not None:
                    evidence_plain = _evidence_to_plain(evidence)
                    if evidence_plain:
                        request_payload["evidence"] = evidence_plain
                        prepared = {**prepared, "request_payload": request_payload}
                        _set_job(
                            job_id,
                            status="analyzing",
                            message="원자료 표시 완료 · LLM 분석 중",
                            partial=_preview_response(prepared, status="analyzing", message="원자료 표시 완료 · LLM 분석 중", evidence=evidence_plain),
                        )
            except Exception as exc:
                _set_job(job_id, status="analyzing", message=f"원자료 일부 실패 · LLM 분석 중: {type(exc).__name__}")

        result = _run_prepared_ui_analysis(prepared, runtime_context)
        _set_job(job_id, status="done", message="", result=result, partial=result)
    except Exception as exc:  # pragma: no cover - 실제 API/환경 의존
        _set_job(job_id, status="error", message=f"{type(exc).__name__}: {exc}", error=f"{type(exc).__name__}: {exc}")


def start_ui_analysis_job(body: dict[str, Any], runtime_context: dict[str, Any] | None = None) -> dict[str, Any]:
    runtime_context = runtime_context or {}
    prepared = _prepare_ui_request(body, runtime_context)
    job_id = uuid4().hex
    now = time.time()
    initial = _preview_response(prepared, status="queued", message="분석 대기 중")
    with _JOBS_LOCK:
        _JOBS[job_id] = {
            "job_id": job_id,
            "status": "queued",
            "message": "분석 대기 중",
            "partial": initial,
            "created_at": now,
            "updated_at": now,
        }
    thread = threading.Thread(target=_run_analysis_job, args=(job_id, prepared, dict(runtime_context)), daemon=True)
    thread.start()
    _prune_jobs(now)
    return get_ui_analysis_job(job_id) or {"job_id": job_id, "status": "queued", "partial": initial}


HTML = r"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>KR Stock Agent UI</title>
  <style>
    :root {
      --bg: #0b1020;
      --panel: #111827;
      --panel2: #162033;
      --text: #e5e7eb;
      --muted: #9ca3af;
      --line: #263246;
      --accent: #60a5fa;
      --good: #22c55e;
      --mid: #f59e0b;
      --bad: #ef4444;
      --none: #94a3b8;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: radial-gradient(circle at top left, #172554 0, var(--bg) 34rem);
      color: var(--text);
      font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    header { padding: 28px 24px 12px; max-width: 1280px; margin: 0 auto; }
    h1 { margin: 0 0 8px; font-size: 28px; }
    .sub { color: var(--muted); margin: 0; line-height: 1.5; }
    main { max-width: 1280px; margin: 0 auto; padding: 16px 24px 36px; }
    .panel {
      background: linear-gradient(180deg, rgba(17,24,39,.96), rgba(17,24,39,.90));
      border: 1px solid var(--line);
      border-radius: 18px;
      padding: 18px;
      box-shadow: 0 20px 60px rgba(0,0,0,.22);
      margin-bottom: 16px;
    }
    .form {
      display: grid;
      grid-template-columns: minmax(320px, 1fr) 130px 120px;
      gap: 10px;
      align-items: end;
    }
    label { display: block; color: var(--muted); font-size: 13px; margin-bottom: 6px; }
    input, select, button {
      width: 100%;
      border-radius: 12px;
      border: 1px solid var(--line);
      background: #0f172a;
      color: var(--text);
      padding: 12px 13px;
      font-size: 15px;
      outline: none;
    }
    input:focus, select:focus { border-color: var(--accent); }
    button {
      cursor: pointer;
      background: linear-gradient(135deg, #2563eb, #38bdf8);
      border: none;
      font-weight: 700;
      color: white;
    }
    button:disabled { opacity: .55; cursor: wait; }
    .grid { display: grid; grid-template-columns: 1.2fr .8fr; gap: 16px; }
    .cards { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
    .card { background: var(--panel2); border: 1px solid var(--line); border-radius: 14px; padding: 14px; min-height: 82px; }
    .card .k { color: var(--muted); font-size: 12px; margin-bottom: 8px; }
    .card .v { font-size: 18px; font-weight: 800; word-break: keep-all; }
    .stock-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 16px;
      margin-bottom: 14px;
      background: rgba(15, 23, 42, .78);
      border: 1px solid var(--line);
      border-radius: 16px;
    }
    .stock-name { font-size: 24px; font-weight: 900; letter-spacing: -.02em; }
    .stock-code { color: var(--muted); font-size: 13px; margin-top: 3px; }
    .stock-price-wrap { text-align: right; }
    .stock-price { font-size: 23px; font-weight: 900; }
    .stock-change { font-size: 14px; font-weight: 800; margin-top: 4px; }
    .stock-meta { color: var(--muted); font-size: 12px; margin-top: 4px; max-width: 360px; }
    .stock-change.good { color: #86efac; }
    .stock-change.bad { color: #fca5a5; }
    .stock-change.neutral, .stock-change.missing { color: var(--muted); }
    .supply-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-top: 12px; }
    .supply-card { background: #0f172a; border: 1px solid var(--line); border-radius: 14px; padding: 14px; }
    .supply-card.good { border-color: rgba(34,197,94,.45); background: rgba(34,197,94,.08); }
    .supply-card.bad { border-color: rgba(239,68,68,.50); background: rgba(239,68,68,.09); }
    .supply-card.neutral { border-color: rgba(245,158,11,.38); background: rgba(245,158,11,.08); }
    .supply-card.missing { border-color: rgba(148,163,184,.30); background: rgba(148,163,184,.07); }
    .supply-head { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:8px; }
    .supply-label { color:#cbd5e1; font-weight:800; }
    .supply-verdict { border-radius:999px; padding:3px 8px; font-size:12px; font-weight:800; background:rgba(255,255,255,.08); }
    .supply-display { font-size:18px; font-weight:900; word-break:keep-all; }
    .brief-summary {
      margin-top: 16px;
      padding: 14px;
      border: 1px solid rgba(96,165,250,.25);
      border-radius: 14px;
      background: rgba(15,23,42,.72);
    }
    .brief-summary .section-title { margin-bottom: 8px; }
    .brief-summary p { color: #dbeafe; line-height: 1.62; margin: 0; }
    .section-title { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin: 0 0 12px; }
    .section-title h2 { margin: 0; font-size: 19px; }
    .hint { color: var(--muted); font-size: 13px; }
    .table-wrap { overflow-x: auto; border: 1px solid var(--line); border-radius: 14px; }
    table { width: 100%; border-collapse: collapse; min-width: 980px; }
    th, td { padding: 11px 12px; border-bottom: 1px solid var(--line); vertical-align: top; text-align: left; }
    th { background: #0f172a; color: #cbd5e1; font-size: 13px; position: sticky; top: 0; }
    td { color: #e2e8f0; font-size: 14px; line-height: 1.42; }
    tr:last-child td { border-bottom: none; }
    .badge { display: inline-flex; align-items: center; justify-content: center; border-radius: 999px; padding: 4px 9px; font-size: 12px; font-weight: 800; white-space: nowrap; }
    .좋음 { background: rgba(34,197,94,.15); color: #86efac; border: 1px solid rgba(34,197,94,.35); }
    .일부좋음, .중립 { background: rgba(245,158,11,.14); color: #fcd34d; border: 1px solid rgba(245,158,11,.35); }
    .주의, .나쁨 { background: rgba(239,68,68,.15); color: #fca5a5; border: 1px solid rgba(239,68,68,.35); }
    .자료부족 { background: rgba(148,163,184,.14); color: #cbd5e1; border: 1px solid rgba(148,163,184,.30); }
    ul { margin: 8px 0 0; padding-left: 18px; color: #d1d5db; }
    li { margin: 4px 0; }
    pre {
      white-space: pre-wrap;
      overflow: auto;
      background: #020617;
      border: 1px solid var(--line);
      border-radius: 14px;
      padding: 14px;
      color: #dbeafe;
      max-height: 520px;
    }
    .error { color: #fecaca; background: rgba(239,68,68,.12); border: 1px solid rgba(239,68,68,.35); padding: 12px; border-radius: 12px; }
    .loading { color: #bfdbfe; }
    .hidden { display: none; }
    @media (max-width: 920px) {
      .form, .grid, .cards, .supply-grid { grid-template-columns: 1fr; }
      main, header { padding-left: 14px; padding-right: 14px; }
    }
  </style>
</head>
<body>
  <header>
    <h1>KR Stock Agent</h1>
    <p class="sub">검색어를 넣으면 LLM이 종목/의도를 먼저 해석하고, 수집 원자료 기반 LLM 에이전트들이 근거·리스크·단기 매매기법을 정리합니다. 주문 실행 기능은 없습니다.</p>
  </header>
  <main>
    <section class="panel">
      <div class="form">
        <div>
          <label for="query">검색</label>
          <input id="query" value="" />
        </div>
        <input id="mode" type="hidden" value="auto" />
        <div>
          <label for="cache">캐시</label>
          <select id="cache">
            <option value="false">새로 분석</option>
            <option value="true">캐시 사용</option>
          </select>
        </div>
        <button id="run">검색/분석</button>
      </div>
    </section>

    <div id="status" class="panel hidden"></div>

    <section id="result">
      <div class="panel">
        <div id="stockHeader" class="stock-header hidden">
          <div>
            <div id="stockName" class="stock-name">-</div>
            <div id="stockCode" class="stock-code">-</div>
          </div>
          <div class="stock-price-wrap">
            <div id="stockPrice" class="stock-price">-</div>
            <div id="stockChange" class="stock-change">-</div>
            <div id="stockMeta" class="stock-meta">-</div>
          </div>
        </div>
        <div class="section-title">
          <h2>요약</h2>
          <span id="symbol" class="hint"></span>
        </div>
        <div class="cards">
          <div class="card"><div class="k">최종 등급</div><div id="rating" class="v">-</div></div>
          <div class="card"><div class="k">위험도</div><div id="risk" class="v">-</div></div>
        </div>
        <div class="section-title" style="margin-top:16px; margin-bottom:8px;">
          <h2>수급</h2>
          <span class="hint">프로그램 · 외국인 · 기관 · 개인</span>
        </div>
        <div id="supplyCards" class="supply-grid"></div>
        <div id="briefSummary" class="brief-summary hidden">
          <div class="section-title"><h2>정리</h2></div>
          <p id="summary"></p>
        </div>
      </div>

      <div class="grid">
        <section class="panel">
          <div class="section-title"><h2>핵심 근거</h2></div>
          <ul id="evidence"></ul>
        </section>
        <section class="panel">
          <div class="section-title"><h2>핵심 리스크</h2></div>
          <ul id="risks"></ul>
        </section>
      </div>

      <section class="panel">
        <div class="section-title">
          <h2>단기 매매기법별 기준근거</h2>
          <span class="hint">좋음/나쁨은 리포트용 판단이며 매수 지시가 아닙니다.</span>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>기법</th>
                <th>판정</th>
                <th>신뢰도</th>
                <th>좋은 기준근거</th>
                <th>나쁜/부족 근거</th>
                <th>진입 기준</th>
                <th>무효/청산</th>
              </tr>
            </thead>
            <tbody id="rules"></tbody>
          </table>
        </div>
      </section>

      <section class="panel">
        <div class="section-title"><h2>전체 리포트</h2><span class="hint">복사용 markdown</span></div>
        <pre id="markdown"></pre>
      </section>
    </section>
  </main>
  <script>
    const $ = (id) => document.getElementById(id);
    const runBtn = $("run");
    const statusBox = $("status");
    const resultBox = $("result");

    function setStatus(message, kind = "loading") {
      statusBox.className = "panel " + (kind === "hidden" ? "hidden" : "");
      statusBox.innerHTML = kind === "error"
        ? `<div class="error">${escapeHtml(message)}</div>`
        : `<div class="loading">${escapeHtml(message)}</div>`;
    }
    function escapeHtml(value) {
      return String(value ?? "").replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
    }
    function cleanDisplayText(value) {
      return String(value ?? "").replace(/\s*\[[^\]]+\]\s*$/g, "").trim();
    }
    function listHtml(items, options = {}) {
      if (!items || !items.length) return `<li>${escapeHtml(options.empty || "없음")}</li>`;
      return items.map(item => {
        const text = options.stripRefs ? cleanDisplayText(item) : String(item ?? "");
        return `<li>${escapeHtml(text || item)}</li>`;
      }).join("");
    }
    function textList(items, empty) {
      if (!items || !items.length) return escapeHtml(empty);
      return `<ul>${items.slice(0, 4).map(item => `<li>${escapeHtml(cleanDisplayText(item))}</li>`).join("")}</ul>`;
    }
    function badge(verdict) {
      const cls = String(verdict || "자료부족").replace(/\s+/g, "");
      return `<span class="badge ${escapeHtml(cls)}">${escapeHtml(verdict || "자료부족")}</span>`;
    }
    function renderSupply(items, pending = false) {
      const rows = items && items.length ? items : [
        {label: "프로그램", verdict: pending ? "분석 중" : "확인 부족", tone: "missing", display: pending ? "분석 중" : "확인 부족"},
        {label: "외국인", verdict: pending ? "분석 중" : "확인 부족", tone: "missing", display: pending ? "분석 중" : "확인 부족"},
        {label: "기관", verdict: pending ? "분석 중" : "확인 부족", tone: "missing", display: pending ? "분석 중" : "확인 부족"},
        {label: "개인", verdict: pending ? "분석 중" : "확인 부족", tone: "missing", display: pending ? "분석 중" : "확인 부족"}
      ];
      $("supplyCards").innerHTML = rows.map(row => `
        <div class="supply-card ${escapeHtml(row.tone || "missing")}">
          <div class="supply-head">
            <span class="supply-label">${escapeHtml(row.label)}</span>
            <span class="supply-verdict">${escapeHtml(row.verdict)}</span>
          </div>
          <div class="supply-display">${escapeHtml(row.display || "확인 필요")}</div>
        </div>`).join("");
    }
    function render(data) {
      const pending = Boolean(data.is_partial && data.job_status !== "done");
      const decision = data.decision || {};
      const stock = data.stock_header || {};
      const hasStockHeader = pending || Boolean(stock.name || stock.symbol || stock.price);
      $("stockHeader").classList.toggle("hidden", !hasStockHeader);
      $("stockName").textContent = stock.name || stock.symbol || (pending ? "분석 중" : "-");
      $("stockCode").textContent = stock.symbol ? `종목코드 ${stock.symbol}` : (pending ? "종목 확인 중" : "");
      $("stockPrice").textContent = stock.price_display && stock.price_display !== "주가 확인 필요" ? stock.price_display : (pending ? "분석 중" : "주가 확인 필요");
      $("stockChange").textContent = `${stock.change_label || "등락률"} ${stock.change_display && stock.change_display !== "등락률 확인 필요" ? stock.change_display : (pending ? "분석 중" : "확인 필요")}`;
      $("stockChange").className = `stock-change ${escapeHtml(stock.tone || "missing")}`;
      $("stockMeta").textContent = stock.meta || (pending ? "Kiwoom SOR 원자료 확인 중" : "");
      $("symbol").textContent = "";
      $("rating").textContent = decision.final_rating || (pending ? "분석 중" : "-");
      $("risk").textContent = decision.risk_level || (pending ? "분석 중" : "-");
      const brief = decision.summary || data.summary || (pending ? "분석 중" : "");
      $("summary").textContent = brief;
      $("briefSummary").classList.toggle("hidden", !brief);
      renderSupply(data.supply_summary || [], pending);
      $("evidence").innerHTML = listHtml(decision.evidence, {stripRefs: true, empty: pending ? "분석 중" : "없음"});
      $("risks").innerHTML = listHtml(decision.risks, {stripRefs: true, empty: pending ? "분석 중" : "없음"});
      const ruleRows = data.short_term_rule_summary || [];
      $("rules").innerHTML = ruleRows.length ? ruleRows.map(row => `
        <tr>
          <td><strong>${escapeHtml(row.name)}</strong></td>
          <td>${badge(row.verdict)}</td>
          <td>${escapeHtml(row.score)}</td>
          <td>${textList(row.good_reasons, "확인 부족")}</td>
          <td>${textList(row.bad_or_missing_reasons, "없음")}</td>
          <td>${escapeHtml(cleanDisplayText(row.entry || "-"))}</td>
          <td>${escapeHtml(cleanDisplayText(row.exit || "-"))}</td>
        </tr>`).join("") : `<tr><td colspan="7">${escapeHtml(pending ? "분석 중" : "결과 없음")}</td></tr>`;
      $("markdown").textContent = data.markdown || (pending ? "분석 중" : "");
      resultBox.classList.remove("hidden");
    }
    function renderPending() {
      render({
        is_partial: true,
        job_status: "pending",
        summary: "분석 중",
        stock_header: {},
        decision: {
          final_rating: "분석 중",
          risk_level: "분석 중",
          summary: "분석 중",
          evidence: [],
          risks: []
        },
        supply_summary: [],
        short_term_rule_summary: [],
        markdown: ""
      });
    }
    function renderIdle() {
      render({
        stock_header: {},
        decision: {final_rating: "-", risk_level: "-", summary: ""},
        supply_summary: [],
        short_term_rule_summary: [],
        markdown: ""
      });
    }
    const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
    async function pollJob(jobId) {
      let lastPartial = "";
      while (true) {
        await sleep(1000);
        const res = await fetch(`/api/analyze/job?job_id=${encodeURIComponent(jobId)}`);
        const job = await res.json();
        if (!res.ok || job.error) throw new Error(job.error || "분석 상태 확인 실패");
        if (job.partial) {
          const partialKey = JSON.stringify({
            status: job.status,
            stock: job.partial.stock_header,
            supply: job.partial.supply_summary,
            summary: job.partial.decision && job.partial.decision.summary
          });
          if (partialKey !== lastPartial) {
            render(job.partial);
            lastPartial = partialKey;
          }
        }
        if (job.status === "done") {
          setStatus("", "hidden");
          render(job.result || job.partial);
          return;
        }
        if (job.status === "error") {
          throw new Error(job.error || job.message || "분석 실패");
        }
        setStatus(job.message || "분석 중");
      }
    }
    async function analyze() {
      const query = $("query").value.trim();
      if (!query) {
        setStatus("검색어, 종목명 또는 6자리 코드를 입력하세요.", "error");
        return;
      }
      runBtn.disabled = true;
      renderPending();
      setStatus("분석 중");
      try {
        const res = await fetch("/api/analyze", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            query,
            mode: $("mode").value,
            use_cache: $("cache").value === "true",
            use_llm_router: true,
            analysis_engine: "llm",
            async: true
          })
        });
        const data = await res.json();
        if (!res.ok || data.error) throw new Error(data.error || "분석 실패");
        if (data.partial) render(data.partial);
        if (data.job_id) {
          await pollJob(data.job_id);
          return;
        }
        setStatus("", "hidden");
        render(data);
      } catch (err) {
        setStatus(err.message || String(err), "error");
      } finally {
        runBtn.disabled = false;
      }
    }
    renderIdle();
    runBtn.addEventListener("click", analyze);
    $("query").addEventListener("keydown", event => {
      if (event.key === "Enter") analyze();
    });
  </script>
</body>
</html>
"""


class TradingAgentUIHandler(BaseHTTPRequestHandler):
    server_version = "KRStockAgentUI/0.1"

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: Any) -> None:
        self._send(status, "application/json; charset=utf-8", _json_dumps(payload))

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        parsed = urlparse(self.path)
        path = parsed.path
        if path in {"/", "/index.html"}:
            self._send(HTTPStatus.OK, "text/html; charset=utf-8", HTML.encode("utf-8"))
            return
        if path == "/api/health":
            self._send_json(HTTPStatus.OK, {"ok": True, "service": "kr-stock-agent-ui"})
            return
        if path == "/api/analyze/job":
            params = parse_qs(parsed.query)
            job_id = str((params.get("job_id") or [""])[0]).strip()
            if not job_id:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "job_id가 필요합니다."})
                return
            job = get_ui_analysis_job(job_id)
            if not job:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "job을 찾지 못했습니다."})
                return
            self._send_json(HTTPStatus.OK, job)
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        parsed = urlparse(self.path)
        if parsed.path != "/api/analyze":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            if not isinstance(body, dict):
                raise ValueError("JSON object가 필요합니다.")
            if _bool(body.get("async"), default=False):
                self._send_json(HTTPStatus.OK, start_ui_analysis_job(body))
                return
            self._send_json(HTTPStatus.OK, build_ui_analysis(body))
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:  # pragma: no cover - 실제 API/환경 의존
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[ui] {self.address_string()} - {fmt % args}")


def run_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> None:
    httpd = ThreadingHTTPServer((host, port), TradingAgentUIHandler)
    print(f"KR Stock Agent UI: http://{host}:{port}")
    print("종료: Ctrl+C")
    httpd.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="KR Stock Agent local web UI")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    run_server(args.host, args.port)


if __name__ == "__main__":
    main()

