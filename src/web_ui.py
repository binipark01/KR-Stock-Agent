from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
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
KST = timezone(timedelta(hours=9))
KNOWN_KRX_CLOSED_DATES = {
    "20260101",
    "20260216",
    "20260217",
    "20260218",
    "20260302",
    "20260501",
    "20260505",
    "20260525",
    "20260603",
    "20260817",
    "20260924",
    "20260925",
    "20261005",
    "20261009",
    "20261225",
    "20261231",
}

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


_LLM_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{1,79}$")


def _normalize_llm_model(value: Any) -> str:
    text = str(value or "").strip()
    return text if _LLM_MODEL_RE.match(text) else ""


def _normalize_llm_reasoning_effort(value: Any, default: str = "low") -> str:
    text = str(value or default).strip().lower()
    return text if text in {"minimal", "low", "medium", "high"} else default


def _normalize_as_of_date(value: Any) -> str:
    text = str(value or "").strip()
    digits = re.sub(r"\D", "", text)
    if len(digits) != 8:
        raise ValueError("수급 기준일은 YYYYMMDD 또는 YYYY-MM-DD 형식이어야 합니다.")
    try:
        datetime.strptime(digits, "%Y%m%d")
    except ValueError as exc:
        raise ValueError("유효한 수급 기준일을 입력해야 합니다.") from exc
    return digits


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


def build_supply_history_payload(symbol: Any, as_of_date: Any) -> dict[str, Any]:
    """UI 수급 상세에서 특정 거래일의 개별종목 수급만 빠르게 조회한다."""

    clean_symbol = _clean_chart_symbol(symbol)
    if not re.fullmatch(r"\d{6}", clean_symbol or ""):
        raise ValueError("6자리 종목코드가 필요합니다.")
    requested_date = _normalize_as_of_date(as_of_date)
    try:
        from .kr.kiwoom.client import build_kiwoom_data_client
        from .kr.flow.symbol_flow import build_krx_symbol_flow_snapshot_v2
    except ImportError:  # direct script execution
        from kr.kiwoom.client import build_kiwoom_data_client
        from kr.flow.symbol_flow import build_krx_symbol_flow_snapshot_v2

    client = build_kiwoom_data_client()
    snapshot = build_krx_symbol_flow_snapshot_v2(client, clean_symbol, as_of_date=requested_date)
    evidence = {
        "symbol": clean_symbol,
        "symbol_flow": snapshot,
        "collected_at": snapshot.get("collected_at"),
    }
    return {
        "ok": True,
        "symbol": clean_symbol,
        "as_of_date": requested_date,
        "requested_date": snapshot.get("requested_date") or requested_date,
        "data_dates": snapshot.get("data_dates") or {},
        "supply_signal": snapshot.get("supply_signal"),
        "supply_summary": build_supply_summary(evidence),
        "warnings": list(snapshot.get("warnings") or []),
        "source": "kiwoom_symbol_flow_v2",
    }


def _recent_krx_business_dates(days: Any = 14) -> list[str]:
    try:
        span = max(1, min(31, int(days)))
    except (TypeError, ValueError):
        span = 14
    today = datetime.now(KST).date()
    target_count = sum(1 for offset in range(span) if (today - timedelta(days=offset)).weekday() < 5)
    dates: list[str] = []
    offset = 0
    max_offset = max(span + 14, 45)
    while len(dates) < target_count and offset < max_offset:
        day = today - timedelta(days=offset)
        ymd = day.strftime("%Y%m%d")
        if _is_krx_business_date(ymd):
            dates.append(ymd)
        offset += 1
    return dates


def _is_krx_business_date(value: str) -> bool:
    try:
        day = datetime.strptime(value, "%Y%m%d")
    except ValueError:
        return False
    if day.weekday() >= 5:
        return False
    return value not in KNOWN_KRX_CLOSED_DATES


