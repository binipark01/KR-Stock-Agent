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


def _normalize_chart_minute_scope(value: Any, default: str = "5") -> str:
    text = str(value or default).strip()
    return text if text in {"1", "3", "5", "10", "15", "30", "45", "60"} else default


def _normalize_chart_daily_scope(value: Any, default: str = "1") -> str:
    text = str(value or default).strip()
    return text if text in {"1", "3", "5", "10"} else default


def _normalize_chart_venue(value: Any, default: str = "SOR") -> str:
    text = str(value or default).strip().upper()
    return text if text in {"SOR", "NXT", "KRX"} else default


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
    return "중립", "neutral"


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


def _first_existing(*values: Any) -> Any:
    for value in values:
        if value not in (None, "", [], {}):
            return value
    return None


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
        _first_existing(best.get("current_price"), best.get("cur_prc"), best.get("price")),
        source="Kiwoom SOR",
        basis=basis,
        change_pct=_first_existing(best.get("change_pct"), best.get("flu_rt")),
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
            _first_existing(basic.get("current_price"), basic.get("closePrice"), stock.get("current_price"), stock.get("price")),
            source="Kiwoom ka10001",
            basis="정규장",
            change_pct=_first_existing(basic.get("change_pct"), basic.get("pct_change"), stock.get("change_pct"), stock.get("pct_change")),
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
    iso_match = re.search(r"T(\d{2}):(\d{2})(?::(\d{2}))?", text)
    if iso_match:
        hh, mm, ss = iso_match.group(1), iso_match.group(2), iso_match.group(3)
        return f"{hh}:{mm}:{ss}" if ss else f"{hh}:{mm}"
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
    freshness: dict[str, Any] | None = None,
    zero_is_missing: bool = False,
) -> dict[str, Any]:
    raw_qty = qty
    notes: list[str] = []
    if zero_is_missing and qty == 0:
        qty = None
        notes.append("원자료 0 → 재확인 필요")
    if freshness:
        note = str(freshness.get("note") or "").strip()
        if note:
            notes.append(note)
        if freshness.get("realtime") is False:
            notes.append("실시간 스트리밍 아님 · REST 재조회 기준")
    amount_won = _amount_to_won(amount, unit=amount_unit)
    estimated = False
    if amount_won is None and qty not in (None, 0) and estimate_price:
        amount_won = qty * estimate_price
        estimated = True
    verdict, tone = _flow_verdict(qty)
    freshness_time = ""
    if freshness:
        freshness_time = _format_time_label(freshness.get("time")) or _format_time_label(freshness.get("collected_at")) or _format_time_label(freshness.get("data_date"))
    time_text = _format_time_label(time) or freshness_time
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
        "freshness": freshness or {},
        "notes": list(dict.fromkeys(notes)),
        "display": _format_supply_display(qty, amount_won, estimated=estimated),
    }


def build_supply_summary(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    symbol_flow = evidence.get("symbol_flow") if isinstance(evidence.get("symbol_flow"), dict) else {}
    flow_snapshot = evidence.get("flow_snapshot") if isinstance(evidence.get("flow_snapshot"), dict) else {}
    source = {**flow_snapshot, **symbol_flow}
    raw_evidence = source.get("raw_evidence") if isinstance(source.get("raw_evidence"), dict) else {}
    freshness = source.get("flow_freshness") if isinstance(source.get("flow_freshness"), dict) else {}
    program_qty = _first_number(source.get("program_net_buy_qty"), source.get("program"), source.get("프로그램"))
    program_amt = _first_number(source.get("program_net_buy_amt"), source.get("program_net_buy_amount"))
    program_amount_unit = str(source.get("program_net_buy_amt_unit") or ("million_krw" if "ka90008_row" in raw_evidence else "won"))
    investor_amount_unit = "million_krw" if ("ka10059_amt_row" in raw_evidence or "ka10066_amt_row" in raw_evidence) else "won"
    foreign_qty = _first_number(source.get("foreign_net_buy_qty"), source.get("foreignerPureBuyQuant"), source.get("foreign"), source.get("외국인"))
    foreign_amt = _first_number(source.get("foreign_net_buy_amt"), source.get("foreign_net_buy_amount"))
    foreign_amount_unit = str(source.get("foreign_net_buy_amt_unit") or investor_amount_unit)
    institution_qty = _first_number(source.get("institution_net_buy_qty"), source.get("organPureBuyQuant"), source.get("institution"), source.get("기관"))
    institution_amt = _first_number(source.get("institution_net_buy_amt"), source.get("institution_net_buy_amount"))
    institution_amount_unit = str(source.get("institution_net_buy_amt_unit") or investor_amount_unit)
    individual_qty = _first_number(source.get("individual_net_buy_qty"), source.get("individualPureBuyQuant"), source.get("individual"), source.get("ind_invsr"), source.get("개인"))
    individual_amt = _first_number(source.get("individual_net_buy_amt"), source.get("individual_net_buy_amount"), source.get("individualPureBuyAmount"))
    individual_amount_unit = str(source.get("individual_net_buy_amt_unit") or investor_amount_unit)
    price = _current_price(evidence, source)
    foreign_freshness = freshness.get("foreign") if isinstance(freshness.get("foreign"), dict) else None
    foreign_zero_is_missing = not (isinstance(foreign_freshness, dict) and foreign_freshness.get("source") == "ka10059")
    return [
        _supply_item("프로그램", program_qty, amount=program_amt, amount_unit=program_amount_unit, estimate_price=price, time=source.get("program_time"), freshness=freshness.get("program") if isinstance(freshness.get("program"), dict) else None),
        _supply_item("외국인", foreign_qty, amount=foreign_amt, amount_unit=foreign_amount_unit, estimate_price=price, freshness=foreign_freshness, zero_is_missing=foreign_zero_is_missing),
        _supply_item("기관", institution_qty, amount=institution_amt, amount_unit=institution_amount_unit, estimate_price=price, freshness=freshness.get("institution") if isinstance(freshness.get("institution"), dict) else None),
        _supply_item("개인", individual_qty, amount=individual_amt, amount_unit=individual_amount_unit, estimate_price=price, freshness=freshness.get("individual") if isinstance(freshness.get("individual"), dict) else None),
    ]


def build_chart_payload(evidence: dict[str, Any]) -> dict[str, Any]:
    technical = evidence.get("technical") if isinstance(evidence.get("technical"), dict) else {}
    chart = technical.get("chart") if isinstance(technical.get("chart"), dict) else {}
    periods = chart.get("periods") if isinstance(chart.get("periods"), dict) else {}
    clean_periods: dict[str, Any] = {}
    for key, value in periods.items():
        if not isinstance(value, dict):
            continue
        candles = [dict(item) for item in value.get("candles") or [] if isinstance(item, dict)]
        if not candles:
            continue
        clean_periods[str(key)] = {
            "api_id": value.get("api_id"),
            "label": value.get("label") or str(key),
            "scope": value.get("scope"),
            "status": value.get("status"),
            "collected_at": value.get("collected_at"),
            "row_count": value.get("row_count"),
            "summary": value.get("summary") if isinstance(value.get("summary"), dict) else {},
            "candles": candles,
        }
    if not clean_periods:
        return {}
    return {
        "source": chart.get("source") or "kiwoom_chart",
        "symbol": chart.get("symbol") or evidence.get("symbol"),
        "query_symbol": chart.get("query_symbol"),
        "chart_venue": chart.get("chart_venue") or "SOR",
        "base_dt": chart.get("base_dt"),
        "minute_scope": chart.get("minute_scope"),
        "daily_scope": chart.get("daily_scope"),
        "default_period": chart.get("default_period") or ("daily" if "daily" in clean_periods else next(iter(clean_periods))),
        "periods": clean_periods,
        "collected_at": chart.get("collected_at") or evidence.get("collected_at"),
    }


def _clean_chart_symbol(value: Any) -> str:
    text = str(value or "").strip().upper()
    match = re.search(r"\d{6}", text)
    return match.group(0) if match else text


def _quote_tick_payload(quote_bundle: dict[str, Any]) -> dict[str, Any]:
    best = quote_bundle.get("best") if isinstance(quote_bundle.get("best"), dict) else {}
    raw = best.get("raw_basic") if isinstance(best.get("raw_basic"), dict) else {}
    price = _first_number(best.get("current_price"), raw.get("cur_prc"))
    if price is not None:
        price = abs(price)
    return {
        "source": quote_bundle.get("source") or "kiwoom_venue_quote",
        "source_type": best.get("source_type") or "ka10001",
        "symbol": best.get("symbol") or quote_bundle.get("symbol"),
        "item": best.get("item"),
        "venue": best.get("venue") or "SOR",
        "name": best.get("name") or raw.get("stk_nm"),
        "current_price": price,
        "change_value": _first_number(best.get("change_value"), raw.get("pred_pre")),
        "change_pct": _first_number(best.get("change_pct"), raw.get("flu_rt")),
        "base_price": _first_number(best.get("base_price"), raw.get("base_pric")),
        "open_price": _first_number(best.get("open_price"), raw.get("open_pric")),
        "high_price": _first_number(best.get("high_price"), raw.get("high_pric")),
        "low_price": _first_number(best.get("low_price"), raw.get("low_pric")),
        "accumulated_volume": _first_number(raw.get("trde_qty"), best.get("volume")),
        "collected_at": best.get("collected_at") or quote_bundle.get("collected_at"),
        "warnings": quote_bundle.get("warnings") or [],
    }


def build_chart_live_payload(symbol: Any, *, minute_scope: Any = "5", daily_scope: Any = "1", chart_venue: Any = "SOR", include_chart: bool = True, period: Any = "minute") -> dict[str, Any]:
    """LLM 분석 없이 차트/현재가만 빠르게 갱신하는 UI 전용 조회."""

    clean_symbol = _clean_chart_symbol(symbol)
    if not clean_symbol:
        raise ValueError("symbol이 필요합니다.")
    scope = _normalize_chart_minute_scope(minute_scope)
    day_scope = _normalize_chart_daily_scope(daily_scope)
    venue = _normalize_chart_venue(chart_venue)
    period_text = str(period or "minute").strip().lower()
    allowed_periods = {"minute", "daily", "weekly", "monthly", "yearly"}
    if period_text == "all":
        selected_periods = ("minute", "daily", "weekly", "monthly", "yearly")
    elif period_text in allowed_periods:
        selected_periods = (period_text,)
    else:
        selected_periods = ("minute",)
    try:
        from .kr.kiwoom.client import build_kiwoom_data_client
        from .kr.kiwoom.quotes import fetch_kiwoom_venue_quote_bundle
        from .kr.kiwoom.charts import fetch_kiwoom_chart_bundle
    except ImportError:  # direct script execution
        from kr.kiwoom.client import build_kiwoom_data_client
        from kr.kiwoom.quotes import fetch_kiwoom_venue_quote_bundle
        from kr.kiwoom.charts import fetch_kiwoom_chart_bundle

    client = build_kiwoom_data_client()
    chart_payload: dict[str, Any] = {}
    warnings: list[str] = []
    if include_chart:
        chart_bundle = fetch_kiwoom_chart_bundle(clean_symbol, client=client, periods=selected_periods, minute_scope=scope, daily_scope=day_scope, chart_venue=venue)
        chart_payload = build_chart_payload({"symbol": clean_symbol, "technical": {"chart": chart_bundle}, "collected_at": chart_bundle.get("collected_at")})
        warnings.extend(str(item) for item in chart_bundle.get("warnings") or [])

    quote_bundle = fetch_kiwoom_venue_quote_bundle(clean_symbol, client=client, venues=(venue,), include_orderbook=False)
    tick = _quote_tick_payload(quote_bundle)
    warnings.extend(str(item) for item in quote_bundle.get("warnings") or [])
    return {
        "ok": True,
        "symbol": clean_symbol,
        "minute_scope": scope,
        "daily_scope": day_scope,
        "chart_venue": venue,
        "period": period_text if period_text in allowed_periods or period_text == "all" else "minute",
        "chart": chart_payload,
        "tick": tick,
        "warnings": list(dict.fromkeys(warnings)),
    }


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
        "chart_minute_scope": _normalize_chart_minute_scope(body.get("chart_minute_scope") or body.get("minute_scope")),
        "chart_daily_scope": _normalize_chart_daily_scope(body.get("chart_daily_scope") or body.get("daily_scope")),
        "chart_venue": _normalize_chart_venue(body.get("chart_venue") or body.get("venue")),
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


def _strategy_group_label(name: Any, category: Any = None) -> str:
    category_text = str(category or "").strip()
    if category_text and category_text not in {"-", "None"}:
        category_map = {
            "momentum": "가격 돌파",
            "breakout": "가격 돌파",
            "flow": "수급",
            "theme": "테마",
            "pullback": "눌림",
            "swing": "눌림",
            "overnight": "종가/시간외",
            "after_hours": "종가/시간외",
            "intraday_high_risk": "급등/VI",
            "high_risk_momentum": "급등/VI",
            "reversal": "반등",
        }
        if category_text in category_map:
            return category_map[category_text]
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
                "group": _clean_display_text(row.get("group")) or _strategy_group_label(row.get("name"), row.get("category")),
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
    chart_payload = build_chart_payload(evidence) if evidence else {}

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
        "chart": chart_payload,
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
                    evidence = build_live_evidence(
                        str(symbols[0]),
                        max_news=int(request_payload.get("max_news") or 8),
                        chart_minute_scope=str(request_payload.get("chart_minute_scope") or "5"),
                        chart_venue=str(request_payload.get("chart_venue") or "SOR"),
                    )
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
        if selected_mode == "krx_agent_analyze" and symbols and str(request_payload.get("analysis_engine") or "").lower() == "llm":
            try:
                from kr_trading_agents_ext.adapters import build_live_evidence

                fresh_evidence = build_live_evidence(
                    str(symbols[0]),
                    max_news=0,
                    chart_minute_scope=str(request_payload.get("chart_minute_scope") or "5"),
                    chart_venue=str(request_payload.get("chart_venue") or "SOR"),
                )
                fresh_plain = _evidence_to_plain(fresh_evidence)
                if fresh_plain:
                    result["supply_summary"] = build_supply_summary(fresh_plain)
                    result["chart"] = build_chart_payload(fresh_plain) or result.get("chart") or {}
                    result["stock_header"] = build_stock_header(
                        {
                            "symbols": symbols,
                            "llm_trading_agents_result": {
                                "evidence": fresh_plain,
                                "portfolio_decision": {},
                            },
                        }
                    )
                    result["live_refresh"] = {
                        "collected_at": fresh_plain.get("collected_at"),
                        "source_trace": fresh_plain.get("source_trace") or [],
                        "note": "분석 완료 직전 Kiwoom 가격/수급을 재조회해 UI 카드만 최신값으로 갱신",
                    }
            except Exception as exc:
                result["live_refresh"] = {"error": f"{type(exc).__name__}: {exc}"}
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
    .chart-panel { padding: 0; overflow: hidden; background: #050b18; }
    .chart-top {
      display:flex; align-items:center; justify-content:space-between; gap:10px;
      padding: 14px 16px;
      border-bottom: 1px solid var(--line);
      background: linear-gradient(180deg, rgba(15,23,42,.96), rgba(5,11,24,.92));
    }
    .chart-title { display:flex; align-items:baseline; gap:10px; min-width:0; }
    .chart-title h2 { margin:0; font-size:18px; }
    .chart-sub { color:var(--muted); font-size:12px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .chart-period-picker {
      display:flex; align-items:center; gap:8px; color:#cbd5e1; font-size:12px; font-weight:900;
    }
    .chart-period-row { display:flex; align-items:center; justify-content:flex-end; gap:8px; flex-wrap:wrap; }
    .chart-period-picker select {
      width:auto; min-width:118px; padding:7px 10px; border-radius:999px; font-size:12px; font-weight:900;
      background:#0f172a; color:#cbd5e1; border:1px solid rgba(96,165,250,.45);
    }
    .chart-actions { display:flex; flex-direction:column; gap:8px; align-items:flex-end; }
    .chart-controls { display:flex; gap:8px; align-items:center; justify-content:flex-end; flex-wrap:wrap; }
    .chart-check {
      display:inline-flex; align-items:center; gap:4px; color:#cbd5e1; font-size:12px; font-weight:800;
      border:1px solid rgba(148,163,184,.22); background:rgba(15,23,42,.72); border-radius:999px; padding:5px 8px;
    }
    .chart-check input { width:auto; padding:0; accent-color:#60a5fa; }
    .chart-controls select {
      width:auto; min-width:92px; padding:6px 9px; border-radius:999px; font-size:12px; font-weight:800;
      background:#0f172a; color:#cbd5e1;
    }
    .chart-reset {
      width:auto; padding:7px 10px; border:1px solid rgba(148,163,184,.28); border-radius:999px;
      background:#111827; color:#e5e7eb; font-size:12px; font-weight:800;
    }
    .chart-wrap { position:relative; height:520px; background:#050b18; }
    #priceChart { display:block; width:100%; height:100%; cursor:crosshair; touch-action:none; }
    #priceChart.dragging { cursor:grabbing; }
    .chart-watermark {
      position:absolute; left:18px; top:18px; pointer-events:none; color:rgba(148,163,184,.16);
      font-size:42px; font-weight:900; letter-spacing:-.04em;
    }
    .chart-legend {
      position:absolute; left:16px; top:12px; display:flex; flex-wrap:wrap; gap:8px; align-items:center;
      color:#cbd5e1; font-size:12px; pointer-events:none;
    }
    .legend-pill { border:1px solid rgba(148,163,184,.22); background:rgba(15,23,42,.72); border-radius:999px; padding:4px 8px; }
    .legend-ma5 { color:#facc15; }
    .legend-ma20 { color:#60a5fa; }
    .legend-ma60 { color:#c084fc; }
    .chart-tooltip {
      position:absolute; left:14px; right:auto; top:48px; min-width:220px; max-width:280px;
      background:rgba(2,6,23,.92); border:1px solid rgba(148,163,184,.28); border-radius:12px;
      padding:10px; color:#e5e7eb; font-size:12px; line-height:1.45; pointer-events:none;
      box-shadow:0 18px 40px rgba(0,0,0,.28);
    }
    .chart-empty { position:absolute; inset:0; display:flex; align-items:center; justify-content:center; color:var(--muted); pointer-events:none; }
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
    .supply-note { margin-top:7px; color:var(--muted); font-size:11px; line-height:1.35; }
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

      <section id="chartPanel" class="panel chart-panel hidden">
        <div class="chart-top">
          <div class="chart-title">
            <h2>차트</h2>
            <span id="chartSub" class="chart-sub">Kiwoom chart</span>
          </div>
          <div class="chart-actions">
            <div class="chart-period-row">
              <label class="chart-period-picker" for="chartPeriodSelect">
                주기
                <select id="chartPeriodSelect"></select>
              </label>
              <label id="chartScopePicker" class="chart-period-picker" for="chartScopeSelect">
                간격
                <select id="chartScopeSelect"></select>
              </label>
            </div>
            <div class="chart-controls" aria-label="차트 설정">
              <label class="chart-check"><input id="chartRealtime" type="checkbox" checked /> 실시간</label>
              <label class="chart-check"><input id="chartCrosshair" type="checkbox" checked /> 값표시</label>
              <label class="chart-check"><input id="chartMA3" type="checkbox" /> MA3</label>
              <label class="chart-check"><input id="chartMA5" type="checkbox" checked /> MA5</label>
              <label class="chart-check"><input id="chartMA10" type="checkbox" /> MA10</label>
              <label class="chart-check"><input id="chartMA20" type="checkbox" checked /> MA20</label>
              <label class="chart-check"><input id="chartMA50" type="checkbox" /> MA50</label>
              <label class="chart-check"><input id="chartMA60" type="checkbox" checked /> MA60</label>
              <label class="chart-check"><input id="chartMA120" type="checkbox" /> MA120</label>
              <label class="chart-check"><input id="chartMA200" type="checkbox" /> MA200</label>
              <label class="chart-check"><input id="chartMA244" type="checkbox" /> MA244</label>
              <label class="chart-check"><input id="chartVolume" type="checkbox" checked /> 거래량</label>
              <select id="chartVisible" title="표시 캔들 수">
                <option value="120">120개</option>
                <option value="240">240개</option>
                <option value="300" selected>300개</option>
                <option value="600">600개</option>
                <option value="all">전체</option>
              </select>
              <button id="chartReset" class="chart-reset" type="button">초기화</button>
            </div>
          </div>
        </div>
        <div class="chart-wrap">
          <canvas id="priceChart"></canvas>
          <div class="chart-watermark">KR Stock</div>
          <div id="chartLegend" class="chart-legend"></div>
          <div id="chartTooltip" class="chart-tooltip hidden"></div>
          <div id="chartEmpty" class="chart-empty">차트 데이터 대기 중</div>
        </div>
      </section>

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
          <h2>매매 기법</h2>
          <span class="hint">좋음/나쁨은 리포트용 판단이며 매수 지시가 아닙니다.</span>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>유형</th>
                <th>기법</th>
                <th>판정</th>
                <th>신뢰도</th>
                <th>현재 맞는 근거</th>
                <th>부족/리스크</th>
                <th>확인할 진입 기준</th>
                <th>무효/청산 기준</th>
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
          ${(row.notes && row.notes.length) ? `<div class="supply-note">${escapeHtml(row.notes[0])}</div>` : ""}
        </div>`).join("");
    }

    const minuteScopes = ["1", "3", "5", "10", "15", "30", "45", "60"];
    const dailyScopes = ["1", "3", "5", "10"];
    const periodLabels = {minute: "분", daily: "일", weekly: "주", monthly: "월", yearly: "년"};
    const periodOrder = ["minute", "daily", "weekly", "monthly", "yearly"];
    const chartPeriodOptions = periodOrder.map(period => ({period, label: periodLabels[period]}));
    const chartScopeOptions = {
      minute: minuteScopes.map(scope => ({scope, label: `${scope}분`})),
      daily: dailyScopes.map(scope => ({scope, label: `${scope}일`}))
    };
    const maWindows = [3, 5, 10, 20, 50, 60, 120, 200, 244];
    const defaultMaWindows = new Set([5, 20, 60]);
    const maColors = {
      3: "#fb7185",
      5: "#facc15",
      10: "#34d399",
      20: "#60a5fa",
      50: "#f97316",
      60: "#c084fc",
      120: "#22d3ee",
      200: "#e879f9",
      244: "#a3e635"
    };
    let chartPayload = {};
    let activeChartPeriod = "";
    let chartDrawState = null;
    const chartViews = {};
    const chartSettings = {volume: true, crosshair: true, visibleCount: "300"};
    maWindows.forEach(windowSize => {
      chartSettings[`ma${windowSize}`] = defaultMaWindows.has(windowSize);
    });
    let chartDrag = null;
    let currentChartSymbol = "";
    let chartTickTimer = null;
    let chartSyncTimer = null;
    let chartTickInFlight = false;
    let chartSyncInFlight = false;
    let lastChartTick = null;
    let selectedMinuteScope = "5";
    let selectedDailyScope = "1";
    let selectedChartVenue = "SOR";

    function formatNumber(value) {
      const n = Number(value);
      if (!Number.isFinite(n)) return "-";
      return Math.round(n).toLocaleString("ko-KR");
    }
    function formatVolume(value) {
      const n = Number(value);
      if (!Number.isFinite(n)) return "-";
      if (Math.abs(n) >= 100000000) return `${(n / 100000000).toFixed(1)}억`;
      if (Math.abs(n) >= 10000) return `${(n / 10000).toFixed(1)}만`;
      return Math.round(n).toLocaleString("ko-KR");
    }
    function chartPeriods(chart) {
      const periods = (chart && chart.periods) || {};
      return periodOrder.filter(key => periods[key] && periods[key].candles && periods[key].candles.length);
    }
    function chartPeriodLabel(key, item, chart) {
      if (key === "minute") return `${chart.minute_scope || "5"}분`;
      if (key === "daily") return `${chart.daily_scope || "1"}일`;
      return periodLabels[key] || item.label || key;
    }
    function chartOptionValue(option) {
      return option.period;
    }
    function currentChartOptionValue() {
      return periodOrder.includes(activeChartPeriod) ? activeChartPeriod : "minute";
    }
    function currentScopeValue(period = activeChartPeriod) {
      if (period === "daily") return selectedDailyScope || "1";
      return selectedMinuteScope || "5";
    }
    function renderChartScopeSelect(period = activeChartPeriod) {
      const picker = $("chartScopePicker");
      const select = $("chartScopeSelect");
      const options = chartScopeOptions[period] || [];
      picker.classList.toggle("hidden", !options.length);
      if (!options.length) {
        select.innerHTML = "";
        return;
      }
      const current = currentScopeValue(period);
      select.innerHTML = options.map(option => {
        return `<option value="${escapeHtml(option.scope)}" ${option.scope === current ? "selected" : ""}>${escapeHtml(option.label)}</option>`;
      }).join("");
      select.value = options.some(option => option.scope === current) ? current : options[0].scope;
    }
    function renderChartTabs() {
      const select = $("chartPeriodSelect");
      const current = currentChartOptionValue();
      select.innerHTML = chartPeriodOptions.map(option => {
        const value = chartOptionValue(option);
        return `<option value="${escapeHtml(value)}" ${value === current ? "selected" : ""}>${escapeHtml(option.label)}</option>`;
      }).join("");
      select.value = current;
      renderChartScopeSelect(current);
    }
    function selectChartPeriod(value) {
      const nextPeriod = periodOrder.includes(String(value || "")) ? String(value || "") : "minute";
      activeChartPeriod = nextPeriod;
      if (nextPeriod === "minute") {
        if (currentChartSymbol && (!chartPayload.periods || !chartPayload.periods.minute)) fetchChartSync("minute");
        else renderChart(chartPayload, false);
        startChartRealtime(true);
      } else if (nextPeriod === "daily") {
        if (currentChartSymbol && (!chartPayload.periods || !chartPayload.periods.daily)) fetchChartSync("daily");
        else renderChart(chartPayload, false);
        startChartRealtime(true);
      } else {
        if (currentChartSymbol && (!chartPayload.periods || !chartPayload.periods[nextPeriod])) fetchChartSync(nextPeriod);
        else renderChart(chartPayload, false);
      }
      renderChartTabs();
    }
    function selectChartScope(value) {
      const scope = String(value || "");
      if (activeChartPeriod === "daily") {
        if (!dailyScopes.includes(scope) || selectedDailyScope === scope) {
          renderChartTabs();
          return;
        }
        selectedDailyScope = scope;
        delete chartViews.daily;
        if (chartPayload.periods) delete chartPayload.periods.daily;
        if (currentChartSymbol) fetchChartSync("daily");
        else renderChart(chartPayload, false);
        startChartRealtime(true);
        renderChartTabs();
        return;
      }
      if (!minuteScopes.includes(scope) || selectedMinuteScope === scope) {
        renderChartTabs();
        return;
      }
      selectedMinuteScope = scope;
      activeChartPeriod = "minute";
      delete chartViews.minute;
      if (chartPayload.periods) delete chartPayload.periods.minute;
      if (currentChartSymbol) fetchChartSync("minute");
      else renderChart(chartPayload, false);
      startChartRealtime(true);
      renderChartTabs();
    }

    function chartDataKey(candles) {
      if (!candles.length) return "empty";
      return `${candles.length}:${candles[0].time || ""}:${candles[candles.length - 1].time || ""}`;
    }
    function defaultVisibleCount(total) {
      if (chartSettings.visibleCount === "all") return total;
      const requested = Number(chartSettings.visibleCount) || 300;
      return Math.max(1, Math.min(total, requested));
    }
    function clampChartView(view, total) {
      const visible = Math.max(1, Math.min(total, view.end - view.start));
      let start = Math.max(0, Math.min(total - visible, view.start));
      return {start, end: start + visible};
    }
    function ensureChartView(period, candles) {
      const total = candles.length;
      const key = chartDataKey(candles);
      let view = chartViews[period];
      if (!view) {
        const visible = defaultVisibleCount(total);
        view = {start: Math.max(0, total - visible), end: total, dataKey: key, total, visiblePreset: chartSettings.visibleCount};
      } else if (view.dataKey !== key) {
        const previousTotal = Number(view.total) || total;
        const visible = Math.max(1, Math.min(total, view.end - view.start));
        const wasAtRightEdge = view.end >= previousTotal;
        if (view.visiblePreset === "custom") {
          view = {
            ...view,
            start: wasAtRightEdge ? Math.max(0, total - visible) : view.start,
            end: wasAtRightEdge ? total : view.start + visible,
            dataKey: key,
            total
          };
        } else {
          const presetVisible = defaultVisibleCount(total);
          view = {start: Math.max(0, total - presetVisible), end: total, dataKey: key, total, visiblePreset: chartSettings.visibleCount};
        }
      } else if (view.visiblePreset !== "custom" && view.visiblePreset !== chartSettings.visibleCount) {
        const visible = defaultVisibleCount(total);
        view = {start: Math.max(0, total - visible), end: total, dataKey: key, total, visiblePreset: chartSettings.visibleCount};
      } else {
        view = {...view, dataKey: key, total};
      }
      const clamped = clampChartView(view, total);
      chartViews[period] = {...view, ...clamped};
      return chartViews[period];
    }
    function resetChartView(period = activeChartPeriod) {
      if (period) delete chartViews[period];
      if (chartPayload && period) drawChart(period);
    }
    function readChartSettings() {
      maWindows.forEach(windowSize => {
        chartSettings[`ma${windowSize}`] = $(`chartMA${windowSize}`).checked;
      });
      chartSettings.volume = $("chartVolume").checked;
      chartSettings.crosshair = $("chartCrosshair").checked;
      chartSettings.visibleCount = $("chartVisible").value || "120";
    }
    function normalizeClientSymbol(value) {
      const match = String(value || "").match(/\d{6}/);
      return match ? match[0] : "";
    }
    function chartMinuteScopeValue() {
      return selectedMinuteScope || "5";
    }
    function setMinuteScopeControls(scope) {
      const value = String(scope || "5");
      if (minuteScopes.includes(value)) selectedMinuteScope = value;
    }
    function chartDailyScopeValue() {
      return selectedDailyScope || "1";
    }
    function setDailyScopeControls(scope) {
      const value = String(scope || "1");
      if (dailyScopes.includes(value)) selectedDailyScope = value;
    }
    function chartVenueValue() {
      return selectedChartVenue || "SOR";
    }
    function setChartVenue(value) {
      const venue = String(value || "SOR").toUpperCase();
      selectedChartVenue = ["SOR", "NXT", "KRX"].includes(venue) ? venue : "SOR";
    }
    function mergeChartPayload(nextChart) {
      if (!nextChart || !nextChart.periods) return chartPayload || {};
      const merged = {
        ...(chartPayload || {}),
        ...nextChart,
        periods: {...((chartPayload && chartPayload.periods) || {}), ...(nextChart.periods || {})}
      };
      if (chartPayload && chartPayload.default_period && merged.periods[chartPayload.default_period]) {
        merged.default_period = chartPayload.default_period;
      }
      chartPayload = merged;
      return merged;
    }
    function formatTickClock(value) {
      if (!value) return "";
      const dt = new Date(value);
      if (Number.isNaN(dt.getTime())) return String(value);
      return dt.toLocaleTimeString("ko-KR", {hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit"});
    }
    function ymdhmss(date, minuteScope) {
      const pad2 = n => String(n).padStart(2, "0");
      const y = date.getFullYear();
      const m = pad2(date.getMonth() + 1);
      const d = pad2(date.getDate());
      const h = pad2(date.getHours());
      const minute = Math.floor(date.getMinutes() / Math.max(1, Number(minuteScope) || 1)) * Math.max(1, Number(minuteScope) || 1);
      return `${y}${m}${d}${h}${pad2(minute)}00`;
    }
    function ymd(date) {
      const pad2 = n => String(n).padStart(2, "0");
      return `${date.getFullYear()}${pad2(date.getMonth() + 1)}${pad2(date.getDate())}`;
    }
    function candleLabel(time, period) {
      const text = String(time || "");
      if (period === "minute" && text.length >= 12) return `${text.slice(4,6)}/${text.slice(6,8)} ${text.slice(8,10)}:${text.slice(10,12)}`;
      if (text.length >= 8) return `${text.slice(2,4)}/${text.slice(4,6)}/${text.slice(6,8)}`;
      return text;
    }
    function parseMinuteBucket(time) {
      const text = String(time || "");
      if (text.length < 12) return null;
      const y = Number(text.slice(0, 4));
      const m = Number(text.slice(4, 6)) - 1;
      const d = Number(text.slice(6, 8));
      const h = Number(text.slice(8, 10));
      const minute = Number(text.slice(10, 12));
      if (![y, m, d, h, minute].every(Number.isFinite)) return null;
      return new Date(y, m, d, h, minute, 0, 0);
    }
    function nextMinuteBucket(time, minuteScope) {
      const dt = parseMinuteBucket(time);
      if (!dt) return "";
      dt.setMinutes(dt.getMinutes() + Math.max(1, Number(minuteScope) || 1));
      return ymdhmss(dt, minuteScope);
    }
    function minuteBucketGap(fromTime, toTime, minuteScope) {
      const from = parseMinuteBucket(fromTime);
      const to = parseMinuteBucket(toTime);
      if (!from || !to) return NaN;
      const unitMs = Math.max(1, Number(minuteScope) || 1) * 60 * 1000;
      return Math.round((to.getTime() - from.getTime()) / unitMs);
    }
    function trimLiveCandles(candles) {
      const requested = Number(chartSettings.visibleCount);
      const maxCandles = Math.max(900, Number.isFinite(requested) ? requested : 900);
      if (candles.length > maxCandles) candles.splice(0, candles.length - maxCandles);
    }
    function appendLiveMinuteCandle(candles, time, price, {flat = false} = {}) {
      const previous = candles[candles.length - 1] || {};
      const base = Number(previous.close) || price;
      const close = flat ? base : price;
      const candle = {
        time,
        label: candleLabel(time, "minute"),
        open: base,
        high: Math.max(base, close),
        low: Math.min(base, close),
        close,
        volume: 0,
        trading_value: null,
        live_interpolated: true
      };
      candles.push(candle);
      trimLiveCandles(candles);
      return candle;
    }
    function recomputeMovingAverages(candles) {
      maWindows.forEach(windowSize => {
        let sum = 0;
        candles.forEach((candle, idx) => {
          sum += Number(candle.close) || 0;
          if (idx >= windowSize) sum -= Number(candles[idx - windowSize].close) || 0;
          candle[`ma${windowSize}`] = idx + 1 >= windowSize ? Number((sum / windowSize).toFixed(2)) : null;
        });
      });
    }
    function applyTickToPeriod(period, tick) {
      const item = chartPayload.periods && chartPayload.periods[period];
      const candles = item && item.candles;
      const price = Number(tick.current_price);
      if (!candles || !candles.length || !Number.isFinite(price) || price <= 0) return false;
      if (period === "daily" && String(chartPayload.daily_scope || chartDailyScopeValue()) !== "1") return false;
      const dt = new Date(tick.collected_at || Date.now());
      if (Number.isNaN(dt.getTime())) return false;
      const minuteScope = chartMinuteScopeValue();
      const bucket = period === "minute" ? ymdhmss(dt, minuteScope) : (period === "daily" ? ymd(dt) : String(candles[candles.length - 1].time || ""));
      let candle = candles[candles.length - 1];
      const lastTime = String(candle.time || "");
      if (bucket < lastTime) return false;
      if (period === "minute" && bucket > lastTime) {
        const gap = minuteBucketGap(lastTime, bucket, minuteScope);
        if (!Number.isFinite(gap) || gap > 5) return false;
        let nextTime = nextMinuteBucket(lastTime, minuteScope);
        while (nextTime && nextTime < bucket) {
          appendLiveMinuteCandle(candles, nextTime, price, {flat: true});
          nextTime = nextMinuteBucket(nextTime, minuteScope);
        }
      }
      if (lastTime < bucket) {
        if (period === "minute") {
          candle = appendLiveMinuteCandle(candles, bucket, price);
        } else {
          candle = {
            time: bucket,
            label: candleLabel(bucket, period),
            open: candles[candles.length - 1].close || price,
            high: price,
            low: price,
            close: price,
            volume: period === "daily" ? (Number(tick.accumulated_volume) || 0) : 0,
            trading_value: null,
            live_interpolated: true
          };
          candles.push(candle);
          trimLiveCandles(candles);
        }
      } else {
        candle.close = price;
        if (period === "minute") {
          candle.high = Math.max(Number(candle.high) || price, price);
          candle.low = Math.min(Number(candle.low) || price, price);
        } else {
          candle.high = Math.max(Number(candle.high) || price, price, Number(tick.high_price) || price);
          candle.low = Math.min(Number(candle.low) || price, price, Number(tick.low_price) || price);
          if (period === "daily" && Number.isFinite(Number(tick.accumulated_volume))) {
            candle.volume = Number(tick.accumulated_volume);
          }
        }
        candle.live_interpolated = true;
      }
      recomputeMovingAverages(candles);
      item.summary = {
        ...(item.summary || {}),
        latest_time: candle.time,
        latest_label: candle.label,
        close: candle.close,
        open: candle.open,
        high: candle.high,
        low: candle.low,
        volume: candle.volume,
        ...Object.fromEntries(maWindows.map(windowSize => [`ma${windowSize}`, candle[`ma${windowSize}`]])),
        candle_count: candles.length
      };
      item.collected_at = tick.collected_at || item.collected_at;
      return true;
    }
    function applyLiveTick(tick, redraw = true) {
      if (!tick || !tick.current_price) return;
      lastChartTick = tick;
      if (normalizeClientSymbol(tick.symbol) === currentChartSymbol || !currentChartSymbol) {
        $("stockPrice").textContent = `${formatNumber(tick.current_price)}원`;
        const pct = Number(tick.change_pct);
        $("stockChange").textContent = `등락률 ${Number.isFinite(pct) ? `${pct > 0 ? "+" : ""}${pct.toFixed(2)}%` : "확인 필요"}`;
        $("stockChange").className = `stock-change ${Number.isFinite(pct) ? (pct > 0 ? "good" : pct < 0 ? "bad" : "neutral") : "missing"}`;
        $("stockMeta").textContent = `${tick.venue || "SOR"} · ${formatTickClock(tick.collected_at)}`;
      }
      if (chartPayload && chartPayload.periods) {
        const changed = ["minute", "daily"].some(period => applyTickToPeriod(period, tick));
        if (changed && redraw && activeChartPeriod) drawChart(activeChartPeriod);
      }
    }
    async function fetchChartSync(periodOverride = "") {
      if (!currentChartSymbol || chartSyncInFlight) return;
      chartSyncInFlight = true;
      try {
        const scope = chartMinuteScopeValue();
        const dayScope = chartDailyScopeValue();
        const venue = chartVenueValue();
        const period = periodOverride || activeChartPeriod || "minute";
        const res = await fetch(`/api/chart?symbol=${encodeURIComponent(currentChartSymbol)}&minute_scope=${encodeURIComponent(scope)}&daily_scope=${encodeURIComponent(dayScope)}&chart_venue=${encodeURIComponent(venue)}&period=${encodeURIComponent(period)}&ts=${Date.now()}`);
        const data = await res.json();
        if (!res.ok || data.error) throw new Error(data.error || "차트 조회 실패");
        if (data.chart && data.chart.periods) {
          setMinuteScopeControls(data.chart.minute_scope || scope);
          setDailyScopeControls(data.chart.daily_scope || dayScope);
          setChartVenue(data.chart.chart_venue || data.chart_venue || venue);
          const merged = mergeChartPayload(data.chart);
          if (!activeChartPeriod) activeChartPeriod = period;
          renderChart(merged, false);
        }
        if (data.tick) applyLiveTick(data.tick, true);
      } catch (err) {
        console.warn("chart sync failed", err);
      } finally {
        chartSyncInFlight = false;
      }
    }
    async function fetchChartTick() {
      if (!currentChartSymbol || chartTickInFlight) return;
      chartTickInFlight = true;
      try {
        const res = await fetch(`/api/chart/tick?symbol=${encodeURIComponent(currentChartSymbol)}&minute_scope=${encodeURIComponent(chartMinuteScopeValue())}&daily_scope=${encodeURIComponent(chartDailyScopeValue())}&chart_venue=${encodeURIComponent(chartVenueValue())}&ts=${Date.now()}`);
        const data = await res.json();
        if (!res.ok || data.error) throw new Error(data.error || "현재가 조회 실패");
        if (data.tick) applyLiveTick(data.tick, true);
        if (!chartPayload.periods || !chartPayload.periods[activeChartPeriod || "minute"]) fetchChartSync(activeChartPeriod || "minute");
      } catch (err) {
        console.warn("chart tick failed", err);
      } finally {
        chartTickInFlight = false;
      }
    }
    function stopChartRealtime() {
      if (chartTickTimer) clearInterval(chartTickTimer);
      if (chartSyncTimer) clearInterval(chartSyncTimer);
      chartTickTimer = null;
      chartSyncTimer = null;
    }
    function startChartRealtime(force = false) {
      if (!$("chartRealtime").checked || !currentChartSymbol) {
        stopChartRealtime();
        return;
      }
      if (!force && chartTickTimer && chartSyncTimer) return;
      stopChartRealtime();
      fetchChartTick();
      chartTickTimer = setInterval(fetchChartTick, 1000);
      chartSyncTimer = setInterval(fetchChartSync, 15000);
    }
    function updateChartRuntime(data) {
      const symbol = normalizeClientSymbol((data.chart && data.chart.symbol) || (data.stock_header && data.stock_header.symbol) || ((data.symbols || [])[0]));
      const scope = (data.chart && data.chart.minute_scope) || chartMinuteScopeValue();
      const dayScope = (data.chart && data.chart.daily_scope) || chartDailyScopeValue();
      const venue = (data.chart && data.chart.chart_venue) || chartVenueValue();
      setMinuteScopeControls(scope);
      setDailyScopeControls(dayScope);
      setChartVenue(venue);
      if (!symbol) return;
      const changed = symbol !== currentChartSymbol;
      currentChartSymbol = symbol;
      startChartRealtime(changed);
    }
    function renderChart(chart, pending = false) {
      chartPayload = chart || {};
      window.chartPayload = chartPayload;
      const keys = chartPeriods(chartPayload);
      const panel = $("chartPanel");
      const empty = $("chartEmpty");
      if (!keys.length) {
        panel.classList.toggle("hidden", !pending);
        empty.textContent = pending ? "차트 데이터 대기 중" : "차트 데이터 없음";
        renderChartTabs();
        $("chartLegend").innerHTML = "";
        $("chartTooltip").classList.add("hidden");
        clearChartCanvas();
        return;
      }
      panel.classList.remove("hidden");
      if (!activeChartPeriod || !keys.includes(activeChartPeriod)) {
        activeChartPeriod = keys.includes("minute") ? "minute" : (keys.includes(chartPayload.default_period) ? chartPayload.default_period : keys[0]);
      }
      renderChartTabs();
      drawChart(activeChartPeriod);
    }
    function clearChartCanvas() {
      const canvas = $("priceChart");
      if (!canvas) return;
      const ctx = canvas.getContext("2d");
      const rect = canvas.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      canvas.width = Math.max(1, Math.floor(rect.width * dpr));
      canvas.height = Math.max(1, Math.floor(rect.height * dpr));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, rect.width, rect.height);
    }
    function drawLine(ctx, points, color, mapX, mapY) {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      let started = false;
      points.forEach((value, idx) => {
        if (value === null || value === undefined || !Number.isFinite(Number(value))) return;
        const x = mapX(idx);
        const y = mapY(Number(value));
        if (!started) { ctx.moveTo(x, y); started = true; }
        else ctx.lineTo(x, y);
      });
      if (started) ctx.stroke();
    }
    function drawChart(period) {
      const item = chartPayload.periods && chartPayload.periods[period];
      const allCandles = item && item.candles ? item.candles : [];
      const canvas = $("priceChart");
      const empty = $("chartEmpty");
      if (!canvas || !allCandles.length) {
        if (empty) empty.textContent = "차트 데이터 없음";
        clearChartCanvas();
        return;
      }
      readChartSettings();
      const view = ensureChartView(period, allCandles);
      const candles = allCandles.slice(view.start, view.end);
      empty.textContent = "";
      const rect = canvas.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      canvas.width = Math.max(1, Math.floor(rect.width * dpr));
      canvas.height = Math.max(1, Math.floor(rect.height * dpr));
      const ctx = canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, rect.width, rect.height);
      const W = rect.width;
      const H = rect.height;
      const pad = {left: 58, right: 76, top: 44, bottom: 30};
      const volH = chartSettings.volume ? Math.max(92, H * 0.22) : 0;
      const priceBottom = chartSettings.volume ? H - pad.bottom - volH - 16 : H - pad.bottom;
      const priceTop = pad.top;
      const priceH = Math.max(120, priceBottom - priceTop);
      const plotW = Math.max(10, W - pad.left - pad.right);
      const prices = [];
      candles.forEach(c => {
        const priceKeys = ["open","high","low","close"];
        maWindows.forEach(windowSize => {
          if (chartSettings[`ma${windowSize}`]) priceKeys.push(`ma${windowSize}`);
        });
        priceKeys.forEach(k => {
          const v = Number(c[k]);
          if (Number.isFinite(v) && v > 0) prices.push(v);
        });
      });
      let minP = Math.min(...prices);
      let maxP = Math.max(...prices);
      const pPad = Math.max((maxP - minP) * 0.08, maxP * 0.005, 1);
      minP -= pPad; maxP += pPad;
      const maxVol = Math.max(...candles.map(c => Number(c.volume) || 0), 1);
      const step = plotW / Math.max(candles.length, 1);
      const bodyW = Math.max(2, Math.min(14, step * 0.62));
      const mapX = idx => pad.left + idx * step + step / 2;
      const mapY = price => priceTop + (maxP - price) / (maxP - minP) * priceH;
      const volTop = chartSettings.volume ? priceBottom + 18 : priceBottom;
      const volBottom = H - pad.bottom;

      ctx.fillStyle = "#050b18";
      ctx.fillRect(0, 0, W, H);
      ctx.strokeStyle = "rgba(148,163,184,.16)";
      ctx.lineWidth = 1;
      ctx.font = "11px ui-sans-serif, system-ui";
      ctx.fillStyle = "#94a3b8";
      for (let i = 0; i <= 5; i++) {
        const y = priceTop + priceH * i / 5;
        const price = maxP - (maxP - minP) * i / 5;
        ctx.beginPath(); ctx.moveTo(pad.left, y); ctx.lineTo(W - pad.right, y); ctx.stroke();
        ctx.fillText(formatNumber(price), W - pad.right + 8, y + 4);
      }
      for (let i = 0; i <= 4; i++) {
        const idx = Math.floor((candles.length - 1) * i / 4);
        const x = mapX(idx);
        ctx.beginPath(); ctx.moveTo(x, priceTop); ctx.lineTo(x, volBottom); ctx.stroke();
        ctx.fillText(String(candles[idx].label || ""), Math.max(6, x - 28), H - 10);
      }
      candles.forEach((c, idx) => {
        const x = mapX(idx);
        const o = Number(c.open), h = Number(c.high), l = Number(c.low), close = Number(c.close);
        const up = close >= o;
        const color = up ? "#ef4444" : "#3b82f6";
        ctx.strokeStyle = color;
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.moveTo(x, mapY(h));
        ctx.lineTo(x, mapY(l));
        ctx.stroke();
        const rawY1 = mapY(Math.max(o, close));
        const rawY2 = mapY(Math.min(o, close));
        const minBodyH = 3;
        let y1 = rawY1;
        let bh = rawY2 - rawY1;
        if (bh < minBodyH) {
          const center = (rawY1 + rawY2) / 2;
          y1 = center - minBodyH / 2;
          bh = minBodyH;
        }
        ctx.fillStyle = color;
        ctx.fillRect(x - bodyW / 2, y1, bodyW, bh);
        if (up) {
          ctx.strokeStyle = "#fecaca";
          ctx.strokeRect(x - bodyW / 2, y1, bodyW, bh);
        }
        if (chartSettings.volume) {
          const v = Number(c.volume) || 0;
          const vh = (v / maxVol) * (volBottom - volTop);
          ctx.fillStyle = up ? "rgba(239,68,68,.38)" : "rgba(59,130,246,.45)";
          ctx.fillRect(x - bodyW / 2, volBottom - vh, bodyW, vh);
        }
      });
      maWindows.forEach(windowSize => {
        if (chartSettings[`ma${windowSize}`]) drawLine(ctx, candles.map(c => c[`ma${windowSize}`]), maColors[windowSize] || "#cbd5e1", mapX, mapY);
      });
      if (chartSettings.volume) {
        ctx.strokeStyle = "rgba(148,163,184,.18)";
        ctx.beginPath(); ctx.moveTo(pad.left, priceBottom + 9); ctx.lineTo(W - pad.right, priceBottom + 9); ctx.stroke();
      }

      const summary = item.summary || {};
      const liveText = lastChartTick && lastChartTick.current_price ? ` · 실시간 ${formatNumber(lastChartTick.current_price)}원 ${formatTickClock(lastChartTick.collected_at)}` : "";
      $("chartSub").textContent = `${chartPayload.symbol || ""} · ${item.label || period} · ${view.start + 1}-${view.end}/${allCandles.length} · ${item.api_id || ""} · ${item.collected_at || chartPayload.collected_at || ""}${liveText}`;
      const legendParts = [
        `<span class="legend-pill">O ${formatNumber(summary.open)} H ${formatNumber(summary.high)} L ${formatNumber(summary.low)} C ${formatNumber(summary.close)}</span>`,
      ];
      maWindows.forEach(windowSize => {
        if (chartSettings[`ma${windowSize}`]) {
          legendParts.push(`<span class="legend-pill" style="color:${maColors[windowSize] || "#cbd5e1"}">MA${windowSize} ${formatNumber(summary[`ma${windowSize}`])}</span>`);
        }
      });
      $("chartLegend").innerHTML = `
        ${legendParts.join("")}`;
      chartDrawState = {candles, allCandles, view, mapX, mapY, minP, maxP, pad, W, H, priceTop, priceBottom, volTop, volBottom, step, plotW, period};
    }
    function updateChartCrosshair(event) {
      if (!chartSettings.crosshair) {
        $("chartTooltip").classList.add("hidden");
        return;
      }
      if (!chartDrawState) return;
      const canvas = $("priceChart");
      const rect = canvas.getBoundingClientRect();
      const x = event.clientX - rect.left;
      const y = event.clientY - rect.top;
      const {candles, pad, W, H, step, mapX, mapY, volTop, volBottom} = chartDrawState;
      if (x < pad.left || x > W - pad.right || y < pad.top || y > H - pad.bottom) {
        $("chartTooltip").classList.add("hidden");
        drawChart(activeChartPeriod);
        return;
      }
      const idx = Math.max(0, Math.min(candles.length - 1, Math.floor((x - pad.left) / step)));
      const c = candles[idx];
      drawChart(activeChartPeriod);
      const ctx = canvas.getContext("2d");
      const dpr = window.devicePixelRatio || 1;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const cx = mapX(idx);
      ctx.strokeStyle = "rgba(226,232,240,.35)";
      ctx.setLineDash([4,4]);
      ctx.beginPath(); ctx.moveTo(cx, pad.top); ctx.lineTo(cx, volBottom); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(pad.left, y); ctx.lineTo(W - pad.right, y); ctx.stroke();
      ctx.setLineDash([]);
      const tip = $("chartTooltip");
      tip.classList.remove("hidden");
      const up = Number(c.close) >= Number(c.open);
      tip.innerHTML = `
        <strong>${escapeHtml(c.label || c.time)}</strong>
        <div>시가 ${formatNumber(c.open)} · 고가 ${formatNumber(c.high)}</div>
        <div>저가 ${formatNumber(c.low)} · 종가 <span style="color:${up ? "#fca5a5" : "#93c5fd"}">${formatNumber(c.close)}</span></div>
        <div>거래량 ${formatVolume(c.volume)}</div>`;
    }
    function leaveChart() {
      $("chartTooltip").classList.add("hidden");
      if (chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
    }
    function zoomChartWheel(event) {
      if (!chartDrawState) return;
      event.preventDefault();
      const {allCandles, view, pad, W, plotW, period} = chartDrawState;
      const total = allCandles.length;
      if (total <= 1) return;
      const rect = $("priceChart").getBoundingClientRect();
      const x = event.clientX - rect.left;
      const focusRatio = Math.max(0, Math.min(1, (x - pad.left) / Math.max(1, plotW)));
      const visible = Math.max(1, view.end - view.start);
      const minVisible = Math.min(total, 20);
      const factor = event.deltaY < 0 ? 0.82 : 1.22;
      const newVisible = Math.max(minVisible, Math.min(total, Math.round(visible * factor)));
      const focusIndex = view.start + focusRatio * visible;
      let start = Math.round(focusIndex - focusRatio * newVisible);
      let end = start + newVisible;
      if (start < 0) { end -= start; start = 0; }
      if (end > total) { start -= end - total; end = total; }
      start = Math.max(0, start);
      chartViews[period] = {...view, start, end, visiblePreset: "custom"};
      drawChart(period);
    }
    function beginChartPan(event) {
      if (!chartDrawState || event.button !== 0) return;
      event.preventDefault();
      const {view, step, period} = chartDrawState;
      chartDrag = {startX: event.clientX, view: {...view}, step: Math.max(1, step), period};
      $("priceChart").classList.add("dragging");
    }
    function handleChartMouseMove(event) {
      if (!chartDrag) {
        updateChartCrosshair(event);
        return;
      }
      const state = chartDrawState;
      if (!state || chartDrag.period !== state.period) return;
      const total = state.allCandles.length;
      const visible = chartDrag.view.end - chartDrag.view.start;
      const shift = Math.round((event.clientX - chartDrag.startX) / chartDrag.step);
      let start = chartDrag.view.start - shift;
      let end = start + visible;
      if (start < 0) { end -= start; start = 0; }
      if (end > total) { start -= end - total; end = total; }
      start = Math.max(0, start);
      chartViews[state.period] = {...chartDrag.view, start, end, visiblePreset: "custom"};
      drawChart(state.period);
    }
    function endChartPan() {
      chartDrag = null;
      $("priceChart").classList.remove("dragging");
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
      renderChart(data.chart || {}, pending);
      updateChartRuntime(data);
      $("evidence").innerHTML = listHtml(decision.evidence, {stripRefs: true, empty: pending ? "분석 중" : "없음"});
      $("risks").innerHTML = listHtml(decision.risks, {stripRefs: true, empty: pending ? "분석 중" : "없음"});
      const ruleRows = data.short_term_rule_summary || [];
      $("rules").innerHTML = ruleRows.length ? ruleRows.map(row => `
        <tr>
          <td>${escapeHtml(row.group || "기타")}</td>
          <td><strong>${escapeHtml(row.name)}</strong></td>
          <td>${badge(row.verdict)}</td>
          <td>${escapeHtml(row.score)}</td>
          <td>${textList(row.good_reasons, "확인 부족")}</td>
          <td>${textList(row.bad_or_missing_reasons, "없음")}</td>
          <td>${escapeHtml(cleanDisplayText(row.entry || "-"))}</td>
          <td>${escapeHtml(cleanDisplayText(row.exit || "-"))}</td>
        </tr>`).join("") : `<tr><td colspan="8">${escapeHtml(pending ? "분석 중" : "결과 없음")}</td></tr>`;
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
            chart: job.partial.chart && job.partial.chart.collected_at,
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
      stopChartRealtime();
      currentChartSymbol = "";
      lastChartTick = null;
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
            chart_minute_scope: chartMinuteScopeValue(),
            chart_daily_scope: chartDailyScopeValue(),
            chart_venue: chartVenueValue(),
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
    $("priceChart").addEventListener("mousemove", handleChartMouseMove);
    $("priceChart").addEventListener("mouseleave", leaveChart);
    $("priceChart").addEventListener("wheel", zoomChartWheel, {passive: false});
    $("priceChart").addEventListener("mousedown", beginChartPan);
    window.addEventListener("mouseup", endChartPan);
    [...maWindows.map(windowSize => `chartMA${windowSize}`), "chartVolume", "chartCrosshair"].forEach(id => {
      $(id).addEventListener("change", () => {
        readChartSettings();
        $("chartTooltip").classList.add("hidden");
        if (chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
      });
    });
    $("chartPeriodSelect").addEventListener("change", event => selectChartPeriod(event.target.value));
    $("chartScopeSelect").addEventListener("change", event => selectChartScope(event.target.value));
    $("chartRealtime").addEventListener("change", () => {
      if ($("chartRealtime").checked) startChartRealtime(true);
      else stopChartRealtime();
    });
    $("chartVisible").addEventListener("change", () => {
      readChartSettings();
      resetChartView(activeChartPeriod);
    });
    $("chartReset").addEventListener("click", () => resetChartView(activeChartPeriod));
    window.addEventListener("resize", () => {
      if (chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
    });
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
        if path in {"/api/chart", "/api/chart/tick"}:
            params = parse_qs(parsed.query)
            symbol = str((params.get("symbol") or [""])[0]).strip()
            minute_scope = str((params.get("minute_scope") or params.get("chart_minute_scope") or ["5"])[0]).strip()
            daily_scope = str((params.get("daily_scope") or params.get("chart_daily_scope") or ["1"])[0]).strip()
            chart_venue = str((params.get("chart_venue") or params.get("venue") or ["SOR"])[0]).strip()
            period = str((params.get("period") or ["minute"])[0]).strip()
            try:
                payload = build_chart_live_payload(symbol, minute_scope=minute_scope, daily_scope=daily_scope, chart_venue=chart_venue, include_chart=(path == "/api/chart"), period=period)
                self._send_json(HTTPStatus.OK, payload)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - 실제 API/환경 의존
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})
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