def build_supply_recent_payload(symbol: Any, *, days: Any = 14) -> dict[str, Any]:
    """UI에서 최근 2주 영업일 수급을 한 번에 확인한다."""

    clean_symbol = _clean_chart_symbol(symbol)
    if not re.fullmatch(r"\d{6}", clean_symbol or ""):
        raise ValueError("6자리 종목코드가 필요합니다.")
    try:
        from .kr.kiwoom.client import build_kiwoom_data_client
        from .kr.flow.symbol_flow import build_krx_symbol_flow_snapshot_v2
    except ImportError:  # direct script execution
        from kr.kiwoom.client import build_kiwoom_data_client
        from kr.flow.symbol_flow import build_krx_symbol_flow_snapshot_v2

    client = build_kiwoom_data_client()
    items: list[dict[str, Any]] = []
    recent_dates = _recent_krx_business_dates(days)
    for as_of_date in recent_dates:
        try:
            snapshot = build_krx_symbol_flow_snapshot_v2(client, clean_symbol, as_of_date=as_of_date)
            evidence = {
                "symbol": clean_symbol,
                "symbol_flow": snapshot,
                "collected_at": snapshot.get("collected_at"),
            }
            items.append(
                {
                    "ok": True,
                    "symbol": clean_symbol,
                    "as_of_date": as_of_date,
                    "requested_date": snapshot.get("requested_date") or as_of_date,
                    "data_dates": snapshot.get("data_dates") or {},
                    "supply_signal": snapshot.get("supply_signal"),
                    "supply_summary": build_supply_summary(evidence),
                    "warnings": list(snapshot.get("warnings") or []),
                }
            )
        except Exception as exc:  # pragma: no cover - 실제 API/환경 의존
            items.append(
                {
                    "ok": False,
                    "symbol": clean_symbol,
                    "as_of_date": as_of_date,
                    "error": f"{type(exc).__name__}: {exc}",
                    "supply_summary": [],
                    "warnings": [],
                }
            )
    return {
        "ok": True,
        "symbol": clean_symbol,
        "days": days,
        "dates": recent_dates,
        "items": items,
        "source": "kiwoom_symbol_flow_v2_recent",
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

    llm_model = _normalize_llm_model(body.get("llm_model") or body.get("model"))
    llm_reasoning_effort = _normalize_llm_reasoning_effort(
        body.get("llm_reasoning_effort") or body.get("reasoning_effort")
    )
    route_runtime_context = dict(runtime_context)
    if llm_model:
        route_runtime_context.setdefault("llm_model", llm_model)
        route_runtime_context.setdefault("llm_router_model", llm_model)
    route_runtime_context.setdefault("llm_reasoning_effort", llm_reasoning_effort)
    route_runtime_context.setdefault("llm_router_reasoning_effort", llm_reasoning_effort)

    route = resolve_search_route(
        query,
        provided_symbols=_explicit_symbols_from_body(body),
        mode=mode,
        runtime_context=route_runtime_context,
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
    if llm_model:
        request_payload["llm_model"] = llm_model
    request_payload["llm_reasoning_effort"] = llm_reasoning_effort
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
            "value_dividend": "가치/배당",
            "long_term_quality": "장기 품질",
            "cyclical_recovery": "업황/사이클",
            "fundamental": "실적",
            "sector": "섹터",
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
    if "가치" in text or "배당" in text:
        return "가치/배당"
    if "장기" in text or "품질" in text:
        return "장기 품질"
    if "업황" in text or "사이클" in text:
        return "업황/사이클"
    if "실적" in text or "컨센서스" in text:
        return "실적"
    if "섹터" in text or "로테이션" in text:
        return "섹터"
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
    symbol_flow = evidence.get("symbol_flow") if isinstance(evidence.get("symbol_flow"), dict) else {}
    as_of_date = evidence.get("as_of_date") or symbol_flow.get("requested_date")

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

    related_context = evidence.get("related_stock_context") if isinstance(evidence, dict) else {}
    if not isinstance(related_context, dict):
        related_context = {}
    if engine == "llm":
        related_stocks = result.get("related_stocks") if isinstance(result.get("related_stocks"), list) else []
        related_stock_caveats = result.get("related_stock_caveats") if isinstance(result.get("related_stock_caveats"), list) else []
    else:
        related_stocks = result.get("related_stocks") or related_context.get("items") or []
        related_stock_caveats = result.get("related_stock_caveats") or related_context.get("notes") or []

    return {
        "agent": raw.get("agent"),
        "mode": raw.get("mode"),
        "analysis_engine": engine,
        "llm_status": result.get("status") if engine == "llm" else None,
        "summary": raw.get("summary"),
        "symbols": raw.get("symbols") or [],
        "name": evidence.get("name"),
        "as_of_date": as_of_date,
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
        "llm_model": result.get("llm_model") or raw.get("llm_model") or raw.get("model"),
        "llm_reasoning_effort": result.get("llm_reasoning_effort") or raw.get("llm_reasoning_effort") or raw.get("reasoning_effort"),
        "agent_sections": result.get("agent_sections") or [],
        "related_stocks": related_stocks,
        "related_stock_caveats": related_stock_caveats,
        "debate": result.get("debate")
        or {
            "bull": result.get("bull_case") or {},
            "bear": result.get("bear_case") or {},
            "research_manager": result.get("research_decision") or {},
        },
        "research_decision": result.get("research_decision") or {},
        "trader_scenario": result.get("trader_scenario") or result.get("trader_decision") or {},
        "risk_reviews": result.get("risk_reviews") or result.get("risk_reports") or ([risk] if risk else []),
        "data_quality": result.get("data_quality") or (decision.get("data_quality") or {}),
        "llm_trace": result.get("llm_trace") or [],
        "llm_failures": result.get("llm_failures") or [],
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
        if job.get("status") == "canceled" and updates.get("status") != "canceled":
            return
        job.update(updates)
        job["updated_at"] = time.time()


def get_ui_analysis_job(job_id: str) -> dict[str, Any] | None:
    _prune_jobs()
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        return dict(job) if job else None


def cancel_ui_analysis_job(job_id: str) -> dict[str, Any] | None:
    """Mark an async UI analysis job as canceled without deleting its latest partial result."""

    clean_job_id = str(job_id or "").strip()
    if not clean_job_id:
        return None
    _prune_jobs()
    now = time.time()
    with _JOBS_LOCK:
        job = _JOBS.get(clean_job_id)
        if not job:
            return None
        if job.get("status") in {"done", "error", "canceled"}:
            return dict(job)
        partial = job.get("partial")
        if isinstance(partial, dict):
            partial = dict(partial)
            partial["is_partial"] = True
            partial["job_status"] = "canceled"
        job.update(
            {
                "status": "canceled",
                "message": "분석 취소됨",
                "cancel_requested": True,
                "canceled_at": now,
                "updated_at": now,
            }
        )
        if isinstance(partial, dict):
            job["partial"] = partial
        return dict(job)


def _job_cancel_requested(job_id: str) -> bool:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id) or {}
        return bool(job.get("cancel_requested") or job.get("status") == "canceled")


def _evidence_to_plain(evidence: Any) -> dict[str, Any]:
    try:
        from kr_trading_agents_ext.evidence_normalizer import evidence_to_plain

        plain = evidence_to_plain(evidence)
        return dict(plain) if isinstance(plain, dict) else {}
    except Exception:
        return {}


def _run_analysis_job(job_id: str, prepared: dict[str, Any], runtime_context: dict[str, Any]) -> None:
    try:
        if _job_cancel_requested(job_id):
            return
        request_payload = dict(prepared["request_payload"])
        symbols = list(prepared.get("symbols") or [])
        selected_mode = prepared.get("selected_mode")
        _set_job(job_id, status="collecting", message="원자료 수집 중", partial=_preview_response(prepared, status="collecting", message="원자료 수집 중"))
        if _job_cancel_requested(job_id):
            return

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
        if _job_cancel_requested(job_id):
            return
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
        if _job_cancel_requested(job_id):
            return
        _set_job(job_id, status="done", message="", result=result, partial=result)
    except Exception as exc:  # pragma: no cover - 실제 API/환경 의존
        if _job_cancel_requested(job_id):
            return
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
            "cancel_requested": False,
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
      --page-gutter: clamp(12px, 1.6vw, 28px);
      --dashboard-side-width: clamp(340px, 28vw, 540px);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: radial-gradient(circle at top left, #172554 0, var(--bg) 34rem);
      color: var(--text);
      font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      overflow-x: hidden;
    }
    header { padding: 24px var(--page-gutter) 10px; width: 100%; max-width: none; margin: 0 auto; }
    h1 { margin: 0 0 8px; font-size: 28px; }
    .sub { color: var(--muted); margin: 0; line-height: 1.5; }
    main { width: 100%; max-width: none; margin: 0 auto; padding: 14px var(--page-gutter) 36px; }
    .panel {
      background: linear-gradient(180deg, rgba(17,24,39,.96), rgba(17,24,39,.90));
      border: 1px solid var(--line);
      border-radius: 18px;
      padding: 18px;
      box-shadow: 0 20px 60px rgba(0,0,0,.22);
      margin-bottom: 16px;
    }
    .resizable-box {
      position: relative;
      min-width: 0;
      max-width: 100%;
      min-height: 86px;
      overflow: visible;
    }
    .resizable-box.box-size-fixed:not(.chart-panel):not(.report-disclosure) {
      overflow: auto;
      scrollbar-width: thin;
    }
    .resizable-box::after {
      content: "";
      position: absolute;
      inset: 0;
      border-radius: inherit;
      pointer-events: none;
      opacity: 0;
      box-shadow: inset 0 0 0 1px rgba(96,165,250,.62);
      transition: opacity .12s ease;
      z-index: 3;
    }
    .resizable-box.edge-hover::after,
    .resizable-box:hover::after {
      opacity: 1;
    }
    .movable-zone {
      position: relative;
    }
    .movable-zone.move-zone-active {
      outline: 1px solid rgba(96,165,250,.28);
      outline-offset: 4px;
      border-radius: 16px;
    }
    .box-resize-edge {
      position: absolute;
      z-index: 7;
      background: transparent;
      touch-action: none;
    }
    .box-resize-edge.n { top: 0; left: 18px; right: 18px; height: 18px; cursor: ns-resize; }
    .box-resize-edge.s { bottom: 0; left: 18px; right: 18px; height: 18px; cursor: ns-resize; }
    .box-resize-edge.e { top: 18px; right: 0; bottom: 18px; width: 18px; cursor: ew-resize; }
    .box-resize-edge.w { top: 18px; left: 0; bottom: 18px; width: 18px; cursor: ew-resize; }
    .box-resize-edge.ne { top: 0; right: 0; width: 22px; height: 22px; cursor: nesw-resize; }
    .box-resize-edge.nw { top: 0; left: 0; width: 22px; height: 22px; cursor: nwse-resize; }
    .box-resize-edge.se { right: 0; bottom: 0; width: 22px; height: 22px; cursor: nwse-resize; }
    .box-resize-edge.sw { left: 0; bottom: 0; width: 22px; height: 22px; cursor: nesw-resize; }
    [data-move-id] {
      position: relative;
      cursor: grab;
    }
    [data-move-id] :is(input, select, textarea, button, a, label, summary, canvas, table, pre, code, [contenteditable="true"], .detail-toggle, .supply-history, .box-resize-edge) {
      cursor: auto;
    }
    [data-move-id].moving-box {
      opacity: .38;
      outline: 1px dashed rgba(52,211,153,.78);
      outline-offset: 3px;
    }
    [data-move-id].drop-before::before,
    [data-move-id].drop-after::after {
      content: "";
      position: absolute;
      z-index: 8;
      left: 10px;
      right: 10px;
      height: 3px;
      border-radius: 999px;
      background: linear-gradient(90deg, rgba(96,165,250,.15), rgba(56,189,248,.95), rgba(96,165,250,.15));
      box-shadow: 0 0 0 1px rgba(96,165,250,.28), 0 0 18px rgba(56,189,248,.32);
      pointer-events: none;
    }
    [data-move-id].drop-before::before { top: -8px; }
    [data-move-id].drop-after::after { bottom: -8px; }
    .moving-box-ghost {
      position: fixed !important;
      z-index: 9999;
      margin: 0 !important;
      pointer-events: none !important;
      opacity: .92;
      cursor: grabbing;
      box-shadow: 0 26px 72px rgba(0,0,0,.48);
      transform: translate3d(0, 0, 0);
      will-change: left, top;
    }
    .moving-box-ghost .box-resize-edge { display: none !important; }
    body.moving-layout {
      cursor: grabbing;
      user-select: none;
    }
    body.moving-layout * {
      cursor: grabbing !important;
    }
    .resizable-card { min-height: 76px; }
    .resizable-card.box-size-fixed { min-height: 72px; }
    body.resizing-box {
      cursor: var(--box-resize-cursor, nwse-resize);
      user-select: none;
    }
    body.resizing-box * {
      cursor: var(--box-resize-cursor, nwse-resize) !important;
    }
    .form {
      display: grid;
      grid-template-columns: minmax(300px, 520px) 220px 120px 108px 112px;
      gap: 10px;
      align-items: end;
      justify-content: start;
      max-width: 1180px;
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
    .dashboard-layout {
      display: grid;
      grid-template-columns: minmax(0, 1fr) 10px var(--dashboard-side-width);
      gap: 10px;
      align-items: start;
      overflow: clip;
    }
    .dashboard-main, .dashboard-side { min-width: 0; }
    .layout-resize-handle {
      position: sticky;
      top: 12px;
      align-self: start;
      width: 10px;
      height: calc(100vh - 24px);
      min-height: 240px;
      padding: 0;
      border: 1px solid rgba(96,165,250,.22);
      border-radius: 999px;
      background: rgba(15,23,42,.58);
      box-shadow: none;
      cursor: col-resize;
    }
    .layout-resize-handle::before {
      content: "";
      display: block;
      width: 2px;
      height: 52px;
      margin: calc(50vh - 52px) auto 0;
      border-radius: 999px;
      background: rgba(191,219,254,.55);
    }
    .layout-resize-handle:hover,
    .layout-resize-handle:focus-visible {
      border-color: rgba(96,165,250,.75);
      background: rgba(37,99,235,.18);
    }
    body.resizing-layout {
      cursor: col-resize;
      user-select: none;
    }
    body.resizing-layout * {
      cursor: col-resize !important;
    }
    .dashboard-side {
      position: sticky;
      top: 12px;
      max-height: calc(100vh - 24px);
      overflow: auto;
      padding-right: 4px;
      scrollbar-width: thin;
    }
    .dashboard-side .panel { margin-bottom: 12px; }
    .summary-panel .cards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .dashboard-side .supply-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .dashboard-side .quick-read-grid,
    .dashboard-side .decision-grid { grid-template-columns: 1fr; }
    .grid { display: grid; grid-template-columns: 1.2fr .8fr; gap: 16px; }
    .quick-read-grid { display:grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap:12px; }
    .quick-read-grid .panel { margin-bottom: 12px; }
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
    .chart-panel { padding: 0; overflow: hidden; background: #000; display:flex; flex-direction:column; }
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
      display:flex; align-items:center; gap:8px; min-height:var(--chart-toolbar-height, 32px); margin:0;
      color:#cbd5e1; font-size:12px; font-weight:900;
    }
    .chart-period-row, .chart-check-row {
      display:flex; align-items:center; justify-content:flex-start; gap:8px; flex-wrap:nowrap; flex:0 0 auto;
      height:var(--chart-toolbar-height, 32px);
    }
    .chart-period-picker select {
      width:auto; min-width:118px; height:var(--chart-toolbar-height, 32px); box-sizing:border-box;
      padding:0 10px; border-radius:999px; font-size:12px; font-weight:900;
      background:#0f172a; color:#cbd5e1; border:1px solid rgba(96,165,250,.45);
    }
    .chart-actions {
      display:flex; flex-direction:row; gap:8px; align-items:center; justify-content:flex-start;
      min-width:0; overflow-x:auto; overflow-y:visible; scrollbar-width:thin; --chart-toolbar-height:32px;
    }
    .chart-controls {
      display:flex; gap:8px; align-items:center; justify-content:flex-start; flex-wrap:nowrap; flex:0 0 auto;
      height:var(--chart-toolbar-height, 32px);
    }
    .chart-check {
      display:inline-flex; align-items:center; gap:4px; color:#cbd5e1; font-size:12px; font-weight:800;
      height:var(--chart-toolbar-height, 32px); box-sizing:border-box;
      border:1px solid rgba(148,163,184,.22); background:rgba(15,23,42,.72); border-radius:999px; padding:0 8px;
      white-space:nowrap; margin:0;
    }
    .chart-check input { width:auto; padding:0; accent-color:#60a5fa; }
    .chart-controls select {
      width:auto; min-width:92px; padding:6px 9px; border-radius:999px; font-size:12px; font-weight:800;
      background:#0f172a; color:#cbd5e1;
    }
    .chart-ma-menu { position:relative; display:flex; align-items:center; height:var(--chart-toolbar-height, 32px); flex:0 0 auto; }
    .chart-ma-button {
      width:auto; min-width:118px; height:var(--chart-toolbar-height, 32px); box-sizing:border-box;
      padding:0 11px; border:1px solid rgba(96,165,250,.45); border-radius:999px;
      background:#0f172a; color:#cbd5e1; font-size:12px; font-weight:900;
      display:inline-flex; align-items:center; justify-content:space-between; gap:10px;
    }
    .chart-ma-button::after { content:"▾"; color:#93c5fd; font-size:10px; }
    .chart-ma-options {
      position:fixed; left:0; top:0; z-index:30;
      width:138px; max-height:min(360px, calc(100vh - 120px)); overflow:auto; padding:6px 0;
      border:1px solid rgba(96,165,250,.55); background:#0f172a; box-shadow:0 20px 48px rgba(0,0,0,.38);
    }
    .chart-ma-options.hidden { display:none; }
    .chart-ma-options .chart-check {
      display:flex; width:100%; border:0; border-radius:0; background:transparent; padding:8px 12px;
    }
    .chart-ma-options .chart-check:hover { background:#2563eb; color:#fff; }
    .chart-select-menu { position:relative; display:flex; align-items:center; height:var(--chart-toolbar-height, 32px); flex:0 0 auto; }
    .chart-select-button {
      width:auto; min-width:92px; height:var(--chart-toolbar-height, 32px); box-sizing:border-box;
      padding:0 11px; border:1px solid rgba(96,165,250,.45); border-radius:999px;
      background:#0f172a; color:#cbd5e1; font-size:12px; font-weight:900;
      display:inline-flex; align-items:center; justify-content:space-between; gap:10px;
    }
    .chart-select-button::after { content:"▾"; color:#93c5fd; font-size:10px; }
    .chart-select-options {
      position:fixed; left:0; top:0; z-index:30;
      width:112px; max-height:min(260px, calc(100vh - 120px)); overflow:auto; padding:6px 0;
      border:1px solid rgba(96,165,250,.55); background:#0f172a; box-shadow:0 20px 48px rgba(0,0,0,.38);
    }
    .chart-select-options.hidden { display:none; }
    .chart-select-option {
      display:flex; width:100%; border:0; border-radius:0; background:transparent; padding:8px 12px;
      color:#cbd5e1; font-size:12px; font-weight:800; text-align:left; cursor:pointer;
    }
    .chart-select-option:hover, .chart-select-option.is-selected { background:rgba(96,165,250,.18); color:#eff6ff; }
    .chart-reset {
      width:auto; height:var(--chart-toolbar-height, 32px); box-sizing:border-box;
      padding:0 10px; border:1px solid rgba(148,163,184,.28); border-radius:999px;
      background:#111827; color:#e5e7eb; font-size:12px; font-weight:800;
    }
    .chart-wrap { position:relative; height:clamp(520px, 48vh, 760px); min-height:320px; flex:1 1 auto; background:#000; }
    #priceChart { display:block; width:100%; height:100%; cursor:crosshair; touch-action:none; }
    #priceChart.dragging { cursor:grabbing; }
    .chart-volume-resize {
      position:absolute; z-index:8; display:none; height:14px; transform:translateY(-50%);
      cursor:ns-resize; touch-action:none;
    }
    .chart-volume-resize.is-visible { display:block; }
    .chart-volume-resize::before {
      content:""; position:absolute; left:0; right:0; top:50%; border-top:1px dashed rgba(96,165,250,.42);
    }
    .chart-volume-resize::after {
      content:""; position:absolute; left:50%; top:50%; width:54px; height:4px;
      transform:translate(-50%, -50%); border-radius:999px; background:rgba(96,165,250,.72);
      box-shadow:0 0 0 3px rgba(15,23,42,.78);
    }
    .chart-volume-resize:hover::after, .chart-volume-resize.is-dragging::after { background:#bfdbfe; }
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
    .supply-history {
      --supply-history-font: 11px;
      --supply-history-pad-x: calc(var(--supply-history-font) * 1.08);
      --supply-history-pad-y: calc(var(--supply-history-font) * .72);
      margin-top: 10px; background: rgba(15,23,42,.45); border: 1px solid rgba(148,163,184,.18); border-radius: 14px; overflow: hidden;
      container-type: inline-size;
    }
    .supply-history > summary {
      cursor:pointer; color:#bfdbfe; font-size:clamp(10px, calc(var(--supply-history-font) * 1.04), 12px); font-weight:900;
      padding:var(--supply-history-pad-y) var(--supply-history-pad-x); list-style-position: inside;
    }
    .supply-history[open] > summary { border-bottom:1px solid rgba(148,163,184,.18); }
    .supply-history-body { padding: var(--supply-history-pad-y) var(--supply-history-pad-x) calc(var(--supply-history-pad-y) * 1.12); }
    .supply-history-controls { display:grid; grid-template-columns: minmax(0, 1fr) 86px; gap:8px; align-items:end; }
    .supply-history-controls input, .supply-history-controls button { padding:8px 10px; font-size:12px; border-radius:10px; }
    .supply-history-status {
      margin-top:calc(var(--supply-history-font) * .66); min-height:calc(var(--supply-history-font) * 1.35);
      color:var(--muted); font-size:clamp(10px, var(--supply-history-font), 12px); line-height:1.35;
    }
    .supply-history-table-wrap { margin-top:calc(var(--supply-history-font) * .66); overflow-x:auto; scrollbar-width:thin; container-type:inline-size; }
    .supply-history-table {
      width:100%; min-width:0; table-layout:fixed; border-collapse:separate; border-spacing:0;
      font-size:var(--supply-history-font); line-height:1.24; color:#cbd5e1; font-variant-numeric:tabular-nums;
    }
    .supply-history-table th, .supply-history-table td {
      padding:calc(var(--supply-history-font) * .48) calc(var(--supply-history-font) * .58);
      border-right:1px solid rgba(148,163,184,.16); border-bottom:1px solid rgba(148,163,184,.16);
      white-space:nowrap; overflow:hidden; text-overflow:ellipsis; text-align:right; background:rgba(2,6,23,.22);
    }
    .supply-history-table thead th {
      color:#bfdbfe; font-weight:900; background:rgba(15,23,42,.86); text-align:center;
      border-top:1px solid rgba(148,163,184,.16);
    }
    .supply-history-table tbody th {
      position:sticky; left:0; z-index:1; width:calc(var(--supply-history-font) * 5.45); color:#e5e7eb; font-weight:900; text-align:left;
      background:#0b1220; border-left:1px solid rgba(148,163,184,.16);
    }
    .supply-history-table thead th:first-child {
      position:sticky; left:0; z-index:2; width:calc(var(--supply-history-font) * 5.45); text-align:left; border-left:1px solid rgba(148,163,184,.16);
    }
    .supply-history-value.good { color:#86efac; }
    .supply-history-value.bad { color:#fca5a5; }
    .supply-history-value.neutral { color:#fde68a; }
    .supply-history-value.missing { color:#94a3b8; }
    .agent-research-panel, .debate-panel-wrap { width:100%; min-width:0; }
    .agent-section-grid { display:grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 520px), 1fr)); gap:14px; }
    .agent-section-card, .decision-card {
      background: rgba(15,23,42,.72);
      border: 1px solid rgba(148,163,184,.22);
      border-radius: 14px;
      padding: 13px;
    }
    .agent-section-card h3, .decision-card h3 { margin:0; font-size:15px; }
    .agent-section-meta { color:var(--muted); font-size:12px; margin-top:4px; }
    .agent-section-summary { margin:10px 0 0; padding-left:18px; color:#dbeafe; font-size:13px; line-height:1.45; }
    .agent-summary { color:#dbeafe; line-height:1.55; margin:0 0 8px; }
    .mini-title { color:#cbd5e1; font-size:12px; font-weight:900; margin-top:8px; }
    .mini-list { margin-top:4px; }
    .detail-toggle {
      margin-top: 8px;
      border: 1px solid rgba(96,165,250,.22);
      border-radius: 12px;
      background: rgba(2,6,23,.22);
      overflow: hidden;
    }
    .detail-toggle summary {
      cursor: pointer;
      user-select: none;
      padding: 9px 10px;
      color: #bfdbfe;
      font-size: 12px;
      font-weight: 900;
      list-style-position: inside;
    }
    .detail-toggle[open] summary { border-bottom: 1px solid rgba(148,163,184,.18); }
    .detail-body { padding: 0 10px 10px; }
    .decision-grid { display:grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap:10px; }
    #debatePanel.decision-grid { grid-template-columns: repeat(auto-fit, minmax(min(100%, 320px), 1fr)); gap:12px; }
    .scenario-grid { display:grid; grid-template-columns: minmax(0, 1fr); gap:8px; }
    .scenario-row { border:1px solid rgba(148,163,184,.18); border-radius:12px; padding:10px; background:rgba(2,6,23,.30); }
    .scenario-row .k { color:var(--muted); font-size:12px; margin-bottom:4px; font-weight:800; }
    .scenario-row .v { color:#e5e7eb; line-height:1.45; }
    .empty-note { color:var(--muted); border:1px dashed rgba(148,163,184,.28); border-radius:12px; padding:12px; background:rgba(15,23,42,.38); }
    .summary-stack { display:flex; flex-direction:column; gap:12px; }
    .summary-cards { display:grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap:10px; }
    .supply-section { min-width:0; }
    .brief-summary {
      margin-top: 0;
      padding: 14px;
      border: 1px solid rgba(96,165,250,.25);
      border-radius: 14px;
      background: rgba(15,23,42,.72);
    }
    .brief-summary .section-title { margin-bottom: 8px; }
    .brief-summary p { color: #dbeafe; line-height: 1.62; margin: 0; }
    .section-title { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px 10px; margin: 0 0 12px; }
    .section-title h2 { flex: 0 0 auto; margin: 0; font-size: 19px; white-space: nowrap; }
    .section-title .hint { flex: 1 1 180px; min-width: 0; text-align: right; }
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
    .report-disclosure { padding: 0; overflow: hidden; }
    .report-disclosure > summary {
      cursor: pointer;
      list-style-position: inside;
      padding: 16px 18px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      color: #e5e7eb;
      font-weight: 900;
    }
    .report-disclosure pre { margin: 0 18px 18px; }
    @media (max-width: 1060px) {
      .dashboard-layout { grid-template-columns: 1fr; }
      .layout-resize-handle { display: none; }
      .dashboard-side { position: static; max-height: none; overflow: visible; padding-right: 0; }
      .dashboard-side .decision-grid { grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); }
    }
    @media (max-width: 920px) {
      :root { --page-gutter: 14px; }
      header, main { width: 100%; }
      header { padding-top: 20px; }
      h1 { font-size: 26px; }
      .panel { border-radius: 14px; padding: 16px; margin-bottom: 12px; }
      .form { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
      .form > div:first-child, .form > button { grid-column: 1 / -1; }
      input, select, button { padding: 10px 12px; }
      .grid, .quick-read-grid, .agent-section-grid, .decision-grid { grid-template-columns: 1fr; }
      .chart-top { align-items:flex-start; flex-direction:column; }
      .chart-actions { align-items:stretch; justify-content:flex-start; width:100%; }
      .chart-period-row, .chart-check-row, .chart-controls { justify-content:flex-start; }
      .chart-top { padding: 12px 14px; }
      .chart-period-picker select { min-width: 104px; }
      .chart-actions { gap:6px; }
      .chart-controls { gap: 6px; overflow: visible; padding-right: 0; }
      .chart-check { padding: 4px 7px; font-size: 11px; }
      .chart-controls select, .chart-reset { padding: 6px 9px; font-size: 11px; }
      .chart-wrap { height: min(48vh, 430px); min-height: 300px; }
      .report-disclosure > summary { padding: 14px 16px; }
      .section-title .hint { text-align: left; }
    }
    @media (max-width: 560px) {
      .stock-header { align-items: flex-start; flex-direction: column; }
      .stock-price-wrap { text-align: left; }
    }
    @media (max-width: 420px) {
      .form { grid-template-columns: 1fr; }
      .chart-wrap { height: 340px; min-height: 280px; }
      .chart-controls { max-height: none; overflow: visible; padding-right: 0; }
    }
  </style>
</head>
<body>
  <header>
    <h1>KR Stock Agent</h1>
    <p class="sub">검색어를 넣으면 LLM이 종목/의도를 먼저 해석하고, 수집 원자료 기반 에이전트들이 리서치 판단·리스크·조건부 매매 시나리오를 정리합니다.</p>
  </header>
  <main>
    <section class="panel resizable-box" data-resize-id="search-controls">
      <div class="form">
        <div>
          <label for="query">검색</label>
          <input id="query" value="" />
        </div>
        <input id="mode" type="hidden" value="auto" />
        <div>
          <label for="llmModel">모델</label>
          <select id="llmModel">
            <option value="gpt-5.5" selected>gpt-5.5</option>
            <option value="gpt-5.4">gpt-5.4</option>
            <option value="gpt-5.4-mini">gpt-5.4-mini</option>
            <option value="gpt-5.3-codex">gpt-5.3-codex</option>
            <option value="gpt-5.3-codex-spark">gpt-5.3-codex-spark</option>
            <option value="gpt-5.2">gpt-5.2</option>
          </select>
        </div>
        <div>
          <label for="llmEffort">추론</label>
          <select id="llmEffort">
            <option value="minimal">minimal</option>
            <option value="low" selected>low</option>
            <option value="medium">medium</option>
            <option value="high">high</option>
          </select>
        </div>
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
      <div class="dashboard-layout">
        <div class="dashboard-main movable-zone" data-move-zone="dashboard-main">
          <section id="chartPanel" class="panel chart-panel resizable-box" data-resize-id="chart-panel" data-move-id="chart-panel">
            <div class="chart-top">
              <div class="chart-title">
                <h2>차트</h2>
                <span id="chartSub" class="chart-sub">Kiwoom chart</span>
              </div>
              <div class="chart-actions">
                <div class="chart-check-row" aria-label="차트 체크 설정">
                  <label class="chart-check"><input id="chartLogScale" type="checkbox" /> 로그축</label>
                  <label class="chart-check"><input id="chartCrosshair" type="checkbox" checked /> 툴팁</label>
                  <label class="chart-check"><input id="chartVolume" type="checkbox" checked /> 거래량</label>
                </div>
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
                  <div id="chartMaMenu" class="chart-ma-menu">
                    <button id="chartMaMenuButton" class="chart-ma-button" type="button" aria-haspopup="true" aria-expanded="false"><span id="chartMaMenuText">이동평균선</span></button>
                    <div id="chartMaOptions" class="chart-ma-options hidden" role="menu">
                      <label class="chart-check"><input id="chartMA3" type="checkbox" /> MA3</label>
                      <label class="chart-check"><input id="chartMA5" type="checkbox" checked /> MA5</label>
                      <label class="chart-check"><input id="chartMA10" type="checkbox" /> MA10</label>
                      <label class="chart-check"><input id="chartMA20" type="checkbox" checked /> MA20</label>
                      <label class="chart-check"><input id="chartMA50" type="checkbox" /> MA50</label>
                      <label class="chart-check"><input id="chartMA60" type="checkbox" checked /> MA60</label>
                      <label class="chart-check"><input id="chartMA120" type="checkbox" /> MA120</label>
                      <label class="chart-check"><input id="chartMA200" type="checkbox" /> MA200</label>
                      <label class="chart-check"><input id="chartMA244" type="checkbox" /> MA244</label>
                    </div>
                  </div>
                  <div id="chartVisibleMenu" class="chart-select-menu">
                    <button id="chartVisibleMenuButton" class="chart-select-button" type="button" aria-haspopup="true" aria-expanded="false"><span id="chartVisibleMenuText">차트 표시</span></button>
                    <div id="chartVisibleOptions" class="chart-select-options hidden" role="menu" aria-label="차트 표시 개수">
                      <button class="chart-select-option" type="button" role="menuitemradio" data-visible-count="120">120개</button>
                      <button class="chart-select-option" type="button" role="menuitemradio" data-visible-count="240">240개</button>
                      <button class="chart-select-option" type="button" role="menuitemradio" data-visible-count="300">300개</button>
                      <button class="chart-select-option" type="button" role="menuitemradio" data-visible-count="600">600개</button>
                      <button class="chart-select-option" type="button" role="menuitemradio" data-visible-count="all">전체</button>
                    </div>
                  </div>
                  <select id="chartVisible" class="hidden" title="표시 캔들 수" aria-hidden="true" tabindex="-1">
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
              <div id="chartVolumeResize" class="chart-volume-resize" role="separator" aria-orientation="horizontal" aria-label="거래량 높이 조절" tabindex="0"></div>
              <div id="chartLegend" class="chart-legend"></div>
              <div id="chartTooltip" class="chart-tooltip hidden"></div>
              <div id="chartEmpty" class="chart-empty">차트 데이터 대기 중</div>
            </div>
          </section>

          <section class="panel agent-research-panel" data-move-id="agent-research-panel">
            <div class="section-title">
              <h2>에이전트 리서치</h2>
              <span class="hint">관점별 LLM 분석 결과</span>
            </div>
            <div id="agentSections" class="agent-section-grid movable-zone" data-move-zone="agent-sections"></div>
          </section>

          <section class="panel debate-panel-wrap" data-move-id="debate-panel-wrap">
            <div class="section-title">
              <h2>찬반 토론 / 1차 결론</h2>
              <span class="hint">bull · bear · research manager</span>
            </div>
            <div id="debatePanel" class="decision-grid movable-zone" data-move-zone="debate-panel"></div>
          </section>

          <section class="panel resizable-box" data-resize-id="strategy-panel" data-move-id="strategy-panel">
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

          <details class="panel report-disclosure resizable-box" data-resize-id="markdown-report-panel" data-move-id="markdown-report-panel">
            <summary><span>전체 리포트</span><span class="hint">복사용 markdown</span></summary>
            <pre id="markdown"></pre>
          </details>
        </div>

        <button id="layoutResizeHandle" class="layout-resize-handle" type="button" title="좌우 패널 폭 조절" aria-label="좌우 패널 폭 조절"></button>

        <aside class="dashboard-side movable-zone" data-move-zone="dashboard-side">
          <section class="panel summary-panel resizable-box" data-resize-id="summary-panel" data-move-id="summary-panel">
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
            <div class="summary-stack movable-zone" data-move-zone="summary-stack">
              <div id="briefSummary" class="brief-summary hidden resizable-box" data-resize-id="brief-summary" data-move-id="brief-summary">
                <div class="section-title"><h2>정리</h2></div>
                <p id="summary"></p>
              </div>
              <div class="cards summary-cards movable-zone" data-move-zone="summary-cards" data-move-id="summary-cards-group">
                <div class="card resizable-box resizable-card" data-resize-id="summary-rating-card" data-move-id="summary-rating-card"><div class="k">최종 등급</div><div id="rating" class="v">-</div></div>
                <div class="card resizable-box resizable-card" data-resize-id="summary-risk-card" data-move-id="summary-risk-card"><div class="k">위험도</div><div id="risk" class="v">-</div></div>
              </div>
              <div class="supply-section" data-move-id="supply-section">
                <div class="section-title" style="margin-top:0; margin-bottom:8px;">
                  <h2>수급</h2>
                  <span class="hint">프로그램 · 외국인 · 기관 · 개인</span>
                </div>
                <div id="supplyCards" class="supply-grid movable-zone" data-move-zone="supply-cards"></div>
                <details id="supplyHistoryPanel" class="supply-history">
                  <summary>최근 2주 수급 보기</summary>
                  <div class="supply-history-body">
                    <div id="supplyHistoryStatus" class="supply-history-status">종목 분석 후 최근 2주 수급을 자동으로 확인합니다.</div>
                    <div id="supplyHistoryCards" class="supply-history-table-wrap"></div>
                  </div>
                </details>
              </div>
            </div>
          </section>

          <div class="quick-read-grid movable-zone" data-move-zone="quick-read">
            <section class="panel resizable-box" data-resize-id="evidence-panel" data-move-id="evidence-panel">
              <div class="section-title"><h2>핵심 근거</h2></div>
              <ul id="evidence"></ul>
            </section>
            <section class="panel resizable-box" data-resize-id="risks-panel" data-move-id="risks-panel">
              <div class="section-title"><h2>핵심 리스크</h2></div>
              <ul id="risks"></ul>
            </section>
          </div>

          <section class="panel resizable-box" data-resize-id="related-stocks-panel" data-move-id="related-stocks-panel">
            <div class="section-title">
              <h2>관련주 맵</h2>
              <span class="hint">같은 테마·섹터·뉴스 맥락 후보</span>
            </div>
            <div id="relatedStocks" class="decision-grid movable-zone" data-move-zone="related-stocks"></div>
          </section>

          <section class="panel resizable-box" data-resize-id="trader-scenario-panel" data-move-id="trader-scenario-panel">
            <div class="section-title">
              <h2>조건부 매매 시나리오</h2>
              <span class="hint">브로커 실행은 별도 레이어</span>
            </div>
            <div id="traderScenario" class="scenario-grid movable-zone" data-move-zone="trader-scenario"></div>
          </section>

          <section class="panel resizable-box" data-resize-id="risk-review-panel" data-move-id="risk-review-panel">
            <div class="section-title">
              <h2>리스크 검토</h2>
              <span class="hint">공격 · 중립 · 보수 관점</span>
            </div>
            <div id="riskReviews" class="decision-grid movable-zone" data-move-zone="risk-reviews"></div>
          </section>

          <section class="panel resizable-box" data-resize-id="data-quality-panel" data-move-id="data-quality-panel">
            <div class="section-title">
              <h2>데이터 품질 / 실행 기록</h2>
              <span class="hint">누락 · 경고 · LLM trace</span>
            </div>
            <div id="dataQuality" class="scenario-grid movable-zone" data-move-zone="data-quality"></div>
          </section>
        </aside>
      </div>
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
    function selectedLlmModel() {
      return $("llmModel").value || "gpt-5.5";
    }
    function restoreLlmModel(savedModel) {
      const modelSelect = $("llmModel");
      const knownModels = Array.from(modelSelect.options).map(option => option.value);
      if (savedModel && knownModels.includes(savedModel)) {
        modelSelect.value = savedModel;
      }
    }
    const dashboardSideWidthKey = "krStockAgent.dashboardSideWidth";
    const boxHeightsKey = "krStockAgent.boxHeights";
    const boxSizesKey = "krStockAgent.boxSizes";
    const boxOrderKey = "krStockAgent.boxOrder";
    const legacyBoxPositionsKey = "krStockAgent.boxPositions";
    const uiStateKey = "krStockAgent.uiState.v1";
    const snapshotDbName = "krStockAgent.uiSnapshot";
    const snapshotStoreName = "snapshots";
    const analysisSnapshotKey = "lastAnalysis";
    let dashboardResizeState = null;
    let boxResizeState = null;
    let boxMoveState = null;
    let supplyHistoryFitFrame = 0;
    let supplyHistoryFitTimer = 0;
    function isNarrowLayout() {
      return (window.innerWidth || document.documentElement.clientWidth || 1280) <= 1060;
    }
    function dashboardSideWidthBounds() {
      const viewport = window.innerWidth || document.documentElement.clientWidth || 1280;
      const min = 320;
      const max = Math.max(min, Math.min(780, viewport - 620));
      return {min, max};
    }
    function clampDashboardSideWidth(width) {
      const {min, max} = dashboardSideWidthBounds();
      return Math.max(min, Math.min(max, Math.round(Number(width) || 0)));
    }
    function applyDashboardSideWidth(width, persist = false) {
      const clamped = clampDashboardSideWidth(width);
      document.documentElement.style.setProperty("--dashboard-side-width", `${clamped}px`);
      if (persist) {
        try { localStorage.setItem(dashboardSideWidthKey, String(clamped)); } catch (_) {}
      }
      if (chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
      scheduleSupplyHistoryFit();
      return clamped;
    }
    function restoreDashboardSideWidth() {
      try {
        const saved = Number(localStorage.getItem(dashboardSideWidthKey));
        if (Number.isFinite(saved) && saved > 0) applyDashboardSideWidth(saved);
      } catch (_) {}
    }
    function beginDashboardResize(event) {
      if (window.matchMedia("(max-width: 1060px)").matches) return;
      const side = document.querySelector(".dashboard-side");
      if (!side) return;
      event.preventDefault();
      dashboardResizeState = {
        startX: event.clientX,
        startWidth: side.getBoundingClientRect().width,
      };
      document.body.classList.add("resizing-layout");
      try { $("layoutResizeHandle").setPointerCapture(event.pointerId); } catch (_) {}
    }
    function updateDashboardResize(event) {
      if (!dashboardResizeState) return;
      const nextWidth = dashboardResizeState.startWidth + dashboardResizeState.startX - event.clientX;
      applyDashboardSideWidth(nextWidth);
    }
    function endDashboardResize() {
      if (!dashboardResizeState) return;
      const current = getComputedStyle(document.documentElement).getPropertyValue("--dashboard-side-width");
      applyDashboardSideWidth(parseFloat(current), true);
      dashboardResizeState = null;
      document.body.classList.remove("resizing-layout");
    }
    function resetDashboardSideWidth() {
      document.documentElement.style.removeProperty("--dashboard-side-width");
      try { localStorage.removeItem(dashboardSideWidthKey); } catch (_) {}
      if (chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
      scheduleSupplyHistoryFit();
    }
    function resizeKey(value) {
      return String(value ?? "box")
        .trim()
        .replace(/\s+/g, "-")
        .replace(/[^0-9A-Za-z가-힣_.:-]/g, "")
        .slice(0, 80) || "box";
    }
    function resizeAttr(value) {
      return escapeHtml(resizeKey(value));
    }
    function readBoxHeights() {
      try {
        const parsed = JSON.parse(localStorage.getItem(boxHeightsKey) || "{}");
        return parsed && typeof parsed === "object" ? parsed : {};
      } catch (_) {
        return {};
      }
    }
    function readBoxSizes() {
      try {
        const parsed = JSON.parse(localStorage.getItem(boxSizesKey) || "{}");
        return parsed && typeof parsed === "object" ? parsed : {};
      } catch (_) {
        return {};
      }
    }
    function writeBoxSize(id, size) {
      if (!id) return;
      const map = readBoxSizes();
      const current = map[id] && typeof map[id] === "object" ? map[id] : {};
      map[id] = {...current};
      if (Number.isFinite(Number(size.width)) && Number(size.width) > 0) map[id].width = Math.round(Number(size.width));
      if (Number.isFinite(Number(size.height)) && Number(size.height) > 0) map[id].height = Math.round(Number(size.height));
      if (Number.isFinite(Number(size.columns)) && Number(size.columns) > 0) map[id].columns = Math.round(Number(size.columns));
      try { localStorage.setItem(boxSizesKey, JSON.stringify(map)); } catch (_) {}
    }
    function removeBoxSize(id) {
      if (!id) return;
      const map = readBoxSizes();
      delete map[id];
      try { localStorage.setItem(boxSizesKey, JSON.stringify(map)); } catch (_) {}
      const legacy = readBoxHeights();
      delete legacy[id];
      try { localStorage.setItem(boxHeightsKey, JSON.stringify(legacy)); } catch (_) {}
    }
    const boxGridUnit = 12;
    function snapBoxPixels(value) {
      return Math.max(boxGridUnit, Math.round((Number(value) || 0) / boxGridUnit) * boxGridUnit);
    }
    function clampBoxHeight(box, height) {
      const min = Number(box.dataset.resizeMin || 72);
      const viewport = window.innerHeight || 900;
      const viewportLimit = viewport * (isNarrowLayout() ? 0.90 : 1.05);
      const shrinkMax = shrinkOnlyMaxHeight(box);
      const maxLimit = shrinkMax ? Math.min(shrinkMax, viewportLimit) : viewportLimit;
      const max = Math.max(min, Math.min(1100, maxLimit));
      return Math.max(min, Math.min(max, snapBoxPixels(height || min)));
    }
    function gridColumnCount(zone) {
      if (!zone) return 1;
      const columns = getComputedStyle(zone).gridTemplateColumns;
      if (!columns || columns === "none") return 1;
      return Math.max(1, columns.split(" ").filter(Boolean).length);
    }
    function isGridChild(box) {
      const parent = box && box.parentElement;
      return Boolean(parent && getComputedStyle(parent).display.includes("grid"));
    }
    function isShrinkOnlyBox(box) {
      return Boolean(box && box.classList && box.classList.contains("resizable-card"));
    }
    function rememberShrinkOnlyBaseSize(box) {
      if (!isShrinkOnlyBox(box)) return;
      const rect = box.getBoundingClientRect();
      if (!box.dataset.resizeBaseHeight && rect.height > 0) {
        box.dataset.resizeBaseHeight = String(Math.round(rect.height));
      }
      if (!box.dataset.resizeBaseWidth && rect.width > 0) {
        box.dataset.resizeBaseWidth = String(Math.round(rect.width));
      }
    }
    function shrinkOnlyMaxHeight(box) {
      const base = Number(box && box.dataset ? box.dataset.resizeBaseHeight : 0);
      return Number.isFinite(base) && base > 0 ? base : null;
    }
    function shrinkOnlyMaxWidth(box) {
      const base = Number(box && box.dataset ? box.dataset.resizeBaseWidth : 0);
      return Number.isFinite(base) && base > 0 ? base : null;
    }
    function clampGridSpan(box, span) {
      const cols = gridColumnCount(box && box.parentElement);
      return Math.max(1, Math.min(cols, Math.round(Number(span) || 1)));
    }
    function gridSpanForWidth(box, width) {
      const parent = box && box.parentElement;
      const cols = gridColumnCount(parent);
      if (!parent || cols <= 1) return 1;
      const styles = getComputedStyle(parent);
      const gap = parseFloat(styles.columnGap || styles.gap || "0") || 0;
      const parentWidth = parent.getBoundingClientRect().width;
      const colWidth = Math.max(1, (parentWidth - gap * (cols - 1)) / cols);
      const raw = (Number(width) + gap) / (colWidth + gap);
      return clampGridSpan(box, Math.ceil(raw));
    }
    function applyBoxColumnSpan(box, span) {
      if (!box) return;
      const nextSpan = isShrinkOnlyBox(box) ? 1 : clampGridSpan(box, span);
      box.dataset.gridSpan = String(nextSpan);
      if (nextSpan > 1) box.style.gridColumn = `span ${nextSpan}`;
      else box.style.gridColumn = "";
      box.style.width = "";
    }
    function clearBoxColumnSpan(box) {
      if (!box) return;
      delete box.dataset.gridSpan;
      box.style.gridColumn = "";
    }
    function clampBoxWidth(box, width) {
      const requestedMin = Number(box.dataset.resizeMinWidth || 140);
      const parent = box && box.parentElement ? box.parentElement : null;
      const parentWidth = parent ? parent.getBoundingClientRect().width : 0;
      const viewport = window.innerWidth || document.documentElement.clientWidth || 1280;
      const basis = Math.max(0, parentWidth || viewport);
      const shrinkMax = shrinkOnlyMaxWidth(box);
      const maxBasis = shrinkMax ? Math.min(shrinkMax, basis) : basis;
      const max = Math.max(80, Math.floor(maxBasis - 2));
      const min = Math.min(Math.max(80, requestedMin), max);
      return Math.max(min, Math.min(max, snapBoxPixels(width || min)));
    }
    function applyBoxInlineSize(box, width) {
      if (!box) return;
      if (isGridChild(box)) {
        applyBoxColumnSpan(box, gridSpanForWidth(box, width));
      } else if (isNarrowLayout()) {
        box.style.width = "";
      } else {
        box.style.width = `${clampBoxWidth(box, width)}px`;
      }
    }
    function fitBoxSizeToContainer(box) {
      if (!box) return;
      const savedSpan = Number(box.dataset.gridSpan || 0);
      if (isGridChild(box)) {
        box.style.width = "";
        if (Number.isFinite(savedSpan) && savedSpan > 0) applyBoxColumnSpan(box, savedSpan);
      } else {
        clearBoxColumnSpan(box);
        const width = parseFloat(box.style.width || "");
        if (isNarrowLayout()) {
          box.style.width = "";
        } else if (Number.isFinite(width) && width > 0) {
          box.style.width = `${clampBoxWidth(box, width)}px`;
        }
      }
      const height = parseFloat(box.style.height || "");
      if (Number.isFinite(height) && height > 0) {
        box.style.height = `${clampBoxHeight(box, height)}px`;
      }
      updateBoxFixedState(box);
    }
    function fitAllBoxBounds(root = document) {
      root.querySelectorAll(".resizable-box").forEach(fitBoxSizeToContainer);
    }
    const boxEdgeSize = 18;
    const boxResizeHandleEdges = ["n", "s", "e", "w", "ne", "nw", "se", "sw"];
    function boxResizeEdgeFromEvent(event, box) {
      if (!event || !box) return "";
      const rect = box.getBoundingClientRect();
      if (!rect.width || !rect.height) return "";
      const x = event.clientX - rect.left;
      const y = event.clientY - rect.top;
      if (x < 0 || y < 0 || x > rect.width || y > rect.height) return "";
      const nearLeft = x <= boxEdgeSize;
      const nearRight = rect.width - x <= boxEdgeSize;
      const nearTop = y <= boxEdgeSize;
      const nearBottom = rect.height - y <= boxEdgeSize;
      let edge = "";
      if (nearTop) edge += "n";
      else if (nearBottom) edge += "s";
      if (nearLeft) edge += "w";
      else if (nearRight) edge += "e";
      return edge;
    }
    function boxResizeCursor(edge) {
      if (edge === "n" || edge === "s") return "ns-resize";
      if (edge === "e" || edge === "w") return "ew-resize";
      if (edge === "ne" || edge === "sw") return "nesw-resize";
      if (edge === "nw" || edge === "se") return "nwse-resize";
      return "";
    }
    function updateBoxEdgeCursor(event) {
      if (boxResizeState || boxMoveState || document.body.classList.contains("moving-layout")) return;
      const box = event.currentTarget;
      const edge = boxResizeEdgeFromEvent(event, box);
      box.classList.toggle("edge-hover", Boolean(edge));
      box.style.cursor = edge ? boxResizeCursor(edge) : "";
    }
    function clearBoxEdgeCursor(event) {
      const box = event.currentTarget;
      if (!box) return;
      box.classList.remove("edge-hover");
      box.style.cursor = "";
    }
    function updateBoxFixedState(box) {
      if (!box) return;
      const hasFixedSize = Boolean(box.style.height || box.style.width);
      box.classList.toggle("box-size-fixed", hasFixedSize);
    }
    function installResizableBox(box) {
      if (!box || box.dataset.resizeReady === "1") return;
      box.dataset.resizeReady = "1";
      rememberShrinkOnlyBaseSize(box);
      const id = box.dataset.resizeId || box.id || "";
      if (id) {
        const savedSize = readBoxSizes()[id] || {};
        const legacyHeight = readBoxHeights()[id];
        const savedHeight = Number(savedSize.height ?? legacyHeight);
        const savedWidth = Number(savedSize.width);
        const savedColumns = Number(savedSize.columns);
        if (Number.isFinite(savedHeight) && savedHeight > 0) {
          box.style.height = `${clampBoxHeight(box, savedHeight)}px`;
        }
        if (Number.isFinite(savedColumns) && savedColumns > 0 && isGridChild(box)) {
          applyBoxColumnSpan(box, savedColumns);
        } else if (Number.isFinite(savedWidth) && savedWidth > 0 && !isGridChild(box) && !isNarrowLayout()) {
          box.style.width = `${clampBoxWidth(box, savedWidth)}px`;
        }
      }
      fitBoxSizeToContainer(box);
      boxResizeHandleEdges.forEach(edge => {
        const handle = document.createElement("div");
        handle.className = `box-resize-edge ${edge}`;
        handle.dataset.boxResizeEdge = edge;
        handle.setAttribute("aria-hidden", "true");
        handle.addEventListener("pointerdown", beginBoxResize);
        handle.addEventListener("dblclick", resetBoxSize);
        box.appendChild(handle);
      });
      box.addEventListener("pointermove", updateBoxEdgeCursor);
      box.addEventListener("pointerleave", clearBoxEdgeCursor);
      box.addEventListener("pointerdown", beginBoxResize);
      box.addEventListener("dblclick", resetBoxSize);
    }
    function installResizableBoxes(root = document) {
      root.querySelectorAll(".resizable-box").forEach(installResizableBox);
    }
    function beginBoxResize(event) {
      if (event.button !== 0) return;
      const rawTarget = event.currentTarget;
      const box = rawTarget && rawTarget.closest ? rawTarget.closest(".resizable-box") : rawTarget;
      const edge = rawTarget && rawTarget.dataset && rawTarget.dataset.boxResizeEdge
        ? rawTarget.dataset.boxResizeEdge
        : boxResizeEdgeFromEvent(event, box);
      if (!box || !edge) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      const rect = box.getBoundingClientRect();
      const cursor = boxResizeCursor(edge) || "nwse-resize";
      document.documentElement.style.setProperty("--box-resize-cursor", cursor);
      boxResizeState = {
        box,
        edge,
        id: box.dataset.resizeId || box.id || "",
        startX: event.clientX,
        startY: event.clientY,
        startWidth: rect.width,
        startHeight: rect.height,
      };
      box.classList.add("edge-hover");
      box.style.cursor = cursor;
      document.body.classList.add("resizing-box");
      try { rawTarget.setPointerCapture(event.pointerId); } catch (_) {}
    }
    function updateBoxResize(event) {
      if (!boxResizeState) return;
      event.preventDefault();
      const {box, edge, startX, startY, startWidth, startHeight} = boxResizeState;
      const dx = event.clientX - startX;
      const dy = event.clientY - startY;
      if (edge.includes("e") || edge.includes("w")) {
        const nextWidth = edge.includes("w") ? startWidth - dx : startWidth + dx;
        applyBoxInlineSize(box, nextWidth);
      }
      if (edge.includes("n") || edge.includes("s")) {
        const nextHeight = edge.includes("n") ? startHeight - dy : startHeight + dy;
        box.style.height = `${clampBoxHeight(box, nextHeight)}px`;
      }
      updateBoxFixedState(box);
      if (box.id === "chartPanel" && chartPayload && activeChartPeriod) {
        drawChart(activeChartPeriod);
      }
    }
    function endBoxResize() {
      if (!boxResizeState) return;
      const box = boxResizeState.box;
      const id = boxResizeState.id;
      if (id) {
        const rect = box.getBoundingClientRect();
        writeBoxSize(id, {width: rect.width, height: rect.height, columns: box.dataset.gridSpan});
      }
      box.classList.remove("edge-hover");
      box.style.cursor = "";
      boxResizeState = null;
      document.body.classList.remove("resizing-box");
      document.documentElement.style.removeProperty("--box-resize-cursor");
      scheduleSupplyHistoryFit();
    }
    function resetBoxSize(event) {
      const rawTarget = event.currentTarget;
      const box = rawTarget && rawTarget.closest ? rawTarget.closest(".resizable-box") : rawTarget;
      const edge = rawTarget && rawTarget.dataset && rawTarget.dataset.boxResizeEdge
        ? rawTarget.dataset.boxResizeEdge
        : boxResizeEdgeFromEvent(event, box);
      if (!box || !edge) return;
      event.preventDefault();
      event.stopPropagation();
      const id = box.dataset.resizeId || box.id || "";
      box.style.height = "";
      box.style.width = "";
      clearBoxColumnSpan(box);
      updateBoxFixedState(box);
      removeBoxSize(id);
      if (box.id === "chartPanel" && chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
    }
    function readBoxOrder() {
      try {
        const parsed = JSON.parse(localStorage.getItem(boxOrderKey) || "{}");
        return parsed && typeof parsed === "object" ? parsed : {};
      } catch (_) {
        return {};
      }
    }
    function moveZoneId(zone) {
      return zone && (zone.dataset.moveZone || zone.id || "");
    }
    function movableChildren(zone) {
      return Array.from(zone ? zone.children : []).filter(child => child.dataset && child.dataset.moveId);
    }
    function rememberDefaultBoxOrder(zone) {
      const current = movableChildren(zone).map(child => child.dataset.moveId);
      if (!current.length) return;
      let stored = [];
      try { stored = JSON.parse(zone.dataset.defaultMoveOrder || "[]"); } catch (_) { stored = []; }
      const sameSet = Array.isArray(stored)
        && stored.length === current.length
        && stored.every(moveId => current.includes(moveId));
      if (!sameSet) zone.dataset.defaultMoveOrder = JSON.stringify(current);
    }
    function writeBoxOrder(zone) {
      const id = moveZoneId(zone);
      if (!id) return;
      const map = readBoxOrder();
      map[id] = movableChildren(zone).map(child => child.dataset.moveId);
      try { localStorage.setItem(boxOrderKey, JSON.stringify(map)); } catch (_) {}
    }
    function restoreDefaultBoxOrder(zone) {
      let order = [];
      try { order = JSON.parse(zone.dataset.defaultMoveOrder || "[]"); } catch (_) { order = []; }
      if (!Array.isArray(order) || !order.length) return;
      const children = movableChildren(zone);
      const byId = new Map(children.map(child => [child.dataset.moveId, child]));
      order.forEach(moveId => {
        const child = byId.get(moveId);
        if (child && child.parentElement === zone) zone.appendChild(child);
      });
    }
    function resetBoxOrder(event) {
      event.preventDefault();
      event.stopPropagation();
      const zone = event.currentTarget.closest(".movable-zone");
      const id = moveZoneId(zone);
      if (!id) return;
      const map = readBoxOrder();
      delete map[id];
      try { localStorage.setItem(boxOrderKey, JSON.stringify(map)); } catch (_) {}
      restoreDefaultBoxOrder(zone);
      if (chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
    }
    function applyBoxOrder(zone) {
      const id = moveZoneId(zone);
      const order = id ? readBoxOrder()[id] : null;
      if (!Array.isArray(order) || !order.length) return;
      const children = movableChildren(zone);
      const byId = new Map(children.map(child => [child.dataset.moveId, child]));
      order.forEach(moveId => {
        const child = byId.get(moveId);
        if (child && child.parentElement === zone) zone.appendChild(child);
      });
    }
    const boxDragIgnoreSelector = "input, select, textarea, button, a, label, summary, canvas, table, pre, code, [contenteditable='true'], .layout-resize-handle, .chart-controls, .chart-actions, .chart-wrap, .detail-toggle, .supply-history, .box-resize-edge";
    function isBoxDragIgnoredTarget(target) {
      return Boolean(target && target.closest && target.closest(boxDragIgnoreSelector));
    }
    function installMovableBox(item) {
      if (!item || item.dataset.moveReady === "1") return;
      item.dataset.moveReady = "1";
      item.addEventListener("pointerdown", beginBoxMove);
    }
    function installMovableZones(root = document) {
      root.querySelectorAll(".movable-zone").forEach(zone => {
        rememberDefaultBoxOrder(zone);
        applyBoxOrder(zone);
        movableChildren(zone).forEach(installMovableBox);
      });
    }
    function stripGhostIds(node) {
      if (!node || !node.querySelectorAll) return;
      if (node.id) node.removeAttribute("id");
      node.querySelectorAll("[id]").forEach(child => child.removeAttribute("id"));
    }
    function createBoxMoveGhost(item, rect) {
      const ghost = item.cloneNode(true);
      stripGhostIds(ghost);
      ghost.classList.add("moving-box-ghost");
      ghost.setAttribute("aria-hidden", "true");
      ghost.style.left = `${Math.round(rect.left)}px`;
      ghost.style.top = `${Math.round(rect.top)}px`;
      ghost.style.width = `${Math.round(rect.width)}px`;
      ghost.style.height = `${Math.round(rect.height)}px`;
      ghost.style.maxWidth = `${Math.round(rect.width)}px`;
      ghost.style.maxHeight = `${Math.round(rect.height)}px`;
      ghost.style.overflow = "hidden";
      document.body.appendChild(ghost);
      return ghost;
    }
    function moveBoxGhost(event) {
      if (!boxMoveState || !boxMoveState.ghost) return;
      const left = event.clientX - boxMoveState.offsetX;
      const top = event.clientY - boxMoveState.offsetY;
      boxMoveState.ghost.style.left = `${Math.round(left)}px`;
      boxMoveState.ghost.style.top = `${Math.round(top)}px`;
    }
    function clearBoxDropMarker() {
      if (!boxMoveState || !boxMoveState.dropTarget) return;
      boxMoveState.dropTarget.classList.remove("drop-before", "drop-after");
      boxMoveState.dropTarget = null;
      boxMoveState.dropPlacement = "";
    }
    function setBoxDropMarker(target, placement) {
      if (!boxMoveState || !target) return;
      if (boxMoveState.dropTarget === target && boxMoveState.dropPlacement === placement) return;
      clearBoxDropMarker();
      target.classList.add(placement === "before" ? "drop-before" : "drop-after");
      boxMoveState.dropTarget = target;
      boxMoveState.dropPlacement = placement;
    }
    function scrollContainerForMove(zone) {
      let current = zone;
      while (current && current !== document.body && current !== document.documentElement) {
        const style = getComputedStyle(current);
        if (/(auto|scroll)/.test(style.overflowY) && current.scrollHeight > current.clientHeight + 2) {
          return current;
        }
        current = current.parentElement;
      }
      return null;
    }
    function autoScrollBoxMove(event) {
      if (!boxMoveState) return;
      const margin = 76;
      const maxStep = 26;
      const scrollable = scrollContainerForMove(boxMoveState.zone);
      if (scrollable) {
        const rect = scrollable.getBoundingClientRect();
        if (event.clientY < rect.top + margin) {
          scrollable.scrollTop -= Math.min(maxStep, Math.ceil((rect.top + margin - event.clientY) / 3));
          return;
        }
        if (event.clientY > rect.bottom - margin) {
          scrollable.scrollTop += Math.min(maxStep, Math.ceil((event.clientY - (rect.bottom - margin)) / 3));
          return;
        }
      }
      if (event.clientY < margin) {
        window.scrollBy(0, -Math.min(maxStep, Math.ceil((margin - event.clientY) / 3)));
      } else if (event.clientY > window.innerHeight - margin) {
        window.scrollBy(0, Math.min(maxStep, Math.ceil((event.clientY - (window.innerHeight - margin)) / 3)));
      }
    }
    function beginBoxMove(event) {
      if (event.button !== 0) return;
      const item = event.currentTarget;
      const zone = item && item.parentElement && item.parentElement.classList.contains("movable-zone") ? item.parentElement : null;
      if (!item || !zone) return;
      if (event.target && event.target.closest && event.target.closest("[data-move-id]") !== item) return;
      if (isBoxDragIgnoredTarget(event.target)) return;
      if (item.classList.contains("resizable-box") && boxResizeEdgeFromEvent(event, item)) return;
      event.preventDefault();
      event.stopPropagation();
      const rect = item.getBoundingClientRect();
      const ghost = createBoxMoveGhost(item, rect);
      boxMoveState = {
        item,
        zone,
        ghost,
        offsetX: event.clientX - rect.left,
        offsetY: event.clientY - rect.top,
        dropTarget: null,
        dropPlacement: "",
        moved: false,
        previousPointerEvents: item.style.pointerEvents || "",
        previousWillChange: item.style.willChange || "",
      };
      item.classList.add("moving-box");
      zone.classList.add("move-zone-active");
      item.style.pointerEvents = "none";
      item.style.willChange = "auto";
      document.body.classList.add("moving-layout");
      try { item.setPointerCapture(event.pointerId); } catch (_) {}
    }
    function shouldInsertBefore(event, target, zone) {
      const rect = target.getBoundingClientRect();
      const display = getComputedStyle(zone).display;
      if (display.includes("grid")) {
        const y = event.clientY;
        if (y < rect.top + rect.height * 0.35) return true;
        if (y > rect.top + rect.height * 0.65) return false;
        return event.clientX < rect.left + rect.width / 2;
      }
      return event.clientY < rect.top + rect.height / 2;
    }
    function updateBoxMove(event) {
      if (!boxMoveState) return;
      event.preventDefault();
      moveBoxGhost(event);
      autoScrollBoxMove(event);
      const {item, zone} = boxMoveState;
      const hovered = document.elementFromPoint(event.clientX, event.clientY);
      const target = hovered && hovered.closest("[data-move-id]");
      if (!target || target === item || target.parentElement !== zone) {
        clearBoxDropMarker();
        return;
      }
      boxMoveState.moved = true;
      const placement = shouldInsertBefore(event, target, zone) ? "before" : "after";
      setBoxDropMarker(target, placement);
      if (placement === "before") zone.insertBefore(item, target);
      else zone.insertBefore(item, target.nextSibling);
    }
    function endBoxMove() {
      if (!boxMoveState) return;
      const {item, zone, moved, ghost} = boxMoveState;
      clearBoxDropMarker();
      item.classList.remove("moving-box");
      zone.classList.remove("move-zone-active");
      item.style.pointerEvents = boxMoveState.previousPointerEvents;
      item.style.willChange = boxMoveState.previousWillChange;
      if (ghost && ghost.parentElement) ghost.parentElement.removeChild(ghost);
      document.body.classList.remove("moving-layout");
      if (moved) writeBoxOrder(zone);
      boxMoveState = null;
      if (chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
    }
    function escapeHtml(value) {
      return String(value ?? "").replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
    }
    function displayText(value) {
      if (Array.isArray(value)) return value.map(displayText).filter(Boolean).join(", ");
      if (value && typeof value === "object") {
        const picked = value.claim ?? value.text ?? value.summary ?? value.thesis ?? value.headline ?? value.name ?? value.agent ?? value.role ?? "";
        if (picked) return displayText(picked);
        try { return JSON.stringify(value); } catch (_) { return String(value); }
      }
      return String(value ?? "");
    }
    function cleanDisplayText(value) {
      return displayText(value).replace(/\s*\[[^\]]+\]\s*$/g, "").trim();
    }
    function listHtml(items, options = {}) {
      if (!items || !items.length) return `<li>${escapeHtml(options.empty || "없음")}</li>`;
      return items.map(item => {
        const text = options.stripRefs ? cleanDisplayText(item) : displayText(item);
        return `<li>${escapeHtml(text || displayText(item))}</li>`;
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
    function confidenceText(value) {
      return typeof value === "number" ? `${Math.round(value * 100)}%` : "-";
    }
    function agentLabel(value) {
      const map = {
        market_analyst: "시장/수급/차트",
        news_sentiment_analyst: "뉴스/공시/심리",
        theme_peer_analyst: "테마/관련주",
        flow_analyst: "수급",
        macro_market_analyst: "시장/매크로",
        liquidity_analyst: "유동성",
        relative_strength_analyst: "상대강도",
        news_analyst: "뉴스",
        disclosure_analyst: "공시",
        catalyst_analyst: "재료",
        overhang_analyst: "오버행",
        theme_analyst: "테마",
        related_stock_analyst: "관련주",
        technical_analyst: "차트",
        strategy_analyst: "전략",
        after_hours_analyst: "시간외",
        fundamental_analyst: "실적/재무",
        data_quality_analyst: "데이터 검수",
        memory_analyst: "이전 기록"
      };
      return map[value] || value || "-";
    }
    function roleLabel(value) {
      const map = {aggressive: "공격", neutral: "중립", conservative: "보수", bull: "상방", bear: "하방"};
      return map[value] || value || "-";
    }
    function detailHtml(label, innerHtml) {
      return `<details class="detail-toggle"><summary>${escapeHtml(label)}</summary><div class="detail-body">${innerHtml}</div></details>`;
    }
    const compactAgentGroups = [
      {id: "market", label: "시장/수급/차트", sourceIds: ["market", "market_flow"]},
      {id: "news_sentiment", label: "뉴스/공시/심리", sourceIds: ["news_sentiment", "news_disclosure"]},
      {id: "theme_peer", label: "테마/관련주", sourceIds: ["theme_peer", "theme"]},
      {id: "strategy", label: "전략", sourceIds: ["strategy", "chart_strategy"]},
      {id: "fundamentals", label: "실적/품질", sourceIds: ["fundamentals", "company_quality"]},
    ];
    function sectionKey(section) {
      return String(section?.id || section?.label || "").trim();
    }
    function compactAgentSections(sections) {
      const rows = Array.isArray(sections) ? sections : [];
      const byKey = new Map(rows.map(section => [sectionKey(section), section]));
      const used = new Set();
      const grouped = compactAgentGroups.map(group => {
        const agents = [];
        const missing = [];
        let expected = 0;
        let present = 0;
        group.sourceIds.forEach(sourceId => {
          const section = byKey.get(sourceId);
          if (!section) return;
          used.add(sourceId);
          const sourceAgents = Array.isArray(section.agents) ? section.agents : [];
          const coverage = section.coverage || {};
          expected += Number.isFinite(Number(coverage.expected)) ? Number(coverage.expected) : sourceAgents.length;
          present += Number.isFinite(Number(coverage.present)) ? Number(coverage.present) : sourceAgents.length;
          if (Array.isArray(coverage.missing)) missing.push(...coverage.missing);
          agents.push(...sourceAgents);
        });
        return {id: group.id, label: group.label, agents, coverage: {expected, present, missing}};
      }).filter(section => section.agents.length || section.coverage.expected);
      const leftovers = rows.filter(section => !used.has(sectionKey(section)));
      return [...grouped, ...leftovers];
    }
    function agentSummaryHtml(agents, pending) {
      const summaries = agents
        .filter(report => report && report.summary)
        .slice(0, 2)
        .map(report => `<li>${escapeHtml(agentLabel(report.agent))}: ${escapeHtml(report.summary)}</li>`);
      if (summaries.length) return `<ul class="agent-section-summary">${summaries.join("")}</ul>`;
      return `<p class="agent-summary">${escapeHtml(pending ? "분석 중" : "요약 없음")}</p>`;
    }
    function agentEvidenceDetail(agents) {
      const reports = Array.isArray(agents) ? agents : [];
      const evidence = reports.flatMap(report => report.key_evidence || report.evidence || []);
      const risks = reports.flatMap(report => [...(report.risks || []), ...(report.unknowns || [])]);
      return detailHtml("근거 / 리스크 / 미확인 보기", `
        <div class="mini-title">근거</div>
        <ul class="mini-list">${listHtml(evidence, {stripRefs: true, empty: "근거 부족"})}</ul>
        <div class="mini-title">리스크/미확인</div>
        <ul class="mini-list">${listHtml(risks, {stripRefs: true, empty: "없음"})}</ul>
      `);
    }
    function renderAgentSections(sections, pending = false) {
      const rows = compactAgentSections(sections);
      $("agentSections").innerHTML = rows.length ? rows.map(section => {
        const agents = Array.isArray(section.agents) ? section.agents : [];
        const sectionId = resizeAttr(section.id || section.label || "분석");
        return `
          <div class="agent-section-card resizable-box" data-resize-id="agent-section-${sectionId}" data-move-id="agent-section-${sectionId}">
            <h3>${escapeHtml(section.label || section.id || "분석")}</h3>
            ${agentSummaryHtml(agents, pending)}
            ${agents.length
              ? agentEvidenceDetail(agents)
              : `<div class="empty-note">${escapeHtml(pending ? "분석 중" : "에이전트 결과 없음")}</div>`}
          </div>`;
      }).join("") : `<div class="empty-note">${escapeHtml(pending ? "분석 중" : "에이전트 결과 없음")}</div>`;
    }
    function relationLabel(value) {
      const map = {high: "강함", medium: "보통", low: "약함", unknown: "미확인"};
      return map[value] || value || "미확인";
    }
    function renderRelatedStocks(items, caveats = [], pending = false) {
      const rows = Array.isArray(items) ? items : [];
      const notes = Array.isArray(caveats) ? caveats : [];
      const noteHtml = notes.length
        ? `<article class="decision-card resizable-box resizable-card" data-resize-id="related-caveats" data-move-id="related-caveats"><h3>주의</h3><ul class="mini-list">${listHtml(notes, {stripRefs: true, empty: "없음"})}</ul></article>`
        : "";
      $("relatedStocks").innerHTML = rows.length ? rows.slice(0, 12).map(item => {
        const themes = Array.isArray(item.themes) ? item.themes : [];
        const relationText = relationLabel(item.relation_strength || item.strength);
        const code = item.symbol || item.code || "";
        const name = item.name || code || "관련주";
        const summary = item.summary || item.relationship || (themes.length ? `${themes.slice(0, 3).join(", ")} 공유` : "관련 후보");
        const reasons = item.why_related || item.reasons || item.reason || [];
        const risks = item.risks || [];
        const gaps = item.info_gaps || item.unknowns || [];
        return `
          <article class="decision-card resizable-box resizable-card" data-resize-id="related-${resizeAttr(code || name)}" data-move-id="related-${resizeAttr(code || name)}">
            <h3>${escapeHtml(name)}${code ? ` <span class="muted">${escapeHtml(code)}</span>` : ""}</h3>
            <div class="agent-section-meta">관계 강도 ${escapeHtml(relationText)}${item.relationship ? ` · ${escapeHtml(item.relationship)}` : ""}</div>
            <p class="agent-summary">${escapeHtml(cleanDisplayText(summary) || "관련 후보")}</p>
            ${detailHtml("관계 근거 / 리스크 / 미확인 보기", `
              <div class="mini-title">관계 근거</div>
              <ul class="mini-list">${listHtml(Array.isArray(reasons) ? reasons : [reasons], {stripRefs: true, empty: "근거 부족"})}</ul>
              <div class="mini-title">테마/섹터</div>
              <ul class="mini-list">${listHtml(themes, {stripRefs: true, empty: "테마 정보 없음"})}</ul>
              <div class="mini-title">리스크</div>
              <ul class="mini-list">${listHtml(risks, {stripRefs: true, empty: "개별 리스크 미분석"})}</ul>
              <div class="mini-title">미확인</div>
              <ul class="mini-list">${listHtml(gaps, {stripRefs: true, empty: "없음"})}</ul>
            `)}
          </article>`;
      }).join("") + noteHtml : `<div class="empty-note">${escapeHtml(pending ? "분석 중" : "관련주 후보 없음")}</div>`;
    }
    function debateCard(title, item, supportKeys = ["support", "key_evidence"], riskKeys = ["challenges", "key_risks"]) {
      const supports = supportKeys.flatMap(key => Array.isArray(item[key]) ? item[key] : []);
      const risks = riskKeys.flatMap(key => Array.isArray(item[key]) ? item[key] : []);
      return `
        <article class="decision-card resizable-box resizable-card" data-resize-id="debate-${resizeAttr(title)}" data-move-id="debate-${resizeAttr(title)}">
          <h3>${escapeHtml(title)}</h3>
          <div class="agent-section-meta">${escapeHtml(item.rating || item.role || "")} ${item.confidence !== undefined ? `· ${escapeHtml(confidenceText(item.confidence))}` : ""}</div>
          <p class="agent-summary">${escapeHtml(item.thesis || item.summary || "요약 없음")}</p>
          ${detailHtml("근거 / 반론 보기", `
            <div class="mini-title">근거</div>
            <ul class="mini-list">${listHtml(supports, {stripRefs: true, empty: "없음"})}</ul>
            <div class="mini-title">반론/리스크</div>
            <ul class="mini-list">${listHtml(risks, {stripRefs: true, empty: "없음"})}</ul>
          `)}
        </article>`;
    }
    function renderDebate(data, pending = false) {
      const debate = data.debate || {};
      const research = debate.research_manager || data.research_decision || {};
      const cards = [
        debateCard("상방 논리", debate.bull || {}, ["support"], ["challenges"]),
        debateCard("하방 논리", debate.bear || {}, ["support"], ["challenges"]),
        debateCard("1차 결론", research || {}, ["key_evidence"], ["key_risks", "conflicts"])
      ];
      const hasContent = [debate.bull, debate.bear, research].some(item => item && Object.keys(item).length);
      $("debatePanel").innerHTML = hasContent ? cards.join("") : `<div class="empty-note">${escapeHtml(pending ? "분석 중" : "토론 결과 없음")}</div>`;
    }
    function scenarioRow(label, value, empty = "-") {
      return `<div class="scenario-row resizable-box resizable-card" data-resize-id="scenario-${resizeAttr(label)}" data-move-id="scenario-${resizeAttr(label)}"><div class="k">${escapeHtml(label)}</div><div class="v">${escapeHtml(cleanDisplayText(value) || empty)}</div></div>`;
    }
    function renderTraderScenario(scenario, pending = false) {
      const item = scenario || {};
      const hasContent = Object.keys(item).length > 0;
      $("traderScenario").innerHTML = hasContent ? [
        scenarioRow("판단", item.action || item.final_action),
        detailHtml("진입/손절/목표/비중 상세 보기", [
          scenarioRow("진입 조건", item.entry_plan || item.entry_zone),
          scenarioRow("무효/손절", item.stop_loss || item.invalidation),
          scenarioRow("목표 논리", item.target_logic || item.target),
          scenarioRow("비중", item.position_size_logic || item.position_size)
        ].join(""))
      ].join("") : `<div class="empty-note">${escapeHtml(pending ? "분석 중" : "시나리오 없음")}</div>`;
    }
    function renderRiskReviews(reviews, pending = false) {
      const rows = Array.isArray(reviews) ? reviews : [];
      $("riskReviews").innerHTML = rows.length ? rows.map(item => `
        <article class="decision-card resizable-box resizable-card" data-resize-id="risk-${resizeAttr(item.role || "risk")}" data-move-id="risk-${resizeAttr(item.role || "risk")}">
          <h3>${escapeHtml(roleLabel(item.role))}</h3>
          <div class="agent-section-meta">위험도 ${escapeHtml(item.risk_level || "-")} · ${escapeHtml(confidenceText(item.confidence))}</div>
          ${detailHtml("차단 조건 / 주의 / 다음 확인 보기", `
            <div class="mini-title">차단 조건</div>
            <ul class="mini-list">${listHtml(item.blockers || [], {stripRefs: true, empty: "없음"})}</ul>
            <div class="mini-title">주의</div>
            <ul class="mini-list">${listHtml(item.cautions || [], {stripRefs: true, empty: "없음"})}</ul>
            <div class="mini-title">다음 확인</div>
            <ul class="mini-list">${listHtml(item.required_checks || [], {stripRefs: true, empty: "없음"})}</ul>
          `)}
        </article>`).join("") : `<div class="empty-note">${escapeHtml(pending ? "분석 중" : "리스크 검토 없음")}</div>`;
    }
    function renderDataQuality(data, pending = false) {
      const quality = data.data_quality || {};
      const failures = Array.isArray(data.llm_failures) ? data.llm_failures : [];
      const trace = Array.isArray(data.llm_trace) ? data.llm_trace : [];
      const failureTexts = failures.map(item => `${item.agent || "agent"}: ${item.error || ""}`);
      const hasContent = Object.keys(quality).length || failures.length || trace.length;
      $("dataQuality").innerHTML = hasContent ? [
        scenarioRow("품질 위험도", quality.risk_level || "-"),
        detailHtml("누락 / 경고 / 실행 기록 보기", [
          `<div class="scenario-row resizable-box resizable-card" data-resize-id="quality-missing" data-move-id="quality-missing"><div class="k">누락</div><ul class="mini-list">${listHtml(quality.missing || [], {stripRefs: true, empty: "없음"})}</ul></div>`,
          `<div class="scenario-row resizable-box resizable-card" data-resize-id="quality-warnings" data-move-id="quality-warnings"><div class="k">경고</div><ul class="mini-list">${listHtml(quality.warnings || [], {stripRefs: true, empty: "없음"})}</ul></div>`,
          `<div class="scenario-row resizable-box resizable-card" data-resize-id="quality-notes" data-move-id="quality-notes"><div class="k">노트</div><ul class="mini-list">${listHtml(quality.notes || [], {stripRefs: true, empty: "없음"})}</ul></div>`,
          `<div class="scenario-row resizable-box resizable-card" data-resize-id="quality-llm-failures" data-move-id="quality-llm-failures"><div class="k">LLM 실패</div><ul class="mini-list">${listHtml(failureTexts, {stripRefs: true, empty: "없음"})}</ul></div>`,
          scenarioRow("Trace", trace.join(" → "), "-")
        ].join(""))
      ].join("") : `<div class="empty-note">${escapeHtml(pending ? "분석 중" : "품질 기록 없음")}</div>`;
    }
    function renderSupply(items, pending = false) {
      const rows = items && items.length ? items : [
        {label: "프로그램", verdict: pending ? "분석 중" : "확인 부족", tone: "missing", display: pending ? "분석 중" : "확인 부족"},
        {label: "외국인", verdict: pending ? "분석 중" : "확인 부족", tone: "missing", display: pending ? "분석 중" : "확인 부족"},
        {label: "기관", verdict: pending ? "분석 중" : "확인 부족", tone: "missing", display: pending ? "분석 중" : "확인 부족"},
        {label: "개인", verdict: pending ? "분석 중" : "확인 부족", tone: "missing", display: pending ? "분석 중" : "확인 부족"}
      ];
      $("supplyCards").innerHTML = rows.map(row => `
        <div class="supply-card ${escapeHtml(row.tone || "missing")} resizable-box resizable-card" data-resize-id="supply-${resizeAttr(row.label)}" data-move-id="supply-${resizeAttr(row.label)}">
          <div class="supply-head">
            <span class="supply-label">${escapeHtml(row.label)}</span>
            <span class="supply-verdict">${escapeHtml(row.verdict)}</span>
          </div>
          <div class="supply-display">${escapeHtml(row.display || "확인 필요")}</div>
        </div>`).join("");
    }
    function yyyymmddToInput(value) {
      const digits = String(value || "").replace(/\D/g, "");
      if (digits.length !== 8) return "";
      return `${digits.slice(0, 4)}-${digits.slice(4, 6)}-${digits.slice(6, 8)}`;
    }
    function inputToYyyymmdd(value) {
      return String(value || "").replace(/\D/g, "");
    }
    function todayInputValue() {
      const d = new Date();
      const p = n => String(n).padStart(2, "0");
      return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
    }
    const supplyHistoryLabels = ["프로그램", "외국인", "기관", "개인"];
    function supplyHistoryDateLabel(day) {
      const ymd = yyyymmddToInput(day.as_of_date || day.requested_date || "");
      return ymd ? ymd.slice(5).replace("-", "/") : String(day.as_of_date || day.requested_date || "-");
    }
    function supplyHistoryBaseLabel(value) {
      return String(value || "").replace(/\s*\([^)]*\)\s*$/, "").trim();
    }
    function supplyHistoryCell(day, label) {
      if (day.ok === false) {
        return {display: "실패", tone: "bad", title: day.error || "수급 조회 실패"};
      }
      const summary = Array.isArray(day.supply_summary) ? day.supply_summary : [];
      const row = summary.find(item => supplyHistoryBaseLabel(item.label) === label) || {};
      const notes = Array.isArray(row.notes) ? row.notes.filter(Boolean) : [];
      return {
        display: row.display || "-",
        tone: row.tone || "missing",
        title: [row.verdict, ...notes].filter(Boolean).join(" · ")
      };
    }
    function supplyHistoryFontForWidth(width) {
      const base = Number(width) / 58;
      return Math.round(Math.max(8.2, Math.min(12, base)) * 100) / 100;
    }
    function setSupplyHistoryFont(panel, value) {
      const next = `${Math.round(Number(value) * 100) / 100}px`;
      if (panel.style.getPropertyValue("--supply-history-font") !== next) {
        panel.style.setProperty("--supply-history-font", next);
      }
    }
    function fitSupplyHistoryTable() {
      const panel = $("supplyHistoryPanel");
      const wrap = $("supplyHistoryCards");
      if (!panel || !wrap) return;
      const table = wrap.querySelector(".supply-history-table");
      if (!table) {
        if (panel.style.getPropertyValue("--supply-history-font")) panel.style.removeProperty("--supply-history-font");
        return;
      }
      const available = Math.max(1, wrap.clientWidth || wrap.getBoundingClientRect().width || 1);
      const base = supplyHistoryFontForWidth(available);
      setSupplyHistoryFont(panel, base);

      const previousWidth = table.style.width;
      const previousMinWidth = table.style.minWidth;
      const previousLayout = table.style.tableLayout;
      table.style.width = "max-content";
      table.style.minWidth = "0";
      table.style.tableLayout = "auto";
      const naturalWidth = Math.max(table.scrollWidth, table.getBoundingClientRect().width);
      table.style.width = previousWidth;
      table.style.minWidth = previousMinWidth;
      table.style.tableLayout = previousLayout;

      if (naturalWidth > available) {
        const fitted = Math.max(8.2, Math.min(base, (base * available * .98) / naturalWidth));
        setSupplyHistoryFont(panel, fitted);
      }
    }
    function scheduleSupplyHistoryFit() {
      if (supplyHistoryFitFrame) cancelAnimationFrame(supplyHistoryFitFrame);
      if (supplyHistoryFitTimer) clearTimeout(supplyHistoryFitTimer);
      const runFit = () => {
        if (supplyHistoryFitFrame) cancelAnimationFrame(supplyHistoryFitFrame);
        if (supplyHistoryFitTimer) clearTimeout(supplyHistoryFitTimer);
        supplyHistoryFitFrame = 0;
        supplyHistoryFitTimer = 0;
        fitSupplyHistoryTable();
      };
      if ("requestAnimationFrame" in window) {
        supplyHistoryFitFrame = requestAnimationFrame(runFit);
        supplyHistoryFitTimer = setTimeout(runFit, 80);
      } else {
        supplyHistoryFitTimer = setTimeout(runFit, 0);
      }
    }
    const supplyHistoryResizeObserver = "ResizeObserver" in window
      ? new ResizeObserver(scheduleSupplyHistoryFit)
      : null;
    function renderSupplyHistoryRows(items) {
      const rows = Array.isArray(items) ? items : [];
      if (!rows.length) {
        $("supplyHistoryCards").innerHTML = "";
        scheduleSupplyHistoryFit();
        return;
      }
      const head = supplyHistoryLabels.map(label => `<th>${escapeHtml(label)}</th>`).join("");
      const body = rows.map(day => `
        <tr>
          <th scope="row" title="${escapeHtml(yyyymmddToInput(day.as_of_date || day.requested_date || "") || day.as_of_date || day.requested_date || "-")}">${escapeHtml(supplyHistoryDateLabel(day))}</th>
          ${supplyHistoryLabels.map(label => {
            const cell = supplyHistoryCell(day, label);
            return `<td class="supply-history-value ${escapeHtml(cell.tone)}" title="${escapeHtml(cell.title || "")}">${escapeHtml(cell.display)}</td>`;
          }).join("")}
        </tr>`).join("");
      $("supplyHistoryCards").innerHTML = `
        <table class="supply-history-table" aria-label="최근 2주 수급 표">
          <thead><tr><th>날짜</th>${head}</tr></thead>
          <tbody>${body}</tbody>
        </table>`;
      scheduleSupplyHistoryFit();
    }
    function setSupplyHistoryStatus(text, tone = "") {
      const status = $("supplyHistoryStatus");
      status.textContent = text || "";
      status.className = `supply-history-status ${tone || ""}`.trim();
    }
    async function loadSupplyHistory() {
      const symbol = currentSupplySymbol;
      if (!symbol) {
        setSupplyHistoryStatus("종목 분석 후 최근 2주 수급을 확인할 수 있습니다.", "error");
        return;
      }
      const historyKey = `${symbol}:14`;
      if (historyKey === lastSupplyHistoryKey && $("supplyHistoryCards").children.length) {
        return;
      }
      if (historyKey === supplyHistoryInFlightKey) {
        return;
      }
      supplyHistoryInFlightKey = historyKey;
      lastSupplyHistoryKey = historyKey;
      renderSupplyHistoryRows([]);
      setSupplyHistoryStatus("최근 2주 수급 미리 조회 중...");
      try {
        const res = await fetch(`/api/supply/recent?symbol=${encodeURIComponent(symbol)}&days=14&ts=${Date.now()}`);
        const data = await res.json();
        if (!res.ok || data.error) throw new Error(data.error || "수급 조회 실패");
        if (currentSupplySymbol !== symbol || lastSupplyHistoryKey !== historyKey) return;
        const items = data.items || [];
        renderSupplyHistoryRows(items);
        const failCount = items.filter(item => item.ok === false).length;
        const okCount = items.length - failCount;
        setSupplyHistoryStatus(`최근 2주 영업일 ${okCount}건 확인${failCount ? ` · 실패 ${failCount}건` : ""}`);
      } catch (err) {
        if (currentSupplySymbol !== symbol) return;
        renderSupplyHistoryRows([]);
        lastSupplyHistoryKey = "";
        setSupplyHistoryStatus(err && err.message ? err.message : "수급 조회 실패", "error");
      } finally {
        if (supplyHistoryInFlightKey === historyKey) supplyHistoryInFlightKey = "";
      }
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
    const chartSettings = {volume: true, crosshair: true, logScale: false, visibleCount: "300"};
    maWindows.forEach(windowSize => {
      chartSettings[`ma${windowSize}`] = defaultMaWindows.has(windowSize);
    });
    let chartDrag = null;
    let chartVolumeRatio = 0.22;
    let chartVolumeResizeDrag = null;
    let currentChartSymbol = "";
    let currentSupplySymbol = "";
    let currentSupplyAsOfDate = "";
    let lastSupplyHistoryKey = "";
    let supplyHistoryInFlightKey = "";
    let chartTickTimer = null;
    let chartSyncTimer = null;
    let chartTickInFlight = false;
    let chartSyncInFlight = false;
    let lastChartTick = null;
    let selectedMinuteScope = "5";
    let selectedDailyScope = "1";
    let selectedChartVenue = "SOR";
    let uiStateSaveTimer = null;
    let snapshotSaveTimer = null;
    let restoredUiState = null;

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
      chartSettings.logScale = $("chartLogScale").checked;
      chartSettings.visibleCount = $("chartVisible").value || "120";
      updateMaMenuText();
      updateChartVisibleMenuText();
    }
    function selectedMaLabels() {
      return maWindows.filter(windowSize => $(`chartMA${windowSize}`).checked).map(windowSize => `MA${windowSize}`);
    }
    function updateMaMenuText() {
      $("chartMaMenuText").textContent = "이동평균선";
    }
    function placeFloatingMenu(menu, button, align = "left") {
      const rect = button.getBoundingClientRect();
      const width = menu.offsetWidth || menu.getBoundingClientRect().width || 140;
      const height = Math.min(menu.scrollHeight || menu.offsetHeight || 240, window.innerHeight - 16);
      const topBelow = rect.bottom + 5;
      const top = topBelow + height <= window.innerHeight - 8 ? topBelow : Math.max(8, rect.top - height - 5);
      const rawLeft = align === "right" ? rect.right - width : rect.left;
      const left = Math.max(8, Math.min(window.innerWidth - width - 8, rawLeft));
      menu.style.left = `${left}px`;
      menu.style.top = `${top}px`;
    }
    function setMaMenuOpen(open) {
      $("chartMaOptions").classList.toggle("hidden", !open);
      $("chartMaMenuButton").setAttribute("aria-expanded", String(open));
      if (open) placeFloatingMenu($("chartMaOptions"), $("chartMaMenuButton"));
    }
    function updateChartVisibleMenuText() {
      $("chartVisibleMenuText").textContent = "차트 표시";
      document.querySelectorAll("[data-visible-count]").forEach(button => {
        const selected = button.dataset.visibleCount === chartSettings.visibleCount;
        button.classList.toggle("is-selected", selected);
        button.setAttribute("aria-checked", String(selected));
      });
    }
    function setChartVisibleMenuOpen(open) {
      $("chartVisibleOptions").classList.toggle("hidden", !open);
      $("chartVisibleMenuButton").setAttribute("aria-expanded", String(open));
      if (open) placeFloatingMenu($("chartVisibleOptions"), $("chartVisibleMenuButton"), "right");
    }
    function selectChartVisible(value) {
      const next = ["120", "240", "300", "600", "all"].includes(String(value || "")) ? String(value) : "300";
      $("chartVisible").value = next;
      readChartSettings();
      setChartVisibleMenuOpen(false);
      scheduleSaveUiState();
      resetChartView(activeChartPeriod);
    }
    function chartVolumeHeightBounds(H, pad) {
      const max = Math.max(48, H - pad.bottom - 16 - pad.top - 120);
      const min = Math.min(max, 72);
      return {min, max};
    }
    function chartVolumeHeight(H, pad) {
      const {min, max} = chartVolumeHeightBounds(H, pad);
      return Math.max(min, Math.min(max, H * chartVolumeRatio));
    }
    function setChartVolumeHeight(H, pad, height) {
      const {min, max} = chartVolumeHeightBounds(H, pad);
      const next = Math.max(min, Math.min(max, height));
      chartVolumeRatio = next / Math.max(1, H);
      scheduleSaveUiState();
    }
    function updateChartVolumeResizeHandle(state = null) {
      const handle = $("chartVolumeResize");
      if (!handle) return;
      const visible = Boolean(state && chartSettings.volume && Number.isFinite(state.volumeSeparatorY));
      handle.classList.toggle("is-visible", visible);
      if (!visible) return;
      handle.style.left = `${state.pad.left}px`;
      handle.style.right = `${state.pad.right}px`;
      handle.style.top = `${state.volumeSeparatorY}px`;
      handle.setAttribute("aria-valuemin", String(Math.round(state.volumeBounds.min)));
      handle.setAttribute("aria-valuemax", String(Math.round(state.volumeBounds.max)));
      handle.setAttribute("aria-valuenow", String(Math.round(state.volH)));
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
      if (!currentChartSymbol) {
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
    function detailStateKey(detail, index) {
      if (!detail) return `detail-${index}`;
      return detail.id
        || detail.dataset.resizeId
        || detail.dataset.moveId
        || (detail.querySelector("summary") && detail.querySelector("summary").textContent.trim())
        || `detail-${index}`;
    }
    function collectDetailsState(root = document) {
      const state = {};
      root.querySelectorAll("details").forEach((detail, index) => {
        state[detailStateKey(detail, index)] = detail.open;
      });
      return state;
    }
    function restoreDetailsState(state = {}, root = document) {
      if (!state || typeof state !== "object") return;
      root.querySelectorAll("details").forEach((detail, index) => {
        const key = detailStateKey(detail, index);
        if (Object.prototype.hasOwnProperty.call(state, key)) detail.open = Boolean(state[key]);
      });
    }
    function collectUiState() {
      const ma = {};
      maWindows.forEach(windowSize => {
        const input = $(`chartMA${windowSize}`);
        if (input) ma[windowSize] = input.checked;
      });
      return {
        query: $("query").value || "",
        cache: $("cache").value || "false",
        llmModel: selectedLlmModel(),
        llmEffort: $("llmEffort").value || "low",
        chart: {
          crosshair: $("chartCrosshair").checked,
          volume: $("chartVolume").checked,
          logScale: $("chartLogScale").checked,
          visibleCount: $("chartVisible").value || chartSettings.visibleCount,
          ma,
          activePeriod: activeChartPeriod || "",
          minuteScope: selectedMinuteScope,
          dailyScope: selectedDailyScope,
          venue: selectedChartVenue,
          volumeRatio: chartVolumeRatio,
          views: Object.fromEntries(Object.entries(chartViews).map(([period, view]) => [period, {
            start: view.start,
            end: view.end,
            visiblePreset: view.visiblePreset,
            dataKey: view.dataKey,
            total: view.total
          }]))
        },
        details: collectDetailsState(),
        scroll: {x: window.scrollX || 0, y: window.scrollY || 0}
      };
    }
    function readUiState() {
      try {
        const parsed = JSON.parse(localStorage.getItem(uiStateKey) || "{}");
        return parsed && typeof parsed === "object" ? parsed : {};
      } catch (_) {
        return {};
      }
    }
    function saveUiStateNow() {
      try { localStorage.setItem(uiStateKey, JSON.stringify(collectUiState())); } catch (_) {}
    }
    function scheduleSaveUiState() {
      clearTimeout(uiStateSaveTimer);
      uiStateSaveTimer = setTimeout(saveUiStateNow, 180);
    }
    function restoreUiState(state = readUiState()) {
      restoredUiState = state || {};
      if (typeof restoredUiState.query === "string") $("query").value = restoredUiState.query;
      if (restoredUiState.cache && Array.from($("cache").options).some(option => option.value === restoredUiState.cache)) $("cache").value = restoredUiState.cache;
      restoreLlmModel(restoredUiState.llmModel || localStorage.getItem("krStockAgent.llmModel"));
      if (restoredUiState.llmEffort && ["minimal", "low", "medium", "high"].includes(restoredUiState.llmEffort)) $("llmEffort").value = restoredUiState.llmEffort;
      const chart = restoredUiState.chart || {};
      if (typeof chart.crosshair === "boolean") $("chartCrosshair").checked = chart.crosshair;
      if (typeof chart.volume === "boolean") $("chartVolume").checked = chart.volume;
      if (typeof chart.logScale === "boolean") $("chartLogScale").checked = chart.logScale;
      if (chart.visibleCount && Array.from($("chartVisible").options).some(option => option.value === chart.visibleCount)) $("chartVisible").value = chart.visibleCount;
      maWindows.forEach(windowSize => {
        if (chart.ma && typeof chart.ma[windowSize] === "boolean") $(`chartMA${windowSize}`).checked = chart.ma[windowSize];
      });
      if (periodOrder.includes(chart.activePeriod)) activeChartPeriod = chart.activePeriod;
      if (minuteScopes.includes(String(chart.minuteScope || ""))) selectedMinuteScope = String(chart.minuteScope);
      if (dailyScopes.includes(String(chart.dailyScope || ""))) selectedDailyScope = String(chart.dailyScope);
      if (["SOR", "NXT", "KRX"].includes(String(chart.venue || "").toUpperCase())) selectedChartVenue = String(chart.venue).toUpperCase();
      if (Number.isFinite(Number(chart.volumeRatio)) && Number(chart.volumeRatio) > 0) chartVolumeRatio = Number(chart.volumeRatio);
      if (chart.views && typeof chart.views === "object") {
        Object.keys(chartViews).forEach(key => delete chartViews[key]);
        Object.entries(chart.views).forEach(([period, view]) => {
          if (view && typeof view === "object") chartViews[period] = {...view};
        });
      }
      readChartSettings();
      restoreDetailsState(restoredUiState.details || {});
    }
    function openSnapshotDb() {
      return new Promise((resolve, reject) => {
        if (!("indexedDB" in window)) {
          reject(new Error("indexedDB unavailable"));
          return;
        }
        const req = indexedDB.open(snapshotDbName, 1);
        req.onupgradeneeded = () => {
          req.result.createObjectStore(snapshotStoreName);
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error || new Error("snapshot DB open failed"));
      });
    }
    function snapshotRequest(mode, callback) {
      return openSnapshotDb().then(db => new Promise((resolve, reject) => {
        const tx = db.transaction(snapshotStoreName, mode);
        const store = tx.objectStore(snapshotStoreName);
        let request;
        try {
          request = callback(store);
        } catch (err) {
          reject(err);
          return;
        }
        tx.oncomplete = () => {
          db.close();
          resolve(request ? request.result : undefined);
        };
        tx.onerror = () => {
          db.close();
          reject(tx.error || new Error("snapshot transaction failed"));
        };
      }));
    }
    function compactChartForSnapshot(chart) {
      if (!chart || !chart.periods) return chart || {};
      const periods = {};
      Object.entries(chart.periods).forEach(([key, item]) => {
        periods[key] = {
          ...(item || {}),
          candles: Array.isArray(item && item.candles) ? item.candles.map(candle => {
            const {raw, ...rest} = candle || {};
            return rest;
          }) : []
        };
      });
      return {...chart, periods};
    }
    function compactAnalysisSnapshot(data) {
      if (!data || typeof data !== "object") return null;
      return {
        ...data,
        is_partial: false,
        job_status: "done",
        chart: compactChartForSnapshot(data.chart || {})
      };
    }
    function saveAnalysisSnapshotNow(data) {
      const compact = compactAnalysisSnapshot(data);
      if (!compact) return;
      snapshotRequest("readwrite", store => store.put({saved_at: Date.now(), data: compact}, analysisSnapshotKey)).catch(() => {});
    }
    function scheduleSaveAnalysisSnapshot(data) {
      clearTimeout(snapshotSaveTimer);
      snapshotSaveTimer = setTimeout(() => saveAnalysisSnapshotNow(data), 250);
    }
    function loadAnalysisSnapshot() {
      return snapshotRequest("readonly", store => store.get(analysisSnapshotKey))
        .then(record => record && record.data ? record.data : null)
        .catch(() => null);
    }
    async function restoreAnalysisSnapshot() {
      const saved = await loadAnalysisSnapshot();
      if (!saved) return;
      render(saved);
      restoreUiState(restoredUiState || readUiState());
      const scroll = (restoredUiState && restoredUiState.scroll) || {};
      if (Number.isFinite(Number(scroll.y)) || Number.isFinite(Number(scroll.x))) {
        setTimeout(() => window.scrollTo(Number(scroll.x) || 0, Number(scroll.y) || 0), 0);
      }
    }
    function renderChart(chart, pending = false) {
      chartPayload = chart || {};
      window.chartPayload = chartPayload;
      const keys = chartPeriods(chartPayload);
      const panel = $("chartPanel");
      const empty = $("chartEmpty");
      if (!keys.length) {
        panel.classList.remove("hidden");
        empty.textContent = pending ? "차트 데이터 대기 중" : "종목 검색 후 차트 데이터 표시";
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
      updateChartVolumeResizeHandle(null);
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
      const volumeBounds = chartVolumeHeightBounds(H, pad);
      const volH = chartSettings.volume ? chartVolumeHeight(H, pad) : 0;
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
      const useLogScale = Boolean(chartSettings.logScale && Number.isFinite(minP) && Number.isFinite(maxP) && minP > 0 && maxP > 0);
      let axisMin = minP;
      let axisMax = maxP;
      if (useLogScale) {
        const logMin = Math.log(minP);
        const logMax = Math.log(maxP);
        const logRange = Math.max(logMax - logMin, 0.01);
        const logPad = Math.max(logRange * 0.08, 0.005);
        axisMin = logMin - logPad;
        axisMax = logMax + logPad;
      } else {
        const pPad = Math.max((maxP - minP) * 0.08, maxP * 0.005, 1);
        axisMin = minP - pPad;
        axisMax = maxP + pPad;
      }
      const maxVol = Math.max(...candles.map(c => Number(c.volume) || 0), 1);
      const step = plotW / Math.max(candles.length, 1);
      const bodyW = Math.max(2, Math.min(14, step * 0.62));
      const mapX = idx => pad.left + idx * step + step / 2;
      const axisRange = Math.max(axisMax - axisMin, 0.000001);
      const mapY = price => {
        const value = Number(price);
        if (!Number.isFinite(value) || (useLogScale && value <= 0)) return priceBottom;
        const mapped = useLogScale ? Math.log(value) : value;
        return priceTop + (axisMax - mapped) / axisRange * priceH;
      };
      const volTop = chartSettings.volume ? priceBottom + 18 : priceBottom;
      const volBottom = H - pad.bottom;
      const volumeSeparatorY = chartSettings.volume ? priceBottom + 9 : null;

      ctx.fillStyle = "#000";
      ctx.fillRect(0, 0, W, H);
      ctx.strokeStyle = "rgba(148,163,184,.16)";
      ctx.lineWidth = 1;
      ctx.font = "11px ui-sans-serif, system-ui";
      ctx.fillStyle = "#94a3b8";
      for (let i = 0; i <= 5; i++) {
        const y = priceTop + priceH * i / 5;
        const axisValue = axisMax - axisRange * i / 5;
        const price = useLogScale ? Math.exp(axisValue) : axisValue;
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
      chartDrawState = {candles, allCandles, view, mapX, mapY, minP, maxP, axisMin, axisMax, useLogScale, pad, W, H, priceTop, priceBottom, volTop, volBottom, volH, volumeBounds, volumeSeparatorY, step, plotW, period};
      updateChartVolumeResizeHandle(chartDrawState);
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
    function updateChartVolumeResize(event) {
      if (!chartVolumeResizeDrag || !chartDrawState) return;
      event.preventDefault();
      const rect = $("priceChart").getBoundingClientRect();
      const handleY = event.clientY - rect.top;
      const nextVolH = chartDrawState.H - chartDrawState.pad.bottom - 7 - handleY;
      setChartVolumeHeight(chartDrawState.H, chartDrawState.pad, nextVolH);
      $("chartTooltip").classList.add("hidden");
      if (chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
    }
    function beginChartVolumeResize(event) {
      if (!chartDrawState || !chartSettings.volume) return;
      event.preventDefault();
      event.stopPropagation();
      chartVolumeResizeDrag = true;
      $("chartVolumeResize").classList.add("is-dragging");
      updateChartVolumeResize(event);
    }
    function endChartVolumeResize() {
      if (!chartVolumeResizeDrag) return;
      chartVolumeResizeDrag = null;
      $("chartVolumeResize").classList.remove("is-dragging");
      scheduleSaveUiState();
    }
    function adjustChartVolumeHeight(delta) {
      if (!chartDrawState || !chartSettings.volume) return;
      setChartVolumeHeight(chartDrawState.H, chartDrawState.pad, chartDrawState.volH + delta);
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
      scheduleSaveUiState();
      drawChart(period);
    }
    function beginChartPan(event) {
      if (!chartDrawState || chartVolumeResizeDrag || event.button !== 0) return;
      event.preventDefault();
      const {view, step, period} = chartDrawState;
      chartDrag = {startX: event.clientX, view: {...view}, step: Math.max(1, step), period};
      $("priceChart").classList.add("dragging");
    }
    function handleChartMouseMove(event) {
      if (chartVolumeResizeDrag) return;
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
      scheduleSaveUiState();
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
      const nextSupplySymbol = stock.symbol || (Array.isArray(data.symbols) && data.symbols.length ? data.symbols[0] : "");
      const nextSupplyAsOfDate = data.as_of_date || "";
      if (nextSupplySymbol && (nextSupplySymbol !== currentSupplySymbol || (nextSupplyAsOfDate && nextSupplyAsOfDate !== currentSupplyAsOfDate))) {
        renderSupplyHistoryRows([]);
        lastSupplyHistoryKey = "";
        supplyHistoryInFlightKey = "";
        setSupplyHistoryStatus("최근 2주 수급 미리 조회 대기 중");
      }
      currentSupplySymbol = nextSupplySymbol || currentSupplySymbol;
      currentSupplyAsOfDate = nextSupplyAsOfDate || currentSupplyAsOfDate;
      if (currentSupplySymbol) loadSupplyHistory();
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
      renderAgentSections(data.agent_sections || [], pending);
      renderRelatedStocks(data.related_stocks || [], data.related_stock_caveats || [], pending);
      renderDebate(data, pending);
      renderTraderScenario(data.trader_scenario || {}, pending);
      renderRiskReviews(data.risk_reviews || [], pending);
      renderDataQuality(data, pending);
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
      installResizableBoxes(resultBox);
      installMovableZones(resultBox);
      fitAllBoxBounds(resultBox);
      restoreDetailsState((restoredUiState && restoredUiState.details) || {});
      scheduleSaveUiState();
      const hasSnapshotData = Boolean(stock.name || stock.symbol || (data.chart && chartPeriods(data.chart).length) || data.markdown);
      if (!pending && hasSnapshotData) scheduleSaveAnalysisSnapshot(data);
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
      currentSupplySymbol = "";
      currentSupplyAsOfDate = "";
      lastSupplyHistoryKey = "";
      supplyHistoryInFlightKey = "";
      renderSupplyHistoryRows([]);
      setSupplyHistoryStatus("종목 분석 후 최근 2주 수급을 자동으로 확인합니다.");
      lastChartTick = null;
      renderPending();
      setStatus("분석 중");
      try {
        const llmModel = selectedLlmModel();
        const llmEffort = $("llmEffort").value || "low";
        try { localStorage.setItem("krStockAgent.llmModel", llmModel); } catch (_) {}
        try { localStorage.setItem("krStockAgent.llmEffort", llmEffort); } catch (_) {}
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
            llm_model: llmModel,
            llm_reasoning_effort: llmEffort,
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
    try {
      restoredUiState = readUiState();
      restoreUiState(restoredUiState);
    } catch (_) {
      try {
        const savedModel = localStorage.getItem("krStockAgent.llmModel");
        restoreLlmModel(savedModel);
        const savedEffort = localStorage.getItem("krStockAgent.llmEffort");
        if (savedEffort && ["minimal", "low", "medium", "high"].includes(savedEffort)) $("llmEffort").value = savedEffort;
      } catch (_) {}
    }
    restoreDashboardSideWidth();
    renderIdle();
    try { restoreUiState(restoredUiState || readUiState()); } catch (_) {}
    restoreAnalysisSnapshot();
    installResizableBoxes(document);
    installMovableZones(document);
    fitAllBoxBounds(document);
    document.addEventListener("input", event => {
      if (event.target && event.target.id === "query") scheduleSaveUiState();
    }, true);
    document.addEventListener("change", scheduleSaveUiState, true);
    document.addEventListener("toggle", event => {
      if (event.target && event.target.tagName === "DETAILS") scheduleSaveUiState();
    }, true);
    window.addEventListener("scroll", scheduleSaveUiState, {passive: true});
    window.addEventListener("beforeunload", saveUiStateNow);
    $("priceChart").addEventListener("mousemove", handleChartMouseMove);
    $("priceChart").addEventListener("mouseleave", leaveChart);
    $("priceChart").addEventListener("wheel", zoomChartWheel, {passive: false});
    $("priceChart").addEventListener("mousedown", beginChartPan);
    window.addEventListener("mouseup", endChartPan);
    $("chartVolumeResize").addEventListener("pointerdown", beginChartVolumeResize);
    $("chartVolumeResize").addEventListener("keydown", event => {
      if (event.key === "ArrowUp" || event.key === "ArrowDown") {
        event.preventDefault();
        adjustChartVolumeHeight(event.key === "ArrowUp" ? 16 : -16);
      }
    });
    [...maWindows.map(windowSize => `chartMA${windowSize}`), "chartVolume", "chartCrosshair", "chartLogScale"].forEach(id => {
      $(id).addEventListener("change", () => {
        readChartSettings();
        $("chartTooltip").classList.add("hidden");
        if (chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
      });
    });
    updateMaMenuText();
    updateChartVisibleMenuText();
    $("chartMaMenuButton").addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      setMaMenuOpen($("chartMaOptions").classList.contains("hidden"));
    });
    $("chartMaOptions").addEventListener("click", event => event.stopPropagation());
    $("chartVisibleMenuButton").addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      setChartVisibleMenuOpen($("chartVisibleOptions").classList.contains("hidden"));
    });
    $("chartVisibleOptions").addEventListener("click", event => {
      const button = event.target.closest("[data-visible-count]");
      if (!button) return;
      event.preventDefault();
      event.stopPropagation();
      selectChartVisible(button.dataset.visibleCount);
    });
    window.addEventListener("click", event => {
      if (!$("chartMaMenu").contains(event.target)) setMaMenuOpen(false);
      if (!$("chartVisibleMenu").contains(event.target)) setChartVisibleMenuOpen(false);
    });
    window.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        setMaMenuOpen(false);
        setChartVisibleMenuOpen(false);
      }
    });
    $("chartPeriodSelect").addEventListener("change", event => selectChartPeriod(event.target.value));
    $("chartScopeSelect").addEventListener("change", event => selectChartScope(event.target.value));
    $("chartVisible").addEventListener("change", () => {
      readChartSettings();
      resetChartView(activeChartPeriod);
    });
    $("chartReset").addEventListener("click", () => resetChartView(activeChartPeriod));
    window.addEventListener("resize", () => {
      const current = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--dashboard-side-width"));
      if (Number.isFinite(current)) applyDashboardSideWidth(current, true);
      fitAllBoxBounds(document);
      scheduleSupplyHistoryFit();
      if (chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
    });
    $("layoutResizeHandle").addEventListener("pointerdown", beginDashboardResize);
    window.addEventListener("pointermove", updateDashboardResize);
    window.addEventListener("pointerup", endDashboardResize);
    window.addEventListener("pointercancel", endDashboardResize);
    window.addEventListener("pointermove", updateBoxResize);
    window.addEventListener("pointerup", endBoxResize);
    window.addEventListener("pointercancel", endBoxResize);
    window.addEventListener("pointermove", updateBoxMove);
    window.addEventListener("pointerup", endBoxMove);
    window.addEventListener("pointercancel", endBoxMove);
    window.addEventListener("pointermove", updateChartVolumeResize);
    window.addEventListener("pointerup", endChartVolumeResize);
    window.addEventListener("pointercancel", endChartVolumeResize);
    $("layoutResizeHandle").addEventListener("dblclick", resetDashboardSideWidth);
    $("layoutResizeHandle").addEventListener("keydown", event => {
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        const current = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--dashboard-side-width"));
        const delta = event.key === "ArrowLeft" ? 24 : -24;
        applyDashboardSideWidth((Number.isFinite(current) ? current : 440) + delta, true);
      }
      if (event.key === "Home") {
        event.preventDefault();
        resetDashboardSideWidth();
      }
    });
    $("supplyHistoryPanel").addEventListener("toggle", () => {
      if (!$("supplyHistoryPanel").open) return;
      scheduleSupplyHistoryFit();
      if (!currentSupplySymbol) {
        setSupplyHistoryStatus("종목 분석 후 최근 2주 수급을 확인할 수 있습니다.");
      }
    });
    if (supplyHistoryResizeObserver) {
      supplyHistoryResizeObserver.observe($("supplyHistoryPanel"));
      supplyHistoryResizeObserver.observe($("supplyHistoryCards"));
    }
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
        if path == "/api/supply/history":
            params = parse_qs(parsed.query)
            symbol = str((params.get("symbol") or [""])[0]).strip()
            as_of_date = str((params.get("as_of_date") or params.get("date") or [""])[0]).strip()
            try:
                self._send_json(HTTPStatus.OK, build_supply_history_payload(symbol, as_of_date))
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - 실제 API/환경 의존
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})
            return
        if path == "/api/supply/recent":
            params = parse_qs(parsed.query)
            symbol = str((params.get("symbol") or [""])[0]).strip()
            days = str((params.get("days") or ["14"])[0]).strip()
            try:
                self._send_json(HTTPStatus.OK, build_supply_recent_payload(symbol, days=days))
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - 실제 API/환경 의존
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})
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
        if parsed.path not in {"/api/analyze", "/api/analyze/cancel"}:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            if not isinstance(body, dict):
                raise ValueError("JSON object가 필요합니다.")
            if parsed.path == "/api/analyze/cancel":
                job_id = str(body.get("job_id") or "").strip()
                if not job_id:
                    raise ValueError("job_id가 필요합니다.")
                job = cancel_ui_analysis_job(job_id)
                if not job:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "job을 찾지 못했습니다."})
                    return
                self._send_json(HTTPStatus.OK, job)
                return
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

