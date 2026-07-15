from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import socket
import ssl
import struct
import tempfile
import threading
import time
from importlib import import_module
from typing import Any, Iterable, assert_never
from urllib.parse import parse_qs, unquote_to_bytes, urlparse, urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

try:
    from .brief_summary import build_brief_summary
    from .main import build_response
    from .kr.search_router import resolve_search_route
    from .trading_journal import JournalEntryNotFound, JournalStorageError, JournalStore, default_journal_path
    from .trading_journal_assets import TRADING_JOURNAL_CSS, TRADING_JOURNAL_JS
    from .trading_journal_models import JournalValidationError, JournalValue
except ImportError:  # direct script execution
    build_brief_summary = import_module("brief_summary").build_brief_summary
    from main import build_response
    from kr.search_router import resolve_search_route
    from trading_journal import JournalEntryNotFound, JournalStorageError, JournalStore, default_journal_path
    from trading_journal_assets import TRADING_JOURNAL_CSS, TRADING_JOURNAL_JS
    from trading_journal_models import JournalValidationError, JournalValue


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18765
JOB_TTL_SECONDS = 60 * 30
JOB_POLL_INTERVAL_SECONDS = 1.0
KST = timezone(timedelta(hours=9))
TRADINGVIEW_HOST = "data.tradingview.com"
TRADINGVIEW_PATH = "/socket.io/websocket"
MARKET_INDEX_SPECS = {
    "kospi": {"label": "코스피200", "symbol": "KRX:KOSPI200", "color": "#60a5fa"},
    "kosdaq": {"label": "코스닥150", "symbol": "KRX:KOSDAQ150", "color": "#f97316"},
    "nasdaq": {"label": "나스닥", "symbol": "NASDAQ:IXIC", "color": "#22d3ee"},
}
MARKET_INDEX_RANGES = {"1d", "5d", "1mo", "3mo", "6mo", "1y", "2y"}
MARKET_INDEX_INTERVALS = {"1m", "5m", "15m", "60m", "1d", "1wk", "1mo"}
TRADINGVIEW_INTERVALS = {
    "1m": "1",
    "5m": "5",
    "15m": "15",
    "60m": "60",
    "1d": "D",
    "1wk": "W",
    "1mo": "M",
}
TRADINGVIEW_POINT_COUNTS = {
    "1m": 390,
    "5m": 390,
    "15m": 180,
    "60m": 180,
    "1d": 180,
    "1wk": 120,
    "1mo": 80,
}
MONTHLY_FALLBACK_WEEKLY_COUNT = 140
MARKET_INDEX_CACHE_TTL_SECONDS = 180
MARKET_INDEX_CACHE_MAX_STALE_SECONDS = 12 * 60 * 60
MARKET_INDEX_TICK_CACHE_TTL_SECONDS = 1.0
MARKET_INDEX_TICK_CACHE_MAX_STALE_SECONDS = 60.0
MARKET_INDEX_CACHE_PATH = Path(tempfile.gettempdir()) / "kr-stock-agent-market-index-cache.json"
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
_JOB_CANCEL_HANDLES: dict[str, Any] = {}
_CLIENT_LATEST_RUNS: dict[str, int] = {}
_CLIENT_ACTIVE_JOBS: dict[str, str] = {}
_MARKET_INDEX_CACHE: dict[str, dict[str, Any]] = {}
_MARKET_INDEX_CACHE_LOCK = threading.RLock()
_MARKET_INDEX_REFRESHING: set[str] = set()
_MARKET_INDEX_TICK_CACHE: dict[str, Any] = {}
_MARKET_INDEX_TICK_LOCK = threading.RLock()
TERMINAL_LIVE_CACHE_TTL_SECONDS = 45
_TERMINAL_LIVE_CACHE: dict[str, Any] = {"payload": None, "updated_at": 0.0, "refreshing": False, "error": ""}
_TERMINAL_LIVE_LOCK = threading.RLock()
_JOURNAL_STORE = JournalStore(default_journal_path())
NAVER_STOCK_QUOTE_TTL_SECONDS = 90
NAVER_STOCK_QUOTE_TIMEOUT_SECONDS = 4
NAVER_STOCK_QUOTE_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) KR-Stock-Agent/0.1"
_NAVER_STOCK_QUOTE_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
_NAVER_STOCK_QUOTE_LOCK = threading.RLock()
NAVER_STOCK_CODE_PATTERN = re.compile(r"[0-9A-Z]{6}")
INDUSTRY_FLOW_CACHE_TTL_SECONDS = 45
INDUSTRY_FLOW_MAX_BUSINESS_DAYS = 24
INDUSTRY_FLOW_COLUMNS = (
    ("individual", "개인", ("ind_netprps", "indv_netprps", "indv", "individual")),
    ("foreign", "외국인", ("frgnr_netprps", "for_netprps", "foreign", "frgnr")),
    ("institution_total", "기관계", ("orgn_netprps", "institution", "orgn")),
    ("finance_investment", "금융투자", ("sc_netprps", "fnnc_invt_netprps", "securities")),
    ("insurance", "보험", ("insrnc_netprps", "insurance")),
    ("investment_trust", "투신", ("invtrt_netprps", "investment_trust")),
    ("other_finance", "기타금융", ("jnsinkm_netprps", "etc_fnnc_netprps", "other_finance")),
    ("bank", "은행", ("bank_netprps", "bank")),
    ("pension", "연기금등", ("endw_netprps", "pension_netprps", "pension")),
    ("private_fund", "사모펀드", ("samo_fund_netprps", "private_fund")),
    ("nation", "국가", ("natn_netprps", "nation")),
    ("other_corporation", "기타법인", ("etc_corp_netprps", "other_corporation")),
)
INDUSTRY_FLOW_MARKETS = {
    "kospi": {"label": "KOSPI", "body": "0"},
    "kosdaq": {"label": "KOSDAQ", "body": "1"},
}
INDUSTRY_FLOW_EXCHANGES = {
    "unified": {"label": "통합", "body": "3"},
    "krx": {"label": "KRX", "body": "1"},
    "nxt": {"label": "NXT", "body": "2"},
}
_INDUSTRY_FLOW_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_INDUSTRY_FLOW_LOCK = threading.RLock()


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


def _has_hangul(text: str) -> bool:
    return any("\uac00" <= char <= "\ud7a3" for char in text)


def _decode_query_bytes(raw: bytes) -> list[str]:
    decoded: list[str] = []
    for encoding in ("utf-8", "cp949", "euc-kr"):
        try:
            text = raw.decode(encoding).strip()
        except UnicodeDecodeError:
            continue
        if text and "\ufffd" not in text and text not in decoded:
            decoded.append(text)
    return decoded


def _decode_query_component(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if "%" in text or "+" in text:
        raw = unquote_to_bytes(text.replace("+", " "))
        for decoded in _decode_query_bytes(raw):
            if _has_hangul(decoded):
                return decoded
        decoded_values = _decode_query_bytes(raw)
        if decoded_values:
            return decoded_values[0]
    if _has_hangul(text):
        return text
    for source_encoding in ("latin-1", "cp1252"):
        try:
            raw = text.encode(source_encoding)
        except UnicodeEncodeError:
            continue
        for decoded in _decode_query_bytes(raw):
            if _has_hangul(decoded):
                return decoded
    return text


def _query_text_param(raw_query: str, key: str) -> str:
    values = _query_text_params(raw_query, key)
    return values[0] if values else ""


def _query_text_params(raw_query: str, key: str) -> list[str]:
    values: list[str] = []
    for part in str(raw_query or "").split("&"):
        raw_name, separator, raw_value = part.partition("=")
        if separator and _decode_query_component(raw_name) == key:
            value = _decode_query_component(raw_value)
            if value:
                values.append(value)
    if values:
        return values
    params = parse_qs(raw_query)
    for raw in params.get(key) or []:
        value = _decode_query_component(raw)
        if value:
            values.append(value)
    return values


def _normalize_chart_minute_scope(value: Any, default: str = "5") -> str:
    text = str(value or default).strip()
    return text if text in {"1", "3", "5", "10", "15", "30", "45", "60"} else default


def _normalize_chart_daily_scope(value: Any, default: str = "1") -> str:
    text = str(value or default).strip()
    return text if text in {"1", "3", "5", "10"} else default


def _normalize_chart_visible_count(value: Any, default: str = "300") -> str:
    text = str(value or default).strip().lower()
    return text if text in {"30", "60", "120", "240", "300", "600", "all"} else default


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
    # Kiwoom은 음수를 이중 마이너스("--143308"), 양수를 "+2572635"로 부호를 붙여 내려준다.
    # 선행 부호를 정규화하지 않으면 float("--143308")가 실패해 순매도(음수) 값이 통째로 0으로 유실된다.
    # (예: ka90013 프로그램 순매도가 전부 0으로 표시되던 버그) — flow/common._to_int와 동일 규칙.
    sign = -1 if text.startswith("-") else 1
    text = text.lstrip("+-")
    if not text:
        return None
    try:
        return float(text) * sign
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


def build_chart_live_payload(symbol: Any, *, minute_scope: Any = "5", daily_scope: Any = "1", chart_venue: Any = "SOR", include_chart: bool = True, period: Any = "minute", chart_visible_count: Any = None) -> dict[str, Any]:
    """LLM 분석 없이 차트/현재가만 빠르게 갱신하는 UI 전용 조회."""

    clean_symbol = _clean_chart_symbol(symbol)
    if not clean_symbol:
        raise ValueError("symbol이 필요합니다.")
    scope = _normalize_chart_minute_scope(minute_scope)
    day_scope = _normalize_chart_daily_scope(daily_scope)
    venue = _normalize_chart_venue(chart_venue)
    visible_count = _normalize_chart_visible_count(chart_visible_count) if chart_visible_count not in (None, "") else None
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
        chart_bundle = fetch_kiwoom_chart_bundle(clean_symbol, client=client, periods=selected_periods, minute_scope=scope, daily_scope=day_scope, chart_venue=venue, max_candles=visible_count)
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
        "chart_visible_count": visible_count,
        "period": period_text if period_text in allowed_periods or period_text == "all" else "minute",
        "chart": chart_payload,
        "tick": tick,
        "warnings": list(dict.fromkeys(warnings)),
    }


def _normalize_market_index_range(value: Any, default: str = "6mo") -> str:
    text = str(value or default).strip().lower()
    return text if text in MARKET_INDEX_RANGES else default


def _normalize_market_index_interval(value: Any, default: str = "1d") -> str:
    text = str(value or default).strip().lower()
    return text if text in MARKET_INDEX_INTERVALS else default


def _index_time_label(timestamp: Any, interval: str) -> tuple[str, str]:
    try:
        dt = datetime.fromtimestamp(int(float(timestamp)), timezone.utc).astimezone(KST)
    except (TypeError, ValueError, OSError):
        text = str(timestamp or "")
        return text, text
    if interval in {"1m", "5m", "15m", "60m"}:
        return dt.strftime("%Y%m%d%H%M"), dt.strftime("%H:%M")
    time_key = dt.strftime("%Y%m%d")
    if interval == "1mo":
        return dt.strftime("%Y%m"), dt.strftime("%y/%m")
    if interval == "1wk":
        return time_key, dt.strftime("%m/%d")
    return time_key, dt.strftime("%m/%d")


def _round_index_value(value: Any) -> float | None:
    number = _to_number(value)
    return round(number, 2) if number is not None else None


def _tradingview_session_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def _tradingview_frame(payload: bytes, opcode: int = 1) -> bytes:
    first = 0x80 | opcode
    length = len(payload)
    mask = os.urandom(4)
    if length < 126:
        header = struct.pack("!BB", first, 0x80 | length)
    elif length < 65536:
        header = struct.pack("!BBH", first, 0x80 | 126, length)
    else:
        header = struct.pack("!BBQ", first, 0x80 | 127, length)
    masked = bytes(byte ^ mask[idx % 4] for idx, byte in enumerate(payload))
    return header + mask + masked


def _tradingview_send(sock: ssl.SSLSocket, text: str) -> None:
    sock.sendall(_tradingview_frame(text.encode("utf-8"), opcode=1))


def _tradingview_send_control(sock: ssl.SSLSocket, opcode: int, payload: bytes = b"") -> None:
    sock.sendall(_tradingview_frame(payload, opcode=opcode))


def _tradingview_read_exact(sock: ssl.SSLSocket, size: int, buffer: bytes) -> tuple[bytes, bytes]:
    while len(buffer) < size:
        chunk = sock.recv(4096)
        if not chunk:
            raise EOFError("TradingView websocket closed")
        buffer += chunk
    return buffer[:size], buffer[size:]


def _tradingview_recv(sock: ssl.SSLSocket, buffer: bytes) -> tuple[str, bytes]:
    header, buffer = _tradingview_read_exact(sock, 2, buffer)
    first, second = header
    opcode = first & 0x0F
    length = second & 0x7F
    if length == 126:
        extended, buffer = _tradingview_read_exact(sock, 2, buffer)
        length = struct.unpack("!H", extended)[0]
    elif length == 127:
        extended, buffer = _tradingview_read_exact(sock, 8, buffer)
        length = struct.unpack("!Q", extended)[0]
    mask = b""
    if second & 0x80:
        mask, buffer = _tradingview_read_exact(sock, 4, buffer)
    payload, buffer = _tradingview_read_exact(sock, length, buffer)
    if mask:
        payload = bytes(byte ^ mask[idx % 4] for idx, byte in enumerate(payload))
    if opcode == 8:
        raise EOFError("TradingView websocket closed")
    if opcode == 9:
        _tradingview_send_control(sock, 10, payload)
        return "", buffer
    if opcode != 1:
        return "", buffer
    return payload.decode("utf-8", errors="ignore"), buffer


def _tradingview_pack(method: str, params: list[Any]) -> str:
    payload = json.dumps({"m": method, "p": params}, separators=(",", ":"))
    return f"~m~{len(payload)}~m~{payload}"


def _tradingview_parse_messages(raw: str) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for part in re.split(r"~m~\d+~m~", raw):
        if not part or part.startswith("~h~"):
            continue
        try:
            message = json.loads(part)
        except json.JSONDecodeError:
            continue
        if isinstance(message, dict):
            messages.append(message)
    return messages


def _tradingview_connect(timeout: int) -> tuple[ssl.SSLSocket, bytes]:
    raw_sock = socket.create_connection((TRADINGVIEW_HOST, 443), timeout=timeout)
    sock = ssl.create_default_context().wrap_socket(raw_sock, server_hostname=TRADINGVIEW_HOST)
    sock.settimeout(timeout)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    request = (
        f"GET {TRADINGVIEW_PATH} HTTP/1.1\r\n"
        f"Host: {TRADINGVIEW_HOST}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "Origin: https://www.tradingview.com\r\n"
        "User-Agent: Mozilla/5.0 (kr-stock-agent)\r\n\r\n"
    )
    sock.sendall(request.encode("ascii"))
    response = b""
    while b"\r\n\r\n" not in response:
        response += sock.recv(4096)
    header, buffer = response.split(b"\r\n\r\n", 1)
    status_line = header.split(b"\r\n", 1)[0]
    if b" 101 " not in status_line:
        raise ConnectionError(status_line.decode("ascii", errors="ignore"))
    return sock, buffer


def _fetch_tradingview_raw_chart(symbol: str, *, interval: str, count: int, timeout: int = 15) -> dict[str, Any]:
    sock, buffer = _tradingview_connect(timeout)
    chart_session = _tradingview_session_id("cs")
    quote_session = _tradingview_session_id("qs")
    symbol_ref = "sds_sym_1"
    series_ref = "sds_1"
    raw_symbol = symbol.strip()
    commands = [
        ("set_auth_token", ["unauthorized_user_token"]),
        ("chart_create_session", [chart_session, ""]),
        ("quote_create_session", [quote_session]),
        (
            "quote_set_fields",
            [
                quote_session,
                "ch",
                "chp",
                "currency_code",
                "description",
                "exchange",
                "lp",
                "lp_time",
                "open_price",
                "prev_close_price",
                "short_name",
                "volume",
            ],
        ),
        ("quote_add_symbols", [quote_session, raw_symbol, {"flags": ["force_permission"]}]),
        ("resolve_symbol", [chart_session, symbol_ref, raw_symbol]),
        ("create_series", [chart_session, series_ref, "s1", symbol_ref, interval, count, ""]),
    ]
    try:
        for method, params in commands:
            _tradingview_send(sock, _tradingview_pack(method, params))
        deadline = time.monotonic() + timeout
        symbol_meta: dict[str, Any] = {}
        quote_meta: dict[str, Any] = {}
        while time.monotonic() < deadline:
            raw, buffer = _tradingview_recv(sock, buffer)
            if raw.startswith("~h~"):
                _tradingview_send(sock, raw)
                continue
            for message in _tradingview_parse_messages(raw):
                method = message.get("m")
                params = message.get("p") if isinstance(message.get("p"), list) else []
                if method == "symbol_error":
                    raise ValueError(f"TradingView symbol error: {raw_symbol}")
                if method == "symbol_resolved" and len(params) >= 3 and isinstance(params[2], dict):
                    symbol_meta = params[2]
                if method == "qsd" and len(params) >= 2 and isinstance(params[1], dict):
                    quote_meta = params[1]
                if method == "timescale_update" and len(params) >= 2 and isinstance(params[1], dict):
                    series = (params[1].get(series_ref) or {}).get("s")
                    if isinstance(series, list) and series:
                        return {"series": series, "symbol_meta": symbol_meta, "quote_meta": quote_meta}
        raise TimeoutError(f"TradingView chart timeout: {raw_symbol}")
    finally:
        try:
            sock.close()
        except Exception:
            pass


def _fetch_tradingview_quotes(symbols: list[str], *, timeout: int = 3) -> dict[str, dict[str, Any]]:
    sock, buffer = _tradingview_connect(timeout)
    quote_session = _tradingview_session_id("qs")
    commands: list[tuple[str, list[Any]]] = [
        ("set_auth_token", ["unauthorized_user_token"]),
        ("quote_create_session", [quote_session]),
        (
            "quote_set_fields",
            [
                quote_session,
                "ch",
                "chp",
                "currency_code",
                "description",
                "exchange",
                "lp",
                "lp_time",
                "open_price",
                "prev_close_price",
                "short_name",
                "volume",
            ],
        ),
    ]
    for symbol in symbols:
        commands.append(("quote_add_symbols", [quote_session, symbol]))
    try:
        for method, params in commands:
            _tradingview_send(sock, _tradingview_pack(method, params))
        deadline = time.monotonic() + timeout
        quotes: dict[str, dict[str, Any]] = {}
        expected = set(symbols)
        while time.monotonic() < deadline:
            raw, buffer = _tradingview_recv(sock, buffer)
            if raw.startswith("~h~"):
                _tradingview_send(sock, raw)
                continue
            for message in _tradingview_parse_messages(raw):
                if message.get("m") != "qsd":
                    continue
                params = message.get("p") if isinstance(message.get("p"), list) else []
                quote = params[1] if len(params) >= 2 and isinstance(params[1], dict) else {}
                symbol = str(quote.get("n") or "")
                if symbol and quote and symbol in expected:
                    current = quotes.setdefault(symbol, {"n": symbol, "v": {}})
                    current["s"] = quote.get("s") or current.get("s")
                    values = quote.get("v") if isinstance(quote.get("v"), dict) else {}
                    current_values = current.setdefault("v", {})
                    if isinstance(current_values, dict):
                        current_values.update(values)
                    for key, value in quote.items():
                        if key not in {"v", "n", "s"}:
                            current[key] = value
            if expected and all(_to_number((quotes.get(symbol, {}).get("v") or {}).get("lp")) is not None for symbol in expected):
                return quotes
        return quotes
    finally:
        try:
            sock.close()
        except Exception:
            pass


def _normalize_tradingview_quote(symbol: str, quote: dict[str, Any]) -> dict[str, Any]:
    values = quote.get("v") if isinstance(quote.get("v"), dict) else {}
    close = _round_index_value(values.get("lp"))
    previous_close = _round_index_value(values.get("prev_close_price"))
    change = _round_index_value(values.get("ch"))
    if change is None and close is not None and previous_close not in (None, 0):
        change = round(close - previous_close, 2)
    change_pct = _round_index_value(values.get("chp"))
    if change_pct is None and change is not None and previous_close not in (None, 0):
        change_pct = round((change / previous_close) * 100, 2)
    volume = _to_number(values.get("volume"))
    if volume is not None and abs(volume) > 10**30:
        volume = None
    time_key, label = _index_time_label(values.get("lp_time") or time.time(), "1m")
    return {
        "symbol": symbol,
        "exchange": values.get("exchange"),
        "currency": values.get("currency_code"),
        "status": quote.get("s") or "ok",
        "summary": {
            "latest_time": time_key,
            "latest_label": label,
            "close": close,
            "previous_close": previous_close,
            "change": change,
            "change_pct": change_pct,
            "open": _round_index_value(values.get("open_price")),
            "volume": int(volume) if volume is not None else None,
        },
    }


def _normalize_tradingview_series(symbol: str, payload: dict[str, Any], *, interval: str) -> dict[str, Any]:
    rows = payload.get("series") if isinstance(payload.get("series"), list) else []
    symbol_meta = payload.get("symbol_meta") if isinstance(payload.get("symbol_meta"), dict) else {}
    quote_meta = payload.get("quote_meta") if isinstance(payload.get("quote_meta"), dict) else {}
    candles: list[dict[str, Any]] = []
    for row in rows:
        values = row.get("v") if isinstance(row, dict) else None
        if not isinstance(values, list) or len(values) < 5:
            continue
        close = _round_index_value(values[4])
        if close is None:
            continue
        open_price = _round_index_value(values[1]) or close
        high_price = _round_index_value(values[2]) or max(open_price, close)
        low_price = _round_index_value(values[3]) or min(open_price, close)
        volume = _to_number(values[5] if len(values) > 5 else None)
        time_key, label = _index_time_label(values[0], interval)
        candles.append(
            {
                "time": time_key,
                "label": label,
                "open": open_price,
                "high": high_price,
                "low": low_price,
                "close": close,
                "volume": int(volume) if volume is not None else None,
            }
        )
    meta_previous_close = _round_index_value((quote_meta.get("v") or {}).get("prev_close_price"))
    latest_close = candles[-1]["close"] if candles else _round_index_value((quote_meta.get("v") or {}).get("lp"))
    prior_close = candles[-2]["close"] if len(candles) > 1 else meta_previous_close
    change = round(latest_close - prior_close, 2) if latest_close is not None and prior_close not in (None, 0) else None
    change_pct = round((change / prior_close) * 100, 2) if change is not None and prior_close not in (None, 0) else None
    return {
        "symbol": symbol,
        "exchange": symbol_meta.get("exchange") or (quote_meta.get("v") or {}).get("exchange"),
        "market_state": symbol_meta.get("session"),
        "currency": symbol_meta.get("currency_code") or (quote_meta.get("v") or {}).get("currency_code"),
        "candles": candles,
        "summary": {
            "latest_label": candles[-1]["label"] if candles else "",
            "close": latest_close,
            "previous_close": prior_close,
            "change": change,
            "change_pct": change_pct,
            "candle_count": len(candles),
        },
    }


def _monthly_label(month_key: str) -> str:
    try:
        return datetime.strptime(month_key, "%Y%m").strftime("%y/%m")
    except ValueError:
        return month_key


def _aggregate_index_chart_to_monthly(chart: dict[str, Any]) -> dict[str, Any]:
    buckets: dict[str, dict[str, Any]] = {}
    for candle in chart.get("candles") or []:
        if not isinstance(candle, dict):
            continue
        month_key = str(candle.get("time") or "")[:6]
        close = _round_index_value(candle.get("close"))
        if len(month_key) != 6 or close is None:
            continue
        open_price = _round_index_value(candle.get("open")) or close
        high_price = _round_index_value(candle.get("high")) or max(open_price, close)
        low_price = _round_index_value(candle.get("low")) or min(open_price, close)
        volume = _to_number(candle.get("volume"))
        if month_key not in buckets:
            buckets[month_key] = {
                "time": month_key,
                "label": _monthly_label(month_key),
                "open": open_price,
                "high": high_price,
                "low": low_price,
                "close": close,
                "volume": int(volume) if volume is not None else None,
            }
            continue
        bucket = buckets[month_key]
        bucket["high"] = max(bucket["high"], high_price)
        bucket["low"] = min(bucket["low"], low_price)
        bucket["close"] = close
        if volume is not None:
            bucket["volume"] = int((bucket.get("volume") or 0) + volume)
    candles = [buckets[key] for key in sorted(buckets)]
    latest_close = candles[-1]["close"] if candles else None
    prior_close = candles[-2]["close"] if len(candles) > 1 else None
    change = round(latest_close - prior_close, 2) if latest_close is not None and prior_close not in (None, 0) else None
    change_pct = round((change / prior_close) * 100, 2) if change is not None and prior_close not in (None, 0) else None
    return {
        **chart,
        "candles": candles,
        "summary": {
            "latest_label": candles[-1]["label"] if candles else "",
            "close": latest_close,
            "previous_close": prior_close,
            "change": change,
            "change_pct": change_pct,
            "candle_count": len(candles),
        },
        "aggregation": "weekly_to_monthly",
    }


def _fetch_tradingview_index_chart(symbol: str, *, range_: str, interval: str, timeout: int = 15, fetcher: Any = None) -> dict[str, Any]:
    tv_interval = TRADINGVIEW_INTERVALS.get(interval, "D")
    count = TRADINGVIEW_POINT_COUNTS.get(interval, 180)
    if fetcher is None:
        try:
            payload = _fetch_tradingview_raw_chart(symbol, interval=tv_interval, count=count, timeout=timeout)
        except Exception:
            if interval != "1mo":
                raise
            fallback_payload = _fetch_tradingview_raw_chart(symbol, interval="W", count=MONTHLY_FALLBACK_WEEKLY_COUNT, timeout=timeout)
            fallback_chart = _normalize_tradingview_series(symbol, fallback_payload, interval="1wk")
            return _aggregate_index_chart_to_monthly(fallback_chart)
    else:
        payload = fetcher(symbol=symbol, interval=tv_interval, count=count, range_=range_)
    return _normalize_tradingview_series(symbol, payload, interval=interval)


def build_market_index_chart_payload(*, range_: Any = "6mo", interval: Any = "1d", fetcher: Any = None) -> dict[str, Any]:
    chart_range = _normalize_market_index_range(range_)
    chart_interval = _normalize_market_index_interval(interval)
    def build_item(item_id: str, spec: dict[str, Any]) -> tuple[str, dict[str, Any], str | None]:
        try:
            chart = _fetch_tradingview_index_chart(str(spec["symbol"]), range_=chart_range, interval=chart_interval, fetcher=fetcher)
            return item_id, {
                "id": item_id,
                "label": spec["label"],
                "symbol": spec["symbol"],
                "color": spec["color"],
                **chart,
            }, None
        except Exception as exc:
            return item_id, {
                "id": item_id,
                "label": spec["label"],
                "symbol": spec["symbol"],
                "color": spec["color"],
                "candles": [],
                "summary": {},
                "status": "error",
            }, f"{spec['label']} 지수 차트 조회 실패: {type(exc).__name__}: {exc}"

    results: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    with ThreadPoolExecutor(max_workers=len(MARKET_INDEX_SPECS)) as executor:
        futures = [executor.submit(build_item, item_id, spec) for item_id, spec in MARKET_INDEX_SPECS.items()]
        for future in futures:
            item_id, item, warning = future.result()
            results[item_id] = item
            if warning:
                warnings.append(warning)
    items = [results[item_id] for item_id in MARKET_INDEX_SPECS]
    return {
        "source": "tradingview_chart",
        "range": chart_range,
        "interval": chart_interval,
        "items": items,
        "warnings": warnings,
        "collected_at": datetime.now(KST).replace(microsecond=0).isoformat(),
    }


_CUSTOM_MARKET_SYMBOL_RE = re.compile(r"^[A-Z0-9]{1,16}:[A-Z0-9._-]{1,24}$")


def _normalize_custom_market_symbol(value: Any) -> str:
    text = str(value or "").strip().upper()
    return text if _CUSTOM_MARKET_SYMBOL_RE.match(text) else ""


def _custom_market_id(symbol: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", str(symbol or "")).strip("_").lower()
    return f"tv_{slug}"


def build_market_index_custom_payload(symbols: Any, *, range_: Any = "6mo", interval: Any = "1d", fetcher: Any = None) -> dict[str, Any]:
    """사용자가 추가한 TradingView 심볼들의 증시 차트를 조회한다(고정 지수와 별개)."""

    chart_range = _normalize_market_index_range(range_)
    chart_interval = _normalize_market_index_interval(interval)
    raw_list = symbols.split(",") if isinstance(symbols, str) else list(symbols or [])
    normalized: list[str] = []
    for raw in raw_list:
        symbol = _normalize_custom_market_symbol(raw)
        if symbol and symbol not in normalized:
            normalized.append(symbol)
    normalized = normalized[:8]

    def build_item(symbol: str) -> tuple[dict[str, Any], str | None]:
        item_id = _custom_market_id(symbol)
        try:
            chart = _fetch_tradingview_index_chart(symbol, range_=chart_range, interval=chart_interval, fetcher=fetcher)
            return {"id": item_id, "label": symbol, "symbol": symbol, "color": "#a3e635", "custom": True, **chart}, None
        except Exception as exc:  # pragma: no cover - 외부 API/환경 의존
            return (
                {"id": item_id, "label": symbol, "symbol": symbol, "color": "#a3e635", "custom": True, "candles": [], "summary": {}, "status": "error"},
                f"{symbol} 차트 조회 실패: {type(exc).__name__}: {exc}",
            )

    items: list[dict[str, Any]] = []
    warnings: list[str] = []
    if normalized:
        with ThreadPoolExecutor(max_workers=min(6, len(normalized))) as executor:
            for item, warning in executor.map(build_item, normalized):
                items.append(item)
                if warning:
                    warnings.append(warning)
    return {
        "source": "tradingview_chart_custom",
        "range": chart_range,
        "interval": chart_interval,
        "items": items,
        "warnings": warnings,
        "collected_at": datetime.now(KST).replace(microsecond=0).isoformat(),
    }


_MARKET_SYMBOL_RESOLVE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["symbol", "display_name", "kind", "confidence", "alternatives"],
    "properties": {
        "symbol": {"type": "string"},
        "display_name": {"type": "string"},
        "kind": {"type": "string"},
        "confidence": {"type": "number"},
        "alternatives": {"type": "array", "items": {"type": "string"}},
    },
}

_MARKET_SYMBOL_RESOLVE_RULES = (
    "사용자가 입력한 자유 텍스트(한국어/영어)를 해석해, 해당하는 TradingView 심볼을 'EXCHANGE:SYMBOL' 형식으로 반환한다.\n"
    "- 한국 종목: KRX:6자리코드 (삼성전자->KRX:005930, SK하이닉스->KRX:000660, 카카오->KRX:035720)\n"
    "- 한국 지수: 코스피->KRX:KOSPI, 코스닥->KRX:KOSDAQ, 코스피200->KRX:KOSPI200, 코스닥150->KRX:KOSDAQ150\n"
    "- 미국 종목: 나스닥 상장은 NASDAQ:티커(애플->NASDAQ:AAPL, 테슬라->NASDAQ:TSLA, 엔비디아->NASDAQ:NVDA), 뉴욕 상장은 NYSE:티커\n"
    "- 미국 지수: 나스닥종합->NASDAQ:IXIC, S&P500->SP:SPX, 다우->DJ:DJI\n"
    "- 기타 지수: 닛케이225->TSE:NI225, 항셍->HSI:HSI, 상해종합->SSE:000001\n"
    "- 환율: 달러원->FX_IDC:USDKRW, 유로달러->FX:EURUSD\n"
    "- 암호화폐: 비트코인->BINANCE:BTCUSDT, 이더리움->BINANCE:ETHUSDT\n"
    "가장 가능성 높은 하나를 symbol에, 그 외 후보를 alternatives 배열에 넣는다. 반드시 'EXCHANGE:SYMBOL' 형식만 쓴다."
)


def resolve_market_symbol_via_llm(query: Any, *, llm_client: Any = None) -> dict[str, Any]:
    """자유 텍스트(예: '애플', '삼성전자', '코스피')를 TradingView 심볼로 해석한다."""

    text = str(query or "").strip()
    if not text:
        raise ValueError("검색어가 필요합니다.")
    # 이미 TradingView 티커 형식이면 LLM 없이 즉시 사용
    direct = _normalize_custom_market_symbol(text)
    if direct:
        return {"symbol": direct, "display_name": direct, "candidates": [direct], "source": "direct"}
    client = llm_client
    if client is None:
        try:
            from kr_trading_agents_ext.llm_client import CodexCLIClient
        except ImportError as exc:  # pragma: no cover - 패키지 경로 의존
            raise RuntimeError(f"LLM 클라이언트를 불러오지 못했습니다: {exc}") from exc
        client = CodexCLIClient(reasoning_effort="low")
    prompt = f"{_MARKET_SYMBOL_RESOLVE_RULES}\n\n사용자 입력: {text}\n\n위 규칙에 따라 JSON으로만 답하라."
    data = client.invoke_json(agent="market_symbol_resolver", prompt=prompt, schema=_MARKET_SYMBOL_RESOLVE_SCHEMA, timeout=90)
    candidates: list[str] = []
    for raw in [data.get("symbol")] + list(data.get("alternatives") or []):
        norm = _normalize_custom_market_symbol(raw)
        if norm and norm not in candidates:
            candidates.append(norm)
    if not candidates:
        raise ValueError(f"'{text}'에 맞는 티커를 찾지 못했습니다.")
    # 실제 TradingView 조회로 검증: 캔들이 나오는 첫 후보를 채택
    chosen = ""
    for candidate in candidates[:4]:
        try:
            chart = _fetch_tradingview_index_chart(candidate, range_="6mo", interval="1d")
            if chart.get("candles"):
                chosen = candidate
                break
        except Exception:
            continue
    return {
        "symbol": chosen or candidates[0],
        "display_name": str(data.get("display_name") or chosen or candidates[0]),
        "kind": str(data.get("kind") or ""),
        "confidence": data.get("confidence"),
        "candidates": candidates,
        "validated": bool(chosen),
        "source": "llm",
    }


def build_market_index_tick_payload(*, fetcher: Any = None) -> dict[str, Any]:
    symbols = [str(spec["symbol"]) for spec in MARKET_INDEX_SPECS.values()]
    quotes = fetcher(symbols=symbols) if fetcher is not None else _fetch_tradingview_quotes(symbols)
    items: list[dict[str, Any]] = []
    warnings: list[str] = []
    for item_id, spec in MARKET_INDEX_SPECS.items():
        symbol = str(spec["symbol"])
        quote = quotes.get(symbol) if isinstance(quotes, dict) else None
        if not isinstance(quote, dict):
            warnings.append(f"{spec['label']} 지수 현재가 조회 실패")
            items.append({"id": item_id, "label": spec["label"], "symbol": symbol, "summary": {}, "status": "error"})
            continue
        tick = _normalize_tradingview_quote(symbol, quote)
        items.append({"id": item_id, "label": spec["label"], "color": spec["color"], **tick})
    return {
        "source": "tradingview_quote",
        "items": items,
        "warnings": warnings,
        "collected_at": datetime.now(KST).replace(microsecond=0).isoformat(),
    }


def _clone_market_index_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(payload, ensure_ascii=False, default=_json_default))


def _market_index_tick_payload_from_chart_payload(payload: dict[str, Any], warning: str = "") -> dict[str, Any] | None:
    items = payload.get("items") if isinstance(payload.get("items"), list) else []
    by_id = {str(item.get("id")): item for item in items if isinstance(item, dict)}
    tick_items: list[dict[str, Any]] = []
    warnings: list[str] = [warning] if warning else []
    for item_id, spec in MARKET_INDEX_SPECS.items():
        item = by_id.get(item_id) or {}
        candles = item.get("candles") if isinstance(item.get("candles"), list) else []
        candle = candles[-1] if candles and isinstance(candles[-1], dict) else {}
        close = _round_index_value(candle.get("close"))
        if close is None:
            warnings.append(f"{spec['label']} 지수 현재가 캐시 없음")
            tick_items.append(
                {
                    "id": item_id,
                    "label": spec["label"],
                    "symbol": spec["symbol"],
                    "color": spec["color"],
                    "summary": {},
                    "status": "error",
                }
            )
            continue
        previous_close = _round_index_value((item.get("summary") or {}).get("previous_close"))
        if previous_close is None and len(candles) > 1 and isinstance(candles[-2], dict):
            previous_close = _round_index_value(candles[-2].get("close"))
        change = round(close - previous_close, 2) if previous_close not in (None, 0) else None
        change_pct = round((change / previous_close) * 100, 2) if change is not None and previous_close not in (None, 0) else None
        volume = _to_number(candle.get("volume"))
        tick_items.append(
            {
                "id": item_id,
                "label": spec["label"],
                "symbol": spec["symbol"],
                "color": spec["color"],
                "exchange": item.get("exchange"),
                "currency": item.get("currency"),
                "status": item.get("status") or "cached",
                "summary": {
                    "latest_time": candle.get("time"),
                    "latest_label": candle.get("label"),
                    "close": close,
                    "previous_close": previous_close,
                    "change": change,
                    "change_pct": change_pct,
                    "open": _round_index_value(candle.get("open")),
                    "volume": int(volume) if volume is not None else None,
                },
            }
        )
    if not tick_items:
        return None
    return {
        "source": "tradingview_chart_cache_tick",
        "items": tick_items,
        "warnings": list(dict.fromkeys(warnings)),
        "collected_at": datetime.now(KST).replace(microsecond=0).isoformat(),
        "cache": {"hit": True, "fallback": "chart"},
    }


def _empty_market_index_tick_payload(warning: str = "") -> dict[str, Any]:
    items = [
        {
            "id": item_id,
            "label": spec["label"],
            "symbol": spec["symbol"],
            "color": spec["color"],
            "summary": {},
            "status": "error",
        }
        for item_id, spec in MARKET_INDEX_SPECS.items()
    ]
    return {
        "source": "tradingview_quote_unavailable",
        "items": items,
        "warnings": [warning] if warning else [],
        "collected_at": datetime.now(KST).replace(microsecond=0).isoformat(),
        "cache": {"hit": False, "fallback": "empty"},
    }


def _latest_market_index_chart_tick_payload(warning: str = "") -> dict[str, Any] | None:
    with _MARKET_INDEX_CACHE_LOCK:
        disk_cache = _read_market_index_disk_cache()
        for cache_key, cached in disk_cache.items():
            if isinstance(cached, dict) and cached.get("payload") and cache_key not in _MARKET_INDEX_CACHE:
                _MARKET_INDEX_CACHE[cache_key] = cached
        candidates = list(_MARKET_INDEX_CACHE.values())
    candidates.sort(key=lambda row: float((row or {}).get("saved_at") or 0), reverse=True)
    default_key = _market_index_cache_key("6mo", "1d")
    default_entry = _MARKET_INDEX_CACHE.get(default_key)
    if default_entry:
        candidates = [default_entry, *[row for row in candidates if row is not default_entry]]
    for cached in candidates:
        cached_payload = cached.get("payload") if isinstance(cached, dict) else None
        if isinstance(cached_payload, dict) and _market_index_payload_usable(cached_payload):
            fallback = _market_index_tick_payload_from_chart_payload(cached_payload, warning)
            if fallback is not None:
                return fallback
    return None


def build_market_index_tick_payload_cached() -> dict[str, Any]:
    with _MARKET_INDEX_TICK_LOCK:
        now = time.time()
        saved_at = float(_MARKET_INDEX_TICK_CACHE.get("saved_at") or 0)
        cached_payload = _MARKET_INDEX_TICK_CACHE.get("payload")
        if isinstance(cached_payload, dict) and now - saved_at <= MARKET_INDEX_TICK_CACHE_TTL_SECONDS:
            payload = _clone_market_index_payload(cached_payload)
            payload["cache"] = {"hit": True, "ttl_seconds": max(0, round(MARKET_INDEX_TICK_CACHE_TTL_SECONDS - (now - saved_at), 2))}
            return payload
        try:
            payload = build_market_index_tick_payload()
        except Exception as exc:
            if isinstance(cached_payload, dict) and now - saved_at <= MARKET_INDEX_TICK_CACHE_MAX_STALE_SECONDS:
                payload = _clone_market_index_payload(cached_payload)
                payload.setdefault("warnings", []).append(f"증시 현재가 새 조회 실패로 마지막 tick을 유지합니다: {type(exc).__name__}")
                payload["cache"] = {"hit": True, "stale": True, "ttl_seconds": 0}
                return payload
            fallback = _latest_market_index_chart_tick_payload(f"증시 현재가 새 조회 실패로 차트 캐시를 사용합니다: {type(exc).__name__}")
            if fallback is not None:
                _MARKET_INDEX_TICK_CACHE["saved_at"] = now
                _MARKET_INDEX_TICK_CACHE["payload"] = _clone_market_index_payload(fallback)
                return fallback
            return _empty_market_index_tick_payload(f"증시 현재가 새 조회 실패: {type(exc).__name__}: {exc}")
        _MARKET_INDEX_TICK_CACHE["saved_at"] = time.time()
        _MARKET_INDEX_TICK_CACHE["payload"] = _clone_market_index_payload(payload)
        payload = _clone_market_index_payload(payload)
        payload["cache"] = {"hit": False, "ttl_seconds": MARKET_INDEX_TICK_CACHE_TTL_SECONDS}
        return payload


def _market_index_payload_usable(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    items = payload.get("items")
    if not isinstance(items, list) or len(items) < len(MARKET_INDEX_SPECS):
        return False
    by_id = {str(item.get("id")): item for item in items if isinstance(item, dict)}
    for item_id in MARKET_INDEX_SPECS:
        candles = by_id.get(item_id, {}).get("candles")
        if not isinstance(candles, list) or not candles:
            return False
    return True


def _market_index_cache_key(range_: str, interval: str) -> str:
    return f"{range_}|{interval}"


def _read_market_index_disk_cache() -> dict[str, dict[str, Any]]:
    try:
        parsed = json.loads(MARKET_INDEX_CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _write_market_index_disk_cache() -> None:
    try:
        payload = json.dumps(_MARKET_INDEX_CACHE, ensure_ascii=False, default=_json_default)
        tmp_path = MARKET_INDEX_CACHE_PATH.with_suffix(".tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        tmp_path.replace(MARKET_INDEX_CACHE_PATH)
    except OSError:
        pass


def _get_market_index_cached_entry(cache_key: str) -> dict[str, Any] | None:
    cached = _MARKET_INDEX_CACHE.get(cache_key)
    if cached:
        return cached
    disk_cache = _read_market_index_disk_cache()
    cached = disk_cache.get(cache_key)
    if isinstance(cached, dict) and cached.get("payload"):
        _MARKET_INDEX_CACHE[cache_key] = cached
        return cached
    return None


def _store_market_index_cache(cache_key: str, payload: dict[str, Any]) -> None:
    now = time.time()
    _MARKET_INDEX_CACHE[cache_key] = {
        "saved_at": now,
        "expires_at": now + MARKET_INDEX_CACHE_TTL_SECONDS,
        "payload": _clone_market_index_payload(payload),
    }
    _write_market_index_disk_cache()


def _refresh_market_index_cache(cache_key: str, chart_range: str, chart_interval: str) -> None:
    try:
        payload = build_market_index_chart_payload(range_=chart_range, interval=chart_interval)
        with _MARKET_INDEX_CACHE_LOCK:
            _store_market_index_cache(cache_key, payload)
    finally:
        with _MARKET_INDEX_CACHE_LOCK:
            _MARKET_INDEX_REFRESHING.discard(cache_key)


def _schedule_market_index_cache_refresh(cache_key: str, chart_range: str, chart_interval: str) -> None:
    with _MARKET_INDEX_CACHE_LOCK:
        if cache_key in _MARKET_INDEX_REFRESHING:
            return
        _MARKET_INDEX_REFRESHING.add(cache_key)
    thread = threading.Thread(
        target=_refresh_market_index_cache,
        args=(cache_key, chart_range, chart_interval),
        daemon=True,
    )
    thread.start()


def build_market_index_chart_payload_cached(*, range_: Any = "6mo", interval: Any = "1d") -> dict[str, Any]:
    chart_range = _normalize_market_index_range(range_)
    chart_interval = _normalize_market_index_interval(interval)
    cache_key = _market_index_cache_key(chart_range, chart_interval)
    now = time.time()
    with _MARKET_INDEX_CACHE_LOCK:
        cached = _get_market_index_cached_entry(cache_key)
        expires_at = float((cached or {}).get("expires_at") or 0)
        saved_at = float((cached or {}).get("saved_at") or 0)
        cached_payload = cached.get("payload") if cached else None
        cached_usable = _market_index_payload_usable(cached_payload)
        if cached and cached_usable and expires_at > now:
            payload = _clone_market_index_payload(cached["payload"])
            payload["cache"] = {"hit": True, "ttl_seconds": max(0, int(float(cached["expires_at"]) - now))}
            return payload
        if cached and cached_usable and now - saved_at <= MARKET_INDEX_CACHE_MAX_STALE_SECONDS:
            payload = _clone_market_index_payload(cached["payload"])
            payload.setdefault("warnings", []).append("증시 차트 이전 캐시를 먼저 표시하고 백그라운드에서 갱신합니다.")
            payload["cache"] = {"hit": True, "stale": True, "ttl_seconds": 0}
            _schedule_market_index_cache_refresh(cache_key, chart_range, chart_interval)
            return payload
    try:
        payload = build_market_index_chart_payload(range_=chart_range, interval=chart_interval)
    except Exception:
        with _MARKET_INDEX_CACHE_LOCK:
            cached = _get_market_index_cached_entry(cache_key)
        if cached and _market_index_payload_usable(cached.get("payload")):
            payload = _clone_market_index_payload(cached["payload"])
            payload.setdefault("warnings", []).append("증시 차트 새 조회 실패로 이전 캐시를 표시합니다.")
            payload["cache"] = {"hit": True, "stale": True, "ttl_seconds": 0}
            return payload
        raise
    with _MARKET_INDEX_CACHE_LOCK:
        _store_market_index_cache(cache_key, payload)
    payload = _clone_market_index_payload(payload)
    payload["cache"] = {"hit": False, "ttl_seconds": MARKET_INDEX_CACHE_TTL_SECONDS}
    return payload


def build_supply_history_payload(symbol: Any, as_of_date: Any) -> dict[str, Any]:
    """UI 수급 상세에서 특정 거래일의 개별종목 수급만 빠르게 조회한다."""

    clean_symbol = _clean_chart_symbol(symbol)
    if not re.fullmatch(r"[0-9A-Z]{6}", clean_symbol or ""):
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


def _normalize_industry_flow_market(value: Any) -> str:
    text = str(value or "kospi").strip().lower()
    aliases = {
        "0": "kospi",
        "kospi": "kospi",
        "krx": "kospi",
        "거래소": "kospi",
        "코스피": "kospi",
        "1": "kosdaq",
        "kosdaq": "kosdaq",
        "코스닥": "kosdaq",
        "all": "all",
        "000": "all",
        "전체": "all",
    }
    return aliases.get(text, "kospi")


def _normalize_industry_flow_unit(value: Any) -> str:
    text = str(value or "amount").strip().lower()
    if text in {"1", "qty", "quantity", "share", "shares", "수량", "천주"}:
        return "qty"
    return "amount"


def _normalize_industry_flow_exchange(value: Any) -> str:
    text = str(value or "unified").strip().lower()
    aliases = {
        "3": "unified",
        "all": "unified",
        "통합": "unified",
        "sor": "unified",
        "unified": "unified",
        "1": "krx",
        "krx": "krx",
        "2": "nxt",
        "nxt": "nxt",
    }
    return aliases.get(text, "unified")


def _normalize_industry_flow_period(value: Any) -> str:
    text = str(value or "1d").strip().lower()
    return text if text in {"1d", "5d", "20d", "custom"} else "1d"


def _normalize_industry_flow_date(value: Any, default: str | None = None) -> str:
    text = str(value or default or datetime.now(KST).strftime("%Y%m%d")).strip()
    digits = re.sub(r"\D", "", text)
    if len(digits) != 8:
        raise ValueError("업종 수급 기준일은 YYYYMMDD 또는 YYYY-MM-DD 형식이어야 합니다.")
    try:
        datetime.strptime(digits, "%Y%m%d")
    except ValueError as exc:
        raise ValueError("유효한 업종 수급 날짜를 입력해야 합니다.") from exc
    return digits


def _last_krx_business_date_on_or_before(value: str) -> str:
    day = datetime.strptime(value, "%Y%m%d").date()
    for offset in range(45):
        candidate = (day - timedelta(days=offset)).strftime("%Y%m%d")
        if _is_krx_business_date(candidate):
            return candidate
    return value


def _industry_flow_business_dates(start_date: str, end_date: str) -> tuple[list[str], list[str]]:
    start = datetime.strptime(start_date, "%Y%m%d").date()
    end = datetime.strptime(end_date, "%Y%m%d").date()
    if end < start:
        start, end = end, start
    dates: list[str] = []
    warnings: list[str] = []
    day = start
    while day <= end:
        ymd = day.strftime("%Y%m%d")
        if _is_krx_business_date(ymd):
            dates.append(ymd)
        day += timedelta(days=1)
    if len(dates) > INDUSTRY_FLOW_MAX_BUSINESS_DAYS:
        dates = dates[-INDUSTRY_FLOW_MAX_BUSINESS_DAYS:]
        warnings.append(f"업종 누적 수급은 최근 {INDUSTRY_FLOW_MAX_BUSINESS_DAYS}영업일까지만 합산했습니다.")
    if not dates:
        fallback = _last_krx_business_date_on_or_before(end_date)
        dates = [fallback]
        warnings.append(f"입력 구간에 영업일이 없어 {fallback} 기준으로 조회했습니다.")
    return dates, warnings


def _industry_flow_dates(period: Any, start_date: Any, end_date: Any) -> tuple[list[str], str, str, str, list[str]]:
    normalized_period = _normalize_industry_flow_period(period)
    today = datetime.now(KST).strftime("%Y%m%d")
    end = _normalize_industry_flow_date(end_date, default=today)
    end = _last_krx_business_date_on_or_before(end)
    warnings: list[str] = []
    if normalized_period == "custom" and start_date:
        start = _normalize_industry_flow_date(start_date, default=end)
        dates, range_warnings = _industry_flow_business_dates(start, end)
        return dates, dates[0], dates[-1], normalized_period, warnings + range_warnings
    count = {"1d": 1, "5d": 5, "20d": 20}.get(normalized_period, 1)
    dates: list[str] = []
    day = datetime.strptime(end, "%Y%m%d").date()
    offset = 0
    while len(dates) < count and offset < count + 45:
        ymd = (day - timedelta(days=offset)).strftime("%Y%m%d")
        if _is_krx_business_date(ymd):
            dates.append(ymd)
        offset += 1
    dates = sorted(dates)
    if not dates:
        dates = [end]
    return dates, dates[0], dates[-1], normalized_period, warnings


def _industry_flow_value(row: dict[str, Any], field_names: tuple[str, ...]) -> float | None:
    return _first_number(*(row.get(name) for name in field_names))


def _normalize_industry_flow_row(row: dict[str, Any], *, market: str, unit: str) -> dict[str, Any]:
    values = {key: _industry_flow_value(row, fields) for key, _label, fields in INDUSTRY_FLOW_COLUMNS}
    code = _first_text(row.get("inds_cd"), row.get("sector_code"), row.get("code"))
    name = _first_text(row.get("inds_nm"), row.get("sector_name"), row.get("name"), code)
    return {
        "code": code,
        "name": name,
        "market": INDUSTRY_FLOW_MARKETS.get(market, {}).get("label", market.upper()),
        "unit": unit,
        "current": _first_number(row.get("cur_prc"), row.get("current")),
        "change": _first_number(row.get("pred_pre"), row.get("change")),
        "change_pct": _first_number(row.get("flu_rt"), row.get("change_pct")),
        "trade_quantity": _first_number(row.get("trde_qty"), row.get("volume")),
        "native_foreign": _first_number(row.get("native_trmt_frgnr_netprps")),
        "values": values,
        "raw": dict(row),
    }


def _merge_industry_flow_rows(target: dict[str, Any], row: dict[str, Any]) -> None:
    target["days"] = int(target.get("days") or 0) + 1
    target["dates"].append(row.get("date"))
    for key, _label, _fields in INDUSTRY_FLOW_COLUMNS:
        current = target["values"].get(key)
        value = row["values"].get(key)
        if value is None:
            continue
        target["values"][key] = (current or 0) + value
    for key in ("current", "change", "change_pct", "trade_quantity", "native_foreign"):
        if row.get(key) is not None:
            target[key] = row.get(key)


def _collect_industry_flow_rows(client: Any, *, market: str, unit: str, exchange: str, dates: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    try:
        from .kr.kiwoom.collectors import call_market_tr
    except ImportError:  # direct script execution
        from kr.kiwoom.collectors import call_market_tr

    market_body = INDUSTRY_FLOW_MARKETS[market]["body"]
    unit_body = "1" if unit == "qty" else "0"
    exchange_body = INDUSTRY_FLOW_EXCHANGES[exchange]["body"]
    collected_at = ""
    env = "unknown"
    base_url = ""
    source = "kiwoom"
    warnings: list[str] = []
    aggregated: dict[tuple[str, str], dict[str, Any]] = {}

    for index, base_dt in enumerate(dates):
        if index > 0:
            time.sleep(0.08)
        body = {"mrkt_tp": market_body, "amt_qty_tp": unit_body, "base_dt": base_dt, "stex_tp": exchange_body}
        try:
            result = call_market_tr(client, "ka10051", body)
        except Exception as exc:  # pragma: no cover - 실제 API/환경 의존
            warnings.append(f"{INDUSTRY_FLOW_MARKETS[market]['label']} {base_dt} 조회 실패: {type(exc).__name__}: {exc}")
            continue
        collected_at = collected_at or result.collected_at
        env = result.env or env
        base_url = result.base_url or base_url
        source = result.source or source
        raw_rows = result.rows or result.data.get("inds_netprps") or []
        if not raw_rows:
            warnings.append(f"{INDUSTRY_FLOW_MARKETS[market]['label']} {base_dt} 업종 수급 데이터가 비어 있습니다.")
            continue
        for raw_row in raw_rows:
            if not isinstance(raw_row, dict):
                continue
            normalized = _normalize_industry_flow_row(raw_row, market=market, unit=unit)
            normalized["date"] = base_dt
            key = (normalized["market"], normalized["code"] or normalized["name"])
            if key not in aggregated:
                aggregated[key] = {
                    **{k: v for k, v in normalized.items() if k not in {"values", "raw", "date"}},
                    "values": {item_key: 0 for item_key, _label, _fields in INDUSTRY_FLOW_COLUMNS},
                    "days": 0,
                    "dates": [],
                }
            _merge_industry_flow_rows(aggregated[key], normalized)

    rows = list(aggregated.values())
    rows.sort(key=lambda item: (0 if str(item.get("name") or "").startswith("종합") else 1, str(item.get("market") or ""), str(item.get("name") or "")))
    meta = {"source": source, "env": env, "base_url": base_url, "collected_at": collected_at}
    return rows, meta, warnings


def build_industry_flow_payload(
    market: Any = "kospi",
    unit: Any = "amount",
    exchange: Any = "unified",
    period: Any = "1d",
    start_date: Any = None,
    end_date: Any = None,
    *,
    force_refresh: bool = False,
    client: Any = None,
) -> dict[str, Any]:
    normalized_market = _normalize_industry_flow_market(market)
    normalized_unit = _normalize_industry_flow_unit(unit)
    normalized_exchange = _normalize_industry_flow_exchange(exchange)
    dates, normalized_start, normalized_end, normalized_period, warnings = _industry_flow_dates(period, start_date, end_date)
    markets = list(INDUSTRY_FLOW_MARKETS) if normalized_market == "all" else [normalized_market]
    cache_key = json.dumps(
        {
            "market": normalized_market,
            "unit": normalized_unit,
            "exchange": normalized_exchange,
            "dates": dates,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    use_cache = client is None
    if use_cache and not force_refresh:
        with _INDUSTRY_FLOW_LOCK:
            cached = _INDUSTRY_FLOW_CACHE.get(cache_key)
            if cached and time.time() - cached[0] <= INDUSTRY_FLOW_CACHE_TTL_SECONDS:
                payload = json.loads(json.dumps(cached[1], ensure_ascii=False, default=_json_default))
                payload["cache"] = {"hit": True, "ttl_seconds": INDUSTRY_FLOW_CACHE_TTL_SECONDS}
                return payload

    if client is None:
        try:
            from .kr.kiwoom.client import build_kiwoom_data_client
        except ImportError:  # direct script execution
            from kr.kiwoom.client import build_kiwoom_data_client
        client = build_kiwoom_data_client()

    rows: list[dict[str, Any]] = []
    meta: dict[str, Any] = {"source": "kiwoom", "env": "unknown", "base_url": "", "collected_at": ""}
    for market_key in markets:
        market_rows, market_meta, market_warnings = _collect_industry_flow_rows(
            client,
            market=market_key,
            unit=normalized_unit,
            exchange=normalized_exchange,
            dates=dates,
        )
        rows.extend(market_rows)
        warnings.extend(market_warnings)
        for key in ("source", "env", "base_url", "collected_at"):
            if market_meta.get(key) and not meta.get(key):
                meta[key] = market_meta[key]

    total_rows = [row for row in rows if str(row.get("name") or "").startswith("종합")]
    totals = {key: sum(float(row.get("values", {}).get(key) or 0) for row in total_rows) for key, _label, _fields in INDUSTRY_FLOW_COLUMNS}
    payload = {
        "ok": True,
        "status": "ok" if rows else "empty",
        "market": normalized_market,
        "market_label": "전체" if normalized_market == "all" else INDUSTRY_FLOW_MARKETS[normalized_market]["label"],
        "unit": normalized_unit,
        "unit_label": "수량(천주)" if normalized_unit == "qty" else "금액(억원)",
        "exchange": normalized_exchange,
        "exchange_label": INDUSTRY_FLOW_EXCHANGES[normalized_exchange]["label"],
        "period": normalized_period,
        "start_date": normalized_start,
        "end_date": normalized_end,
        "dates": dates,
        "business_days": len(dates),
        "columns": [{"key": key, "label": label} for key, label, _fields in INDUSTRY_FLOW_COLUMNS],
        "rows": rows,
        "summary": {
            "row_count": len(rows),
            "market_count": len(markets),
            "totals": totals,
        },
        "source": meta.get("source") or "kiwoom",
        "source_environment": meta.get("env") or "unknown",
        "base_url": meta.get("base_url") or "",
        "collected_at": meta.get("collected_at") or datetime.now(KST).replace(microsecond=0).isoformat(),
        "warnings": warnings,
        "cache": {"hit": False, "ttl_seconds": INDUSTRY_FLOW_CACHE_TTL_SECONDS},
    }
    if use_cache:
        with _INDUSTRY_FLOW_LOCK:
            _INDUSTRY_FLOW_CACHE[cache_key] = (time.time(), json.loads(json.dumps(payload, ensure_ascii=False, default=_json_default)))
    return payload


def _supply_recent_retry_attempts() -> int:
    try:
        return max(1, min(4, int(os.environ.get("KR_STOCK_SUPPLY_RECENT_RETRIES") or "2")))
    except (TypeError, ValueError):
        return 2


def _supply_recent_retry_delay(attempt: int) -> float:
    try:
        base = max(0.0, float(os.environ.get("KR_STOCK_SUPPLY_RECENT_RETRY_DELAY") or "0.7"))
    except (TypeError, ValueError):
        base = 0.7
    return base * max(1, attempt + 1)


def _supply_summary_needs_retry(summary: list[dict[str, Any]]) -> bool:
    if len(summary) < 4:
        return True
    for row in summary:
        display = str(row.get("display") or "")
        if "확인 필요" in display or "금액 확인 필요" in display:
            return True
        if row.get("qty") is None or row.get("amount") is None:
            return True
    return False


def build_supply_recent_payload(symbol: Any, *, days: Any = 14) -> dict[str, Any]:
    """UI에서 최근 2주 영업일 수급을 한 번에 확인한다."""

    clean_symbol = _clean_chart_symbol(symbol)
    if not re.fullmatch(r"[0-9A-Z]{6}", clean_symbol or ""):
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
            snapshot: dict[str, Any] = {}
            supply_summary: list[dict[str, Any]] = []
            attempts = _supply_recent_retry_attempts()
            last_exc: Exception | None = None
            for attempt in range(attempts):
                try:
                    snapshot = build_krx_symbol_flow_snapshot_v2(client, clean_symbol, as_of_date=as_of_date)
                    evidence = {
                        "symbol": clean_symbol,
                        "symbol_flow": snapshot,
                        "collected_at": snapshot.get("collected_at"),
                    }
                    supply_summary = build_supply_summary(evidence)
                    if not _supply_summary_needs_retry(supply_summary):
                        break
                except Exception as exc:  # pragma: no cover - 실제 API/환경 의존
                    last_exc = exc
                if attempt < attempts - 1:
                    time.sleep(_supply_recent_retry_delay(attempt))
            if not snapshot and last_exc is not None:
                raise last_exc
            items.append(
                {
                    "ok": True,
                    "symbol": clean_symbol,
                    "as_of_date": as_of_date,
                    "requested_date": snapshot.get("requested_date") or as_of_date,
                    "data_dates": snapshot.get("data_dates") or {},
                    "supply_signal": snapshot.get("supply_signal"),
                    "supply_summary": supply_summary,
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
        "chart_visible_count": _normalize_chart_visible_count(body.get("chart_visible_count") or body.get("visible_count")),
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
_INTERNAL_LABEL_REPLACEMENTS = (
    (re.compile(r"\bsame_theme\b"), "같은 테마"),
    (re.compile(r"\bsame_sector\b"), "같은 업종"),
    (re.compile(r"\bnews_peer\b"), "뉴스 비교군"),
    (re.compile(r"\btheme_peer\b"), "테마 비교군"),
    (re.compile(r"\bbull_researcher\b"), "상방 논리"),
    (re.compile(r"\bbear_researcher\b"), "하방 논리"),
    (re.compile(r"\bresearch_manager\b"), "1차 결론"),
    (re.compile(r"\bresearch manager\b"), "1차 결론"),
    (re.compile(r"\bmarket_analyst\b"), "시장/수급/차트"),
    (re.compile(r"\bnews_sentiment_analyst\b"), "뉴스/공시/심리"),
    (re.compile(r"\btheme_peer_analyst\b"), "테마/관련주"),
    (re.compile(r"\bstrategy_analyst\b"), "전략"),
    (re.compile(r"\bfundamental_analyst\b"), "실적/품질"),
    (re.compile(r"\bbuy_watch\b"), "매수 후보 관찰"),
    (re.compile(r"\bnot_enough_data\b"), "자료 부족"),
    (re.compile(r"\bsummary에서\s*"), "요약상 "),
    (re.compile(r"\bsummary\b"), "요약"),
    (re.compile(r"(?<![A-Za-z0-9_])breakout\s*=\s*false(?![A-Za-z0-9_])"), "돌파 조건 미충족"),
    (re.compile(r"(?<![A-Za-z0-9_])breakout\s*=\s*true(?![A-Za-z0-9_])"), "돌파 조건 충족"),
    (re.compile(r"(?<![A-Za-z0-9_])passed\s*=\s*false(?![A-Za-z0-9_])"), "조건 미충족"),
    (re.compile(r"(?<![A-Za-z0-9_])passed\s*=\s*true(?![A-Za-z0-9_])"), "조건 충족"),
    (re.compile(r"(?<![A-Za-z0-9_])daily_breakout\s*=\s*false(?![A-Za-z0-9_])"), "일봉 돌파 아님"),
    (re.compile(r"(?<![A-Za-z0-9_])daily_breakout\s*=\s*true(?![A-Za-z0-9_])"), "일봉 돌파"),
    (re.compile(r"\bprevious_high\b"), "이전 고점"),
    (re.compile(r"\bprev_high\b"), "이전 고점"),
    (re.compile(r"\bhigh\s+([0-9,]+원)을"), r"이전 고점 \1을"),
    (re.compile(r"현재가\s+([0-9,]+원)은"), r"현재가는 \1으로"),
    (re.compile(r"외국인프로그램"), "외국인·프로그램"),
    (re.compile(r"관계\s*=\s*medium"), "관계=보통"),
    (re.compile(r"관계\s*=\s*high"), "관계=높음"),
    (re.compile(r"관계\s*=\s*low"), "관계=낮음"),
    (re.compile(r"\bneutral\b"), "중립"),
    (re.compile(r"\bbullish\b"), "상방"),
    (re.compile(r"\bbearish\b"), "하방"),
    (re.compile(r"\bBull\b"), "상방"),
    (re.compile(r"\bBear\b"), "하방"),
    (re.compile(r"\bpayload\b"), "제공 자료"),
)


def _replace_internal_labels(text: str) -> str:
    cleaned = text
    for pattern, replacement in _INTERNAL_LABEL_REPLACEMENTS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def _clean_display_text(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("claim") or value.get("text") or ""
    return _replace_internal_labels(_SOURCE_REF_RE.sub(" ", str(value or "")).strip())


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
                "best_for": _clean_display_text(row.get("best_for")),
                "good_reasons": _clean_display_list(row.get("good_reasons")),
                "bad_or_missing_reasons": _clean_display_list(row.get("bad_or_missing_reasons")),
                "entry": _clean_display_text(row.get("entry")) or "-",
                "exit": _clean_display_text(row.get("exit")) or "-",
                "must_check_next": _clean_display_list(row.get("must_check_next")),
            }
        )
    return result


def _clean_visible_markdown(markdown: Any) -> str:
    return _replace_internal_labels(_SOURCE_REF_RE.sub(" ", str(markdown or "")).strip())


def _related_subject_code(raw: dict[str, Any], evidence: dict[str, Any], result: dict[str, Any]) -> str:
    candidates: list[Any] = []
    for source in (evidence, result, raw):
        for key in ("symbol", "code", "stock_code", "ticker"):
            candidates.append(source.get(key))
    symbols = raw.get("symbols")
    if isinstance(symbols, list):
        candidates.extend(symbols)
    for candidate in candidates:
        code = _normalize_naver_stock_code(candidate)
        if code:
            return code
    return ""


def _related_subject_name(raw: dict[str, Any], evidence: dict[str, Any], result: dict[str, Any]) -> str:
    for source in (evidence, result, raw):
        text = _first_text(source.get("name"), source.get("stock_name"), source.get("company_name"))
        if text:
            return text
    return _first_text(raw.get("query"), raw.get("request"))


def _iter_theme_candidate_rows() -> Iterable[tuple[str, dict[str, Any]]]:
    for row in HUKE_STOCKS:
        if isinstance(row, dict):
            yield str(row.get("theme") or ""), row
    for theme, rows in HUKE_THEME_DETAIL_STOCKS.items():
        for row in rows:
            if isinstance(row, dict):
                yield str(theme or row.get("theme") or ""), row
    for item in (_load_krx_theme_universe().get("themes") or []):
        if not isinstance(item, dict):
            continue
        theme = str(item.get("parent_theme") or item.get("name") or "")
        for row in item.get("members") or []:
            if isinstance(row, dict):
                yield theme, row


def _related_subject_theme(raw: dict[str, Any], evidence: dict[str, Any], result: dict[str, Any]) -> str:
    code = _related_subject_code(raw, evidence, result)
    theme_by_code = _terminal_theme_by_code()
    if code and theme_by_code.get(code):
        return theme_by_code[code]
    name = _related_subject_name(raw, evidence, result).strip().lower()
    if not name:
        return ""
    for theme, row in _iter_theme_candidate_rows():
        row_name = str(row.get("name") or row.get("stock_name") or "").strip().lower()
        row_code = _normalize_naver_stock_code(row.get("code"))
        if (row_name and name in row_name) or (row_code and row_code == code):
            return theme
    return ""


def _fallback_related_stocks(raw: dict[str, Any], evidence: dict[str, Any], result: dict[str, Any], *, limit: int = 6) -> list[dict[str, Any]]:
    theme = _related_subject_theme(raw, evidence, result)
    if not theme:
        return []
    subject_code = _related_subject_code(raw, evidence, result)
    sectors = _huke_theme_sectors([dict(row) for row in HUKE_STOCKS])
    theme_rows = _huke_theme_stock_map(sectors, [dict(row) for row in HUKE_STOCKS]).get(theme, [])
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in theme_rows:
        code = _normalize_naver_stock_code(row.get("code"))
        if not code or code == subject_code or code in seen:
            continue
        seen.add(code)
        rows.append(
            {
                **dict(row),
                "code": code,
                "symbol": code,
                "relationship": "same_theme",
                "related_source": "same_theme_fallback",
            }
        )
        if len(rows) >= limit:
            break
    return rows


def project_ui_response(raw: dict[str, Any]) -> dict[str, Any]:
    engine, result = _agent_result(raw)
    decision = result.get("portfolio_decision") or {}
    risk = result.get("risk_review") or {}
    evidence = result.get("evidence") or {}
    stock_header = build_stock_header(raw)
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
    if not related_stocks:
        related_stocks = _fallback_related_stocks(raw, evidence, result)
    related_stocks = _enrich_related_stocks(related_stocks) if related_stocks else []

    decision_summary = _clean_display_text(decision.get("summary") or decision.get("headline"))
    fallback_summary = _clean_display_text(raw.get("summary"))
    short_term_rule_summary = _clean_rule_rows(raw.get("short_term_rule_summary") or [])

    return {
        "agent": raw.get("agent"),
        "mode": raw.get("mode"),
        "analysis_engine": engine,
        "llm_status": result.get("status") if engine == "llm" else None,
        "summary": raw.get("summary"),
        "symbols": raw.get("symbols") or [],
        "name": evidence.get("name"),
        "as_of_date": as_of_date,
        "stock_header": stock_header,
        "decision": {
            "final_rating": decision.get("final_rating"),
            "final_action": decision.get("final_action"),
            "summary": decision_summary,
            "evidence": evidence_lines,
            "risks": risk_lines,
            "next_steps": next_steps,
            "risk_level": risk_level,
        },
        "brief_summary": build_brief_summary(
            stock_header=stock_header,
            decision_summary=decision_summary,
            fallback_summary=fallback_summary,
            evidence_lines=_clean_display_list(evidence_lines),
            risk_lines=_clean_display_list(risk_lines),
            next_steps=_clean_display_list(next_steps),
            supply_summary=supply_summary,
            chart_payload=chart_payload,
            rule_rows=short_term_rule_summary,
        ),
        "supply_summary": supply_summary,
        "chart": chart_payload,
        "short_term_rule_summary": short_term_rule_summary,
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
            _JOB_CANCEL_HANDLES.pop(job_id, None)
        if old_ids:
            old_id_set = set(old_ids)
            for client_id, active_job_id in list(_CLIENT_ACTIVE_JOBS.items()):
                if active_job_id in old_id_set:
                    _CLIENT_ACTIVE_JOBS.pop(client_id, None)


def _client_analysis_session_id(value: Any) -> str:
    text = re.sub(r"[^A-Za-z0-9_.:-]", "", str(value or "").strip())
    return text[:96]


def _client_analysis_run_id(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _record_client_analysis_start(client_id: str, run_id: int) -> tuple[str, bool]:
    if not client_id or run_id <= 0:
        return "", False
    with _JOBS_LOCK:
        latest_run_id = int(_CLIENT_LATEST_RUNS.get(client_id) or 0)
        if run_id < latest_run_id:
            return "", True
        _CLIENT_LATEST_RUNS[client_id] = run_id
        previous_job_id = _CLIENT_ACTIVE_JOBS.pop(client_id, "")
    return previous_job_id, False


def _client_analysis_is_stale(client_id: str, run_id: int) -> bool:
    if not client_id or run_id <= 0:
        return False
    with _JOBS_LOCK:
        return run_id < int(_CLIENT_LATEST_RUNS.get(client_id) or 0)


def _set_client_active_job(client_id: str, run_id: int, job_id: str) -> bool:
    if not client_id or run_id <= 0:
        return True
    with _JOBS_LOCK:
        if run_id < int(_CLIENT_LATEST_RUNS.get(client_id) or 0):
            return False
        _CLIENT_ACTIVE_JOBS[client_id] = job_id
    return True


def _clear_client_active_job(job_id: str) -> None:
    with _JOBS_LOCK:
        for client_id, active_job_id in list(_CLIENT_ACTIVE_JOBS.items()):
            if active_job_id == job_id:
                _CLIENT_ACTIVE_JOBS.pop(client_id, None)


def _stale_client_analysis_response() -> dict[str, Any]:
    return {
        "job_id": "",
        "status": "canceled",
        "message": "새 검색 요청으로 이전 요청을 중단했습니다.",
        "partial": {
            "is_partial": True,
            "job_status": "canceled",
            "summary": "새 검색 요청으로 중단됨",
        },
        "cancel_requested": True,
    }


def _register_job_cancel_handle(job_id: str, handle: Any) -> None:
    if handle is None:
        return
    with _JOBS_LOCK:
        _JOB_CANCEL_HANDLES[job_id] = handle


def _unregister_job_cancel_handle(job_id: str) -> None:
    with _JOBS_LOCK:
        _JOB_CANCEL_HANDLES.pop(job_id, None)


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
    cancel_handle = None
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
        cancel_handle = _JOB_CANCEL_HANDLES.get(clean_job_id)
        for client_id, active_job_id in list(_CLIENT_ACTIVE_JOBS.items()):
            if active_job_id == clean_job_id:
                _CLIENT_ACTIVE_JOBS.pop(client_id, None)
        canceled = dict(job)
    if cancel_handle is not None and hasattr(cancel_handle, "cancel"):
        cancel_handle.cancel()
    return canceled


def _job_cancel_requested(job_id: str) -> bool:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id) or {}
        return bool(job.get("cancel_requested") or job.get("status") == "canceled")


def _build_job_llm_client(job_id: str, request_payload: dict[str, Any], runtime_context: dict[str, Any]) -> Any | None:
    existing = runtime_context.get("llm_client")
    if existing is not None:
        return existing
    if str(request_payload.get("analysis_engine") or "").strip().lower() != "llm":
        return None
    try:
        from kr_trading_agents_ext.llm_client import CodexCLIClient
    except ImportError:
        return None
    llm_model = _normalize_llm_model(request_payload.get("llm_model") or request_payload.get("model") or runtime_context.get("llm_model"))
    llm_reasoning_effort = _normalize_llm_reasoning_effort(
        request_payload.get("llm_reasoning_effort")
        or request_payload.get("reasoning_effort")
        or runtime_context.get("llm_reasoning_effort")
    )
    return CodexCLIClient(
        model=llm_model or None,
        reasoning_effort=llm_reasoning_effort or None,
        cancel_requested=lambda: _job_cancel_requested(job_id),
    )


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
        runtime_context = dict(runtime_context)
        job_llm_client = _build_job_llm_client(job_id, request_payload, runtime_context)
        if job_llm_client is not None:
            runtime_context["llm_client"] = job_llm_client
            _register_job_cancel_handle(job_id, job_llm_client)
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
                        chart_visible_count=request_payload.get("chart_visible_count"),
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
                    chart_visible_count=request_payload.get("chart_visible_count"),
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
    finally:
        _unregister_job_cancel_handle(job_id)
        _clear_client_active_job(job_id)


def start_ui_analysis_job(body: dict[str, Any], runtime_context: dict[str, Any] | None = None) -> dict[str, Any]:
    runtime_context = runtime_context or {}
    client_id = _client_analysis_session_id(body.get("client_session_id"))
    client_run_id = _client_analysis_run_id(body.get("client_run_id"))
    previous_job_id, is_stale = _record_client_analysis_start(client_id, client_run_id)
    if previous_job_id:
        cancel_ui_analysis_job(previous_job_id)
    if is_stale:
        return _stale_client_analysis_response()
    prepared = _prepare_ui_request(body, runtime_context)
    if _client_analysis_is_stale(client_id, client_run_id):
        return _stale_client_analysis_response()
    job_id = uuid4().hex
    now = time.time()
    initial = _preview_response(prepared, status="queued", message="분석 대기 중")
    if not _set_client_active_job(client_id, client_run_id, job_id):
        return _stale_client_analysis_response()
    with _JOBS_LOCK:
        _JOBS[job_id] = {
            "job_id": job_id,
            "status": "queued",
            "message": "분석 대기 중",
            "partial": initial,
            "cancel_requested": False,
            "client_session_id": client_id,
            "client_run_id": client_run_id,
            "created_at": now,
            "updated_at": now,
        }
    thread = threading.Thread(target=_run_analysis_job, args=(job_id, prepared, dict(runtime_context)), daemon=True)
    thread.start()
    _prune_jobs(now)
    return get_ui_analysis_job(job_id) or {"job_id": job_id, "status": "queued", "partial": initial}


HUKE_THEME_SECTORS: list[dict[str, Any]] = [
    {"name": "반도체", "count": 35, "amount": 602.5, "pct": 6.25, "leader": "삼성전자", "up": 18, "down": 77},
    {"name": "AI", "count": 15, "amount": 75.3, "pct": 19.69, "leader": "NAVER", "up": 47, "down": 47},
    {"name": "자동차", "count": 73, "amount": 47.3, "pct": 1.83, "leader": "현대차", "up": 18, "down": 73},
    {"name": "2차전지", "count": 30, "amount": 25.2, "pct": 3.39, "leader": "LG에너지솔루션", "up": 20, "down": 70},
    {"name": "전력기기", "count": 32, "amount": 24.6, "pct": -0.01, "leader": "LS ELECTRIC", "up": 34, "down": 59},
    {"name": "건설", "count": 64, "amount": 20.7, "pct": 19.06, "leader": "SGC이테크건설", "up": 6, "down": 88},
    {"name": "방산", "count": 29, "amount": 16.4, "pct": -0.54, "leader": "한화에어로스페이스", "up": 10, "down": 90},
    {"name": "원전", "count": 13, "amount": 14.0, "pct": 2.67, "leader": "두산에너빌리티", "up": 15, "down": 85},
    {"name": "금융", "count": 49, "amount": 14.0, "pct": 1.85, "leader": "삼성생명", "up": 31, "down": 63},
    {"name": "조선", "count": 25, "amount": 10.5, "pct": -0.24, "leader": "HD현대중공업", "up": 20, "down": 80},
    {"name": "바이오", "count": 71, "amount": 8.3, "pct": 4.21, "leader": "한미약품", "up": 10, "down": 87},
    {"name": "PCB/기판", "count": 8, "amount": 7.8, "pct": -0.34, "leader": "대덕전자", "up": 25, "down": 75},
    {"name": "로봇", "count": 10, "amount": 5.2, "pct": 26.51, "leader": "두산로보틱스", "up": 20, "down": 80},
    {"name": "화학/소재", "count": 41, "amount": 3.1, "pct": -2.38, "leader": "한화솔루션", "up": 10, "down": 88},
    {"name": "화장품", "count": 15, "amount": 2.9, "pct": 4.29, "leader": "에이피알", "up": 27, "down": 73},
    {"name": "기타", "count": 107, "amount": 2.8, "pct": -2.17, "leader": "포스코인터내셔널", "up": 11, "down": 82},
    {"name": "소비재", "count": 63, "amount": 2.6, "pct": 0.66, "leader": "SK네트웍스", "up": 16, "down": 81},
    {"name": "게임", "count": 8, "amount": 1.7, "pct": 4.39, "leader": "NHN", "up": 50, "down": 50},
    {"name": "음식료", "count": 36, "amount": 1.7, "pct": -2.41, "leader": "삼양식품", "up": 14, "down": 81},
    {"name": "통신장비", "count": 9, "amount": 1.7, "pct": 7.53, "leader": "LG유플러스", "up": 44, "down": 56},
    {"name": "에너지", "count": 14, "amount": 1.5, "pct": -1.88, "leader": "유니슨", "up": 21, "down": 71},
    {"name": "보안", "count": 6, "amount": 1.4, "pct": 3.73, "leader": "한화비전", "up": 67, "down": 33},
    {"name": "철강/금속", "count": 30, "amount": 1.1, "pct": -1.66, "leader": "현대제철", "up": 13, "down": 87},
    {"name": "엔터/콘텐츠", "count": 12, "amount": 0.9, "pct": 10.19, "leader": "CJ ENM", "up": 33, "down": 67},
    {"name": "물류/운송", "count": 15, "amount": 0.8, "pct": -3.54, "leader": "팬오션", "up": 7, "down": 93},
    {"name": "리테일테크", "count": 7, "amount": 0.4, "pct": 0.17, "leader": "현대백화점", "up": 29, "down": 57},
    {"name": "소프트웨어", "count": 7, "amount": 0.2, "pct": 3.43, "leader": "신세계I&C", "up": 29, "down": 71},
    {"name": "의료기기", "count": 5, "amount": 0.2, "pct": -1.55, "leader": "코스맥스", "up": 0, "down": 100},
    {"name": "디스플레이", "count": 4, "amount": 0.2, "pct": -9.07, "leader": "광전자", "up": 25, "down": 50},
    {"name": "핀테크", "count": 1, "amount": 0.3, "pct": -0.51, "leader": "다우기술", "up": 0, "down": 100},
    {"name": "전자부품", "count": 1, "amount": 0.3, "pct": -3.94, "leader": "와이투솔루션", "up": 0, "down": 100},
    {"name": "가상자산", "count": 1, "amount": 0.4, "pct": -2.62, "leader": "유수홀딩스", "up": 0, "down": 100},
    {"name": "교육", "count": 2, "amount": 0.4, "pct": 0.19, "leader": "비상교육", "up": 50, "down": 0},
]

HUKE_THEME_SECTOR_MERGE_TARGETS: dict[str, str] = {
    # 타산업 교차병합 제거: 전자부품/PCB·기판/디스플레이/소프트웨어/보안/핀테크/가상자산/리테일테크/에너지는
    # 부모 대테마로 흡수하지 않는다(아래 _HEATMAP_EXCLUDED_SECTORS로 대테마에서도 제외).
    "AI/소프트웨어/보안": "AI",
    "화장품": "소비재",
    "전력기기/전선": "전력기기",
    "지주/밸류업": "금융",
    "수급랭킹": "기타",
}

# 겹치거나 저가치라 대테마에서 숨기는 섹터(데이터/유니버스는 보존, 히트맵·세부맵에만 비노출)
_HEATMAP_EXCLUDED_SECTORS: frozenset[str] = frozenset({
    "전자부품", "PCB/기판", "디스플레이", "소프트웨어", "보안",
    "핀테크", "가상자산", "리테일테크", "에너지",
    "철강/금속", "의료기기", "교육",
})


def _theme_sector_canonical_name(name: Any) -> str:
    text = str(name or "").strip()
    return HUKE_THEME_SECTOR_MERGE_TARGETS.get(text, text)


def _theme_sector_member_names(name: Any) -> tuple[str, ...]:
    canonical = _theme_sector_canonical_name(name)
    names = [canonical]
    for source_name, target_name in HUKE_THEME_SECTOR_MERGE_TARGETS.items():
        if target_name == canonical and source_name not in names:
            names.append(source_name)
    return tuple(names)


def _merge_huke_theme_sector_row(target: dict[str, Any], row: dict[str, Any]) -> None:
    current_amount = float(_to_number(target.get("amount")) or 0)
    next_amount = float(_to_number(row.get("amount")) or 0)
    current_pct = float(_to_number(target.get("pct")) or 0)
    next_pct = float(_to_number(row.get("pct")) or 0)
    amount_total = current_amount + next_amount
    if amount_total > 0:
        target["pct"] = round(((current_pct * current_amount) + (next_pct * next_amount)) / amount_total, 2)
    target["amount"] = round(amount_total, 1)
    target["count"] = max(int(target.get("count") or 0), int(row.get("count") or 0))
    target["up"] = max(0, int(target.get("up") or 0)) + max(0, int(row.get("up") or 0))
    target["down"] = max(0, int(target.get("down") or 0)) + max(0, int(row.get("down") or 0))
    target["leader"] = target.get("leader") or row.get("leader")
    target["subtheme_count"] = int(target.get("subtheme_count") or 0) + int(row.get("subtheme_count") or 0)
    merged = list(target.get("merged_themes") or [target.get("name")])
    source_name = str(row.get("name") or "").strip()
    if source_name and source_name not in merged:
        merged.append(source_name)
    target["merged_themes"] = merged
    if row.get("source"):
        target["source"] = f"{target.get('source') or 'sector'}:{row.get('source')}"


HUKE_STOCKS: list[dict[str, Any]] = [
    {"code": "000660", "name": "SK하이닉스", "theme": "반도체", "price": 2363000, "change": 30000, "pct": 1.29, "foreign": -11610123, "trend": -2110876, "streak": -17, "score": 100},
    {"code": "001440", "name": "대한전선", "theme": "전력기기", "price": 125500, "change": -2800, "pct": -2.18, "foreign": 249769, "trend": 41195, "streak": 20, "score": 100},
    {"code": "005380", "name": "현대차", "theme": "자동차", "price": 761000, "change": -7000, "pct": -0.91, "foreign": -4598727, "trend": -1873316, "streak": -17, "score": 100},
    {"code": "005930", "name": "삼성전자", "theme": "반도체", "price": 362500, "change": 13500, "pct": 3.87, "foreign": 1925581, "trend": 637601, "streak": 10, "score": 100},
    {"code": "017670", "name": "SK텔레콤", "theme": "통신장비", "price": 106700, "change": 4800, "pct": 4.71, "foreign": 492232, "trend": 80331, "streak": 9, "score": 83},
    {"code": "128940", "name": "한미약품", "theme": "바이오", "price": 363000, "change": 7000, "pct": 1.97, "foreign": 390120, "trend": 120880, "streak": 7, "score": 82},
    {"code": "032640", "name": "LG유플러스", "theme": "통신장비", "price": 12820, "change": -30, "pct": -0.23, "foreign": 1925581, "trend": 637601, "streak": 10, "score": 81},
    {"code": "007660", "name": "이수페타시스", "theme": "AI", "price": 43800, "change": 1550, "pct": 3.67, "foreign": 711230, "trend": 210450, "streak": 8, "score": 80},
    {"code": "022100", "name": "포스코DX", "theme": "소프트웨어", "price": 44150, "change": 1000, "pct": 2.32, "foreign": 431230, "trend": 121550, "streak": 6, "score": 80},
    {"code": "298040", "name": "효성중공업", "theme": "전력기기", "price": 498000, "change": 12000, "pct": 2.47, "foreign": 290430, "trend": 90410, "streak": 6, "score": 79},
    {"code": "012330", "name": "현대모비스", "theme": "자동차", "price": 761000, "change": -7000, "pct": -0.91, "foreign": -4598727, "trend": -1873316, "streak": -17, "score": 78},
    {"code": "010120", "name": "LS ELECTRIC", "theme": "전력기기", "price": 286000, "change": 8500, "pct": 3.06, "foreign": 260112, "trend": 94120, "streak": 5, "score": 76},
]


HUKE_PREFERRED_PAIRS: list[dict[str, Any]] = [
    {"common_code": "003550", "common_name": "LG", "preferred_code": "003555", "preferred_name": "LG우", "market": "KOSPI", "common_price": 165800, "preferred_price": 91200, "average_gap_pct": 25.09, "trading_value": 47.6, "same_days": 107, "quality": "good", "grade": "B", "notes": ["배당 상세 DB 미연결"]},
    {"common_code": "336370", "common_name": "솔루스첨단소재", "preferred_code": "33637L", "preferred_name": "솔루스첨단소재2우B", "market": "KOSPI", "common_price": 11960, "preferred_price": 2690, "average_gap_pct": 61.72, "trading_value": 0.8986, "same_days": 107, "quality": "watch", "grade": "C", "notes": ["품절 거래 주의"]},
    {"common_code": "000150", "common_name": "두산", "preferred_code": "000157", "preferred_name": "두산2우B", "market": "KOSPI", "common_price": 2203000, "preferred_price": 584000, "average_gap_pct": 57.84, "trading_value": 13.8, "same_days": 107, "quality": "good", "grade": "A", "notes": []},
    {"common_code": "000150", "common_name": "두산", "preferred_code": "000155", "preferred_name": "두산우", "market": "KOSPI", "common_price": 2203000, "preferred_price": 736000, "average_gap_pct": 51.70, "trading_value": 191.3, "same_days": 107, "quality": "good", "grade": "A", "notes": []},
    {"common_code": "008060", "common_name": "대덕", "preferred_code": "00806K", "preferred_name": "대덕1우", "market": "KOSPI", "common_price": 20400, "preferred_price": 13130, "average_gap_pct": 21.11, "trading_value": 3.2, "same_days": 107, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "005380", "common_name": "현대차", "preferred_code": "005389", "preferred_name": "현대차3우B", "market": "KOSPI", "common_price": 750000, "preferred_price": 275000, "average_gap_pct": 49.65, "trading_value": 84.9, "same_days": 107, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "000810", "common_name": "삼성화재", "preferred_code": "000815", "preferred_name": "삼성화재우", "market": "KOSPI", "common_price": 604000, "preferred_price": 381500, "average_gap_pct": 23.19, "trading_value": 101.9, "same_days": 107, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "336260", "common_name": "두산퓨얼셀", "preferred_code": "33626L", "preferred_name": "두산퓨얼셀2우B", "market": "KOSPI", "common_price": 89600, "preferred_price": 10500, "average_gap_pct": 75.16, "trading_value": 4.6, "same_days": 5, "quality": "watch", "grade": "A", "notes": ["동일 거래일 부족"]},
    {"common_code": "066570", "common_name": "LG전자", "preferred_code": "066575", "preferred_name": "LG전자우", "market": "KOSPI", "common_price": 380500, "preferred_price": 124400, "average_gap_pct": 54.21, "trading_value": 688.9, "same_days": 107, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "005380", "common_name": "현대차", "preferred_code": "005387", "preferred_name": "현대차2우B", "market": "KOSPI", "common_price": 750000, "preferred_price": 295500, "average_gap_pct": 47.53, "trading_value": 861.9, "same_days": 107, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "005380", "common_name": "현대차", "preferred_code": "005385", "preferred_name": "현대차우", "market": "KOSPI", "common_price": 750000, "preferred_price": 295000, "average_gap_pct": 47.95, "trading_value": 580.5, "same_days": 107, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "000720", "common_name": "현대건설", "preferred_code": "000725", "preferred_name": "현대건설우", "market": "KOSPI", "common_price": 58500, "preferred_price": 23700, "average_gap_pct": 47.30, "trading_value": 8.2, "same_days": 107, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "012630", "common_name": "HDC", "preferred_code": "012635", "preferred_name": "HDC우", "market": "KOSPI", "common_price": 13200, "preferred_price": 7680, "average_gap_pct": 28.72, "trading_value": 1.1, "same_days": 101, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "010060", "common_name": "OCI홀딩스", "preferred_code": "010067", "preferred_name": "OCI홀딩스우", "market": "KOSPI", "common_price": 99500, "preferred_price": 61200, "average_gap_pct": 27.10, "trading_value": 2.5, "same_days": 96, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "004020", "common_name": "현대제철", "preferred_code": "004025", "preferred_name": "현대제철우", "market": "KOSPI", "common_price": 37800, "preferred_price": 22600, "average_gap_pct": 30.41, "trading_value": 0.74, "same_days": 83, "quality": "watch", "grade": "C", "notes": ["거래대금 부족"]},
    {"common_code": "000880", "common_name": "한화", "preferred_code": "00088K", "preferred_name": "한화3우B", "market": "KOSPI", "common_price": 60300, "preferred_price": 36500, "average_gap_pct": 31.90, "trading_value": 12.6, "same_days": 107, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "004990", "common_name": "롯데지주", "preferred_code": "00499K", "preferred_name": "롯데지주우", "market": "KOSPI", "common_price": 38200, "preferred_price": 22400, "average_gap_pct": 32.77, "trading_value": 0.95, "same_days": 90, "quality": "watch", "grade": "C", "notes": ["거래대금 부족"]},
    {"common_code": "005490", "common_name": "POSCO홀딩스", "preferred_code": "005495", "preferred_name": "POSCO홀딩스우", "market": "KOSPI", "common_price": 438000, "preferred_price": 296000, "average_gap_pct": 25.60, "trading_value": 21.4, "same_days": 107, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "051900", "common_name": "LG생활건강", "preferred_code": "051905", "preferred_name": "LG생활건강우", "market": "KOSPI", "common_price": 426000, "preferred_price": 252500, "average_gap_pct": 35.11, "trading_value": 9.8, "same_days": 107, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "034220", "common_name": "LG디스플레이", "preferred_code": "03422K", "preferred_name": "LG디스플레이우", "market": "KOSPI", "common_price": 15100, "preferred_price": 9100, "average_gap_pct": 33.02, "trading_value": 1.7, "same_days": 91, "quality": "watch", "grade": "C", "notes": ["거래대금 부족"]},
    {"common_code": "009150", "common_name": "삼성전기", "preferred_code": "009155", "preferred_name": "삼성전기우", "market": "KOSPI", "common_price": 125500, "preferred_price": 81800, "average_gap_pct": 30.25, "trading_value": 18.9, "same_days": 107, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "001040", "common_name": "CJ", "preferred_code": "001045", "preferred_name": "CJ우", "market": "KOSPI", "common_price": 164800, "preferred_price": 98600, "average_gap_pct": 36.02, "trading_value": 6.5, "same_days": 107, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "006800", "common_name": "미래에셋증권", "preferred_code": "006805", "preferred_name": "미래에셋증권우", "market": "KOSPI", "common_price": 14150, "preferred_price": 8020, "average_gap_pct": 37.92, "trading_value": 7.1, "same_days": 107, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "011170", "common_name": "롯데케미칼", "preferred_code": "011175", "preferred_name": "롯데케미칼우", "market": "KOSPI", "common_price": 78300, "preferred_price": 49600, "average_gap_pct": 34.10, "trading_value": 2.0, "same_days": 96, "quality": "good", "grade": "B", "notes": []},
    {"common_code": "003620", "common_name": "KG모빌리티", "preferred_code": "00362K", "preferred_name": "KG모빌리티우", "market": "KOSPI", "common_price": 7120, "preferred_price": 4240, "average_gap_pct": 36.60, "trading_value": 0.22, "same_days": 28, "quality": "missing", "grade": "D", "notes": ["동일 거래일 부족", "거래대금 부족"]},
    {"common_code": "032350", "common_name": "롯데관광개발", "preferred_code": "03235K", "preferred_name": "롯데관광개발우", "market": "KOSPI", "common_price": 9250, "preferred_price": 5980, "average_gap_pct": 32.20, "trading_value": 0.18, "same_days": 21, "quality": "missing", "grade": "D", "notes": ["데이터 부족"]},
    {"common_code": "034810", "common_name": "해성산업", "preferred_code": "03481K", "preferred_name": "해성산업1우", "market": "KOSDAQ", "common_price": 6500, "preferred_price": 6060, "average_gap_pct": 6.77, "trading_value": 0.06, "same_days": 30, "quality": "watch", "grade": "C", "notes": ["거래대금 부족"]},
    {"common_code": "021040", "common_name": "대호특수강", "preferred_code": "021045", "preferred_name": "대호특수강우", "market": "KOSDAQ", "common_price": 1004, "preferred_price": 2595, "average_gap_pct": -158.47, "trading_value": 0.01, "same_days": 30, "quality": "watch", "grade": "C", "notes": ["거래대금 부족"]},
    {"common_code": "032680", "common_name": "소프트센", "preferred_code": "032685", "preferred_name": "소프트센우", "market": "KOSDAQ", "common_price": 919, "preferred_price": 23000, "average_gap_pct": -2402.72, "trading_value": 0.25, "same_days": 30, "quality": "watch", "grade": "C", "notes": ["거래대금 부족"]},
]


HUKE_THEME_DETAIL_STOCKS: dict[str, list[dict[str, Any]]] = {
    "반도체": [
        {"code": "005930", "name": "삼성전자", "price": 362500, "pct": 10.88, "amount": 310.1},
        {"code": "000660", "name": "SK하이닉스", "price": 2363000, "pct": 1.29, "amount": 292.4},
        {"code": "042700", "name": "한미반도체", "price": 127900, "pct": 6.12, "amount": 73.9},
        {"code": "000990", "name": "DB하이텍", "price": 53400, "pct": 2.04, "amount": 38.6},
        {"code": "403870", "name": "HPSP", "price": 42100, "pct": -1.31, "amount": 31.5},
    ],
    "AI": [
        {"code": "035420", "name": "NAVER", "price": 244500, "pct": 17.31, "amount": 75.3},
        {"code": "066570", "name": "LG전자", "price": 104800, "pct": 29.86, "amount": 42.8},
        {"code": "018260", "name": "삼성에스디에스", "price": 174600, "pct": 17.56, "amount": 35.1},
        {"code": "035720", "name": "카카오", "price": 61200, "pct": 5.24, "amount": 18.7},
        {"code": "007660", "name": "이수페타시스", "price": 43800, "pct": 3.67, "amount": 17.2},
    ],
    "자동차": [
        {"code": "005380", "name": "현대차", "price": 761000, "pct": -0.91, "amount": 47.3},
        {"code": "012330", "name": "현대모비스", "price": 761000, "pct": -0.91, "amount": 30.4},
        {"code": "000270", "name": "기아", "price": 106200, "pct": 1.92, "amount": 24.9},
        {"code": "204320", "name": "HL만도", "price": 45650, "pct": 2.18, "amount": 15.7},
        {"code": "011210", "name": "현대위아", "price": 68200, "pct": -1.42, "amount": 12.2},
    ],
    "2차전지": [
        {"code": "373220", "name": "LG에너지솔루션", "price": 377000, "pct": 3.39, "amount": 25.2},
        {"code": "006400", "name": "삼성SDI", "price": 298500, "pct": 2.11, "amount": 20.1},
        {"code": "247540", "name": "에코프로비엠", "price": 182000, "pct": -1.22, "amount": 15.5},
        {"code": "086520", "name": "에코프로", "price": 84600, "pct": 4.18, "amount": 13.3},
    ],
    "전력기기": [
        {"code": "010120", "name": "LS ELECTRIC", "price": 286000, "pct": 3.06, "amount": 24.6},
        {"code": "001440", "name": "대한전선", "price": 125500, "pct": -2.18, "amount": 18.2},
        {"code": "298040", "name": "효성중공업", "price": 498000, "pct": 2.47, "amount": 16.4},
        {"code": "267260", "name": "HD현대일렉트릭", "price": 491000, "pct": -1.83, "amount": 14.0},
        {"code": "103590", "name": "일진전기", "price": 40500, "pct": 3.34, "amount": 8.5},
    ],
    "방산": [
        {"code": "012450", "name": "한화에어로스페이스", "price": 1251000, "pct": -0.56, "amount": 16.4},
        {"code": "079550", "name": "LIG넥스원", "price": 257500, "pct": 4.13, "amount": 12.5},
        {"code": "047810", "name": "한국항공우주", "price": 73200, "pct": 2.40, "amount": 10.9},
        {"code": "064350", "name": "현대로템", "price": 88500, "pct": -1.75, "amount": 8.6},
    ],
    "원전": [
        {"code": "034020", "name": "두산에너빌리티", "price": 32600, "pct": 2.67, "amount": 14.0},
        {"code": "051600", "name": "한전KPS", "price": 48200, "pct": 1.36, "amount": 7.8},
        {"code": "052690", "name": "한전기술", "price": 81600, "pct": 3.22, "amount": 6.4},
    ],
    "금융": [
        {"code": "032830", "name": "삼성생명", "price": 101800, "pct": 1.85, "amount": 14.0},
        {"code": "055550", "name": "신한지주", "price": 65400, "pct": 2.41, "amount": 12.7},
        {"code": "086790", "name": "하나금융지주", "price": 77100, "pct": 1.15, "amount": 10.1},
    ],
    "조선": [
        {"code": "329180", "name": "HD현대중공업", "price": 338000, "pct": -0.24, "amount": 10.5},
        {"code": "010140", "name": "삼성중공업", "price": 18900, "pct": 2.55, "amount": 8.9},
        {"code": "042660", "name": "한화오션", "price": 74500, "pct": -1.68, "amount": 7.3},
    ],
    "바이오": [
        {"code": "128940", "name": "한미약품", "price": 363000, "pct": 1.97, "amount": 8.3},
        {"code": "068270", "name": "셀트리온", "price": 187900, "pct": 4.21, "amount": 7.6},
        {"code": "207940", "name": "삼성바이오로직스", "price": 1095000, "pct": 0.82, "amount": 6.8},
        {"code": "000100", "name": "유한양행", "price": 118400, "pct": 2.65, "amount": 5.4},
    ],
    "통신장비": [
        {"code": "017670", "name": "SK텔레콤", "price": 106700, "pct": 4.71, "amount": 1.7},
        {"code": "032640", "name": "LG유플러스", "price": 12820, "pct": -0.23, "amount": 1.4},
        {"code": "030200", "name": "KT", "price": 52100, "pct": 1.08, "amount": 1.2},
    ],
    "소프트웨어": [
        {"code": "022100", "name": "포스코DX", "price": 44150, "pct": 2.32, "amount": 0.8},
        {"code": "035510", "name": "신세계I&C", "price": 13450, "pct": 3.43, "amount": 0.2},
        {"code": "012510", "name": "더존비즈온", "price": 120100, "pct": 0.08, "amount": 0.2},
    ],
}


def _theme_rows(items: list[tuple[str, str, int, float, float]]) -> list[dict[str, Any]]:
    return [{"code": code, "name": name, "price": price, "pct": pct, "amount": amount} for code, name, price, pct, amount in items]


_THEME_UNIVERSE_CACHE: dict[str, Any] | None = None


def _load_krx_theme_universe() -> dict[str, Any]:
    global _THEME_UNIVERSE_CACHE
    if _THEME_UNIVERSE_CACHE is not None:
        return _THEME_UNIVERSE_CACHE
    path = Path(__file__).resolve().parents[1] / "config" / "krx_theme_universe.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = {"themes": []}
    _THEME_UNIVERSE_CACHE = data if isinstance(data, dict) else {"themes": []}
    return _THEME_UNIVERSE_CACHE


def _theme_universe_buckets(theme_name: Any, parent_theme: Any = None) -> list[str]:
    name = str(theme_name or "")
    parent = str(parent_theme or "")
    text = f"{parent}/{name}" if parent else name
    buckets: list[str] = []

    def add(bucket: str) -> None:
        if bucket and bucket not in buckets:
            buckets.append(bucket)

    add(name)
    if parent in {row["name"] for row in HUKE_THEME_SECTORS}:
        add(parent)
    if "반도체" in text:
        add("반도체")
    if any(token in text for token in ["전력기기", "전선", "전력망", "스마트그리드", "변압기"]):
        add("전력기기")
    if "전기부품" in text:
        add("전자부품")
    if "원전" in text:
        add("원전")
    if "조선" in text:
        add("조선")
    if any(token in text for token in ["방산", "우주"]):
        add("방산")
    if "자동차" in text:
        add("자동차")
    if "2차전지" in text or "이차전지" in text:
        add("2차전지")
    if "화학" in text or "정유" in text:
        add("화학/소재")
        add("에너지")
    if "바이오" in text or "의료AI" in text or "디지털헬스" in text:
        add("바이오")
        if any(token in text for token in ["의료AI", "디지털헬스", "미용", "헬스케어"]):
            add("의료기기")
    if any(token in text for token in ["은행", "금융", "보험", "증권"]):
        add("금융")
        if "핀테크" in text:
            add("핀테크")
    if (
        "인터넷" in text
        or "인공지능" in text
        or ("플랫폼" in text and "바이오" not in text)
        or ("AI" in text and "의료AI" not in text)
    ):
        add("AI")
    if any(token in text for token in ["소프트웨어", "보안"]):
        add("소프트웨어")
        if "보안" in text:
            add("보안")
    if "게임" in text:
        add("게임")
    if any(token in text for token in ["엔터", "미디어"]):
        add("엔터/콘텐츠")
    if any(token in text for token in ["화장품", "미용"]):
        add("화장품")
    if "음식료" in text:
        add("음식료")
    if any(token in text for token in ["유통", "의류", "여행"]):
        add("소비재")
        add("리테일테크")
    if any(token in text for token in ["건설", "기계"]):
        add("건설")
    if "로봇" in text or "자동화" in text:
        add("로봇")
    if any(token in text for token in ["통신", "IDC"]):
        add("통신장비")
    if any(token in text for token in ["지주", "밸류업"]):
        add("기타")
    if any(token in text for token in ["해운", "항공", "물류"]):
        add("물류/운송")
    return buckets


def _huke_known_stock_values() -> dict[str, dict[str, Any]]:
    values: dict[str, dict[str, Any]] = {}
    for row in HUKE_STOCKS:
        code = str(row.get("code") or "")
        if code:
            values[code] = dict(row)
    for theme, rows in HUKE_THEME_DETAIL_STOCKS.items():
        for row in rows:
            code = str(row.get("code") or "")
            if not code:
                continue
            current = values.setdefault(code, {})
            current.setdefault("theme", theme)
            for key in ("name", "price", "pct", "amount", "score"):
                if row.get(key) not in (None, ""):
                    current[key] = row.get(key)
    return values


def _round_naver_eok_amount(value: float) -> float:
    return round(value, 2) if abs(value) < 1 else round(value, 1)


def _parse_naver_eok_value(value: Any) -> float | None:
    if value in (None, ""):
        return None
    text = str(value).strip().replace(",", "")
    if not text or text in {"-", "N/A"}:
        return None
    sign = -1 if text.startswith("-") else 1
    text = text.lstrip("+-").strip()
    if "백만" in text:
        number = _to_number(text.split("백만", 1)[0])
        return _round_naver_eok_amount(sign * number / 100) if number is not None else None
    total = 0.0
    found_unit = False
    jo_match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*조", text)
    if jo_match:
        total += float(jo_match.group(1)) * 10000
        found_unit = True
    eok_match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*억", text)
    if eok_match:
        total += float(eok_match.group(1))
        found_unit = True
    if found_unit:
        return _round_naver_eok_amount(sign * total)
    number = _to_number(text)
    if number is None:
        return None
    return _round_naver_eok_amount(sign * number / 100_000_000)


def _naver_stock_api_json(url: str) -> Any:
    req = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": NAVER_STOCK_QUOTE_USER_AGENT,
        },
    )
    with urlopen(req, timeout=NAVER_STOCK_QUOTE_TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode("utf-8"))


def _naver_total_info_map(payload: dict[str, Any]) -> dict[str, Any]:
    infos = payload.get("totalInfos") if isinstance(payload, dict) else []
    result: dict[str, Any] = {}
    for item in infos or []:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "")
        if code:
            result[code] = item.get("value")
    return result


def _normalize_naver_stock_code(code: Any) -> str:
    clean_code = str(code or "").strip().upper()
    return clean_code if NAVER_STOCK_CODE_PATTERN.fullmatch(clean_code) else ""


def _fetch_naver_stock_quote_uncached(code: str) -> dict[str, Any] | None:
    clean_code = _normalize_naver_stock_code(code)
    if not clean_code:
        return None
    basic_payload = _naver_stock_api_json(f"https://m.stock.naver.com/api/stock/{clean_code}/basic")
    integration_payload = _naver_stock_api_json(f"https://m.stock.naver.com/api/stock/{clean_code}/integration")
    info_map = _naver_total_info_map(integration_payload if isinstance(integration_payload, dict) else {})
    price = _first_price_number(basic_payload.get("closePrice") if isinstance(basic_payload, dict) else None, info_map.get("lastClosePrice"))
    pct = _first_number(basic_payload.get("fluctuationsRatio") if isinstance(basic_payload, dict) else None)
    volume = _first_number(info_map.get("accumulatedTradingVolume"))
    amount = _parse_naver_eok_value(info_map.get("accumulatedTradingValue"))
    market_cap = _parse_naver_eok_value(info_map.get("marketValue"))
    amount_estimated = False
    if amount is None and price is not None and volume is not None:
        amount = _round_naver_eok_amount(price * volume / 100_000_000)
        amount_estimated = True
    if price is None and pct is None and amount is None:
        return None
    return {
        "code": clean_code,
        "name": integration_payload.get("stockName") if isinstance(integration_payload, dict) else None,
        "price": int(price) if price is not None and float(price).is_integer() else price,
        "pct": round(pct, 2) if pct is not None else None,
        "amount": _round_naver_eok_amount(amount) if amount is not None else None,
        "marketCap": _round_naver_eok_amount(market_cap) if market_cap is not None else None,
        "volume": int(volume) if volume is not None else None,
        "quote_status": "verified",
        "quote_source": "naver_mobile_stock",
        "quote_amount_estimated": amount_estimated,
        "quote_date": str((basic_payload.get("localTradedAt") if isinstance(basic_payload, dict) else "") or "")[:10],
        "quote_time": basic_payload.get("localTradedAt") if isinstance(basic_payload, dict) else None,
        "quote_market_status": basic_payload.get("marketStatus") if isinstance(basic_payload, dict) else None,
        "quote_delay_time": basic_payload.get("delayTime") if isinstance(basic_payload, dict) else None,
        "quote_delay_name": basic_payload.get("delayTimeName") if isinstance(basic_payload, dict) else None,
        "collected_at": datetime.now(KST).replace(microsecond=0).isoformat(),
    }


def _fetch_naver_stock_quote(code: str, *, force_refresh: bool = False) -> dict[str, Any] | None:
    clean_code = _normalize_naver_stock_code(code)
    if not clean_code:
        return None
    now = time.time()
    if not force_refresh:
        with _NAVER_STOCK_QUOTE_LOCK:
            cached = _NAVER_STOCK_QUOTE_CACHE.get(clean_code)
            if cached and now - cached[0] < NAVER_STOCK_QUOTE_TTL_SECONDS:
                return dict(cached[1]) if isinstance(cached[1], dict) else None
    try:
        quote = _fetch_naver_stock_quote_uncached(clean_code)
    except Exception:
        quote = None
    with _NAVER_STOCK_QUOTE_LOCK:
        _NAVER_STOCK_QUOTE_CACHE[clean_code] = (now, dict(quote) if isinstance(quote, dict) else None)
    return quote


# --- 토스증권 Open API (시세 보강: 현재가/시총 벌크) ---------------------------
_TOSS_TOKEN_CACHE: dict[str, Any] = {"token": "", "expires_at": 0.0}
_TOSS_TOKEN_LOCK = threading.RLock()
_TOSS_OVERLAY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_TOSS_OVERLAY_TTL_SECONDS = 300
_TOSS_DISABLED_UNTIL: dict[str, float] = {"ts": 0.0}
# 등락률/거래대금은 종목별 candles 호출이 필요 → 10req/s 한도에 맞춰 스로틀.
_TOSS_CANDLE_LOCK = threading.Lock()
_TOSS_CANDLE_LAST: dict[str, float] = {"ts": 0.0}
_TOSS_CANDLE_MIN_INTERVAL = 0.12


def _toss_env() -> dict[str, str]:
    path = os.environ.get("TOSS_ENV_FILE") or str(Path(__file__).resolve().parents[1] / "config" / "toss.env")
    env: dict[str, str] = {}
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    except Exception:
        return {}
    return env


def _toss_base() -> str:
    return (_toss_env().get("TOSS_OPEN_API_BASE_URL") or "https://openapi.tossinvest.com").rstrip("/")


def _toss_token() -> str:
    now = time.time()
    with _TOSS_TOKEN_LOCK:
        if _TOSS_TOKEN_CACHE["token"] and float(_TOSS_TOKEN_CACHE["expires_at"]) - now > 60:
            return str(_TOSS_TOKEN_CACHE["token"])
    env = _toss_env()
    cid = env.get("TOSS_OPEN_API_CLIENT_ID", "")
    sec = env.get("TOSS_OPEN_API_CLIENT_SECRET", "")
    if not cid or not sec:
        return ""
    try:
        data = urlencode({"grant_type": "client_credentials", "client_id": cid, "client_secret": sec}).encode()
        req = Request(_toss_base() + "/oauth2/token", data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
        with urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        token = str(payload.get("access_token") or "")
        ttl = float(_to_number(payload.get("expires_in")) or 0)
        with _TOSS_TOKEN_LOCK:
            _TOSS_TOKEN_CACHE["token"] = token
            _TOSS_TOKEN_CACHE["expires_at"] = now + max(60.0, ttl - 120.0)
        return token
    except Exception:  # pragma: no cover - 자격증명/네트워크 의존
        return ""


def _toss_get_json(path: str, token: str) -> Any:
    req = Request(_toss_base() + path, headers={"Authorization": "Bearer " + token})
    with urlopen(req, timeout=12) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _toss_candle_throttle() -> None:
    with _TOSS_CANDLE_LOCK:
        wait = _TOSS_CANDLE_MIN_INTERVAL - (time.time() - _TOSS_CANDLE_LAST["ts"])
        if wait > 0:
            time.sleep(wait)
        _TOSS_CANDLE_LAST["ts"] = time.time()


def _toss_candle_change(code: str, token: str) -> dict[str, Any] | None:
    """토스 일봉 2개로 등락률(종가 대비)·거래대금(대표가×거래량, 억) 근사치를 만든다."""
    for attempt in range(3):
        try:
            _toss_candle_throttle()
            data = _toss_get_json("/api/v1/candles?symbol=" + code + "&interval=1d&count=2", token)
            # 응답 형태가 {"result": {"candles": [...]}} 또는 {"candles": [...]} 등으로 올 수 있어 견고하게 파싱.
            result = data.get("result") if isinstance(data, dict) else None
            if isinstance(result, dict):
                candles = result.get("candles")
            elif isinstance(result, list):
                candles = result
            else:
                candles = data.get("candles") if isinstance(data, dict) else None
            if not isinstance(candles, list) or len(candles) < 2:
                return None
            rows = sorted(candles, key=lambda c: str(c.get("timestamp") or ""))
            latest, prev = rows[-1], rows[-2]
            close = _to_number(latest.get("closePrice"))
            prev_close = _to_number(prev.get("closePrice"))
            volume = _to_number(latest.get("volume"))
            high = _to_number(latest.get("highPrice"))
            low = _to_number(latest.get("lowPrice"))
            out: dict[str, Any] = {}
            if prev_close not in (None, 0):
                out["prev_close"] = prev_close  # 오버레이에서 표시가격(lastPrice) 대비 등락률 재계산용
            if close is not None and prev_close not in (None, 0):
                out["pct"] = round((close - prev_close) / prev_close * 100, 2)
            if close is not None and volume:
                typical = (high + low + close) / 3 if (high is not None and low is not None) else close
                out["amount"] = round(typical * volume / 100_000_000, 1)  # 거래대금(억) 근사
            return out or None
        except Exception as exc:  # pragma: no cover - 네트워크/레이트리밋 의존
            if getattr(exc, "code", None) == 429 and attempt < 2:
                headers = getattr(exc, "headers", None)
                retry_after = headers.get("Retry-After") if hasattr(headers, "get") else None
                try:
                    delay = float(retry_after) if retry_after is not None else 0.0
                except (TypeError, ValueError):
                    delay = 0.0
                time.sleep(max(delay, 0.4 * (attempt + 1)))
                continue
            return None
    return None


def _fetch_toss_price_marketcap(codes: list[str], *, with_candles: bool = True) -> dict[str, dict[str, Any]]:
    """토스로 현재가/시총(벌크) + (with_candles면) 등락률/거래대금(종목별 candles)을 받는다.
    토스 candles 엔드포인트는 종목당 ~1s + 8워커/스로틀 한계라 48종목이면 ~10s로 매우 느리다.
    테마맵은 with_candles=False로 벌크(현재가/시총)만 빠르게 받고, 등락률/거래대금은 네이버 폴백(병렬)으로 채운다."""
    now = time.time()
    if now < _TOSS_DISABLED_UNTIL["ts"]:
        return {}
    valid = [str(c) for c in codes if re.fullmatch(r"\d{6}", str(c or ""))]
    out: dict[str, dict[str, Any]] = {}
    pending: list[str] = []
    for code in valid:
        cached = _TOSS_OVERLAY_CACHE.get(code)
        if cached and now - cached[0] < _TOSS_OVERLAY_TTL_SECONDS:
            out[code] = cached[1]
        elif code not in pending:
            pending.append(code)
    if not pending:
        return out
    token = _toss_token()
    if not token:
        _TOSS_DISABLED_UNTIL["ts"] = now + 60
        return out
    try:
        for i in range(0, len(pending), 200):
            chunk = pending[i:i + 200]
            syms = ",".join(chunk)
            prices = _toss_get_json("/api/v1/prices?symbols=" + syms, token)
            stocks = _toss_get_json("/api/v1/stocks?symbols=" + syms, token)
            price_by = {str(r.get("symbol")): _to_number(r.get("lastPrice")) for r in (prices.get("result") or []) if isinstance(r, dict)}
            shares_by = {str(r.get("symbol")): _to_number(r.get("sharesOutstanding")) for r in (stocks.get("result") or []) if isinstance(r, dict)}
            entries: dict[str, dict[str, Any]] = {}
            for code in chunk:
                price = price_by.get(code)
                if price is None or price <= 0:
                    continue
                entry: dict[str, Any] = {
                    "price": int(price) if float(price).is_integer() else price,
                    "quote_source": "toss_open_api",
                }
                shares = shares_by.get(code)
                if shares and shares > 0:
                    entry["marketCap"] = round(price * shares / 100_000_000, 1)
                entries[code] = entry
            # 등락률/거래대금은 종목별 candles로 보강(스로틀·병렬). 실패하면 그 필드만 비고 네이버가 폴백.
            cand_codes = list(entries.keys()) if with_candles else []
            if cand_codes:
                worker_count = max(1, min(8, len(cand_codes)))
                with ThreadPoolExecutor(max_workers=worker_count) as executor:
                    for code, change in zip(cand_codes, executor.map(lambda c: _toss_candle_change(c, token), cand_codes)):
                        if isinstance(change, dict):
                            # 등락률은 표시가격(lastPrice) 대비 전일종가로 재계산 → price와 일치. 없으면 캔들 pct 사용.
                            prev_close = change.get("prev_close")
                            entry_price = entries[code].get("price")
                            if prev_close not in (None, 0) and entry_price not in (None, ""):
                                entries[code]["pct"] = round((float(entry_price) - float(prev_close)) / float(prev_close) * 100, 2)
                            elif change.get("pct") is not None:
                                entries[code]["pct"] = change["pct"]
                            if change.get("amount") is not None:
                                entries[code]["amount"] = change["amount"]
                                entries[code]["amount_estimated"] = True
            for code, entry in entries.items():
                _TOSS_OVERLAY_CACHE[code] = (now, entry)
                out[code] = entry
    except Exception:  # pragma: no cover - 자격증명/네트워크 의존
        _TOSS_DISABLED_UNTIL["ts"] = now + 60
    return out


def _enrich_theme_rows_with_quotes(
    rows: list[dict[str, Any]],
    *,
    fetcher: Any = None,
    max_workers: int = 10,
    force_refresh: bool = False,
) -> list[dict[str, Any]]:
    fetch_quote = fetcher or (lambda code: _fetch_naver_stock_quote(code, force_refresh=force_refresh))
    codes = []
    seen: set[str] = set()
    for row in rows:
        code = _normalize_naver_stock_code(row.get("code"))
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    use_toss = fetcher is None
    # 1) 토스 우선(현재가/시총=벌크, 등락률/거래대금=candles). 커스텀 fetcher(테스트/배치)면 건너뜀.
    toss_overlay: dict[str, dict[str, Any]] = {}
    if use_toss and codes:
        # 토스는 현재가/시총(벌크)만 빠르게. 등락률/거래대금은 아래 네이버 폴백(병렬)이 채운다 → 느린 candles 회피.
        toss_overlay = _fetch_toss_price_marketcap(codes, with_candles=False)

    def _toss_full(code: str) -> bool:
        entry = toss_overlay.get(code)
        return bool(entry and entry.get("price") not in (None, "") and entry.get("pct") is not None)

    # 2) 네이버는 폴백: 토스가 현재가+등락률까지 못 채운 종목만 조회(이중 호출 방지 = 일원화).
    naver_codes = codes if not use_toss else [code for code in codes if not _toss_full(code)]
    quotes: dict[str, dict[str, Any]] = {}
    if naver_codes:
        worker_count = max(1, min(max_workers, len(naver_codes)))
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            for code, quote in zip(naver_codes, executor.map(fetch_quote, naver_codes)):
                if isinstance(quote, dict):
                    quotes[code] = quote
    enriched: list[dict[str, Any]] = []
    for row in rows:
        next_row = dict(row)
        code = _normalize_naver_stock_code(next_row.get("code"))
        quote = quotes.get(code)
        if quote:
            for key in ("name", "price", "pct", "amount", "volume", "marketCap"):
                if quote.get(key) not in (None, ""):
                    next_row[key] = quote.get(key)
            next_row["quote_status"] = "verified"
            next_row["quote_source"] = quote.get("quote_source") or "naver_mobile_stock"
            next_row["quote_date"] = quote.get("quote_date")
            next_row["quote_time"] = quote.get("quote_time")
            next_row["quote_market_status"] = quote.get("quote_market_status")
            next_row["quote_delay_time"] = quote.get("quote_delay_time")
            next_row["quote_delay_name"] = quote.get("quote_delay_name")
            next_row["quote_amount_estimated"] = bool(quote.get("quote_amount_estimated"))
            next_row["quote_collected_at"] = quote.get("collected_at")
        elif not toss_overlay.get(code):
            next_row["quote_status"] = "unavailable" if next_row.get("quote_status") == "needs_quote" else next_row.get("quote_status", "unavailable")
        # 3) 토스 값으로 덮어쓴다(현재가/시총/등락률/거래대금). 빠진 필드는 네이버 폴백값이 남는다.
        toss = toss_overlay.get(code)
        if toss:
            if toss.get("price") not in (None, ""):
                next_row["price"] = toss["price"]
            if toss.get("marketCap") not in (None, ""):
                next_row["marketCap"] = toss["marketCap"]
            if toss.get("pct") is not None:
                next_row["pct"] = toss["pct"]
            if toss.get("amount") is not None:
                next_row["amount"] = toss["amount"]
                next_row["quote_amount_estimated"] = True
            next_row["quote_status"] = "verified"  # 토스 실시세로 인정
            next_row["price_source"] = "toss_open_api"
            if toss.get("pct") is not None:
                next_row["quote_source"] = "toss_open_api"  # 등락률까지 토스면 완전 일원화
        enriched.append(next_row)
    return enriched


def _related_stock_code(row: dict[str, Any]) -> str:
    return _normalize_naver_stock_code(_first_text(row.get("symbol"), row.get("code")))


def _related_stock_supply_source(row: dict[str, Any]) -> dict[str, Any]:
    source = dict(row)
    for key in ("supply", "flow", "flow_snapshot", "symbol_flow"):
        nested = row.get(key)
        if isinstance(nested, dict):
            source.update(nested)
    return source


def _related_stock_supply_summary(row: dict[str, Any]) -> list[dict[str, Any]]:
    source = _related_stock_supply_source(row)
    price = _first_price_number(source.get("price"), source.get("current_price"), source.get("closePrice"))
    investor_amount_unit = str(source.get("investor_amount_unit") or source.get("amount_unit") or "won")
    items = [
        _supply_item(
            "프로그램",
            _first_number(
                source.get("program_net_buy_qty"),
                source.get("program_net_buy_quantity"),
                source.get("program_net_buy"),
                source.get("program"),
            ),
            amount=_first_number(source.get("program_net_buy_amt"), source.get("program_net_buy_amount")),
            amount_unit=str(source.get("program_net_buy_amt_unit") or source.get("program_amount_unit") or investor_amount_unit),
            estimate_price=price,
            time=source.get("program_time"),
            zero_is_missing=True,
        ),
        _supply_item(
            "외국인",
            _first_number(
                source.get("foreign_net_buy_qty"),
                source.get("foreign_net_buy_quantity"),
                source.get("foreign_net_buy"),
                source.get("foreignerPureBuyQuant"),
                source.get("foreign"),
            ),
            amount=_first_number(source.get("foreign_net_buy_amt"), source.get("foreign_net_buy_amount")),
            amount_unit=str(source.get("foreign_net_buy_amt_unit") or investor_amount_unit),
            estimate_price=price,
            zero_is_missing=True,
        ),
        _supply_item(
            "기관",
            _first_number(
                source.get("institution_net_buy_qty"),
                source.get("institution_net_buy_quantity"),
                source.get("institution_net_buy"),
                source.get("organPureBuyQuant"),
                source.get("institution"),
            ),
            amount=_first_number(source.get("institution_net_buy_amt"), source.get("institution_net_buy_amount")),
            amount_unit=str(source.get("institution_net_buy_amt_unit") or investor_amount_unit),
            estimate_price=price,
            zero_is_missing=True,
        ),
        _supply_item(
            "개인",
            _first_number(
                source.get("individual_net_buy_qty"),
                source.get("individual_net_buy_quantity"),
                source.get("individual_net_buy"),
                source.get("individualPureBuyQuant"),
                source.get("individual"),
            ),
            amount=_first_number(source.get("individual_net_buy_amt"), source.get("individual_net_buy_amount")),
            amount_unit=str(source.get("individual_net_buy_amt_unit") or investor_amount_unit),
            estimate_price=price,
            zero_is_missing=True,
        ),
    ]
    return [item for item in items if item.get("qty") is not None or item.get("amount") is not None]


def _enrich_related_stocks(rows: list[dict[str, Any]], *, fetcher: Any = None, max_workers: int = 8) -> list[dict[str, Any]]:
    source_rows = [dict(row) for row in rows if isinstance(row, dict)]
    if not source_rows:
        return []
    codes: list[str] = []
    seen: set[str] = set()
    for row in source_rows[:12]:
        code = _related_stock_code(row)
        if code and code not in seen:
            seen.add(code)
            codes.append(code)

    quotes: dict[str, dict[str, Any]] = {}
    fetch_quote = fetcher or _fetch_naver_stock_quote
    if codes and fetch_quote:
        worker_count = max(1, min(max_workers, len(codes)))
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            for code, quote in zip(codes, executor.map(fetch_quote, codes)):
                if isinstance(quote, dict):
                    quotes[code] = quote

    known_values = _huke_known_stock_values()
    enriched: list[dict[str, Any]] = []
    for row in source_rows:
        next_row = dict(row)
        code = _related_stock_code(next_row)
        if code:
            next_row.setdefault("code", code)
            next_row.setdefault("symbol", code)
        known = known_values.get(code) or {}
        for key in ("name", "price", "pct", "amount"):
            if next_row.get(key) in (None, "") and known.get(key) not in (None, ""):
                next_row[key] = known.get(key)
        quote = quotes.get(code) or {}
        if quote:
            for key in ("name", "price", "pct", "amount", "volume", "marketCap"):
                if quote.get(key) not in (None, ""):
                    next_row[key] = quote.get(key)
            next_row["quote_status"] = quote.get("quote_status") or "verified"
            next_row["quote_source"] = quote.get("quote_source") or "naver_mobile_stock"
            next_row["quote_date"] = quote.get("quote_date")
            next_row["quote_time"] = quote.get("quote_time")
            next_row["quote_amount_estimated"] = bool(quote.get("quote_amount_estimated"))
        elif known and not next_row.get("quote_status"):
            next_row["quote_status"] = "seed"
        if not isinstance(next_row.get("supply_summary"), list):
            next_row["supply_summary"] = _related_stock_supply_summary(next_row)
        enriched.append(next_row)
    return enriched


def _theme_universe_rows_for(theme: str, *, sector_amount: float = 1.0, sector_pct: float = 0) -> list[dict[str, Any]]:
    data = _load_krx_theme_universe()
    known_by_code = _huke_known_stock_values()
    canonical_theme = _theme_sector_canonical_name(theme)
    merge_aliases = canonical_theme == theme
    theme_members = set(_theme_sector_member_names(theme)) if merge_aliases else {theme}
    rows: list[dict[str, Any]] = []
    for theme_idx, item in enumerate(data.get("themes") or []):
        if not isinstance(item, dict):
            continue
        buckets = _theme_universe_buckets(item.get("name"), item.get("parent_theme"))
        canonical_buckets = {_theme_sector_canonical_name(bucket) for bucket in buckets} if merge_aliases else set()
        if merge_aliases and theme not in canonical_buckets and not theme_members.intersection(buckets):
            continue
        if not merge_aliases and theme not in buckets:
            continue
        subtheme = str(item.get("name") or "")
        members = item.get("members") if isinstance(item.get("members"), list) else []
        for member_idx, member in enumerate(members):
            if not isinstance(member, dict):
                continue
            code = str(member.get("code") or "").strip()
            name = str(member.get("name") or "").strip()
            if not code or not name:
                continue
            rank = len(rows)
            known = known_by_code.get(code) or {}
            known_amount = _to_number(known.get("amount"))
            known_price = _to_number(known.get("price"))
            known_pct = _to_number(known.get("pct"))
            has_known_quote = any(value is not None for value in (known_amount, known_price, known_pct))
            rows.append(
                {
                    "code": code,
                    "name": name,
                    "theme": theme,
                    "subtheme": subtheme,
                    "price": known_price,
                    "pct": known_pct,
                    "amount": round(known_amount, 1) if known_amount is not None else None,
                    "score": known.get("score") or max(55, 76 - min(18, theme_idx) + max(0, 8 - member_idx)),
                    "source": "krx_theme_universe",
                    "quote_status": "seed" if has_known_quote else "needs_quote",
                }
            )
    return rows


def _theme_universe_sector_base_name(theme_name: Any, parent_theme: Any, base_names: set[str]) -> str:
    parent = str(parent_theme or "")
    canonical_parent = _theme_sector_canonical_name(parent)
    if canonical_parent in base_names:
        return canonical_parent
    name = str(theme_name or "")
    canonical_name = _theme_sector_canonical_name(name)
    if canonical_name in base_names:
        return canonical_name
    for bucket in _theme_universe_buckets(name, parent):
        canonical_bucket = _theme_sector_canonical_name(bucket)
        if canonical_bucket in base_names and canonical_bucket != name:
            return canonical_bucket
    return ""


def _huke_theme_universe_sector_rows() -> list[dict[str, Any]]:
    data = _load_krx_theme_universe()
    base_by_name = {str(row.get("name") or ""): dict(row) for row in HUKE_THEME_SECTORS}
    base_names = set(base_by_name)
    grouped: dict[str, dict[str, Any]] = {}
    for item in data.get("themes") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        members = item.get("members") if isinstance(item.get("members"), list) else []
        member_codes = {str(member.get("code") or "").strip() for member in members if isinstance(member, dict) and member.get("code")}
        count = len(member_codes) or len(members)
        if count <= 0:
            continue
        base_name = _theme_universe_sector_base_name(name, item.get("parent_theme"), base_names)
        group_name = base_name or ("기타" if "기타" in base_names else name)
        group = grouped.setdefault(
            group_name,
            {
                "name": group_name,
                "codes": set(),
                "member_total": 0,
                "subtheme_count": 0,
                "leaders": [],
                "order": 1000 + len(grouped),
            },
        )
        group["codes"].update(member_codes)
        group["member_total"] += count
        group["subtheme_count"] += 1
        leader = next((str(member.get("name") or "").strip() for member in members if isinstance(member, dict) and member.get("name")), name)
        group["leaders"].append((count, leader))

    rows: list[dict[str, Any]] = []
    for group_name, group in grouped.items():
        count = len(group["codes"]) or int(group.get("member_total") or 0)
        base = base_by_name.get(group_name, {})
        base_amount = float(base.get("amount") or max(0.4, count * 0.18))
        amount = round(max(0.4, base_amount), 1)
        pct = float(base.get("pct") or 0)
        base_up = float(base.get("up") or 0)
        base_down = float(base.get("down") or 0)
        up_ratio = base_up / (base_up + base_down) if (base_up + base_down) > 0 else (0.62 if pct >= 0 else 0.38)
        up_count = max(0, min(count, int(round(count * up_ratio))))
        leaders = sorted(group.get("leaders") or [], key=lambda row: row[0], reverse=True)
        rows.append(
            {
                "name": group_name,
                "count": count,
                "amount": amount,
                "pct": pct,
                "leader": base.get("leader") or (leaders[0][1] if leaders else group_name),
                "up": up_count,
                "down": max(0, count - up_count),
                "subtheme_count": int(group.get("subtheme_count") or 0),
                "source": "krx_theme_universe_aggregate",
                "order": int(group.get("order") or 1000),
            }
        )
    return rows


def _huke_theme_sectors(stocks: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    sector_by_name: dict[str, dict[str, Any]] = {}
    for order, row in enumerate(HUKE_THEME_SECTORS):
        raw_name = str(row.get("name") or "")
        name = _theme_sector_canonical_name(raw_name)
        if name:
            next_row = {"order": order, "source": "seed", **dict(row), "name": name, "merged_themes": [raw_name]}
            if name in sector_by_name:
                _merge_huke_theme_sector_row(sector_by_name[name], next_row)
            else:
                sector_by_name[name] = next_row
    for row in _huke_theme_universe_sector_rows():
        name = _theme_sector_canonical_name(row.get("name"))
        if not name:
            continue
        row = {**row, "name": name}
        if name in sector_by_name:
            existing = sector_by_name[name]
            existing["count"] = max(int(existing.get("count") or 0), int(row.get("count") or 0))
            existing["amount"] = max(float(existing.get("amount") or 0), float(row.get("amount") or 0))
            existing["up"] = max(int(existing.get("up") or 0), int(row.get("up") or 0))
            existing["down"] = max(int(existing.get("down") or 0), int(row.get("down") or 0))
            existing["leader"] = existing.get("leader") or row.get("leader")
            existing["source"] = f"{existing.get('source')}:universe"
        else:
            sector_by_name[name] = dict(row)

    for row in stocks or []:
        theme = _theme_sector_canonical_name(row.get("theme"))
        if not theme or theme in sector_by_name:
            continue
        sector_by_name[theme] = {
            "name": theme,
            "count": 1,
            "amount": 0.4,
            "pct": float(row.get("pct") or 0),
            "leader": row.get("name") or theme,
            "up": 1 if float(row.get("pct") or 0) >= 0 else 0,
            "down": 0 if float(row.get("pct") or 0) >= 0 else 1,
            "source": "live_stock_theme",
            "order": 2000 + len(sector_by_name),
        }
    ordered = sorted(sector_by_name.values(), key=lambda row: (float(row.get("amount") or 0), -int(row.get("order") or 0)), reverse=True)
    return [row for row in ordered if str(row.get("name") or "") not in _HEATMAP_EXCLUDED_SECTORS]


HUKE_THEME_DETAIL_STOCKS.update(
    {
        "반도체": _theme_rows(
            [
                ("005930", "삼성전자", 362500, 10.88, 310.1),
                ("000660", "SK하이닉스", 2363000, 1.29, 292.4),
                ("042700", "한미반도체", 127900, 6.12, 73.9),
                ("000990", "DB하이텍", 53400, 2.04, 38.6),
                ("403870", "HPSP", 42100, -1.31, 31.5),
                ("058470", "리노공업", 218000, 1.74, 28.4),
                ("039030", "이오테크닉스", 178000, 3.08, 25.7),
                ("067310", "하나마이크론", 23100, 2.63, 21.5),
                ("036540", "SFA반도체", 6120, 1.18, 18.1),
                ("064760", "티씨케이", 101500, -0.86, 15.4),
                ("095340", "ISC", 74200, 2.21, 14.8),
                ("240810", "원익IPS", 37800, 1.92, 14.2),
                ("222800", "심텍", 32200, -1.04, 12.6),
                ("140860", "파크시스템스", 174000, 2.11, 11.8),
                ("101490", "에스앤에스텍", 36100, 1.05, 10.9),
                ("089030", "테크윙", 48100, 4.36, 10.4),
                ("322310", "오로스테크놀로지", 24600, 2.75, 7.9),
            ]
        ),
        "AI": _theme_rows(
            [
                ("035420", "NAVER", 244500, 17.31, 75.3),
                ("066570", "LG전자", 104800, 29.86, 42.8),
                ("018260", "삼성에스디에스", 174600, 17.56, 35.1),
                ("035720", "카카오", 61200, 5.24, 18.7),
                ("007660", "이수페타시스", 43800, 3.67, 17.2),
                ("012510", "더존비즈온", 120100, 0.08, 12.8),
                ("022100", "포스코DX", 44150, 2.32, 10.9),
                ("036570", "엔씨소프트", 221000, -0.92, 9.7),
                ("108860", "셀바스AI", 18900, 4.12, 8.5),                ("347860", "알체라", 6420, 2.08, 4.3),
                ("376300", "디어유", 31200, 1.27, 3.9),
            ]
        ),
        "자동차": _theme_rows(
            [
                ("005380", "현대차", 761000, -0.91, 47.3),
                ("012330", "현대모비스", 761000, -0.91, 30.4),
                ("000270", "기아", 106200, 1.92, 24.9),
                ("204320", "HL만도", 45650, 2.18, 15.7),
                ("011210", "현대위아", 68200, -1.42, 12.2),
                ("161390", "한국타이어앤테크놀로지", 43800, 0.76, 10.5),
                ("018880", "한온시스템", 5120, -0.39, 8.7),
                ("003620", "KG모빌리티", 7120, 1.11, 7.4),
                ("005850", "에스엘", 36500, 2.43, 6.9),
                ("013570", "디와이", 7130, 1.92, 4.6),                ("011070", "LG이노텍", 153000, 0.84, 18.4),
            ]
        ),
        "2차전지": _theme_rows(
            [
                ("373220", "LG에너지솔루션", 377000, 3.39, 25.2),
                ("006400", "삼성SDI", 298500, 2.11, 20.1),
                ("247540", "에코프로비엠", 182000, -1.22, 15.5),
                ("086520", "에코프로", 84600, 4.18, 13.3),
                ("051910", "LG화학", 312000, 1.08, 12.5),
                ("096770", "SK이노베이션", 117000, -0.74, 10.6),
                ("003670", "포스코퓨처엠", 224000, 1.65, 9.9),
                ("066970", "엘앤에프", 121500, -2.14, 8.4),
                ("278280", "천보", 68200, 1.23, 5.6),
                ("393890", "더블유씨피", 26300, 0.96, 4.8),
                ("121600", "나노신소재", 91200, 1.81, 4.4),
                ("222080", "씨아이에스", 11150, 2.36, 3.9),
                ("361610", "SK아이이테크놀로지", 45200, 1.18, 6.5),
            ]
        ),
        "전력기기": _theme_rows(
            [
                ("010120", "LS ELECTRIC", 286000, 3.06, 24.6),
                ("001440", "대한전선", 125500, -2.18, 18.2),
                ("298040", "효성중공업", 498000, 2.47, 16.4),
                ("267260", "HD현대일렉트릭", 491000, -1.83, 14.0),
                ("103590", "일진전기", 40500, 3.34, 8.5),
                ("006260", "LS", 157000, 1.86, 8.2),
                ("062040", "산일전기", 58200, 2.44, 6.1),
                ("033100", "제룡전기", 68900, 2.18, 5.2),
                ("000500", "가온전선", 51800, 1.27, 4.0),
                ("006340", "대원전선", 3120, 1.95, 2.6),
                ("147830", "제룡산업", 11200, 1.42, 2.3),
                ("017040", "광명전기", 2640, 2.71, 1.6),
            ]
        ),
        "건설": _theme_rows(
            [
                ("006360", "GS건설", 19700, 1.06, 20.7),
                ("000720", "현대건설", 58500, 1.84, 18.5),
                ("028050", "삼성E&A", 26700, 0.92, 16.1),
                ("047040", "대우건설", 4180, 1.21, 12.3),
                ("375500", "DL이앤씨", 36500, -0.44, 10.7),
                ("294870", "HDC현대산업개발", 21700, 2.19, 8.4),                ("013580", "계룡건설", 15100, 0.88, 2.9),
                ("002410", "범양건영", 2240, 1.12, 1.7),
                ("001470", "삼부토건", 1540, -1.03, 1.5),
            ]
        ),
        "방산": _theme_rows(
            [
                ("012450", "한화에어로스페이스", 1251000, -0.56, 16.4),
                ("079550", "LIG넥스원", 257500, 4.13, 12.5),
                ("047810", "한국항공우주", 73200, 2.40, 10.9),
                ("064350", "현대로템", 88500, -1.75, 8.6),
                ("272210", "한화시스템", 22650, 1.52, 7.3),
                ("000880", "한화", 60300, 1.03, 6.8),
                ("010820", "퍼스텍", 3380, 2.06, 3.4),
                ("099320", "쎄트렉아이", 47600, 1.81, 3.1),
                ("065450", "빅텍", 4580, 1.44, 2.7),
                ("064960", "SNT모티브", 62300, 1.82, 3.2),
            ]
        ),
        "원전": _theme_rows(
            [
                ("034020", "두산에너빌리티", 32600, 2.67, 14.0),
                ("051600", "한전KPS", 48200, 1.36, 7.8),
                ("052690", "한전기술", 81600, 3.22, 6.4),
                ("010120", "LS ELECTRIC", 286000, 3.06, 5.2),
                ("298040", "효성중공업", 498000, 2.47, 4.8),
                ("083650", "비에이치아이", 16900, 2.16, 3.4),
                ("011700", "한신기계", 3720, 1.06, 1.8),
                ("017040", "광명전기", 2640, 2.71, 1.6),
            ]
        ),
        "금융": _theme_rows(
            [
                ("032830", "삼성생명", 101800, 1.85, 14.0),
                ("055550", "신한지주", 65400, 2.41, 12.7),
                ("086790", "하나금융지주", 77100, 1.15, 10.1),
                ("105560", "KB금융", 84200, 1.33, 13.2),
                ("316140", "우리금융지주", 16600, 0.91, 8.8),
                ("138930", "BNK금융지주", 10850, 0.74, 4.4),
                ("024110", "기업은행", 15100, 0.66, 5.1),
                ("071050", "한국금융지주", 75400, 1.57, 5.8),
                ("006800", "미래에셋증권", 14150, 0.44, 7.1),
                ("039490", "키움증권", 139000, 1.22, 4.7),
                ("005830", "DB손해보험", 102000, 0.98, 4.6),
                ("001450", "현대해상", 35700, 0.86, 3.9),
            ]
        ),
        "조선": _theme_rows(
            [
                ("329180", "HD현대중공업", 338000, -0.24, 10.5),
                ("010140", "삼성중공업", 18900, 2.55, 8.9),
                ("042660", "한화오션", 74500, -1.68, 7.3),
                ("009540", "HD한국조선해양", 246000, 0.92, 8.2),
                ("010620", "HD현대미포", 132000, 1.48, 5.6),
                ("082740", "한화엔진", 17500, 2.12, 4.3),
                ("071970", "HD현대마린엔진", 69800, -1.83, 3.8),
                ("100090", "SK오션플랜트", 14400, 1.35, 2.9),                ("077970", "STX엔진", 19600, 1.91, 2.0),
            ]
        ),
        "바이오": _theme_rows(
            [
                ("128940", "한미약품", 363000, 1.97, 8.3),
                ("068270", "셀트리온", 187900, 4.21, 7.6),
                ("207940", "삼성바이오로직스", 1095000, 0.82, 6.8),
                ("000100", "유한양행", 118400, 2.65, 5.4),
                ("326030", "SK바이오팜", 89400, 1.42, 4.8),
                ("302440", "SK바이오사이언스", 54200, 0.68, 3.7),
                ("196170", "알테오젠", 298000, 3.24, 5.9),
                ("141080", "리가켐바이오", 84500, 2.35, 4.2),
                ("214150", "클래시스", 56800, 1.74, 4.1),
                ("145020", "휴젤", 302000, 0.91, 3.8),
                ("064550", "바이오니아", 32600, 1.12, 2.6),
                ("237690", "에스티팜", 92500, 1.65, 2.4),
            ]
        ),
        "PCB/기판": _theme_rows(
            [
                ("353200", "대덕전자", 24300, -0.34, 7.8),
                ("222800", "심텍", 32200, -1.04, 6.5),
                ("007660", "이수페타시스", 43800, 3.67, 6.2),
                ("009150", "삼성전기", 125500, -4.84, 5.8),
                ("011070", "LG이노텍", 153000, 0.84, 5.1),
                ("033640", "네패스", 17700, 1.24, 2.9),
                ("095340", "ISC", 74200, 2.21, 3.4),
                ("025320", "시노펙스", 9230, 1.73, 2.0),
                ("080580", "오킨스전자", 6110, 2.04, 1.6),
            ]
        ),
        "로봇": _theme_rows(
            [
                ("454910", "두산로보틱스", 86600, 26.51, 5.2),
                ("277810", "레인보우로보틱스", 158000, 2.18, 4.7),
                ("090360", "로보스타", 29600, 1.46, 2.8),
                ("108490", "로보티즈", 25800, 1.92, 2.5),
                ("090710", "휴림로봇", 2850, 2.47, 2.1),
                ("056080", "유진로봇", 7020, 1.11, 1.8),
                ("348340", "뉴로메카", 32200, 2.04, 1.7),                ("389500", "에스비비테크", 26800, 1.77, 1.3),
            ]
        ),
        "화학/소재": _theme_rows(
            [
                ("009830", "한화솔루션", 28200, -2.38, 3.1),
                ("051910", "LG화학", 312000, 1.08, 3.0),
                ("011170", "롯데케미칼", 78300, -1.44, 2.7),
                ("011780", "금호석유", 154000, 0.58, 2.4),
                ("004000", "롯데정밀화학", 42300, -0.62, 1.9),
                ("298050", "효성첨단소재", 287000, 1.33, 1.8),
                ("298020", "효성티앤씨", 354000, 0.92, 1.6),
                ("014680", "한솔케미칼", 157000, 1.52, 1.5),
                ("078930", "GS", 47000, -0.31, 1.4),
                ("003240", "태광산업", 672000, 0.34, 1.1),
            ]
        ),
        "화장품": _theme_rows(
            [
                ("090430", "아모레퍼시픽", 147000, 4.29, 2.9),
                ("051900", "LG생활건강", 426000, 1.18, 2.6),
                ("278470", "에이피알", 78000, 3.82, 2.4),
                ("161890", "한국콜마", 69800, 2.71, 1.9),
                ("192820", "코스맥스", 193000, -1.55, 1.8),
                ("214420", "토니모리", 9250, 2.16, 1.1),
                ("241710", "코스메카코리아", 58400, 1.92, 1.0),
                ("018250", "애경산업", 16900, 0.83, 0.8),
                ("257720", "실리콘투", 41200, 4.41, 1.4),
            ]
        ),
        "기타": _theme_rows(
            [
                ("047050", "포스코인터내셔널", 48300, -2.17, 2.8),
                ("001120", "LX인터내셔널", 31800, 0.76, 2.4),
                ("028670", "팬오션", 3890, -1.18, 2.0),
                ("180640", "한진칼", 83100, 1.36, 1.8),
                ("028260", "삼성물산", 168000, 0.62, 3.7),
                ("003550", "LG", 165800, 1.14, 3.2),
                ("034730", "SK", 176500, -0.41, 2.9),
                ("078930", "GS", 41500, 0.73, 2.5),
                ("267250", "HD현대", 78500, 1.02, 3.0),
                ("000150", "두산", 331000, 1.46, 2.7),
                ("001040", "CJ", 121500, 0.58, 2.3),
                ("402340", "SK스퀘어", 92800, 1.12, 2.6),
                ("004990", "롯데지주", 24150, -0.41, 1.4),
                ("000120", "CJ대한통운", 102000, 0.86, 2.1),
                ("004170", "신세계", 162000, -0.38, 1.5),
                ("008770", "호텔신라", 53600, 1.05, 1.3),
            ]
        ),
        "소비재": _theme_rows(
            [
                ("001740", "SK네트웍스", 4980, 0.66, 2.6),
                ("004170", "신세계", 162000, -0.38, 2.2),
                ("023530", "롯데쇼핑", 62100, 0.74, 2.0),
                ("139480", "이마트", 68200, -0.92, 1.8),
                ("282330", "BGF리테일", 112000, 0.38, 1.6),
                ("007070", "GS리테일", 22500, 0.44, 1.4),
                ("002790", "아모레G", 32400, 0.61, 1.3),
                ("005440", "현대지에프홀딩스", 5140, 0.32, 0.9),
                ("111770", "영원무역", 45200, 1.08, 1.1),
                ("383220", "F&F", 66400, -0.74, 1.0),
            ]
        ),
        "게임": _theme_rows(
            [
                ("181710", "NHN", 17470, 4.39, 1.7),
                ("036570", "엔씨소프트", 221000, -0.92, 1.6),
                ("259960", "크래프톤", 305000, 1.22, 2.9),
                ("251270", "넷마블", 51800, 1.48, 1.5),
                ("293490", "카카오게임즈", 18500, 0.77, 1.1),
                ("112040", "위메이드", 37200, 2.14, 1.0),
                ("095660", "네오위즈", 21800, 1.06, 0.7),
                ("263750", "펄어비스", 38100, -0.81, 0.9),
            ]
        ),
        "음식료": _theme_rows(
            [
                ("003230", "삼양식품", 648000, -2.41, 1.7),
                ("097950", "CJ제일제당", 323000, 0.66, 1.6),
                ("271560", "오리온", 100000, 0.52, 1.4),
                ("004370", "농심", 412000, 0.31, 1.2),
                ("005180", "빙그레", 78300, 1.16, 0.9),
                ("280360", "롯데웰푸드", 152000, 0.44, 0.8),
                ("007310", "오뚜기", 402000, 0.23, 0.7),
                ("033780", "KT&G", 104000, 0.58, 1.3),
                ("001680", "대상", 21300, 0.74, 0.6),
            ]
        ),
        "통신장비": _theme_rows(
            [
                ("017670", "SK텔레콤", 106700, 4.71, 1.7),
                ("032640", "LG유플러스", 12820, -0.23, 1.4),
                ("030200", "KT", 52100, 1.08, 1.2),
                ("078070", "유비쿼스홀딩스", 13600, 1.04, 0.9),
                ("073490", "이노와이어리스", 21100, 1.62, 0.7),
                ("039560", "다산네트웍스", 3890, 2.18, 0.6),
                ("115440", "우리넷", 7210, 1.34, 0.5),
                ("088800", "에이스테크", 1280, -0.76, 0.4),
                ("010170", "대한광통신", 1060, 1.21, 0.3),
            ]
        ),
        "에너지": _theme_rows(
            [
                ("018000", "유니슨", 1290, -1.88, 1.5),
                ("096770", "SK이노베이션", 117000, -0.74, 3.1),
                ("010950", "S-Oil", 68200, 0.42, 2.5),
                ("267250", "HD현대", 76200, 0.63, 2.2),
                ("009830", "한화솔루션", 28200, -2.38, 1.8),
                ("006120", "SK디스커버리", 41800, 0.52, 1.1),
                ("112610", "씨에스윈드", 45200, 1.25, 1.2),
                ("389260", "대명에너지", 14200, -0.68, 0.7),
            ]
        ),
        "보안": _theme_rows(
            [
                ("489790", "한화비전", 41200, 3.73, 1.4),
                ("053800", "안랩", 61500, 1.16, 1.1),
                ("131090", "시큐브", 1080, 0.93, 0.4),
                ("136540", "윈스", 12600, 0.64, 0.5),
                ("203650", "드림시큐리티", 3120, 1.28, 0.5),
                ("032680", "소프트센", 620, 1.11, 0.3),
                ("042510", "라온시큐어", 2380, 1.42, 0.4),
            ]
        ),
        "철강/금속": _theme_rows(
            [
                ("004020", "현대제철", 37800, -1.66, 1.1),
                ("005490", "POSCO홀딩스", 438000, 0.92, 4.8),
                ("010130", "고려아연", 540000, 1.08, 2.4),
                ("001230", "동국홀딩스", 9210, 0.51, 0.8),
                ("002240", "고려제강", 20800, 0.86, 0.6),
                ("016380", "KG스틸", 6420, -0.74, 0.7),
                ("014820", "동원시스템즈", 31800, 0.42, 0.5),
                ("103140", "풍산", 76500, 1.28, 1.2),
                ("001430", "세아베스틸지주", 21400, 0.74, 0.7),
            ]
        ),
        "엔터/콘텐츠": _theme_rows(
            [
                ("035760", "CJ ENM", 82100, 10.19, 0.9),
                ("352820", "하이브", 213000, 1.18, 2.8),
                ("041510", "에스엠", 87400, 1.94, 1.7),
                ("122870", "와이지엔터테인먼트", 45800, 2.11, 1.2),
                ("035900", "JYP Ent.", 68500, 1.47, 1.5),
                ("253450", "스튜디오드래곤", 40400, 0.91, 0.7),
                ("214320", "이노션", 19200, 0.48, 0.5),
                ("376300", "디어유", 31200, 1.27, 0.6),
                ("289220", "자이언트스텝", 6980, 2.06, 0.4),
            ]
        ),
        "물류/운송": _theme_rows(
            [
                ("028670", "팬오션", 3890, -3.54, 0.8),
                ("003490", "대한항공", 22800, 0.52, 1.8),
                ("180640", "한진칼", 83100, 1.36, 1.3),
                ("020560", "아시아나항공", 11100, 0.64, 0.9),
                ("000120", "CJ대한통운", 102000, 0.86, 1.2),
                ("086280", "현대글로비스", 196000, 0.73, 1.5),
                ("011200", "HMM", 18600, -0.82, 1.4),
                ("004140", "동방", 2350, 1.02, 0.4),
                ("005430", "한국공항", 58200, 0.31, 0.3),
            ]
        ),
        "리테일테크": _theme_rows(
            [
                ("069960", "현대백화점", 52200, 0.17, 0.4),
                ("023530", "롯데쇼핑", 62100, 0.74, 0.8),
                ("282330", "BGF리테일", 112000, 0.38, 0.7),
                ("139480", "이마트", 68200, -0.92, 0.8),
                ("007070", "GS리테일", 22500, 0.44, 0.6),
                ("004170", "신세계", 162000, -0.38, 0.7),
                ("035510", "신세계I&C", 13450, 3.43, 0.5),
                ("053280", "예스24", 5120, 1.14, 0.3),
            ]
        ),
        "소프트웨어": _theme_rows(
            [
                ("022100", "포스코DX", 44150, 2.32, 0.8),
                ("035510", "신세계I&C", 13450, 3.43, 0.2),
                ("012510", "더존비즈온", 120100, 0.08, 0.2),
                ("035420", "NAVER", 244500, 17.31, 2.6),
                ("035720", "카카오", 61200, 5.24, 1.8),
                ("018260", "삼성에스디에스", 174600, 17.56, 1.7),
                ("036570", "엔씨소프트", 221000, -0.92, 1.0),
                ("053800", "안랩", 61500, 1.16, 0.6),
                ("376300", "디어유", 31200, 1.27, 0.5),
                ("108860", "셀바스AI", 18900, 4.12, 0.5),
            ]
        ),
        "의료기기": _theme_rows(
            [
                ("214150", "클래시스", 56800, 1.74, 0.9),
                ("214450", "파마리서치", 166000, 2.08, 0.8),
                ("145020", "휴젤", 302000, 0.91, 0.8),
                ("099190", "아이센스", 21400, 1.44, 0.6),
                ("228670", "레이", 15600, 0.72, 0.3),
                ("290650", "엘앤씨바이오", 24500, 1.02, 0.4),
                ("253840", "수젠텍", 6100, 1.36, 0.2),
                ("246960", "이노테라피", 7800, -0.58, 0.2),
            ]
        ),
        "디스플레이": _theme_rows(
            [
                ("034220", "LG디스플레이", 15100, -9.07, 0.2),                ("108320", "LX세미콘", 73300, 1.42, 0.8),
                ("039030", "이오테크닉스", 178000, 3.08, 0.7),
                ("336370", "솔루스첨단소재", 11960, 0.78, 0.3),
                ("178320", "서진시스템", 28300, 1.37, 0.5),
                ("161580", "필옵틱스", 22800, 2.24, 0.4),
            ]
        ),
        "핀테크": _theme_rows(
            [
                ("023590", "다우기술", 21300, -0.51, 0.3),
                ("035720", "카카오", 61200, 5.24, 1.6),
                ("035420", "NAVER", 244500, 17.31, 1.5),
                ("377300", "카카오페이", 31200, 1.06, 0.8),
                ("086790", "하나금융지주", 77100, 1.15, 0.7),
                ("105560", "KB금융", 84200, 1.33, 0.8),
                ("039490", "키움증권", 139000, 1.22, 0.6),
                ("064480", "브리지텍", 6720, 0.84, 0.2),
            ]
        ),
        "전자부품": _theme_rows(
            [
                ("011070", "LG이노텍", 153000, 0.84, 0.3),
                ("009150", "삼성전기", 125500, -4.84, 1.0),
                ("091700", "파트론", 7820, 0.72, 0.4),
                ("033240", "자화전자", 23800, 1.16, 0.4),
                ("025320", "시노펙스", 9230, 1.73, 0.5),
                ("178320", "서진시스템", 28300, 1.37, 0.5),
                ("049070", "인탑스", 22500, 0.95, 0.3),
                ("213420", "덕산네오룩스", 31200, 1.06, 0.4),
            ]
        ),
        "가상자산": _theme_rows(
            [
                ("000700", "유수홀딩스", 5410, -2.62, 0.4),
                ("042420", "네오위즈홀딩스", 21700, 1.22, 0.4),
                ("112040", "위메이드", 37200, 2.14, 0.9),
                ("035720", "카카오", 61200, 5.24, 1.2),
                ("035420", "NAVER", 244500, 17.31, 1.1),
                ("052790", "액토즈소프트", 7380, 1.05, 0.2),
                ("123420", "위메이드플레이", 8120, 1.64, 0.3),
            ]
        ),
        "교육": _theme_rows(
            [
                ("100220", "비상교육", 4620, 0.19, 0.4),
                ("072870", "메가스터디", 11700, 0.48, 0.3),
                ("215200", "메가스터디교육", 52600, 0.86, 0.6),
                ("095720", "웅진씽크빅", 2180, 1.11, 0.3),
                ("019680", "대교", 2450, 0.42, 0.2),
                ("289010", "아이스크림에듀", 3310, 1.06, 0.2),
            ]
        ),
    }
)


# 테마 멤버십 오분류 정리(데이터 소스 catch-all 보정).
# KRX 유니버스의 "전력기기/전선"·"스마트그리드/전력제어"는 콘덴서·태양광·방산·검침까지
# 싹 끌어모은 catch-all이라, 전력기기(중전기/변압기/전선)와 무관한 종목이 섞인다.
# 아래 코드들은 base 테마에서 제외한다(원래 업종으로는 자유롭게 남는다).
# 삼성전기(009150)는 이전 결정/계약 테스트로 전력기기에 유지하므로 여기 넣지 않는다.
_THEME_MEMBER_EXCLUDE: dict[str, set[str]] = {
    "전력기기": {
        "001820",  # 삼화콘덴서 (적층세라믹콘덴서/MLCC, 전력기기 아님)
        "009470",  # 삼화전기 (콘덴서)
        "011930",  # 신성이엔지 (태양광/클린룸)
        "042370",  # 비츠로테크 (방산/플라즈마)
        "054220",  # 비츠로시스 (검침/계측 시스템)
        "040160",  # 누리플렉스 (AMI/스마트미터)
        "057540",  # 옴니시스템 (스마트미터)
        "199820",  # 제일일렉트릭 (소형 잡주, 대표성 없음)
    },
    "AI": {
        "099190",  # 아이센스 (혈당측정 의료기기, AI 아님)
        "066790",  # 씨씨에스 (케이블TV 방송, AI 아님)
    },
    "방산": {
        "361610",  # SK아이이테크놀로지 (EV/ESS 분리막 → 2차전지로 재배치, 방산 유니버스 태그 무력화)
        # 027360 아주IB투자: 유니버스 "우주" 묶음(이노스페이스 등) 관련주라 유지(제외 취소).
    },
    "원전": {
        "126340",  # 비나텍 (슈퍼커패시터/수소연료전지, 원전 아님)
    },
    "조선": {
        "064960",  # SNT모티브 (자동차모터+방산 → 방산으로 재배치, 조선 유니버스 태그 무력화)
    },
    "자동차": {
        "126560",  # 현대퓨처넷 (광고/네트워크 지주, 자동차 아님)
    },
}

# 순수 지주/상사는 금융·조선 등 특정 테마에서만 빼면 assigned_codes 구조상 다음 테마로 옮겨붙는다.
# 그래서 "기타"(지주/상사 캐치올)를 제외한 모든 테마에서 빼고, 본거지인 "기타"에만 남긴다.
_THEME_MEMBER_HOLDINGS_HOME = "기타"
_THEME_MEMBER_EXCLUDE_GLOBAL: set[str] = {
    "028260",  # 삼성물산 (상사/건설 지주)
    "003550",  # LG (지주)
    "267250",  # HD현대 (지주)
    "001040",  # CJ (지주)
    "000150",  # 두산 (지주)
    "402340",  # SK스퀘어 (투자지주)
    "004990",  # 롯데지주 (지주)
    "034730",  # SK (그룹 지주 — SK텔레콤은 별도로 AI에 남음)
    "078930",  # GS (그룹 지주 — 정유/유통, 화학사 아님)
}


def _is_theme_member_excluded(theme: Any, code: Any) -> bool:
    code_str = str(code or "")
    theme_str = str(theme or "")
    # 지주/상사는 본거지 "기타"에만 두고 나머지 테마에선 전부 제외.
    if code_str in _THEME_MEMBER_EXCLUDE_GLOBAL and theme_str != _THEME_MEMBER_HOLDINGS_HOME:
        return True
    bucket = _THEME_MEMBER_EXCLUDE.get(theme_str)
    if not bucket:
        return False
    return code_str in bucket


def _huke_theme_stock_map(sectors: list[dict[str, Any]], stocks: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    assigned_codes: set[str] = set()
    for idx, sector in enumerate(sectors):
        theme = str(sector.get("name") or "")
        member_themes = _theme_sector_member_names(theme)
        seen: set[str] = set()
        rows_by_code: dict[str, dict[str, Any]] = {}
        rows: list[dict[str, Any]] = []
        for row in stocks:
            raw_theme = str(row.get("theme") or "").strip()
            if _theme_sector_canonical_name(raw_theme) != theme:
                continue
            code = str(row.get("code") or "")
            if code and code in assigned_codes:
                continue
            if _is_theme_member_excluded(theme, code):
                continue
            seen.add(code)
            price = _to_number(row.get("price"))
            amount = _to_number(row.get("amount"))
            rows.append(
                {
                    "code": code,
                    "name": row.get("name"),
                    "theme": theme,
                    "subtheme": row.get("subtheme") or (raw_theme if raw_theme and raw_theme != theme else ""),
                    "price": price,
                    "pct": row.get("pct"),
                    "amount": round(amount, 1) if amount is not None else None,
                    "score": row.get("score"),
                    "quote_status": row.get("quote_status") or ("kiwoom" if amount is not None else "needs_quote"),
                }
            )
            if code:
                rows_by_code[code] = rows[-1]
        for detail_theme in member_themes:
            for row in HUKE_THEME_DETAIL_STOCKS.get(detail_theme, []):
                code = str(row.get("code") or "")
                if code and code in assigned_codes:
                    continue
                if code and code in seen:
                    continue
                if _is_theme_member_excluded(theme, code):
                    continue
                seen.add(code)
                has_quote = any(row.get(key) not in (None, "") for key in ("price", "pct", "amount"))
                subtheme = row.get("subtheme") or (detail_theme if detail_theme != theme else "")
                rows.append({**row, "theme": theme, "subtheme": subtheme, "score": row.get("score") or 70 + (len(rows) % 25), "quote_status": "seed" if has_quote else "needs_quote"})
                if code:
                    rows_by_code[code] = rows[-1]
        for row in _theme_universe_rows_for(theme, sector_amount=float(sector.get("amount") or 1), sector_pct=float(sector.get("pct") or 0)):
            code = str(row.get("code") or "")
            if code and code in assigned_codes:
                continue
            if _is_theme_member_excluded(theme, code):
                continue
            if code and code in seen:
                existing = rows_by_code.get(code)
                if existing is not None and row.get("subtheme") and not existing.get("subtheme"):
                    existing["subtheme"] = row.get("subtheme")
                    existing["source"] = row.get("source") or existing.get("source")
                continue
            seen.add(code)
            rows.append(row)
            if code:
                rows_by_code[code] = rows[-1]
        if not rows:
            rows.append(
                {
                    "code": "",
                    "name": sector.get("leader") or theme,
                    "theme": theme,
                    "subtheme": "",
                    "price": None,
                    "pct": sector.get("pct"),
                    "amount": sector.get("amount"),
                    "score": max(50, 85 - idx),
                    "quote_status": "sector",
                }
            )
        result[theme] = sorted(rows, key=lambda row: float(_to_number(row.get("amount")) or 0), reverse=True)[:48]
        assigned_codes.update(code for code in seen if code)
    return result


def _huke_theme_subtheme_stock_maps(sectors: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    data = _load_krx_theme_universe()
    base_names = {str(row.get("name") or "") for row in HUKE_THEME_SECTORS}
    sector_by_name = {str(row.get("name") or ""): dict(row) for row in sectors}
    result: dict[str, list[dict[str, Any]]] = {}
    for item in data.get("themes") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        base_name = _theme_universe_sector_base_name(name, item.get("parent_theme"), base_names)
        if not base_name or name == base_name:
            continue
        sector = sector_by_name.get(base_name, {})
        rows = _theme_universe_rows_for(
            name,
            sector_amount=float(sector.get("amount") or 1),
            sector_pct=float(sector.get("pct") or 0),
        )
        rows = [row for row in rows if not _is_theme_member_excluded(base_name, row.get("code"))]
        if rows:
            result[name] = sorted(rows, key=lambda row: float(_to_number(row.get("amount")) or 0), reverse=True)[:48]
    return result


def _sync_theme_sector_breadth(sectors: list[dict[str, Any]], theme_stocks: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    synced: list[dict[str, Any]] = []
    for sector in sectors:
        row = dict(sector)
        theme = str(row.get("name") or "")
        rows = [item for item in theme_stocks.get(theme, []) if str(item.get("code") or "")]
        if rows:
            quoted_rows = [item for item in rows if _to_number(item.get("pct")) is not None]
            amount_values = [_to_number(item.get("amount")) for item in rows]
            known_amount_values = [float(value) for value in amount_values if value is not None]
            if known_amount_values:
                row["amount"] = round(sum(known_amount_values), 1)
                leader = max(rows, key=lambda item: float(_to_number(item.get("amount")) or 0))
                row["leader"] = leader.get("name") or row.get("leader")
            pct_base = 0.0
            pct_weight = 0.0
            for item in quoted_rows:
                weight = max(0.1, float(_to_number(item.get("amount")) or 0.1))
                pct_base += weight
                pct_weight += float(_to_number(item.get("pct")) or 0) * weight
            if pct_base > 0:
                row["pct"] = round(pct_weight / pct_base, 2)
            up = sum(1 for item in quoted_rows if (_to_number(item.get("pct")) or 0) >= 0)
            down = max(0, len(quoted_rows) - up)
            row["shown_count"] = len(rows)
            row["count"] = max(int(row.get("count") or 0), len(rows))
            row["up"] = up
            row["down"] = down
        else:
            count = max(0, int(row.get("count") or 0))
            up = max(0, min(count, int(row.get("up") or 0)))
            row["up"] = up
            row["down"] = max(0, count - up)
            row["shown_count"] = count
        synced.append(row)
    return sorted(
        synced,
        key=lambda item: (float(_to_number(item.get("amount")) or 0), -int(_to_number(item.get("order")) or 0)),
        reverse=True,
    )


FLOW_PERIODS: dict[str, float] = {
    "1d": 0.16,
    "5d": 0.42,
    "20d": 1.0,
    "60d": 2.15,
    "120d": 3.4,
}


FLOW_INVESTORS: tuple[tuple[str, str], ...] = (
    ("program", "프로그램"),
    ("foreign", "외국인"),
    ("institution", "기관"),
    ("individual", "개인"),
)


def _flow_investor_quantity(row: dict[str, Any], investor: str) -> float | None:
    return _first_number(
        row.get(investor),
        row.get(f"{investor}_net_buy_qty"),
        row.get(f"{investor}_net_buy_quantity"),
    )


def _flow_investor_amount(row: dict[str, Any], investor: str) -> float | None:
    return _first_number(
        row.get(f"{investor}_amount"),
        row.get(f"{investor}_net_buy_amt"),
        row.get(f"{investor}_net_buy_amount"),
    )


def _flow_row_is_exact(row: dict[str, Any]) -> bool:
    return bool(row.get("flow_exact") or row.get("source") == "kiwoom_rank_scan")


def _flow_row_sort_quantity(row: dict[str, Any]) -> float:
    return _first_number(row.get("foreign"), row.get("program"), row.get("institution"), row.get("individual"), row.get("trend")) or 0


def _flow_exact_periods(row: dict[str, Any]) -> dict[str, dict[str, Any]]:
    quantities = {
        investor: _flow_investor_quantity(row, investor)
        for investor, _label in FLOW_INVESTORS
    }
    amounts = {
        investor: _flow_investor_amount(row, investor)
        for investor, _label in FLOW_INVESTORS
    }
    values = {
        investor: int(value) if value is not None else None
        for investor, value in quantities.items()
    }
    amount_values = {
        investor: float(value) if value is not None else None
        for investor, value in amounts.items()
    }
    ratios = {investor: None for investor, _label in FLOW_INVESTORS}
    streaks = {investor: 0 for investor, _label in FLOW_INVESTORS}
    recent_exits = {investor: False for investor, _label in FLOW_INVESTORS}
    metric = {
        **values,
        "trend": values.get("program"),
        "ratio": None,
        "streak": 0,
        "recent_exit": False,
        "ratios": ratios,
        "streaks": streaks,
        "recent_exits": recent_exits,
        "amounts": amount_values,
        "amount_unit": row.get("flow_amount_unit") or "million_krw",
        "exact": True,
        "source": row.get("source") or "kiwoom_rank_scan",
    }
    return {key: dict(metric) for key in FLOW_PERIODS}


# 기간 키 → 누적 일수. ka10059 일별 시계열을 이만큼 합산해 진짜 기간 수급을 만든다.
# ka10059는 한 번에 ~100거래일만 줘서 250d는 120d와 사실상 동일(중복) → 제외.
FLOW_PERIOD_DAYS: dict[str, int] = {"1d": 1, "5d": 5, "20d": 20, "60d": 60, "120d": 120}
_KA10059_INVESTOR_COLS = {"foreign": "frgnr_invsr", "institution": "orgn", "individual": "ind_invsr", "pension": "penfnd_etc"}


def _ka10059_rows_desc(rows: Any) -> list[dict[str, Any]]:
    items = [row for row in (rows or []) if isinstance(row, dict)]
    return sorted(items, key=lambda row: str(row.get("dt") or row.get("date") or ""), reverse=True)


def _signed_run_length(series_latest_first: list[float]) -> int:
    """최근일부터 같은 부호(순매수/순매도)가 며칠 연속인지. 매수=양수, 매도=음수 부호 유지."""

    nums = [v for v in series_latest_first if v is not None]
    if not nums or nums[0] == 0:
        return 0
    sign = 1 if nums[0] > 0 else -1
    run = 0
    for value in nums:
        cur = 1 if value > 0 else (-1 if value < 0 else 0)
        if cur == sign:
            run += 1
        else:
            break
    return run * sign


def _ka10059_period_sums(qty_rows: Any, amt_rows: Any) -> dict[str, dict[str, Any]]:
    """ka10059 일별 행(수량/금액)을 1D/5D/20D/60D/120D 누적으로 합산한다.

    프로그램은 ka10059에 없어 None. 금액은 amt_qty_tp=1 기준 백만원 단위.
    streak(연속 순매수일)은 기간 무관(현재 연속 흐름), ratio(수급비율)=기간 순매수금액/거래대금×100.
    """

    qty = _ka10059_rows_desc(qty_rows)
    amt = _ka10059_rows_desc(amt_rows)
    series_rows = qty if qty else amt  # 받은 쪽(수량 또는 금액)으로 부호(연속일) 계산 — 부호는 동일.
    # 거래량/전일 거래량(종목 총거래량, acc_trde_qty). 기간 무관 — 최근일/직전일 그대로 노출.
    trade_value_today = _to_number((series_rows[0] or {}).get("acc_trde_prica")) if series_rows else None
    vol_today = _to_number((series_rows[0] or {}).get("acc_trde_qty")) if series_rows else None
    vol_prev = _to_number((series_rows[1] or {}).get("acc_trde_qty")) if len(series_rows) > 1 else None

    # 연속일/최근이탈: 일별 순매수 부호 시계열 기준. 기간과 무관한 "지금 연속 흐름".
    streaks_all: dict[str, Any] = {}
    exits_all: dict[str, Any] = {}
    for investor, col in _KA10059_INVESTOR_COLS.items():
        series = [float(value) for value in (_to_number(row.get(col)) for row in series_rows) if value is not None]
        streaks_all[investor] = _signed_run_length(series)
        # 최근 매수하다 오늘 매도로 돌아섰는지(직전 5일 누적 순매수 > 0인데 오늘 순매도)
        exits_all[investor] = bool(series and series[0] < 0 and sum(series[1:6]) > 0)
    streaks_all["program"] = 0
    exits_all["program"] = False

    periods: dict[str, dict[str, Any]] = {}
    for pkey, ndays in FLOW_PERIOD_DAYS.items():
        values: dict[str, Any] = {}
        amounts: dict[str, Any] = {}
        ratios: dict[str, Any] = {}
        prica_sum = (
            sum(float(_to_number(row.get("acc_trde_prica")) or 0) for row in amt[:ndays]) if amt else 0.0
        )
        vol_sum = (
            sum(float(_to_number(row.get("acc_trde_qty")) or 0) for row in qty[:ndays]) if qty else 0.0
        )
        for investor, col in _KA10059_INVESTOR_COLS.items():
            qty_sum = int(sum(float(_to_number(row.get(col)) or 0) for row in qty[:ndays])) if qty else None
            values[investor] = qty_sum
            if amt:
                amt_sum = round(sum(float(_to_number(row.get(col)) or 0) for row in amt[:ndays]), 2)
                amounts[investor] = amt_sum
                # 수급비율 = 순매수금액 / 거래대금 × 100.
                ratios[investor] = round(100.0 * amt_sum / prica_sum, 2) if prica_sum else None
            else:
                amounts[investor] = None
                # 금액 콜이 없으면(수량 기준 조회) 수량/거래량으로 비율 계산 — 가격이 상쇄되어 거의 동일.
                ratios[investor] = round(100.0 * qty_sum / vol_sum, 2) if (qty_sum is not None and vol_sum) else None
        values["program"] = None
        amounts["program"] = None
        ratios["program"] = None
        periods[pkey] = {
            **values,
            "trend": values.get("foreign"),
            "ratio": ratios.get("foreign"),
            "streak": streaks_all.get("foreign", 0),
            "recent_exit": exits_all.get("foreign", False),
            "ratios": ratios,
            "streaks": dict(streaks_all),
            "recent_exits": dict(exits_all),
            "amounts": amounts,
            "amount_unit": "million_krw",
            "volume": int(vol_today) if vol_today is not None else None,
            "trade_value": trade_value_today,
            "prev_volume": int(vol_prev) if vol_prev is not None else None,
            "exact": True,
            "source": "ka10059_period",
        }
    return periods


def _huke_flow_rows(stocks: list[dict[str, Any]], sell_rows: list[dict[str, Any]], theme_stocks: dict[str, list[dict[str, Any]]], *, include_products: bool = False) -> list[dict[str, Any]]:
    rows_by_code: dict[str, dict[str, Any]] = {}
    code_pattern = r"[0-9A-Z]{6}" if include_products else r"\d{6}"

    def merge(row: dict[str, Any], theme: str = "") -> None:
        code = str(row.get("code") or "").strip()
        if not re.fullmatch(code_pattern, code or ""):
            return
        if not include_products and (row.get("product") or _is_terminal_excluded_product(code, row.get("name"))):
            return
        current = rows_by_code.setdefault(
            code,
            {
                "code": code,
                "name": row.get("name") or code,
                "theme": theme or row.get("theme") or row.get("subtheme") or "수급",
                "subtheme": row.get("subtheme") or "",
                "price": None,
                "change": None,
                "pct": None,
                "foreign": None,
                "program": None,
                "institution": None,
                "individual": None,
                "trend": None,
                "foreign_amount": None,
                "program_amount": None,
                "institution_amount": None,
                "individual_amount": None,
                "flow_exact": bool(row.get("flow_exact")),
                "flow_amount_unit": row.get("flow_amount_unit") or "",
                "streak": None,
                "amount": 0,
                "score": 0,
                "source": row.get("source") or "theme_universe",
            },
        )
        for key in ("name", "theme", "subtheme", "source"):
            if row.get(key) and not current.get(key):
                current[key] = row.get(key)
        if theme and (not current.get("theme") or current.get("theme") == "수급"):
            current["theme"] = theme
        for key in (
            "price",
            "change",
            "pct",
            "foreign",
            "program",
            "institution",
            "individual",
            "trend",
            "foreign_amount",
            "program_amount",
            "institution_amount",
            "individual_amount",
            "flow_amount_unit",
            "streak",
            "score",
        ):
            if row.get(key) not in (None, ""):
                current[key] = row.get(key)
        if row.get("flow_exact"):
            current["flow_exact"] = True
        current["amount"] = max(float(current.get("amount") or 0), float(_to_number(row.get("amount")) or 0))

    for row in stocks:
        merge(dict(row))
    for row in sell_rows:
        merge(dict(row))
    for theme, items in theme_stocks.items():
        for row in items:
            merge(dict(row), theme)

    flow_rows: list[dict[str, Any]] = []
    for idx, row in enumerate(rows_by_code.values(), 1):
        if not _flow_row_is_exact(row):
            continue
        periods = _flow_exact_periods(row)
        current = periods["1d"]
        streak = int(current.get("streak") or 0)
        side = "buy" if _flow_row_sort_quantity(current) >= 0 else "sell"
        flow_rows.append(
            {
                "code": row.get("code"),
                "name": row.get("name"),
                "theme": row.get("theme") or "수급",
                "subtheme": row.get("subtheme") or "",
                "price": row.get("price"),
                "change": row.get("change") if row.get("change") is not None else round((float(_to_number(row.get("price")) or 0) * float(_to_number(row.get("pct")) or 0)) / 100),
                "pct": row.get("pct"),
                "foreign": current.get("foreign"),
                "program": current.get("program"),
                "institution": current.get("institution"),
                "individual": current.get("individual"),
                "trend": current.get("trend"),
                "streak": streak,
                "ratio": current.get("ratio"),
                "periods": periods,
                "amounts": current.get("amounts") or {},
                "amount_unit": current.get("amount_unit") or row.get("flow_amount_unit") or "",
                "flow_exact": bool(current.get("exact") or row.get("flow_exact")),
                "source": row.get("source"),
                "badge": "반전 후보" if current.get("recent_exit") else ("연속 매수" if side == "buy" else "연속 매도"),
                "side": side,
                "latest": "2026.06.01",
                "score": row.get("score") or max(52, 90 - min(idx, 40)),
            }
        )
    return flow_rows


def _build_huke_flow_payload(
    stocks: list[dict[str, Any]],
    sell_rows: list[dict[str, Any]],
    theme_stocks: dict[str, list[dict[str, Any]]],
    *,
    latest: str,
    include_products: bool = False,
) -> dict[str, Any]:
    rows = _huke_flow_rows(stocks, sell_rows, theme_stocks, include_products=include_products)
    buy = sorted(
        [row for row in rows if row.get("side") != "sell"],
        key=lambda row: (abs(int(row.get("streak") or 0)), abs(_flow_row_sort_quantity(row))),
        reverse=True,
    )
    sell = sorted(
        [row for row in rows if row.get("side") == "sell"],
        key=lambda row: (abs(int(row.get("streak") or 0)), abs(_flow_row_sort_quantity(row))),
        reverse=True,
    )
    displayed = len(buy)
    total_foreign = sum(int(row.get("foreign") or 0) for row in buy)
    recent_exit = sum(1 for row in rows if (row.get("periods", {}).get("20d") or {}).get("recent_exit"))
    default_period = "1d" if any(row.get("flow_exact") for row in rows) else "20d"
    return {
        "summary": {
            "displayed": displayed,
            "foreign_total": total_foreign,
            "recent_exit": recent_exit,
            "coverage": f"{len(rows)} / {len(rows)}",
            "latest": latest,
            "period": default_period,
            "side": "buy",
            "sort": "streak",
        },
        "rows": rows,
        "buy": buy,
        "sell": sell,
        "investors": [{"key": key, "label": label} for key, label in FLOW_INVESTORS],
        "periods": list(FLOW_PERIODS),
        "sorts": ["quantity", "streak", "ratio"],
    }


def _terminal_theme_by_code() -> dict[str, str]:
    themes: dict[str, str] = {}
    for row in HUKE_STOCKS:
        code = str(row.get("code") or "")
        theme = str(row.get("theme") or "")
        if code and theme:
            themes[code] = theme
    for theme, rows in HUKE_THEME_DETAIL_STOCKS.items():
        for row in rows:
            code = str(row.get("code") or "")
            if code and code not in themes:
                themes[code] = theme
    for item in (_load_krx_theme_universe().get("themes") or []):
        if not isinstance(item, dict):
            continue
        theme = str(item.get("parent_theme") or item.get("name") or "")
        for row in item.get("members") or []:
            if not isinstance(row, dict):
                continue
            code = str(row.get("code") or "")
            if code and code not in themes:
                themes[code] = theme
    return themes


def _terminal_filter_stocks(stocks: list[dict[str, Any]], query: Any) -> list[dict[str, Any]]:
    text = str(query or "").strip().lower()
    rows = [dict(row) for row in stocks]
    if not text:
        return rows
    filtered = [
        row
        for row in rows
        if text in str(row.get("name") or "").lower()
        or text in str(row.get("code") or "").lower()
        or text in str(row.get("theme") or "").lower()
    ]
    return filtered or rows


def _is_terminal_excluded_product(code: Any, name: Any) -> bool:
    text = f"{code or ''} {name or ''}".upper()
    prefixes = ("KODEX", "TIGER", "KBSTAR", "ACE", "SOL", "HANARO", "ARIRANG", "KOSEF", "TIMEFOLIO", "RISE")
    product_tokens = ("ETF", "ETN", "인버스", "레버리지", "선물인버스", "선물레버리지")
    return any(prefix in text for prefix in prefixes) or any(token in text for token in product_tokens)


def _terminal_live_value(*values: Any, default: float = 0) -> float:
    for value in values:
        number = _to_number(value)
        if number is not None:
            return number
    return default


def _preferred_quality_label(value: Any) -> str:
    quality = str(value or "").strip().lower()
    if quality == "good":
        return "우량"
    if quality == "watch":
        return "주의"
    if quality == "missing":
        return "자료 부족"
    return "확인"


def _preferred_status(row: dict[str, Any], gap_delta: float) -> tuple[str, str]:
    quality = str(row.get("quality") or "").lower()
    if quality == "missing":
        return "자료 부족", "missing"
    if quality == "watch":
        return "자료 상태 주의", "watch"
    if gap_delta >= 10:
        return "평균보다 할인 확대", "expanded"
    if gap_delta >= 5:
        return "할인 확대", "expanded"
    if gap_delta <= -5:
        return "괴리 축소", "compressed"
    return "평균권", "neutral"


def _preferred_quote_map(source_rows: list[dict[str, Any]], fetcher: Any) -> dict[str, dict[str, Any]]:
    if not fetcher:
        return {}
    codes: list[str] = []
    seen: set[str] = set()
    for row in source_rows:
        for key in ("common_code", "preferred_code"):
            code = _normalize_naver_stock_code(row.get(key))
            if code and code not in seen:
                seen.add(code)
                codes.append(code)
    if not codes:
        return {}
    quotes: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=max(1, min(8, len(codes)))) as executor:
        for code, quote in zip(codes, executor.map(fetcher, codes)):
            if isinstance(quote, dict):
                quotes[code] = quote
    return quotes


def build_preferred_share_payload(rows: list[dict[str, Any]] | None = None, *, collected_at: Any = None, fetcher: Any = None) -> dict[str, Any]:
    """보통주-우선주 가격 괴리율 화면용 payload를 만든다."""

    source_rows = rows or HUKE_PREFERRED_PAIRS
    quote_map = _preferred_quote_map(source_rows, fetcher)
    normalized: list[dict[str, Any]] = []
    for idx, raw in enumerate(source_rows, 1):
        common_code = _normalize_naver_stock_code(raw.get("common_code")) or str(raw.get("common_code") or "")
        preferred_code = _normalize_naver_stock_code(raw.get("preferred_code")) or str(raw.get("preferred_code") or "")
        common_quote = quote_map.get(common_code) or {}
        preferred_quote = quote_map.get(preferred_code) or {}
        common_price = _terminal_live_value(common_quote.get("price", raw.get("common_price")), default=0)
        preferred_price = _terminal_live_value(preferred_quote.get("price", raw.get("preferred_price")), default=0)
        average_gap = _terminal_live_value(raw.get("average_gap_pct"), default=0)
        current_gap = round((1 - preferred_price / common_price) * 100, 2) if common_price > 0 and preferred_price > 0 else None
        gap_delta = round((current_gap or 0) - average_gap, 2) if current_gap is not None else None
        status, status_tone = _preferred_status(dict(raw), gap_delta or 0)
        notes = [str(item) for item in raw.get("notes") or [] if str(item).strip()]
        quality = str(raw.get("quality") or "good").lower()
        trading_value = _terminal_live_value(preferred_quote.get("amount", raw.get("trading_value")), default=0)
        quote_date = preferred_quote.get("quote_date") or common_quote.get("quote_date")
        quote_time = preferred_quote.get("quote_time") or common_quote.get("quote_time")
        row = {
            "rank": idx,
            "common_code": common_code,
            "common_name": str(raw.get("common_name") or ""),
            "preferred_code": preferred_code,
            "preferred_name": str(raw.get("preferred_name") or ""),
            "market": str(raw.get("market") or "KOSPI").upper(),
            "common_price": int(common_price) if common_price else None,
            "preferred_price": int(preferred_price) if preferred_price else None,
            "current_gap_pct": current_gap,
            "average_gap_pct": average_gap,
            "gap_delta_pct": gap_delta,
            "trading_value": trading_value,
            "same_days": int(_terminal_live_value(raw.get("same_days"), default=0)),
            "quality": quality,
            "quality_label": _preferred_quality_label(quality),
            "grade": str(raw.get("grade") or "-"),
            "status": status,
            "status_tone": status_tone,
            "notes": notes,
            "missing": quality == "missing" or bool(notes and any("부족" in note for note in notes)),
            "quote_status": "verified" if common_quote or preferred_quote else "seed",
            "quote_date": quote_date,
            "quote_time": quote_time,
        }
        normalized.append(row)
    normalized.sort(key=lambda item: ((item.get("gap_delta_pct") or -999), item.get("trading_value") or 0), reverse=True)
    for idx, row in enumerate(normalized, 1):
        row["rank"] = idx
    total = len(normalized)
    calculable = sum(1 for row in normalized if row.get("current_gap_pct") is not None)
    expanded = sum(1 for row in normalized if (row.get("gap_delta_pct") or 0) > 0)
    missing = sum(1 for row in normalized if row.get("missing"))
    markets = sorted({str(row.get("market") or "") for row in normalized if row.get("market")})
    return {
        "summary": {
            "total": total,
            "calculable": calculable,
            "expanded": expanded,
            "missing": missing,
            "kospi": sum(1 for row in normalized if row.get("market") == "KOSPI"),
            "kosdaq": sum(1 for row in normalized if row.get("market") == "KOSDAQ"),
        },
        "as_of": datetime.now(KST).strftime("%Y.%m.%d"),
        "collected_at": str(collected_at or datetime.now(KST).replace(microsecond=0).isoformat()),
        "markets": markets,
        "rows": normalized,
        "notes": [
            "현재 괴리율 = 100 - 우선주가격/보통주가격*100",
            "평균 대비는 현재 괴리율에서 과거 평균 괴리율을 뺀 값",
            "거래대금·동일거래일 부족 종목은 별도 자료 상태로 표시",
        ],
    }


def _discovery_market_for_code(code: str, theme: str = "") -> str:
    kosdaq_codes = {"007660", "022100", "035510", "042700", "086520", "247540", "403870", "950140", "950220"}
    if code in kosdaq_codes or theme in {"소프트웨어", "PCB/기판", "게임", "의료기기"}:
        return "KOSDAQ"
    return "KOSPI"


def _discovery_signal(streak: int, pct: float, score: int) -> tuple[str, str]:
    if streak >= 3:
        return "trend", f"{streak}일째 상승"
    if streak == 2:
        return "two_up", "2일째 상승"
    if streak == 1 or pct > 2:
        return "first_up", "첫 상승"
    if score >= 78 and pct < 0:
        return "pullback", "눌림목"
    if streak <= -3:
        return "three_fail", f"{abs(streak)}일째 하락"
    return "watch", "관찰"


def _discovery_status(score: float, *, pass_at: float = 70, check_at: float = 45) -> str:
    if score >= pass_at:
        return "PASS"
    if score >= check_at:
        return "CHECK"
    return "FAIL"


def _discovery_conditions(row: dict[str, Any]) -> list[dict[str, Any]]:
    score = int(_terminal_live_value(row.get("score"), default=60))
    pct = _terminal_live_value(row.get("pct"), default=0)
    foreign = _terminal_live_value(row.get("foreign"), default=0)
    trend = _terminal_live_value(row.get("trend"), default=0)
    price = _terminal_live_value(row.get("price"), default=0)
    streak = int(_terminal_live_value(row.get("streak"), default=0))
    trading_value = max(0.0, price * max(abs(foreign), abs(trend), 10000) / 100000000)
    relative_strength = max(0.0, min(100.0, score * 0.62 + pct * 6 + (8 if streak > 0 else -4)))
    trend_template = max(0.0, min(100.0, score * 0.72 + max(0, streak) * 4 - max(0, -streak) * 2))
    volume_score = max(0.0, min(100.0, 54 + math.log10(max(1, abs(trend))) * 7 + max(0, pct) * 3))
    liquidity_score = max(0.0, min(100.0, 45 + math.log10(max(1, trading_value)) * 18))
    overheat_score = max(0.0, min(100.0, 100 - max(0, pct - 6) * 7 - max(0, streak - 12) * 3))
    data_quality = 100.0
    return [
        {
            "name": "relative_strength",
            "label": "상대강도",
            "status": _discovery_status(relative_strength, pass_at=72, check_at=50),
            "score": round(relative_strength, 2),
            "note": f"점수 {score} · 등락 {pct:+.2f}% · 수급연속 {streak:+d}일",
        },
        {
            "name": "trend_template",
            "label": "추세 템플릿",
            "status": _discovery_status(trend_template, pass_at=74, check_at=52),
            "score": round(trend_template, 2),
            "note": f"추세정렬 {min(8, max(0, int(score / 12)))} / 8 · 방향 {streak:+d}",
        },
        {
            "name": "volume_confirmation",
            "label": "거래 확인",
            "status": _discovery_status(volume_score, pass_at=70, check_at=48),
            "score": round(volume_score, 2),
            "note": f"프로그램/기관 대용 흐름 {trend:+,.0f}주",
        },
        {
            "name": "liquidity_exclusion",
            "label": "유동성 제외",
            "status": _discovery_status(liquidity_score, pass_at=64, check_at=45),
            "score": round(liquidity_score, 2),
            "note": f"추정 거래대금 {trading_value:,.1f}억",
        },
        {
            "name": "overheat_exclusion",
            "label": "과열 제외",
            "status": _discovery_status(overheat_score, pass_at=68, check_at=45),
            "score": round(overheat_score, 2),
            "note": "과열 아님" if overheat_score >= 68 else "단기 과열 가능성 확인",
        },
        {
            "name": "data_quality_exclusion",
            "label": "데이터 품질",
            "status": "PASS",
            "score": round(data_quality, 2),
            "note": "기본 시세·수급 필드 확인",
        },
    ]


def _discovery_chart(row: dict[str, Any], idx: int, *, points: int = 126) -> dict[str, Any]:
    code = str(row.get("code") or "000000")
    price = max(100.0, _terminal_live_value(row.get("price"), default=50000))
    score = _terminal_live_value(row.get("score"), default=70)
    pct = _terminal_live_value(row.get("pct"), default=0)
    streak = _terminal_live_value(row.get("streak"), default=0)
    foreign = abs(_terminal_live_value(row.get("foreign"), default=0))
    seed = (sum(ord(ch) for ch in code) + idx * 17) % 29 + 5
    start = price * max(0.42, min(0.92, 0.78 - (score - 70) / 260 - pct / 160))
    candles: list[dict[str, Any]] = []
    prev_close = start
    today = datetime.now(KST).date()
    for i in range(points):
        progress = i / max(1, points - 1)
        drift = (score - 58) / 220 + max(-0.08, min(0.12, pct / 55))
        wave = math.sin((i + seed) / 5.2) * 0.018 + math.cos((i + seed) / 13.0) * 0.012
        burst = max(0.0, progress - 0.72) * max(0.0, streak) * 0.018
        close = max(100.0, start * (1 + drift * progress + burst + wave))
        open_price = max(100.0, prev_close * (1 + math.sin((i + seed) / 3.1) * 0.006))
        high = max(open_price, close) * (1 + 0.006 + abs(math.sin((i + seed) / 4.7)) * 0.008)
        low = min(open_price, close) * (1 - 0.006 - abs(math.cos((i + seed) / 4.3)) * 0.007)
        volume = int(max(1200, foreign / 75 + 45000 * (1 + abs(math.sin((i + seed) / 6))) + i * max(0, score - 60) * 12))
        day = today - timedelta(days=(points - i))
        candles.append(
            {
                "time": day.isoformat(),
                "label": day.strftime("%m/%d"),
                "open": round(open_price, 2),
                "high": round(high, 2),
                "low": round(low, 2),
                "close": round(close, 2),
                "volume": volume,
            }
        )
        prev_close = close
    factor = price / max(1.0, candles[-1]["close"])
    for candle in candles:
        for key in ("open", "high", "low", "close"):
            candle[key] = round(candle[key] * factor, 2)
    closes = [float(candle["close"]) for candle in candles]
    high_line = max(closes[-40:]) if closes else price
    low_line = min(closes[-40:]) if closes else price
    return {
        "basis": "6개월 보기",
        "candles": candles,
        "resistance": round(high_line * 1.03, 2),
        "support": round(low_line * 0.97, 2),
        "benchmark": "KOSPI",
        "benchmark_return": round((score - 62) * 1.7, 2),
        "relative_return": round((score - 70) * 1.35 + pct, 2),
    }


def build_discovery_payload(rows: list[dict[str, Any]] | None = None, *, collected_at: Any = None) -> dict[str, Any]:
    """발굴·진단 화면에서 바로 쓸 후보, 조건, 차트 payload를 만든다."""

    source_rows = rows or HUKE_STOCKS
    normalized: list[dict[str, Any]] = []
    for idx, raw in enumerate(source_rows, 1):
        row = dict(raw)
        code = str(row.get("code") or "")
        name = str(row.get("name") or "")
        theme = str(row.get("theme") or "기타")
        score = int(_terminal_live_value(row.get("score"), default=60))
        pct = _terminal_live_value(row.get("pct"), default=0)
        foreign = _terminal_live_value(row.get("foreign"), default=0)
        trend = _terminal_live_value(row.get("trend"), default=0)
        streak = int(_terminal_live_value(row.get("streak"), default=0))
        signal, signal_label = _discovery_signal(streak, pct, score)
        market = _discovery_market_for_code(code, theme)
        conditions = _discovery_conditions(row)
        passed = sum(1 for item in conditions if item.get("status") == "PASS")
        failed = sum(1 for item in conditions if item.get("status") == "FAIL")
        final_score = int(round(score * 0.72 + passed * 5 - failed * 8 + max(0, pct) * 1.5))
        final_score = max(0, min(100, final_score))
        modes = ["watch"]
        if final_score >= 74:
            modes.insert(0, "scan")
        if abs(foreign) >= 250000 or abs(trend) >= 80000:
            modes.append("hold")
        judgment = "양호" if final_score >= 78 and failed == 0 else ("관찰" if final_score >= 62 else "제외")
        candidate = {
            "rank": idx,
            "code": code,
            "name": name,
            "theme": theme,
            "market": market,
            "price": int(_terminal_live_value(row.get("price"), default=0)) or None,
            "change": row.get("change"),
            "pct": pct,
            "foreign": int(foreign),
            "trend": int(trend),
            "streak": streak,
            "score": final_score,
            "raw_score": score,
            "judgment": judgment,
            "signal": signal,
            "signal_label": signal_label,
            "modes": sorted(set(modes), key=modes.index),
            "tags": [signal_label, f"{theme}", f"조건 {passed}/6"],
            "conditions": conditions,
            "chart": _discovery_chart(row, idx),
            "checks": {
                "supply": "외국인 순매수 확인" if foreign >= 0 else "최근 순매도 · 재확인 필요",
                "program": "프로그램 흐름 확인" if trend >= 0 else "프로그램 매도 우위 확인",
                "market": f"{market} · {theme} · 상대 {pct:+.2f}%",
            },
            "setup": f"{signal_label} · 조건 {passed}/6 · {judgment}",
            "risk_notes": [
                "수급은 장중 변동 가능",
                "단기 급등 후 추격 매수 금지" if pct >= 5 else "눌림/돌파 위치 재확인",
            ],
        }
        normalized.append(candidate)
    normalized.sort(key=lambda item: (item.get("score") or 0, item.get("streak") or 0), reverse=True)
    for idx, row in enumerate(normalized, 1):
        row["rank"] = idx
    passed_rows = [row for row in normalized if (row.get("score") or 0) >= 74]
    excluded_rows = [row for row in normalized if (row.get("score") or 0) < 60]
    latest = str(collected_at or datetime.now(KST).replace(microsecond=0).isoformat())
    return {
        "summary": {
            "pass": len(passed_rows),
            "analyzed": len(normalized),
            "best": max([int(row.get("score") or 0) for row in normalized] or [0]),
            "excluded": len(excluded_rows),
            "watch": len(normalized) - len(passed_rows) - len(excluded_rows),
            "latest": latest,
            "badge": f"추세 · 2일째 상승 · {len(passed_rows)}개",
        },
        "filters": {
            "modes": [
                {"value": "scan", "label": "종목발굴"},
                {"value": "hold", "label": "보유진단"},
                {"value": "watch", "label": "관심진단"},
            ],
            "presets": [
                {"value": "breakout", "label": "돌파"},
                {"value": "pullback", "label": "눌림"},
                {"value": "trend", "label": "추세"},
                {"value": "rs", "label": "RS 리더"},
                {"value": "holding", "label": "보유 건강도"},
            ],
            "markets": ["KOSPI", "KOSDAQ", "ALL"],
            "ranges": ["6M", "1Y", "3Y", "5Y"],
            "limits": ["40", "100", "300", "all"],
            "signals": [
                {"value": "all", "label": "전체"},
                {"value": "first_up", "label": "첫 상승"},
                {"value": "two_up", "label": "2일째"},
                {"value": "three_fail", "label": "3일째"},
            ],
        },
        "candidates": normalized,
        "conditions": normalized[0]["conditions"] if normalized else [],
        "notes": [
            "이 화면은 주문을 실행하지 않고 후보 선별과 진단 근거만 제공합니다.",
            "발굴·진단 실행은 현재 캐시 payload를 다시 불러와 필터를 재적용합니다.",
        ],
    }


def build_chart_condition_payload(discovery_payload: dict[str, Any] | None = None, *, collected_at: Any = None) -> dict[str, Any]:
    """차트 조건 조합 화면용 스캔 payload를 만든다."""

    discovery_payload = discovery_payload or build_discovery_payload(collected_at=collected_at)
    source_candidates = [dict(row) for row in discovery_payload.get("candidates") or []]
    candidates: list[dict[str, Any]] = []
    for idx, raw in enumerate(source_candidates, 1):
        score = int(_terminal_live_value(raw.get("score"), default=0))
        streak = int(_terminal_live_value(raw.get("streak"), default=0))
        pct = _terminal_live_value(raw.get("pct"), default=0)
        conditions = list(raw.get("conditions") or [])
        pass_count = sum(1 for item in conditions if item.get("status") == "PASS")
        adx = round(max(18.0, min(88.0, 28 + score * 0.42 + max(0, streak) * 0.85 + max(0, pct) * 0.5)), 1)
        candidate = {
            "rank": idx,
            "code": raw.get("code"),
            "name": raw.get("name"),
            "theme": raw.get("theme"),
            "market": raw.get("market") or "KOSPI",
            "price": raw.get("price"),
            "pct": raw.get("pct"),
            "streak": raw.get("streak"),
            "score": score,
            "adx": adx,
            "bars": 80,
            "condition_pass": pass_count,
            "condition_total": len(conditions) or 6,
            "setup": raw.get("setup") or raw.get("signal_label") or "조건 확인",
            "signal": raw.get("signal"),
            "signal_label": raw.get("signal_label"),
            "chart": raw.get("chart") or {},
            "checks": raw.get("checks") or {},
            "conditions": conditions,
            "risk_notes": raw.get("risk_notes") or [],
            "compare": {
                "market": raw.get("market") or "KOSPI",
                "benchmark_return": (raw.get("chart") or {}).get("benchmark_return"),
                "relative_return": (raw.get("chart") or {}).get("relative_return"),
            },
        }
        candidates.append(candidate)
    candidates.sort(key=lambda row: (row.get("score") or 0, row.get("adx") or 0), reverse=True)
    for idx, row in enumerate(candidates, 1):
        row["rank"] = idx
    passed = [row for row in candidates if (row.get("score") or 0) >= 74]
    analyzed = max(len(candidates), 40 if len(candidates) >= 20 else len(candidates))
    return {
        "styles": ["단기 스윙", "중기 추세", "장기 리더십"],
        "scan": {
            "candles": ["일봉", "주봉"],
            "basis": ["오늘"],
            "markets": ["KOSPI", "KOSDAQ", "ALL"],
            "ranges": ["1M", "3M", "6M", "1Y", "3Y", "5Y", "10Y", "20Y"],
            "operators": ["AND", "OR", "점수"],
        },
        "summary": {
            "analyzed": analyzed,
            "pass": len(passed),
            "best": max([int(row.get("score") or 0) for row in candidates] or [0]),
            "excluded": max(0, analyzed - len(passed)),
            "label": f"확정 일봉 후보 · trend_strength_adx · {len(passed)}개",
            "collected_at": str(collected_at or discovery_payload.get("summary", {}).get("latest") or datetime.now(KST).replace(microsecond=0).isoformat()),
        },
        "groups": [
            {"name": "시장", "items": ["지수동행", "시장체력", "섹터주도", "시장변동성"]},
            {"name": "추세", "items": ["상대강도", "추세정렬", "52주신고가", "추세강도"]},
            {"name": "전일", "items": ["박스권돌파", "눌림목", "거래량확인", "손익비"]},
            {"name": "운영", "items": ["무효화선", "ATR위험", "돌파실패", "추세약화"]},
            {"name": "제외", "items": ["과열", "유동성부족", "장기하락", "데이터불량"]},
        ],
        "selected": ["중기 추세", "추세강도 PASS"],
        "candidates": candidates,
        "notes": [
            "차트 조건 조합은 후보 관찰/위험 근거를 보여주며 주문은 실행하지 않습니다.",
            "현재 후보는 터미널 수급·테마 후보 payload에서 재계산합니다.",
        ],
    }


def _kiwoom_rank_share_quantity(*values: Any) -> int | None:
    quantity = _first_number(*values)
    if quantity is None:
        return None
    return int(round(quantity * 1000))


def _terminal_live_row_from_candidate(candidate: dict[str, Any], idx: int, theme_by_code: dict[str, str]) -> dict[str, Any] | None:
    code = str(candidate.get("code") or "").strip()
    # ETF/ETN(영숫자 코드 포함)도 스냅샷엔 보관하되 product 태그를 단다. 표시 여부는 소비 단계에서 결정.
    if not re.fullmatch(r"[0-9A-Z]{6}", code or ""):
        return None
    name = candidate.get("name") or code
    metrics = candidate.get("metrics") if isinstance(candidate.get("metrics"), dict) else {}
    score = int(_terminal_live_value(candidate.get("score"), default=0))
    foreign = _kiwoom_rank_share_quantity(
        metrics.get("foreign_net_buy_quantity"),
        metrics.get("investor_net_buy_quantity"),
    )
    foreign_amount = _first_number(
        metrics.get("foreign_net_buy_amount"),
        metrics.get("investor_net_buy_amount"),
    )
    program = _kiwoom_rank_share_quantity(
        metrics.get("program_net_buy_quantity"),
        metrics.get("program_net_buy_qty"),
    )
    program_amount = _first_number(
        metrics.get("program_net_buy_amount"),
        metrics.get("program_net_buy_amt"),
    )
    institution = _kiwoom_rank_share_quantity(
        metrics.get("institution_net_buy_quantity"),
        metrics.get("institution_net_buy_qty"),
    )
    institution_amount = _first_number(
        metrics.get("institution_net_buy_amount"),
        metrics.get("institution_net_buy_amt"),
    )
    individual = _kiwoom_rank_share_quantity(
        metrics.get("individual_net_buy_quantity"),
        metrics.get("individual_net_buy_qty"),
    )
    individual_amount = _first_number(
        metrics.get("individual_net_buy_amount"),
        metrics.get("individual_net_buy_amt"),
    )
    trading_value = _first_number(metrics.get("trading_value"), metrics.get("trade_value"))
    return {
        "code": code,
        "name": name,
        "theme": theme_by_code.get(code, "수급랭킹"),
        "price": int(abs(_terminal_live_value(metrics.get("current_price"), default=0))) or None,
        "change": 0,
        "pct": _terminal_live_value(metrics.get("change_pct")),
        "foreign": foreign,
        "foreign_amount": foreign_amount,
        "program": program,
        "program_amount": program_amount,
        "institution": institution,
        "institution_amount": institution_amount,
        "individual": individual,
        "individual_amount": individual_amount,
        "trend": program,
        "streak": None,
        "amount": round(abs(trading_value) / 100_000_000, 1) if trading_value is not None else None,
        "score": max(50, min(100, 55 + score * 9)),
        "source": "kiwoom_rank_scan",
        "flow_exact": True,
        "flow_amount_unit": "million_krw",
        "quote_status": "kiwoom" if trading_value is not None else "needs_quote",
        "product": _is_terminal_excluded_product(code, name),
    }


def _terminal_sell_rows_from_rank_scan(scan: dict[str, Any], theme_by_code: dict[str, str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    sections = scan.get("sections") if isinstance(scan.get("sections"), dict) else {}
    for item in ((sections.get("foreign_institution") or {}).get("rows") or []):
        flow_pairs = [
            (
                item.get("foreign_net_buy_code") or item.get("code"),
                item.get("foreign_net_buy_name") or item.get("name"),
                item.get("foreign_net_buy_quantity"),
                item.get("foreign_net_buy_amount"),
                "외국인",
                1,
            ),
            (
                item.get("institution_net_buy_code"),
                item.get("institution_net_buy_name"),
                item.get("institution_net_buy_quantity"),
                item.get("institution_net_buy_amount"),
                "기관",
                1,
            ),
            (
                item.get("foreign_net_sell_code"),
                item.get("foreign_net_sell_name"),
                item.get("foreign_net_sell_quantity"),
                item.get("foreign_net_sell_amount"),
                "외국인",
                -1,
            ),
            (
                item.get("institution_net_sell_code"),
                item.get("institution_net_sell_name"),
                item.get("institution_net_sell_quantity"),
                item.get("institution_net_sell_amount"),
                "기관",
                -1,
            ),
        ]
        for code_value, name, qty, amount, label, sign in flow_pairs:
            code = str(code_value or "").strip()
            if not re.fullmatch(r"[0-9A-Z]{6}", code or ""):
                continue
            flow_qty = _kiwoom_rank_share_quantity(qty)
            flow_amount = _first_number(amount)
            quantity_value = sign * abs(flow_qty) if flow_qty is not None else None
            amount_value = sign * abs(flow_amount) if flow_amount is not None else None
            is_foreign = label == "외국인"
            rows.append(
                {
                    "code": code,
                    "name": name or code,
                    "theme": theme_by_code.get(code, label),
                    "price": int(abs(_terminal_live_value(item.get("current_price"), default=0))) or None,
                    "change": 0,
                    "pct": _terminal_live_value(item.get("change_pct")),
                    "foreign": quantity_value if is_foreign else None,
                    "foreign_amount": amount_value if is_foreign else None,
                    "institution": None if is_foreign else quantity_value,
                    "institution_amount": None if is_foreign else amount_value,
                    "program": None,
                    "program_amount": None,
                    "individual": None,
                    "individual_amount": None,
                    "trend": None,
                    "streak": -max(1, min(20, len(rows) + 1)),
                    "amount": None,
                    "score": max(50, 90 - len(rows)),
                    "source": "kiwoom_rank_scan",
                    "flow_exact": True,
                    "flow_amount_unit": "million_krw",
                    "quote_status": "needs_quote",
                    "product": _is_terminal_excluded_product(code, name),
                }
            )
    for item in ((sections.get("program_net_buy") or {}).get("rows") or []):
        code = str(item.get("code") or "").strip()
        name = item.get("name") or code
        if not re.fullmatch(r"[0-9A-Z]{6}", code or ""):
            continue
        program_qty = _kiwoom_rank_share_quantity(item.get("program_net_buy_quantity"))
        rows.append(
            {
                "code": code,
                "name": name,
                "theme": theme_by_code.get(code, "프로그램"),
                "price": int(abs(_terminal_live_value(item.get("current_price"), default=0))) or None,
                "change": 0,
                "pct": _terminal_live_value(item.get("change_pct")),
                "foreign": None,
                "foreign_amount": None,
                "institution": None,
                "institution_amount": None,
                "program": program_qty,
                "program_amount": _first_number(item.get("program_net_buy_amount")),
                "individual": None,
                "individual_amount": None,
                "trend": program_qty,
                "streak": 0,
                "amount": None,
                "score": max(50, 90 - len(rows)),
                "source": "kiwoom_rank_scan",
                "flow_exact": True,
                "flow_amount_unit": "million_krw",
                "quote_status": "needs_quote",
                "product": _is_terminal_excluded_product(code, name),
            }
        )
    deduped: dict[str, dict[str, Any]] = {}
    for row in rows:
        code = str(row.get("code") or "")
        current = deduped.setdefault(code, row)
        for key in (
            "foreign",
            "foreign_amount",
            "institution",
            "institution_amount",
            "program",
            "program_amount",
            "individual",
            "individual_amount",
            "trend",
        ):
            if row.get(key) not in (None, ""):
                current[key] = row.get(key)
    return list(deduped.values())


def _build_terminal_live_payload() -> dict[str, Any] | None:
    try:
        from .kr.kiwoom.client import build_kiwoom_data_client
        from .kr.flow.rank_scan import build_krx_flow_rank_scan, build_krx_flow_trade_candidates
    except ImportError:  # direct script execution
        from kr.kiwoom.client import build_kiwoom_data_client
        from kr.flow.rank_scan import build_krx_flow_rank_scan, build_krx_flow_trade_candidates

    client = build_kiwoom_data_client()
    scan = build_krx_flow_rank_scan(client=client, limit=30)
    candidates = build_krx_flow_trade_candidates(scan, limit=30)
    theme_by_code = _terminal_theme_by_code()
    rows = [
        mapped
        for idx, candidate in enumerate(candidates, 1)
        for mapped in [_terminal_live_row_from_candidate(candidate, idx, theme_by_code)]
        if mapped
    ]
    if not rows:
        return None
    return {
        "stocks": rows,
        "sell_rows": _terminal_sell_rows_from_rank_scan(scan, theme_by_code),
        "rank_scan": scan,
        "collected_at": scan.get("collected_at") or datetime.now(KST).replace(microsecond=0).isoformat(),
        "source_environment": scan.get("source_environment"),
    }


def _refresh_terminal_live_payload() -> None:
    try:
        payload = _build_terminal_live_payload()
        with _TERMINAL_LIVE_LOCK:
            if payload:
                _TERMINAL_LIVE_CACHE["payload"] = payload
                _TERMINAL_LIVE_CACHE["updated_at"] = time.time()
                _TERMINAL_LIVE_CACHE["error"] = ""
            else:
                _TERMINAL_LIVE_CACHE["error"] = "live rank scan returned no candidates"
    except Exception as exc:  # pragma: no cover - 실제 API/환경 의존
        with _TERMINAL_LIVE_LOCK:
            _TERMINAL_LIVE_CACHE["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        with _TERMINAL_LIVE_LOCK:
            _TERMINAL_LIVE_CACHE["refreshing"] = False


def _schedule_terminal_live_refresh(force: bool = False) -> None:
    with _TERMINAL_LIVE_LOCK:
        if _TERMINAL_LIVE_CACHE.get("refreshing"):
            return
        cached = _TERMINAL_LIVE_CACHE.get("payload")
        updated_at = float(_TERMINAL_LIVE_CACHE.get("updated_at") or 0)
        if cached and not force and time.time() - updated_at < TERMINAL_LIVE_CACHE_TTL_SECONDS:
            return
        _TERMINAL_LIVE_CACHE["refreshing"] = True
    threading.Thread(target=_refresh_terminal_live_payload, daemon=True).start()


def _terminal_live_snapshot(use_live: bool, force_refresh: bool = False) -> tuple[dict[str, Any] | None, str, str]:
    if not use_live:
        return None, "fallback", ""
    with _TERMINAL_LIVE_LOCK:
        cached = _TERMINAL_LIVE_CACHE.get("payload")
        updated_at = float(_TERMINAL_LIVE_CACHE.get("updated_at") or 0)
        error = str(_TERMINAL_LIVE_CACHE.get("error") or "")
        refreshing = bool(_TERMINAL_LIVE_CACHE.get("refreshing"))
        fresh = bool(cached) and time.time() - updated_at < TERMINAL_LIVE_CACHE_TTL_SECONDS
    if force_refresh or not fresh:
        _schedule_terminal_live_refresh(force=force_refresh)
    with _TERMINAL_LIVE_LOCK:
        cached = _TERMINAL_LIVE_CACHE.get("payload")
        error = str(_TERMINAL_LIVE_CACHE.get("error") or error or "")
        refreshing = bool(_TERMINAL_LIVE_CACHE.get("refreshing"))
    if cached:
        return dict(cached), "refreshing" if refreshing and not fresh else "ready", error
    return None, "refreshing" if refreshing else "fallback", error


def _build_terminal_payload_from_rows(
    stocks: list[dict[str, Any]],
    *,
    query: Any = "",
    sell_rows: list[dict[str, Any]] | None = None,
    live_status: str = "fallback",
    live_error: str = "",
    source: str = "demo",
    source_environment: Any = None,
    collected_at: Any = None,
    include_products: bool = False,
) -> dict[str, Any]:
    all_stocks = [dict(row) for row in stocks] or [dict(row) for row in HUKE_STOCKS]
    # 테마/발굴/섹터는 항상 개별종목만(ETF 제외). ETF는 "ETF 포함" 토글 시 수급 흐름에만 들어간다.
    non_product_stocks = [row for row in all_stocks if not row.get("product")]
    filtered_stocks = _terminal_filter_stocks(non_product_stocks, query)
    sectors = _huke_theme_sectors(non_product_stocks)
    positive = sum(1 for row in sectors if row["pct"] > 0)
    negative = sum(1 for row in sectors if row["pct"] < 0)
    buy_rows = sorted(filtered_stocks, key=lambda row: (row.get("streak") or 0, row.get("foreign") or 0), reverse=True)
    # 수급 흐름 입력: include_products면 ETF 포함, 아니면 개별종목만.
    flow_buy_source = _terminal_filter_stocks(all_stocks if include_products else non_product_stocks, query)
    sell_base = sell_rows if sell_rows is not None else all_stocks
    if not include_products:
        sell_base = [row for row in sell_base if not row.get("product")]
    sell_source = _terminal_filter_stocks(sell_base, query)
    sell_rank_rows = sorted(sell_source, key=lambda row: (row.get("streak") or 0, row.get("foreign") or 0))
    theme_stocks = _huke_theme_stock_map(sectors, non_product_stocks)
    theme_stocks.update(_huke_theme_subtheme_stock_maps(sectors))
    sectors = _sync_theme_sector_breadth(sectors, theme_stocks)
    positive = sum(1 for row in sectors if row["pct"] > 0)
    negative = sum(1 for row in sectors if row["pct"] < 0)
    theme_stock_count = len(
        {
            str(row.get("code") or "")
            for rows in theme_stocks.values()
            for row in rows
            if str(row.get("code") or "")
        }
    )
    now = datetime.now(KST).replace(microsecond=0)
    collected = str(collected_at or now.isoformat())
    warnings = []
    if live_error:
        warnings.append(live_error)
    discovery_payload = build_discovery_payload(filtered_stocks, collected_at=collected)
    flow_payload = _build_huke_flow_payload(flow_buy_source, sell_rank_rows, theme_stocks, latest=now.strftime("%Y.%m.%d"), include_products=include_products)
    preferred_fetcher = _fetch_naver_stock_quote if live_status != "fallback" else None
    return {
        "brand": "KR Stock Agent",
        "db_rows": 3695858,
        "db_stock_count": 975,
        "theme_stock_count": theme_stock_count,
        "theme_group_count": len(sectors),
        "daily_date": now.strftime("%Y.%m.%d"),
        "collected_at": collected,
        "source": source,
        "source_environment": source_environment,
        "live_status": live_status,
        "warnings": warnings,
        "theme_map": {
            "summary": {"sectors": len(sectors), "stocks": theme_stock_count, "positive": positive, "negative": negative},
            "sectors": sectors,
            "treemap": [
                {"name": row["name"], "value": max(4, row["amount"] * 4), "pct": row["pct"], "leader": row["leader"], "count": row["count"]}
                for row in sectors[:36]
            ],
            "selected_theme": sectors[0]["name"] if sectors else "",
            "theme_stocks": theme_stocks,
        },
        "flow": flow_payload,
        "preferred": build_preferred_share_payload(collected_at=collected, fetcher=preferred_fetcher),
        "discovery": discovery_payload,
        "chart_conditions": build_chart_condition_payload(discovery_payload, collected_at=collected),
        "forecast": {
            "cards": [
                {"name": "예측판", "value": "관찰 우위", "note": "수급/추세 동시 충족 후보 중심"},
                {"name": "수학적모델", "value": "조건 점수 83", "note": "상대강도, 추세, 유동성 기준"},
                {"name": "우선주", "value": "본주 우선", "note": "우선주 수급 결측은 별도 표시"},
            ]
        },
        "settings": {"auto_refresh": "1초 tick / 15초 sync", "order": "읽기 전용", "theme": "dark"},
    }


def build_huke_terminal_payload(query: Any = "", *, use_live: bool = False, force_refresh: bool = False, include_products: bool = False) -> dict[str, Any]:
    live_payload, live_status, live_error = _terminal_live_snapshot(use_live, force_refresh=force_refresh)
    if live_payload and live_payload.get("stocks"):
        return _build_terminal_payload_from_rows(
            list(live_payload.get("stocks") or []),
            query=query,
            sell_rows=list(live_payload.get("sell_rows") or []),
            live_status=live_status,
            live_error=live_error,
            source="kiwoom_rank_scan",
            source_environment=live_payload.get("source_environment"),
            collected_at=live_payload.get("collected_at"),
            include_products=include_products,
        )
    return _build_terminal_payload_from_rows(
        [dict(row) for row in HUKE_STOCKS],
        query=query,
        live_status=live_status,
        live_error=live_error,
        source="fallback_seed",
        include_products=include_products,
    )


# --- 테마 세부 종목맵: 종목별 실제 수급(외국인/기관/프로그램/개인) 일괄 조회 + 캐시 ---
_THEME_SUPPLY_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
_THEME_SUPPLY_TTL_SECONDS = 600
_THEME_SUPPLY_FAIL_TTL_SECONDS = 120
_THEME_SUPPLY_DEFAULT_LIMIT = 48
_THEME_SUPPLY_MAX_WORKERS = 6
_FLOW_PERIOD_CACHE: dict[str, tuple[float, dict[str, dict[str, Any]] | None]] = {}
_FLOW_PERIOD_TTL_SECONDS = 600
_FLOW_PERIOD_MAX_WORKERS = 6
_FLOW_PERIOD_DEFAULT_LIMIT = 40

# 프로그램 기간 수급(ka90013)은 종목당 페이징이 필요해 비용이 크다 → 투자자=프로그램일 때만 조건부 로드.
_PROGRAM_PERIOD_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
_PROGRAM_PERIOD_TTL_SECONDS = 600
_KA90013_MAX_PAGES = 3  # 페이지당 ~20행 → 약 60행(1d/5d/20d/60d 커버). 데이터 부족한 120d는 None.


def _supply_summary_to_flow_values(supply_summary: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """build_supply_summary 결과(프로그램/외국인/기관/개인)를 flow metric 키로 변환한다."""

    by_label: dict[str, dict[str, Any]] = {}
    for item in supply_summary or []:
        base = str(item.get("label") or "").split("(")[0].strip()
        if base:
            by_label[base] = item

    def _qty(base: str) -> int | None:
        value = by_label.get(base, {}).get("qty")
        return int(value) if isinstance(value, (int, float)) else None

    def _amt(base: str) -> float | None:
        value = by_label.get(base, {}).get("amount")
        return float(value) if isinstance(value, (int, float)) else None

    values = {"foreign": _qty("외국인"), "program": _qty("프로그램"), "institution": _qty("기관"), "individual": _qty("개인")}
    amounts = {"foreign": _amt("외국인"), "program": _amt("프로그램"), "institution": _amt("기관"), "individual": _amt("개인")}
    return values, amounts


def _fetch_symbol_supply_flow_row(client: Any, code: str) -> dict[str, Any] | None:
    """종목 1개의 실제 수급을 조회해 트리맵이 바로 쓰는 flow-row 형태로 변환(+캐시)한다."""

    now = time.time()
    cached = _THEME_SUPPLY_CACHE.get(code)
    if cached is not None:
        ts, payload = cached
        ttl = _THEME_SUPPLY_TTL_SECONDS if payload is not None else _THEME_SUPPLY_FAIL_TTL_SECONDS
        if now - ts < ttl:
            return payload
    try:
        from .kr.flow.symbol_flow import build_krx_symbol_flow_snapshot_v2
    except ImportError:  # direct script execution
        from kr.flow.symbol_flow import build_krx_symbol_flow_snapshot_v2
    result: dict[str, Any] | None = None
    try:
        snapshot = build_krx_symbol_flow_snapshot_v2(client, code)
        evidence = {"symbol": code, "symbol_flow": snapshot, "collected_at": snapshot.get("collected_at")}
        values, amounts = _supply_summary_to_flow_values(build_supply_summary(evidence))
        if any(v is not None for v in values.values()) or any(a is not None for a in amounts.values()):
            metric = {
                **values,
                "trend": values.get("program"),
                "ratio": None,
                "streak": 0,
                "recent_exit": False,
                "ratios": {investor: None for investor in values},
                "streaks": {investor: 0 for investor in values},
                "recent_exits": {investor: False for investor in values},
                "amounts": amounts,
                "amount_unit": "won",
                "exact": True,
                "source": "theme_symbol_supply",
            }
            result = {
                "code": code,
                "flow_exact": True,
                "source": "theme_symbol_supply",
                "amount_unit": "won",
                "amounts": amounts,
                "periods": {period: dict(metric) for period in FLOW_PERIODS},
                "collected_at": snapshot.get("collected_at"),
                **values,
                "trend": values.get("program"),
            }
    except Exception:  # pragma: no cover - 실제 API/환경 의존
        result = None
    _THEME_SUPPLY_CACHE[code] = (now, result)
    return result


class UnknownThemeError(ValueError):
    def __init__(self, theme: str, available: list[str]) -> None:
        self.theme = theme
        self.available = available
        super().__init__("선택한 테마의 종목 데이터가 없습니다.")


def _theme_stock_rows_map() -> dict[str, list[dict[str, Any]]]:
    all_stocks = [dict(row) for row in HUKE_STOCKS]
    sectors = _huke_theme_sectors(all_stocks)
    theme_stocks = _huke_theme_stock_map(sectors, all_stocks)
    theme_stocks.update(_huke_theme_subtheme_stock_maps(sectors))
    return theme_stocks


def _available_theme_names(theme_stocks: dict[str, list[dict[str, Any]]] | None = None, *, limit: int = 80) -> list[str]:
    names: list[str] = []

    def add(name: Any) -> None:
        text = str(name or "").strip()
        if text and text not in names:
            names.append(text)

    for name in sorted((theme_stocks or {}).keys()):
        add(name)
    for row in HUKE_THEME_SECTORS:
        add(_theme_sector_canonical_name(row.get("name")))
    data = _load_krx_theme_universe()
    for item in data.get("themes") or []:
        if not isinstance(item, dict):
            continue
        add(item.get("parent_theme"))
        add(item.get("name"))
        add(_theme_sector_canonical_name(item.get("parent_theme")))
        add(_theme_sector_canonical_name(item.get("name")))
    return names[:limit]


def _theme_rows_for_request(theme: Any, *, theme_stocks: dict[str, list[dict[str, Any]]] | None = None) -> tuple[str, list[dict[str, Any]]]:
    theme_name = str(theme or "").strip()
    if not theme_name:
        raise ValueError("theme이 필요합니다.")
    stock_map = theme_stocks or _theme_stock_rows_map()
    rows = [dict(row) for row in (stock_map.get(theme_name) or [])]
    if not rows:
        rows = _theme_universe_rows_for(theme_name)
    if not rows:
        raise UnknownThemeError(theme_name, _available_theme_names(stock_map))
    return theme_name, rows


def build_theme_supply_payload(theme: Any, *, limit: Any = _THEME_SUPPLY_DEFAULT_LIMIT, force_refresh: bool = False) -> dict[str, Any]:
    """세부 종목맵용으로 테마 상위 N종목의 실제 수급을 종목별로 일괄 조회한다."""

    theme_name, rows = _theme_rows_for_request(theme)
    try:
        limit_n = max(1, min(int(limit or _THEME_SUPPLY_DEFAULT_LIMIT), 48))
    except (TypeError, ValueError):
        limit_n = _THEME_SUPPLY_DEFAULT_LIMIT
    targets: list[tuple[str, str]] = []
    seen: set[str] = set()
    for row in sorted(rows, key=lambda r: float(_to_number(r.get("amount")) or 0), reverse=True):
        code = str(row.get("code") or "").strip()
        if re.fullmatch(r"\d{6}", code or "") and code not in seen:
            seen.add(code)
            targets.append((code, str(row.get("name") or code)))
        if len(targets) >= limit_n:
            break
    if force_refresh:
        for code, _name in targets:
            _THEME_SUPPLY_CACHE.pop(code, None)
    rows_out: list[dict[str, Any]] = []
    if targets:
        try:
            from .kr.kiwoom.client import build_kiwoom_data_client
        except ImportError:  # direct script execution
            from kr.kiwoom.client import build_kiwoom_data_client
        client = build_kiwoom_data_client()
        codes = [code for code, _name in targets]
        names = {code: name for code, name in targets}
        worker_count = max(1, min(_THEME_SUPPLY_MAX_WORKERS, len(codes)))
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            for code, flow_row in zip(codes, executor.map(lambda target_code: _fetch_symbol_supply_flow_row(client, target_code), codes)):
                if flow_row:
                    enriched = dict(flow_row)
                    enriched["name"] = names.get(code) or code
                    rows_out.append(enriched)
    return {
        "theme": theme_name,
        "rows": rows_out,
        "requested": len(targets),
        "resolved": len(rows_out),
        "limit": limit_n,
        "source": "kiwoom_symbol_flow_v2",
        "collected_at": datetime.now(KST).replace(microsecond=0).isoformat(),
    }


def _fetch_flow_period_row(client: Any, code: str, *, force_refresh: bool = False, basis: str = "amount") -> dict[str, Any] | None:
    """ka10059 일별 시계열로 종목 한 개의 기간별(1D~120D) 누적 수급 + 현재가/등락률을 만든다.

    화면 표시기준(basis)에 해당하는 콜만 호출해 속도를 2배로: 금액=amt_qty_tp 1, 수량=2.
    연속일/수급비율은 받은 쪽에서 계산되므로 한 콜로 충분하다.
    """

    basis = "quantity" if str(basis).lower() == "quantity" else "amount"
    cache_key = f"{code}:{basis}"
    now = time.time()
    if not force_refresh:
        cached = _FLOW_PERIOD_CACHE.get(cache_key)
        if cached and now - cached[0] < _FLOW_PERIOD_TTL_SECONDS:
            return cached[1]
    try:
        from .kr.flow.symbol_flow import _call_ka10059
    except ImportError:  # direct script execution
        from kr.flow.symbol_flow import _call_ka10059
    result: dict[str, Any] | None = None
    try:
        today = datetime.now(KST).strftime("%Y%m%d")
        if basis == "quantity":
            fetched = _call_ka10059(client, code, today, amt_qty_tp="2")
            periods = _ka10059_period_sums(fetched.rows, [])
        else:
            fetched = _call_ka10059(client, code, today, amt_qty_tp="1")
            periods = _ka10059_period_sums([], fetched.rows)
        if any(periods[p].get("ratio") is not None or periods[p].get("amounts", {}).get("foreign") is not None or periods[p].get("foreign") is not None for p in periods):
            latest = _ka10059_rows_desc(fetched.rows)
            price = None
            pct = None
            if latest:
                price_raw = _to_number(latest[0].get("cur_prc"))
                price = int(abs(price_raw)) if price_raw is not None else None
                pct_raw = _to_number(latest[0].get("flu_rt"))
                pct = round(pct_raw / 100, 2) if pct_raw is not None else None  # ka10059 flu_rt은 0.01% 단위(×100)
            result = {"periods": periods, "price": price, "pct": pct}
    except Exception:  # pragma: no cover - 실제 API/환경 의존
        result = None
    _FLOW_PERIOD_CACHE[cache_key] = (now, result)
    return result


def _fetch_ka90013_rows(client: Any, code: str, today: str) -> list[dict[str, Any]]:
    """ka90013(종목일별프로그램매매추이) 일별 원본 행을 날짜 내림차순으로 반환. 실패 시 [].

    페이지당 ~20행이라 _KA90013_MAX_PAGES만큼만 받는다. 프로그램 기간 누적/일별 패널이 공유한다.
    """

    try:
        from .kr.flow.symbol_flow import _is_rate_limited_error, _retry_after_seconds, _throttle_ka10059
        from .kr.kiwoom.collectors import call_market_tr
    except ImportError:  # direct script execution
        from kr.flow.symbol_flow import _is_rate_limited_error, _retry_after_seconds, _throttle_ka10059
        from kr.kiwoom.collectors import call_market_tr

    def _page(cont: str, nkey: str) -> Any:
        for attempt in range(3):
            _throttle_ka10059(client)
            try:
                return call_market_tr(
                    client,
                    "ka90013",
                    {"amt_qty_tp": "2", "stk_cd": code, "date": today},
                    cont_yn=cont,
                    next_key=nkey,
                )
            except Exception as exc:  # pragma: no cover - 레이트리밋 의존
                if not _is_rate_limited_error(exc) or attempt == 2:
                    raise
                time.sleep(_retry_after_seconds(exc, 0.9 * (attempt + 1)))
        return None

    rows: list[dict[str, Any]] = []
    cont_yn, next_key = "N", ""
    for _ in range(_KA90013_MAX_PAGES):
        res = _page(cont_yn, next_key)
        if res is None:
            break
        rows.extend(row for row in (res.rows or []) if isinstance(row, dict))
        cont_yn = (res.cont_yn or "N").upper()
        next_key = res.next_key or ""
        if cont_yn != "Y" or not next_key:
            break
    return _ka10059_rows_desc(rows)  # 날짜 내림차순(최근 우선)


def _fetch_program_period_row(client: Any, code: str, *, force_refresh: bool = False) -> dict[str, Any] | None:
    """ka90013(종목일별프로그램매매추이)로 프로그램 기간별 순매수(수량/금액)+연속일을 만든다.

    페이지당 ~20행이라 _KA90013_MAX_PAGES만큼만 받아 채울 수 있는 기간만 채운다(나머지 None).
    """

    now = time.time()
    if not force_refresh:
        cached = _PROGRAM_PERIOD_CACHE.get(code)
        if cached and now - cached[0] < _PROGRAM_PERIOD_TTL_SECONDS:
            return cached[1]
    result: dict[str, Any] | None = None
    try:
        today = datetime.now(KST).strftime("%Y%m%d")
        rows = _fetch_ka90013_rows(client, code, today)
        if rows:
            qty_series = [float(_to_number(row.get("prm_netprps_qty")) or 0) for row in rows]
            streak = _signed_run_length(qty_series)
            periods: dict[str, Any] = {}
            for pkey, ndays in FLOW_PERIOD_DAYS.items():
                if len(rows) < ndays:
                    periods[pkey] = None  # 그 기간을 채울 데이터가 부족 → 표시 안 함(오해 방지)
                    continue
                chunk = rows[:ndays]
                qty = int(sum(float(_to_number(row.get("prm_netprps_qty")) or 0) for row in chunk))
                amt = round(sum(float(_to_number(row.get("prm_netprps_amt")) or 0) for row in chunk), 2)
                vol = sum(float(_to_number(row.get("trde_qty")) or 0) for row in chunk)
                periods[pkey] = {"qty": qty, "amt": amt, "ratio": round(100.0 * qty / vol, 2) if vol else None}
            result = {"periods": periods, "streak": streak}
    except Exception:  # pragma: no cover - 실제 API/환경 의존
        result = None
    _PROGRAM_PERIOD_CACHE[code] = (now, result)
    return result


_FLOW_DAILY_DEFAULT_DAYS = 10


def build_flow_daily_payload(code: Any, *, days: Any = _FLOW_DAILY_DEFAULT_DAYS, basis: str = "amount") -> dict[str, Any]:
    """수급 순위에서 종목 클릭 시 오른쪽 패널에 뿌릴 '최근 2주 일별 수급'.

    순위표와 동일 소스(ka10059 투자자 + ka90013 프로그램)로 5주체(외국인/기관/개인/연기금/프로그램)의
    일별 순매수를 날짜 내림차순으로 반환한다. amount는 백만원(÷100=억), quantity는 주.
    """

    basis = "quantity" if str(basis).lower() == "quantity" else "amount"
    clean = _clean_chart_symbol(code)
    if not re.fullmatch(r"[0-9A-Z]{6}", clean or ""):
        raise ValueError("6자리 종목코드가 필요합니다.")
    try:
        days_n = max(1, min(int(days), 30))
    except (TypeError, ValueError):
        days_n = _FLOW_DAILY_DEFAULT_DAYS

    try:
        from .kr.kiwoom.client import build_kiwoom_data_client
        from .kr.flow.symbol_flow import _call_ka10059
    except ImportError:  # direct script execution
        from kr.kiwoom.client import build_kiwoom_data_client
        from kr.flow.symbol_flow import _call_ka10059

    client = build_kiwoom_data_client()
    today = datetime.now(KST).strftime("%Y%m%d")
    amt_qty_tp = "2" if basis == "quantity" else "1"
    fetched = _call_ka10059(client, clean, today, amt_qty_tp=amt_qty_tp)
    inv_rows = _ka10059_rows_desc(fetched.rows)[:days_n]

    # 프로그램(ka90013)은 별도 TR — 날짜별 값 맵. amount=prm_netprps_amt(백만원), quantity=prm_netprps_qty(주).
    prog_col = "prm_netprps_qty" if basis == "quantity" else "prm_netprps_amt"
    prog_by_date: dict[str, float] = {}
    try:
        for prow in _fetch_ka90013_rows(client, clean, today):
            pdate = str(prow.get("dt") or prow.get("date") or "")
            pval = _to_number(prow.get(prog_col))
            if pdate and pval is not None:
                prog_by_date[pdate] = pval
    except Exception:  # pragma: no cover - 실제 API/환경 의존
        prog_by_date = {}

    rows_out: list[dict[str, Any]] = []
    for row in inv_rows:
        date = str(row.get("dt") or row.get("date") or "")
        entry: dict[str, Any] = {"date": date}
        for investor, col in _KA10059_INVESTOR_COLS.items():
            entry[investor] = _to_number(row.get(col))
        entry["program"] = prog_by_date.get(date)
        price_raw = _to_number(row.get("cur_prc"))
        entry["price"] = int(abs(price_raw)) if price_raw is not None else None
        pct_raw = _to_number(row.get("flu_rt"))
        entry["pct"] = round(pct_raw / 100, 2) if pct_raw is not None else None  # flu_rt은 0.01% 단위
        rows_out.append(entry)

    return {
        "ok": True,
        "code": clean,
        "basis": basis,
        "amount_unit": "million_krw",
        "days": days_n,
        "rows": rows_out,
        "source": "ka10059_daily+ka90013",
        "collected_at": datetime.now(KST).replace(microsecond=0).isoformat(),
    }


def _merge_program_into_periods(periods: dict[str, Any], program: dict[str, Any] | None) -> None:
    """ka10059 기간 metric에 프로그램(수량/금액/비율/연속일)을 주입한다."""

    streak = int((program or {}).get("streak") or 0)
    prog_periods = (program or {}).get("periods") or {}
    for pkey, metric in periods.items():
        if not isinstance(metric, dict):
            continue
        pp = prog_periods.get(pkey) if isinstance(prog_periods, dict) else None
        metric["program"] = pp.get("qty") if isinstance(pp, dict) else None
        metric.setdefault("amounts", {})["program"] = pp.get("amt") if isinstance(pp, dict) else None
        metric.setdefault("ratios", {})["program"] = pp.get("ratio") if isinstance(pp, dict) else None
        metric.setdefault("streaks", {})["program"] = streak if isinstance(pp, dict) else 0


def build_flow_periods_payload(codes: Any, *, limit: Any = _FLOW_PERIOD_DEFAULT_LIMIT, force_refresh: bool = False, with_program: bool = False, basis: str = "amount") -> dict[str, Any]:
    """수급 순위에 보이는 종목들의 진짜 기간별(1D/5D/20D/60D/120D) 수급을 종목별로 계산한다."""

    basis = "quantity" if str(basis).lower() == "quantity" else "amount"

    if isinstance(codes, str):
        raw = [part.strip() for part in codes.split(",")]
    else:
        raw = [str(part or "").strip() for part in (codes or [])]
    try:
        limit_n = max(1, min(int(limit or _FLOW_PERIOD_DEFAULT_LIMIT), 60))
    except (TypeError, ValueError):
        limit_n = _FLOW_PERIOD_DEFAULT_LIMIT
    targets: list[str] = []
    for value in raw:
        code = value[1:] if value[:1].upper() == "A" and value[1:].isdigit() else value
        code = str(code or "").strip().upper()
        # 6자리 숫자(일반주) + 영숫자 단축코드(ETF/ETN, 예: 0197X0) 모두 허용.
        if re.fullmatch(r"[0-9A-Z]{6}", code) and code not in targets:
            targets.append(code)
        if len(targets) >= limit_n:
            break
    rows_out: dict[str, dict[str, Any]] = {}
    if targets:
        try:
            from .kr.kiwoom.client import build_kiwoom_data_client
        except ImportError:  # direct script execution
            from kr.kiwoom.client import build_kiwoom_data_client
        client = build_kiwoom_data_client()
        worker_count = max(1, min(_FLOW_PERIOD_MAX_WORKERS, len(targets)))
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            fetched = executor.map(lambda target: _fetch_flow_period_row(client, target, force_refresh=force_refresh, basis=basis), targets)
            for code, entry in zip(targets, fetched):
                if entry and entry.get("periods"):
                    rows_out[code] = {"code": code, "periods": entry["periods"], "price": entry.get("price"), "pct": entry.get("pct")}
        if with_program and rows_out:
            prog_targets = list(rows_out.keys())
            prog_workers = max(1, min(_FLOW_PERIOD_MAX_WORKERS, len(prog_targets)))
            with ThreadPoolExecutor(max_workers=prog_workers) as executor:
                progs = executor.map(lambda target: _fetch_program_period_row(client, target, force_refresh=force_refresh), prog_targets)
                for code, program in zip(prog_targets, progs):
                    _merge_program_into_periods(rows_out[code]["periods"], program)
    note = (
        "외국인/기관/개인/연기금은 ka10059 기간 누적. 프로그램은 ka90013으로 데이터 채워지는 기간만(최근 1d/5d/20d/60d 위주, 120d는 부족 시 빈값)."
        if with_program
        else "프로그램은 ka10059 미제공으로 기간 누적 없음(외국인/기관/개인/연기금만). 프로그램 선택 시 ka90013으로 별도 조회."
    )
    return {
        "rows": rows_out,
        "requested": len(targets),
        "resolved": len(rows_out),
        "periods": list(FLOW_PERIOD_DAYS),
        "source": "ka10059_period",
        "program_loaded": bool(with_program),
        "note": note,
        "collected_at": datetime.now(KST).replace(microsecond=0).isoformat(),
    }


def build_theme_quote_payload(theme: Any, *, force_refresh: bool = False) -> dict[str, Any]:
    theme_name, rows = _theme_rows_for_request(theme)
    enriched = _enrich_theme_rows_with_quotes(rows, force_refresh=force_refresh)
    verified = sum(1 for row in enriched if row.get("quote_status") == "verified")
    missing = sum(1 for row in enriched if row.get("quote_status") != "verified")
    return {
        "theme": theme_name,
        "rows": sorted(enriched, key=lambda row: float(_to_number(row.get("amount")) or 0), reverse=True)[:48],
        "source": "naver_mobile_stock",
        "verified_count": verified,
        "missing_count": missing,
        "force_refresh": bool(force_refresh),
        "collected_at": datetime.now(KST).replace(microsecond=0).isoformat(),
    }


def build_market_turnover_payload() -> dict[str, Any]:
    reason = "시장별 총거래대금 원자료를 제공하는 로컬 수집기가 없습니다."
    collected_at = datetime.now(KST).replace(microsecond=0).isoformat()
    return {
        "available": False,
        "source": "not_available",
        "reason": reason,
        "unit": "won",
        "markets": {
            "kospi": {"available": False, "value": None, "reason": reason},
            "kosdaq": {"available": False, "value": None, "reason": reason},
        },
        "collected_at": collected_at,
    }


def _public_external_error(operation: str) -> dict[str, Any]:
    return {"error": f"{operation} 중 일시적인 오류가 발생했습니다.", "retryable": True}


def _unknown_theme_payload(exc: UnknownThemeError) -> dict[str, Any]:
    return {"error": "unknown theme", "message": str(exc), "theme": exc.theme, "available": exc.available}


def build_theme_quote_batch_payload(themes: Any, *, force_refresh: bool = False) -> dict[str, Any]:
    if isinstance(themes, str):
        raw_theme_names = [part.strip() for part in themes.split(",")]
    else:
        raw_theme_names = [str(part or "").strip() for part in (themes or [])]
    theme_names: list[str] = []
    for name in raw_theme_names:
        if name and name not in theme_names:
            theme_names.append(name)
    if not theme_names:
        raise ValueError("theme 목록이 필요합니다.")
    theme_names = theme_names[:16]

    theme_stocks = _theme_stock_rows_map()
    rows_by_theme: dict[str, list[dict[str, Any]]] = {}
    codes: list[str] = []
    seen_codes: set[str] = set()
    first_unknown: UnknownThemeError | None = None
    for theme_name in theme_names:
        try:
            theme_name, rows = _theme_rows_for_request(theme_name, theme_stocks=theme_stocks)
        except UnknownThemeError as exc:
            if first_unknown is None:
                first_unknown = exc
            continue
        rows_by_theme[theme_name] = rows
        for row in rows:
            code = str(row.get("code") or "").strip()
            if re.fullmatch(r"\d{6}", code) and code not in seen_codes:
                seen_codes.add(code)
                codes.append(code)
    if not rows_by_theme and first_unknown is not None:
        raise first_unknown
    if not rows_by_theme:
        raise ValueError("선택한 테마의 종목 데이터가 없습니다.")

    quotes: dict[str, dict[str, Any]] = {}
    if codes:
        worker_count = max(1, min(14, len(codes)))
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            for code, quote in zip(codes, executor.map(lambda item: _fetch_naver_stock_quote(item, force_refresh=force_refresh), codes)):
                if isinstance(quote, dict):
                    quotes[code] = quote

    def fetch_quote(code: str) -> dict[str, Any] | None:
        quote = quotes.get(str(code or "").strip())
        return dict(quote) if isinstance(quote, dict) else None

    collected_at = datetime.now(KST).replace(microsecond=0).isoformat()
    payloads: list[dict[str, Any]] = []
    for theme_name in theme_names:
        rows = rows_by_theme.get(theme_name)
        if not rows:
            payloads.append({"theme": theme_name, "rows": [], "verified_count": 0, "missing_count": 0})
            continue
        enriched = _enrich_theme_rows_with_quotes(rows, fetcher=fetch_quote, max_workers=1, force_refresh=force_refresh)
        verified = sum(1 for row in enriched if row.get("quote_status") == "verified")
        missing = sum(1 for row in enriched if row.get("quote_status") != "verified")
        payloads.append(
            {
                "theme": theme_name,
                "rows": sorted(enriched, key=lambda row: float(_to_number(row.get("amount")) or 0), reverse=True)[:48],
                "verified_count": verified,
                "missing_count": missing,
            }
        )
    return {
        "themes": payloads,
        "source": "naver_mobile_stock",
        "force_refresh": bool(force_refresh),
        "collected_at": collected_at,
    }


HTML = r"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>KR Stock Agent UI</title>
  <link rel="stylesheet" href="/assets/trading-journal.css" />
  <style>
    :root {
      --bg0: #0d1013;
      --bg1: #14181d;
      --bg2: #1a2027;
      --bg3: #212933;
      --bg: var(--bg0);
      --panel: var(--bg1);
      --panel2: var(--bg2);
      --text: #e8ecf1;
      --muted: #9aa6b3;
      --line: #2a323d;
      --accent: #4f8ef7;
      --good: #22c55e;
      --mid: #f59e0b;
      --bad: #ef4444;
      --none: #94a3b8;
      --page-gutter: clamp(12px, 1.6vw, 28px);
      --workspace-max-width: 1760px;
      --dashboard-side-width: clamp(340px, 28vw, 540px);
      /* 유동 타입 스케일: 큰 화면에선 기존 px 유지, 창을 줄이면 비율에 맞춰 축소 */
      --fs-2xs: clamp(10px, 0.35vw + 6.5px, 11px);
      --fs-xs: clamp(10.5px, 0.4vw + 7px, 12px);
      --fs-sm: clamp(11.5px, 0.45vw + 7.5px, 13px);
      --fs-md: clamp(12px, 0.5vw + 8px, 14px);
      --fs-base: clamp(13px, 0.5vw + 9px, 15px);
      --fs-lg: clamp(14px, 0.7vw + 8.5px, 17px);
      --fs-xl: clamp(15px, 0.8vw + 9px, 18px);
      --fs-2xl: clamp(20px, 1.5vw + 9px, 28px);
      /* 유동 박스 치수 */
      --theme-cell-height: clamp(132px, 12vw, 168px);
      --market-canvas-height: clamp(220px, 26vh, 320px);
    }
    body[data-theme="navy"] {
      --bg0: #0b1020; --bg1: #111827; --bg2: #162033; --bg3: #1c2940;
      --text: #eef1f6; --muted: #aab6c8; --line: #263246; --accent: #60a5fa;
    }
    body[data-theme="navy"] {
      background:
        radial-gradient(1100px 560px at 50% -14%, rgba(70,104,184,.16), transparent 60%),
        linear-gradient(180deg, #0c1424 0%, #080e19 50%, #060a12 100%);
    }
    *, *::before, *::after { box-sizing: border-box; }
    :where(button, input, select, textarea) { min-width: 0; max-width: 100%; }
    :where(button) { overflow: hidden; text-overflow: ellipsis; }
    body {
      margin: 0;
      background: linear-gradient(180deg, #101418 0%, #0d1013 40%, #0b0e11 100%);
      color: var(--text);
      font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      font-size: var(--fs-base);
      line-height: 1.55;
      overflow-x: hidden;
    }
    header { padding: 24px var(--page-gutter) 10px; width: 100%; max-width: var(--workspace-max-width); margin: 0 auto; }
    h1 { margin: 0 0 8px; font-size: var(--fs-2xl); }
    .sub { color: var(--muted); margin: 0; line-height: 1.5; }
    main { width: 100%; max-width: var(--workspace-max-width); margin: 0 auto; padding: 14px var(--page-gutter) 36px; }
    .panel {
      background: var(--bg1);
      border: 1px solid var(--line);
      border-radius: 18px;
      padding: 18px;
      box-shadow: 0 6px 20px rgba(0,0,0,.28);
      margin-bottom: 16px;
    }
    .resizable-box {
      position: relative;
      min-width: 0;
      max-width: 100%;
      min-height: 86px;
      overflow: visible;
    }
    .resizable-box.box-size-fixed:not(.chart-panel):not(.market-index-panel):not(.report-disclosure) {
      overflow: auto;
      scrollbar-width: thin;
    }
    .market-index-panel.box-size-fixed { height: auto !important; }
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
    .dashboard-main > .resizable-box,
    .dashboard-side > .resizable-box { width: 100%; }
    :where(.panel, .card, .stock-header, .summary-stack, .summary-cards, .supply-section, .brief-summary, .scenario-row, .empty-note) {
      min-width: 0;
      max-width: 100%;
    }
    :where(.stock-name, .stock-code, .stock-meta, .card .k, .card .v, .scenario-row .k, .scenario-row .v, .agent-summary, .brief-summary p, .empty-note) {
      overflow-wrap: anywhere;
      word-break: keep-all;
    }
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
    .dashboard-side .decision-grid { grid-template-columns: 1fr; }
    .grid { display: grid; grid-template-columns: 1.2fr .8fr; gap: 16px; }
    .cards { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
    .card { background: var(--panel2); border: 1px solid var(--line); border-radius: 12px; padding: 8px 12px; min-height: 44px; }
    .card .k { color: var(--muted); font-size: 11px; margin-bottom: 4px; }
    .card .v { font-size: 16px; font-weight: 800; word-break: keep-all; }
    .stock-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 8px 12px;
      margin-bottom: 8px;
      background: rgba(15, 23, 42, .78);
      border: 1px solid var(--line);
      border-radius: 11px;
    }
    .stock-name { font-size: 17px; font-weight: 900; letter-spacing: -.02em; }
    .stock-code { color: var(--muted); font-size: 11px; margin-top: 1px; }
    .stock-price-wrap { text-align: right; }
    .stock-price { font-size: 18px; font-weight: 900; }
    .stock-change { font-size: 12px; font-weight: 800; margin-top: 2px; }
    .stock-change.good { color: #86efac; }
    .stock-change.bad { color: #fca5a5; }
    .stock-change.neutral, .stock-change.missing { color: var(--muted); }
    .chart-panel { padding: 0; overflow: hidden; background: #000; display:flex; flex-direction:column; }
    .chart-top {
      display:flex; align-items:center; justify-content:space-between; gap:8px 10px; flex-wrap:wrap; overflow:visible;
      padding: 14px 16px;
      border-bottom: 1px solid var(--line);
      background: var(--bg1);
    }
    .chart-title { display:flex; align-items:baseline; gap:8px; min-width:0; flex:0 1 160px; overflow:hidden; }
    .chart-title h2 { margin:0; font-size:var(--fs-xl); white-space:nowrap; flex:0 0 auto; }
    .chart-sub { color:var(--muted); font-size:var(--fs-xs); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; min-width:0; max-width:86px; }
    .chart-period-picker {
      display:flex; align-items:center; gap:5px; min-height:var(--chart-toolbar-height, 32px); margin:0; min-width:0; flex:0 1 auto;
      color:#cbd5e1; font-size:var(--fs-xs); font-weight:900;
    }
    .chart-period-row, .chart-check-row {
      display:flex; align-items:center; justify-content:flex-start; gap:5px; flex-wrap:nowrap; flex:0 1 auto; min-width:0;
      min-height:var(--chart-toolbar-height, 32px);
    }
    .chart-period-picker select {
      width:clamp(52px, 8cqw, 96px); min-width:52px; max-width:96px; height:var(--chart-toolbar-height, 32px); box-sizing:border-box;
      padding:0 20px 0 8px; border-radius:999px; font-size:var(--fs-xs); font-weight:900;
      background:#0f172a; color:#cbd5e1; border:1px solid rgba(96,165,250,.45);
    }
    .chart-actions {
      display:flex; flex-direction:row; flex-wrap:wrap; gap:5px; align-items:center; justify-content:flex-end;
      flex:1 1 auto; min-width:0; overflow:visible; container-type:inline-size; --chart-toolbar-height:32px;
    }
    .chart-controls {
      display:flex; gap:5px; align-items:center; justify-content:flex-start; flex-wrap:wrap; flex:0 1 auto; min-width:0;
      min-height:var(--chart-toolbar-height, 32px);
    }
    .chart-check {
      display:inline-flex; align-items:center; gap:4px; color:#cbd5e1; font-size:var(--fs-xs); font-weight:800; flex:0 1 auto; min-width:0;
      height:var(--chart-toolbar-height, 32px); box-sizing:border-box;
      border:1px solid rgba(148,163,184,.22); background:rgba(15,23,42,.72); border-radius:999px; padding:0 7px;
      white-space:nowrap; margin:0;
    }
    .chart-check input { width:auto; padding:0; accent-color:#60a5fa; }
    .chart-controls select {
      width:clamp(52px, 8cqw, 96px); min-width:52px; max-width:96px; padding:6px 20px 6px 8px; border-radius:999px; font-size:var(--fs-xs); font-weight:800;
      background:#0f172a; color:#cbd5e1;
    }
    .chart-ma-menu { position:relative; display:flex; align-items:center; height:var(--chart-toolbar-height, 32px); flex:0 1 auto; min-width:0; }
    .chart-ma-button {
      width:clamp(70px, 8cqw, 88px); min-width:70px; max-width:88px; height:var(--chart-toolbar-height, 32px); box-sizing:border-box;
      padding:0 8px; border:1px solid rgba(96,165,250,.45); border-radius:999px;
      background:#0f172a; color:#cbd5e1; font-size:var(--fs-xs); font-weight:900;
      display:inline-flex; align-items:center; justify-content:space-between; gap:6px;
    }
    .chart-ma-button span, .chart-select-button span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; min-width:0; }
    .chart-ma-button::after { content:"▾"; color:#93c5fd; font-size:10px; }
    .chart-ma-options {
      position:fixed; left:0; top:0; z-index:30;
      width:178px; max-height:min(420px, calc(100vh - 120px)); overflow:auto; padding:6px 0;
      border:1px solid rgba(96,165,250,.55); background:#0f172a; box-shadow:0 20px 48px rgba(0,0,0,.38);
    }
    .chart-ma-options.hidden { display:none; }
    .chart-ma-row {
      display:flex; align-items:center; justify-content:space-between; gap:8px; padding:0 8px;
    }
    .chart-ma-row:hover { background:#2563eb; }
    .chart-ma-options .chart-check {
      display:flex; flex:1 1 auto; min-width:0; width:auto; border:0; border-radius:0; background:transparent; padding:8px 4px;
    }
    .chart-ma-options .chart-check:hover { background:transparent; color:#fff; }
    .ma-color-input {
      flex:0 0 auto; width:28px; height:24px; padding:0; border:1px solid rgba(148,163,184,.38);
      border-radius:7px; background:#020617; cursor:pointer;
    }
    .ma-color-input::-webkit-color-swatch-wrapper { padding:2px; }
    .ma-color-input::-webkit-color-swatch { border:0; border-radius:5px; }
    .ma-color-input::-moz-color-swatch { border:0; border-radius:5px; }
    .chart-select-menu { position:relative; display:flex; align-items:center; height:var(--chart-toolbar-height, 32px); flex:0 1 auto; min-width:0; }
    .chart-select-button {
      width:clamp(84px, 9cqw, 96px); min-width:84px; max-width:96px; height:var(--chart-toolbar-height, 32px); box-sizing:border-box;
      padding:0 8px; border:1px solid rgba(96,165,250,.45); border-radius:999px;
      background:#0f172a; color:#cbd5e1; font-size:var(--fs-xs); font-weight:900;
      display:inline-flex; align-items:center; justify-content:space-between; gap:6px;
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
      color:#cbd5e1; font-size:var(--fs-xs); font-weight:800; text-align:left; cursor:pointer;
    }
    .chart-select-option:hover, .chart-select-option.is-selected { background:rgba(96,165,250,.18); color:#eff6ff; }
    .chart-reset {
      width:auto; height:var(--chart-toolbar-height, 32px); box-sizing:border-box;
      padding:0 9px; border:1px solid rgba(148,163,184,.28); border-radius:999px;
      background:#111827; color:#e5e7eb; font-size:var(--fs-xs); font-weight:800;
    }
    .chart-wrap { position:relative; height:clamp(520px, 48vh, 760px); min-height:320px; flex:1 1 auto; background:#000; }
    #priceChart { display:block; width:100%; height:100%; cursor:crosshair; touch-action:none; }
    #priceChart.dragging { cursor:grabbing; }
    #priceChart.lwc-hidden { display:none; }
    /* TradingView Lightweight Charts 컨테이너(메인 priceChart 전용). 기본 숨김, JS가 활성 시 표시. */
    #priceChartLwc { display:none; position:absolute; inset:0; width:100%; height:100%; }
    .price-chart-lwc-legend {
      position:absolute; left:16px; top:12px; z-index:7; display:none; flex-wrap:wrap; gap:8px; align-items:center;
      color:#cbd5e1; font-size:var(--fs-xs); pointer-events:none;
    }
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
      color:#cbd5e1; font-size:var(--fs-xs); pointer-events:none;
    }
    .legend-pill { border:1px solid rgba(148,163,184,.22); background:rgba(15,23,42,.72); border-radius:999px; padding:4px 8px; }
    .legend-ma5 { color:#facc15; }
    .legend-ma20 { color:#60a5fa; }
    .legend-ma60 { color:#c084fc; }
    .chart-tooltip {
      position:absolute; left:14px; right:auto; top:48px; min-width:220px; max-width:280px;
      background:rgba(2,6,23,.92); border:1px solid rgba(148,163,184,.28); border-radius:12px;
      padding:10px; color:#e5e7eb; font-size:var(--fs-xs); line-height:1.45; pointer-events:none;
      box-shadow:0 18px 40px rgba(0,0,0,.28);
    }
    .chart-empty { position:absolute; inset:0; display:flex; align-items:center; justify-content:center; color:var(--muted); pointer-events:none; }
    .market-index-panel { padding:0; overflow:hidden; background:#000; min-height:438px; }
    .market-index-top {
      display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px 10px; overflow:visible;
      padding:12px 16px; border-bottom:1px solid var(--line); background:#05070d;
    }
    .market-index-title { display:flex; align-items:baseline; gap:8px; min-width:0; flex:0 1 170px; overflow:hidden; }
    .market-index-title h2 { margin:0; font-size:var(--fs-xl); white-space:nowrap; flex:0 0 auto; }
    .market-index-status { color:var(--muted); font-size:var(--fs-xs); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .market-index-add { display:flex; align-items:center; gap:6px; flex:0 0 auto; }
    .market-index-add input { height:32px; padding:0 10px; border:1px solid var(--line); border-radius:8px; background:rgba(2,6,23,.5); color:var(--text); font-size:var(--fs-sm); width:220px; max-width:44vw; }
    .market-index-add input:focus { border-color:var(--accent); outline:none; }
    .market-index-add-btn { height:32px; }
    .market-index-card-custom { position:relative; padding-top:16px; }
    .market-index-remove { position:absolute; top:6px; right:8px; z-index:3; width:20px; height:20px; line-height:18px; text-align:center; border:1px solid rgba(248,250,252,.22); border-radius:999px; background:rgba(2,6,23,.55); color:#e3e9f2; font-size:var(--fs-sm); font-weight:900; cursor:pointer; padding:0; }
    .market-index-remove:hover { border-color:rgba(248,113,113,.7); color:#fca5a5; }
    .market-index-controls { display:flex; align-items:center; justify-content:flex-end; flex-wrap:wrap; gap:6px; flex:1 1 auto; min-width:0; overflow:visible; container-type:inline-size; }
    .market-index-controls .chart-check { height:32px; box-sizing:border-box; padding:0 7px; font-size:var(--fs-xs); }
    .market-index-controls .chart-ma-menu, .market-index-controls .chart-select-menu { height:32px; }
    .market-index-controls .chart-ma-button, .market-index-controls .chart-select-button, .market-index-controls .chart-reset { height:32px; }
    .market-index-picker { display:flex; align-items:center; gap:5px; height:32px; margin:0; color:#dbeafe; font-size:var(--fs-xs); font-weight:900; white-space:nowrap; min-width:0; flex:0 1 auto; }
    .market-index-picker select {
      width:clamp(52px, 8cqw, 96px); min-width:52px; max-width:96px; height:32px; padding:5px 20px 5px 8px;
      border:1px solid #315a91; border-radius:8px; background:#07142a; color:#eaf2ff;
      font-size:var(--fs-xs); font-weight:800;
    }
    .market-index-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(min(100%, 320px), 1fr)); gap:1px; background:rgba(148,163,184,.22); }
    .market-index-card {
      background:#000; min-height:372px; padding:12px; position:relative; cursor:pointer;
      outline:1px solid transparent; outline-offset:-2px; transition:outline-color .15s ease, box-shadow .15s ease;
    }
    .market-index-card.is-active {
      outline-color:rgba(96,165,250,.95);
      box-shadow:inset 0 0 0 1px rgba(96,165,250,.45), 0 0 0 1px rgba(96,165,250,.28);
    }
    .market-index-card.is-active::after {
      content:"설정 중"; position:absolute; right:10px; bottom:10px; z-index:4;
      padding:3px 7px; border-radius:999px; border:1px solid rgba(96,165,250,.55);
      background:rgba(15,23,42,.86); color:#bfdbfe; font-size:var(--fs-2xs); font-weight:900; pointer-events:none;
    }
    .market-index-card:focus-visible { outline-color:#bfdbfe; }
    .market-index-head { display:flex; align-items:flex-start; justify-content:space-between; gap:8px; min-height:42px; }
    .market-index-name { font-size:15px; font-weight:900; color:#f8fafc; }
    .market-index-value { text-align:right; font-weight:900; color:#f8fafc; font-variant-numeric:tabular-nums; }
    .market-index-change { text-align:right; font-size:var(--fs-xs); color:var(--muted); font-variant-numeric:tabular-nums; }
    .market-index-change.good { color:#f87171; }
    .market-index-change.bad { color:#60a5fa; }
    .market-index-change.neutral { color:#cbd5e1; }
    .market-index-canvas-wrap { position:relative; height:var(--market-canvas-height); margin-top:8px; }
    .market-index-canvas-wrap canvas { width:100%; height:100%; display:block; cursor:crosshair; touch-action:none; }
    .market-index-canvas-wrap canvas.dragging { cursor:grabbing; }
    .market-index-empty { position:absolute; inset:0; display:grid; place-items:center; color:var(--muted); font-size:var(--fs-xs); pointer-events:none; }
    .market-index-tooltip { left:10px; top:10px; min-width:180px; max-width:230px; }
    .supply-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 7px; margin-top: 7px; }
    /* 글씨뿐 아니라 박스(패딩/간격/모서리)도 카드 폭(cqi)·창 비율에 맞춰 줄어든다. cqi = 카드 너비의 1%. */
    .supply-grid { gap: clamp(5px, 0.6vw, 8px); margin-top: clamp(5px, 0.6vw, 8px); }
    /* resizable-card의 min-height:76px가 내용(~40px)보다 커서 박스가 비어 보였음 → 내용 높이에 맞게 낮춘다. */
    .supply-card { background: #0f172a; border: 1px solid var(--line); border-radius: clamp(8px, 5cqi, 12px); padding: clamp(4px, 3.4cqi, 9px) clamp(5px, 4.2cqi, 10px); container-type: inline-size; min-height: 0; }
    .supply-card.good { border-color: rgba(34,197,94,.45); background: rgba(34,197,94,.08); }
    .supply-card.bad { border-color: rgba(239,68,68,.50); background: rgba(239,68,68,.09); }
    .supply-card.neutral { border-color: rgba(245,158,11,.38); background: rgba(245,158,11,.08); }
    .supply-card.missing { border-color: rgba(148,163,184,.30); background: rgba(148,163,184,.07); }
    .supply-head { display:flex; align-items:center; justify-content:space-between; gap:clamp(3px, 2cqi, 6px); margin-bottom:clamp(2px, 1.8cqi, 5px); }
    .supply-label { color:#cbd5e1; font-weight:800; white-space:nowrap; font-size:clamp(10px, 5.5cqi, 13px); min-width:0; overflow:hidden; text-overflow:ellipsis; }
    .supply-verdict { border-radius:999px; padding:clamp(1px, 0.9cqi, 3px) clamp(4px, 3cqi, 8px); font-size:clamp(8px, 4.2cqi, 12px); font-weight:800; background:rgba(255,255,255,.08); white-space:nowrap; flex:0 0 auto; }
    .supply-display { font-size:clamp(10px, 8cqi, 16px); font-weight:900; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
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
    .supply-history-controls input, .supply-history-controls button { padding:8px 10px; font-size:var(--fs-xs); border-radius:10px; }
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
    .supply-history-value.good { color:#fb7185; }
    .supply-history-value.bad { color:#60a5fa; }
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
    .agent-section-meta { color:var(--muted); font-size:var(--fs-xs); margin-top:4px; }
    .agent-section-summary { margin:10px 0 0; padding-left:18px; color:#dbeafe; font-size:var(--fs-sm); line-height:1.45; }
    .agent-summary { color:#dbeafe; line-height:1.55; margin:0 0 8px; }
    .related-stock-metrics { display:grid; grid-template-columns:repeat(3, minmax(0, 1fr)); gap:8px; margin:11px 0 9px; }
    .related-stock-metrics div {
      min-width:0; border:1px solid rgba(148,163,184,.16); border-radius:10px; padding:8px; background:rgba(2,6,23,.22);
    }
    .related-stock-metrics span { display:block; color:#94a3b8; font-size:var(--fs-2xs); font-weight:900; }
    .related-stock-metrics strong { display:block; margin-top:4px; color:#f8fafc; font-size:var(--fs-sm); line-height:1.25; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
    .related-stock-metrics strong.good, .related-supply-pill.good { color:#fb7185; }
    .related-stock-metrics strong.bad, .related-supply-pill.bad { color:#60a5fa; }
    .related-stock-metrics strong.neutral, .related-supply-pill.neutral { color:#fde68a; }
    .related-stock-metrics strong.missing, .related-supply-pill.missing { color:#94a3b8; }
    .related-stock-supply { display:flex; flex-wrap:wrap; gap:6px; margin:0 0 9px; }
    .related-supply-pill {
      display:inline-flex; align-items:center; min-width:0; max-width:100%; border:1px solid rgba(148,163,184,.18);
      border-radius:999px; padding:4px 8px; background:rgba(15,23,42,.54); color:#cbd5e1; font-size:var(--fs-2xs); font-weight:900;
    }
    .related-supply-pill span { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
    .mini-title { color:#cbd5e1; font-size:var(--fs-xs); font-weight:900; margin-top:8px; }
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
    .scenario-row .k { color:var(--muted); font-size:var(--fs-xs); margin-bottom:4px; font-weight:800; }
    .scenario-row .v { color:#e5e7eb; line-height:1.45; }
    .empty-note { color:var(--muted); border:1px dashed rgba(148,163,184,.28); border-radius:12px; padding:12px; background:rgba(15,23,42,.38); }
    .summary-stack { display:flex; flex-direction:column; gap:9px; }
    .summary-cards { display:grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap:8px; }
    .supply-section { min-width:0; }
    .brief-summary {
      margin-top: 0;
      padding: 10px 11px;
      border: 1px solid rgba(96,165,250,.25);
      border-radius: 12px;
      background: rgba(15,23,42,.72);
    }
    .brief-summary .section-title { margin-bottom: 6px; }
    .brief-summary :where(p, dl, dd, ul) { color: rgb(219 234 254); line-height: 1.48; margin: 0; }
    .brief-summary dl { display: grid; gap: 6px; }
    .brief-summary-row { display: grid; grid-template-columns: 58px minmax(0, 1fr); gap: 10px; align-items: start; }
    .brief-summary dt { color: rgb(147 197 253); font-weight: 800; white-space: nowrap; }
    .brief-summary ul { padding-left: 18px; }
    .section-title { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px 10px; margin: 0 0 12px; }
    .section-title h2 { flex: 0 0 auto; margin: 0; font-size: 19px; white-space: nowrap; }
    .section-title .hint { flex: 1 1 180px; min-width: 0; text-align: right; }
    .hint { color: var(--muted); font-size: 13px; }
    .table-wrap { overflow-x: auto; border: 1px solid var(--line); border-radius: 14px; }
    table { width: 100%; border-collapse: collapse; min-width: 980px; }
    .strategy-rules-table { min-width: 1110px; table-layout: fixed; }
    .strategy-rules-table th, .strategy-rules-table td { word-break: keep-all; overflow-wrap: break-word; }
    .strategy-rules-table .rule-sub { display:block; margin-top:2px; font-size:var(--fs-2xs); color:var(--muted); font-weight:400; }
    .strategy-rules-table .rule-tag { display:inline-block; margin-left:6px; padding:1px 6px; border-radius:999px; border:1px solid var(--line); background:var(--bg2); color:var(--muted); font-size:var(--fs-2xs); font-weight:600; vertical-align:1px; white-space:nowrap; }
    .strategy-rules-table th:nth-child(1), .strategy-rules-table td:nth-child(1) { width: 152px; }
    .strategy-rules-table th:nth-child(2), .strategy-rules-table td:nth-child(2) { width: 82px; }
    .strategy-rules-table th:nth-child(3), .strategy-rules-table td:nth-child(3) { width: 74px; }
    .strategy-rules-table th:nth-child(6), .strategy-rules-table td:nth-child(6),
    .strategy-rules-table th:nth-child(7), .strategy-rules-table td:nth-child(7) { width: 190px; }
    th, td { padding: 11px 12px; border-bottom: 1px solid var(--line); vertical-align: top; text-align: left; }
    th { background: #0f172a; color: #cbd5e1; font-size: 13px; position: sticky; top: 0; }
    td { color: #e2e8f0; font-size: 14px; line-height: 1.42; }
    tr:last-child td { border-bottom: none; }
    .badge { display: inline-flex; align-items: center; justify-content: center; border-radius: 999px; padding: 4px 9px; font-size: 12px; font-weight: 800; white-space: nowrap; }
    .좋음, .충족 { background: rgba(34,197,94,.15); color: #86efac; border: 1px solid rgba(34,197,94,.35); }
    .일부좋음, .부분충족, .중립, .관찰 { background: rgba(245,158,11,.14); color: #fcd34d; border: 1px solid rgba(245,158,11,.35); }
    .주의, .나쁨, .미충족 { background: rgba(239,68,68,.15); color: #fca5a5; border: 1px solid rgba(239,68,68,.35); }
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
    .huke-header {
      display:flex; align-items:center; gap:16px; flex-wrap:wrap; padding:10px var(--page-gutter) 6px;
    }
    .huke-brand {
      display:flex; align-items:center; gap:12px; flex:0 0 auto; min-width:0;
      border:0; background:transparent; color:inherit; padding:0; margin:0; text-align:left;
      cursor:pointer; box-shadow:none;
    }
    .huke-brand:hover .huke-logo { border-color:rgba(147,197,253,.92); background:rgba(59,130,246,.18); }
    .huke-brand:focus-visible { outline:2px solid rgba(147,197,253,.86); outline-offset:4px; border-radius:16px; }
    .huke-logo {
      width:52px; height:52px; border-radius:14px; border:1px solid rgba(96,165,250,.55);
      display:grid; place-items:center; background:rgba(59,130,246,.10); color:#bfdbfe;
      font-size:var(--fs-xl); font-weight:1000; box-shadow:0 0 22px rgba(96,165,250,.12);
    }
    .huke-brand h1 { margin:0; font-size:28px; letter-spacing:-.03em; }
    .huke-nav {
      display:flex; align-items:center; gap:7px; flex:1 1 620px; justify-content:flex-start; min-width:min(100%, 420px);
      overflow:visible; flex-wrap:wrap; scrollbar-width:none;
    }
    .huke-nav::-webkit-scrollbar { display:none; }
    .huke-tab {
      width:auto; min-width:max-content; height:38px; padding:0 15px; border-radius:999px;
      border:1px solid rgba(148,163,184,.28); background:rgba(17,24,39,.86);
      color:#e5e7eb; font-size:var(--fs-sm); font-weight:900; box-shadow:none;
      cursor:grab; user-select:none; touch-action:none;
    }
    .huke-tab:active { cursor:grabbing; }
    .huke-tab.is-active {
      border-color:rgba(147,197,253,.9); background:rgba(30,64,175,.32);
      box-shadow:inset 0 0 0 1px rgba(147,197,253,.18);
    }
    .huke-nav.is-tab-reordering .huke-tab { cursor:grabbing; }
    .huke-tab.is-terminal-tab-dragging {
      opacity:.46; outline:1px dashed rgba(147,197,253,.88); outline-offset:3px;
    }
    .huke-terminal { margin-bottom:22px; }
    .huke-terminal.hidden { display:none; }
    :where(.huke-terminal, .huke-panel, .huke-subpanel, .huke-metrics, .huke-metric, .huke-card-grid, .huke-feature-card, .huke-discovery, .huke-chart-card, .huke-list, .candidate-card, .chart-workspace, .chart-result-panel, .chart-preview-panel, .chart-result-card, .chart-diagnosis-card, .condition-builder, .condition-group, .preferred-controls, .preferred-filter-group, .preferred-detail, .theme-sector, .treemap-cell, .theme-subtheme-group, .theme-subtheme-stocks, .theme-stock-cell, .industry-flow-panel, .industry-flow-controls, .industry-flow-wrap) {
      min-width: 0;
      max-width: 100%;
    }
    :where(.huke-section-head > div, .huke-subbar > div, .market-index-head > div, .candidate-card > span:first-child, .chart-result-card > span:first-child, .chart-result-head > div, .chart-preview-head > div, .preferred-detail > div, .condition-row > div) {
      min-width: 0;
      max-width: 100%;
    }
    :where(.huke-section-head h2, .huke-section-head p, .huke-subbar h3, .huke-chip, .huke-code, .theme-detail-meta, .huke-stock-name, .flow-badge, .preferred-detail h3, .preferred-detail p, .candidate-card strong, .candidate-card small, .candidate-tags span, .condition-row strong, .condition-row small, .chart-result-head h3, .chart-preview-head h3, .chart-result-card strong, .chart-result-card small, .chart-diagnosis-card strong, .chart-diagnosis-card span, .huke-feature-card h3, .huke-feature-card p, .discovery-mini-card strong, .discovery-mini-card span) {
      max-width: 100%;
      overflow-wrap: anywhere;
      word-break: keep-all;
    }
    :where(.huke-tab, .huke-filter, .preferred-filter, .preferred-action, .discovery-filter, .discovery-action, .chart-filter, .chart-range-tab, .chart-action, .condition-btn, .chart-select-option, .preferred-status-pill, .condition-status, .score-pill) {
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .terminal-home { display:none; }
    .terminal-home.is-active { display:block; }
    .huke-view { display:none; }
    .huke-view.is-active { display:block; }
    .huke-panel {
      background:var(--bg1);
      border:1px solid rgba(148,163,184,.26); border-radius:24px; padding:18px;
      box-shadow:0 26px 70px rgba(0,0,0,.34); margin-bottom:18px;
    }
    .huke-section-head { display:flex; justify-content:space-between; gap:14px; align-items:flex-start; margin-bottom:18px; }
    .huke-section-head h2 { margin:0 0 6px; font-size:25px; letter-spacing:-.03em; }
    .huke-section-head p { margin:0; color:#9ca3af; font-size:var(--fs-sm); line-height:1.45; }
    .huke-chip {
      display:inline-flex; align-items:center; justify-content:center; min-height:26px; padding:4px 11px; border-radius:999px;
      background:rgba(16,185,129,.14); color:#34d399; font-size:var(--fs-xs); font-weight:900; white-space:nowrap;
    }
    .huke-subpanel { border:1px solid rgba(148,163,184,.18); border-radius:18px; overflow:hidden; background:rgba(2,6,23,.28); }
    .huke-subbar { display:flex; justify-content:space-between; align-items:center; gap:12px; padding:14px 16px; border-bottom:1px solid rgba(148,163,184,.15); }
    .huke-subbar h3 { margin:0; font-size:16px; }
    .huke-tools { display:flex; gap:8px; flex-wrap:wrap; align-items:center; }
    .huke-tools span, .huke-filter {
      display:inline-flex; align-items:center; justify-content:center; width:auto; height:30px; padding:0 12px; border-radius:999px;
      border:1px solid rgba(148,163,184,.24); background:rgba(15,23,42,.64); color:#cbd5e1; font-size:var(--fs-xs); font-weight:900;
    }
    .huke-filter.is-active { border-color:#60a5fa; background:rgba(37,99,235,.35); color:#eff6ff; }
    .theme-picker { display:flex; gap:8px; }
    .theme-control-panel {
      display:grid; grid-template-columns:repeat(4, minmax(0, 1fr)); gap:14px;
      padding:14px 16px; border-bottom:1px solid rgba(148,163,184,.15); background:rgba(2,6,23,.18);
    }
    .theme-control-group { min-width:0; border-radius:10px; transition:opacity .14s ease; }
    .theme-control-group[draggable="true"] .theme-control-label { cursor:grab; user-select:none; }
    .theme-control-group.is-control-dragging { opacity:.4; }
    .theme-control-group.is-control-dragover { outline:1px dashed rgba(96,165,250,.7); outline-offset:3px; }
    .theme-control-handle { display:inline-block; margin-right:6px; color:#64748b; font-weight:400; letter-spacing:-1px; }
    .theme-control-group[draggable="true"]:hover .theme-control-handle { color:#93c5fd; }
    .theme-control-buttons .huke-filter[draggable="true"] { cursor:grab; }
    .theme-control-buttons .huke-filter.is-control-dragging { opacity:.4; }
    .theme-control-label { margin:0 0 8px; color:#e5e7eb; font-size:var(--fs-xs); font-weight:1000; }
    .theme-control-buttons { display:flex; gap:7px; flex-wrap:wrap; align-items:center; min-width:0; }
    .theme-control-buttons .huke-filter { height:32px; padding:0 13px; }
    .huke-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(142px, 1fr)); gap:8px; padding:14px; }
    .theme-sector {
      grid-column:span var(--theme-card-span, 1); min-height:var(--theme-card-height, 108px);
      border-radius:10px; padding:12px; border:1px solid rgba(255,255,255,.08);
      background:linear-gradient(135deg, rgba(30,64,175,.72), rgba(15,23,42,.92)); overflow:hidden;
      color:#f8fafc; text-align:left; cursor:grab; box-shadow:none; user-select:none; touch-action:none;
    }
    .theme-sector:active { cursor:grabbing; }
    .theme-sector.is-theme-dragging { opacity:.38; outline:1px dashed rgba(147,197,253,.85); outline-offset:-3px; }
    .theme-sector.is-theme-pointer-dragging { cursor:grabbing; }
    .theme-sector.hot { background:linear-gradient(135deg, rgba(158,44,74,.55), rgba(92,30,42,.68)); }
    .theme-sector.cold { background:linear-gradient(135deg, rgba(46,84,160,.55), rgba(18,52,86,.68)); }
    .theme-sector.neutral { background:linear-gradient(135deg, rgba(33,43,60,.66), rgba(15,23,42,.88)); }
    .theme-sector.is-active {
      border-color:rgba(147,197,253,.95); box-shadow:inset 0 0 0 2px rgba(96,165,250,.42), 0 0 0 1px rgba(96,165,250,.24);
    }
    .theme-sector.is-quote-pending { opacity:.6; border-style:dashed; }
    .theme-sector.is-quote-pending .meta { color:#9aa6b8; }
    .theme-sector.is-quote-pending .theme-bar span { background:#60a5fa; animation:themeQuotePulse 1.1s ease-in-out infinite; }
    .theme-list-row.is-quote-pending td { color:#9aa6b8; font-style:italic; }
    @keyframes themeQuotePulse { 0%,100% { opacity:.45; } 50% { opacity:1; } }
    .theme-sector strong { display:flex; justify-content:space-between; gap:8px; font-size:var(--fs-sm); min-width:0; }
    .theme-sector strong span:first-child { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
    .theme-sector strong span:last-child { flex:0 0 auto; }
    .theme-sector .meta { margin-top:8px; color:#e5e7eb; font-size:var(--fs-xs); line-height:1.45; overflow:hidden; text-overflow:ellipsis; }
    .theme-bar { margin-top:8px; height:6px; border-radius:999px; background:#60a5fa; overflow:hidden; }
    .theme-bar span { display:block; height:100%; background:#fb7185; }
    .theme-list { padding:14px; border-top:1px solid rgba(148,163,184,.15); }
    .theme-list-table { width:100%; border-collapse:collapse; table-layout:fixed; min-width:720px; }
    .theme-list-wrap { overflow:auto; scrollbar-width:thin; }
    .theme-list-table th, .theme-list-table td {
      padding:11px 10px; border-bottom:1px solid rgba(148,163,184,.13); font-size:var(--fs-xs);
      overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
    }
    .theme-list-table th { color:#93a4b8; text-align:left; background:rgba(2,6,23,.42); }
    .theme-list-table td:nth-child(n+3), .theme-list-table th:nth-child(n+3) { text-align:right; }
    .theme-list-row { cursor:pointer; }
    .theme-list-row:hover { background:rgba(96,165,250,.08); }
    .theme-list-row.is-active { background:rgba(37,99,235,.22); color:#eff6ff; }
    .theme-list-row.is-expanded { background:rgba(96,165,250,.12); }
    .theme-list-caret { display:inline-block; width:14px; color:#94a3b8; font-size:9px; }
    .theme-list-row.is-expanded .theme-list-caret { color:#93c5fd; }
    .theme-list-detail > td { padding:0 0 10px; background:rgba(2,6,23,.4); white-space:normal; overflow:visible; text-align:left; }
    .theme-list-detail-grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(220px, 1fr)); gap:6px; padding:10px 14px; }
    .theme-list-stock { display:grid; grid-template-columns:1fr auto; grid-template-areas:"name amt" "meta pct"; gap:1px 10px; padding:7px 10px; border:1px solid rgba(148,163,184,.14); border-radius:8px; background:rgba(15,23,42,.5); font-size:var(--fs-xs); }
    .theme-list-stock-name { grid-area:name; font-weight:800; color:#f1f5f9; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .theme-list-stock-meta { grid-area:meta; color:#94a3b8; font-size:var(--fs-2xs); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .theme-list-stock-amt { grid-area:amt; color:#cbd5e1; text-align:right; white-space:nowrap; }
    .theme-list-stock-pct { grid-area:pct; text-align:right; font-weight:800; white-space:nowrap; }
    .theme-list-stock.hot .theme-list-stock-pct { color:#fca5a5; }
    .theme-list-stock.cold .theme-list-stock-pct { color:#93c5fd; }
    .theme-list-stock.neutral .theme-list-stock-pct { color:#e2e8f0; }
    .theme-list-more { padding:6px 14px 0; color:#94a3b8; font-size:var(--fs-2xs); }
    .theme-list-detail-empty { padding:10px 14px; color:#94a3b8; font-size:var(--fs-xs); }
    .huke-treemap { display:grid; grid-template-columns:repeat(12, 1fr); grid-auto-rows:58px; gap:3px; padding:14px; border-top:1px solid rgba(148,163,184,.15); }
    .treemap-cell {
      grid-column:span var(--span, 2); grid-row:span var(--rowspan, 1); min-height:58px;
      border-radius:8px; padding:8px; overflow:hidden; background:rgba(59,130,246,.64);
      border:1px solid rgba(255,255,255,.08); color:#e5e7eb; font-size:var(--fs-xs);
      text-align:left; cursor:pointer; box-shadow:none;
    }
    .treemap-cell strong { display:block; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
    .treemap-cell.hot { background:rgba(158,44,74,.58); }
    .treemap-cell.cold { background:rgba(46,84,160,.58); }
    .treemap-cell.neutral { background:rgba(40,52,70,.64); }
    .treemap-cell.is-active { outline:2px solid rgba(147,197,253,.9); outline-offset:-2px; }
    .theme-detail-meta { color:#9ca3af; font-size:var(--fs-xs); font-weight:800; }
    .theme-stock-map {
      display:flex; flex-direction:column; gap:10px; min-width:0;
      padding:16px; border-top:1px solid rgba(148,163,184,.14); background:rgba(2,6,23,.30);
    }
    .theme-subtheme-group {
      width:100%; min-width:0; border:1px solid rgba(148,163,184,.13); border-radius:10px;
      padding:11px; background:rgba(15,23,42,.26);
    }
    .theme-subtheme-head {
      display:flex; align-items:center; justify-content:space-between; gap:10px; margin-bottom:8px;
      color:#e5e7eb; font-size:var(--fs-sm); font-weight:900;
    }
    .theme-subtheme-head span:first-child { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
    .theme-subtheme-head span:last-child { flex:0 0 auto; color:#b6c7dd; }
    .theme-subtheme-stocks {
      display:grid; grid-template-columns:repeat(12, 1fr); grid-auto-rows:var(--theme-cell-height); gap:8px; min-width:0;
    }
    .theme-stock-cell {
      grid-column:span var(--span, 2); grid-row:span var(--rowspan, 1); min-height:var(--theme-cell-height);
      display:flex; flex-direction:column;
      border:1px solid rgba(255,255,255,.08); border-radius:12px; padding:13px 15px;
      color:#f8fafc; text-align:left; overflow:hidden; cursor:pointer; box-shadow:none;
      position:relative; background:linear-gradient(135deg, rgba(36,54,104,.50), rgba(17,24,39,.90));
      transition:border-color .16s ease, transform .16s ease, box-shadow .16s ease;
    }
    .theme-stock-cell:hover, .theme-stock-cell:focus-visible {
      border-color:rgba(248,250,252,.56); transform:translateY(-1px); box-shadow:inset 0 0 0 1px rgba(255,255,255,.10);
    }
    .theme-stock-cell.is-chart-selected { border-color:#facc15; box-shadow:inset 0 0 0 1px rgba(250,204,21,.62); }
    .theme-stock-cell.is-chart-loading::after {
      content:"차트"; position:absolute; top:8px; right:8px; border:1px solid rgba(250,204,21,.62);
      border-radius:999px; padding:2px 6px; color:#fef3c7; background:rgba(15,23,42,.56); font-size:10px; font-weight:1000;
    }
    .theme-stock-cell.hot { background:linear-gradient(135deg, rgba(150,42,72,.46), rgba(64,26,40,.74)); }
    .theme-stock-cell.cold { background:linear-gradient(135deg, rgba(42,74,150,.46), rgba(18,40,72,.74)); }
    .theme-stock-cell.neutral { background:linear-gradient(135deg, rgba(33,43,60,.62), rgba(15,23,42,.88)); }
    .theme-stock-cell strong { display:block; font-size:var(--fs-lg); line-height:1.26; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .theme-stock-cell small { display:block; margin-top:6px; color:#e3e9f2; font-size:var(--fs-sm); line-height:1.4; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .theme-stock-flow {
      display:flex; flex-direction:column; gap:2px;
      margin-top:auto; padding-top:8px; min-width:0; color:#eaf0f8;
      font-size:var(--fs-2xs); font-weight:500; line-height:1.28; white-space:normal; overflow:hidden; overflow-wrap:anywhere;
    }
    .theme-stock-flow-segment { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .theme-stock-flow-divider { display:none; }
    .theme-stock-flow-segment .flow-label { color:#94a3b8; }
    .theme-stock-flow-segment.hot .flow-value { color:#f87171; }
    .theme-stock-flow-segment.cold .flow-value { color:#60a5fa; }
    .theme-stock-flow-segment.neutral .flow-value { color:#cbd5e1; }
    .theme-stock-flow.missing .theme-stock-flow-segment { color:#94a3b8; }
    .theme-stock-inline-chart {
      grid-column:1 / -1; grid-row:span 3; min-height:380px; align-self:start; overflow:hidden;
      border:1px solid rgba(96,165,250,.34); border-radius:8px; padding:10px;
      background:rgba(2,6,23,.86); box-shadow:inset 0 0 0 1px rgba(255,255,255,.04);
      display:flex; flex-direction:column; gap:8px; position:relative;
    }
    .theme-stock-inline-head {
      display:flex; align-items:center; justify-content:space-between; gap:10px;
      color:#f8fafc; font-size:var(--fs-sm); font-weight:1000;
    }
    .theme-stock-inline-head span:last-child { color:#a7b6cb; font-size:var(--fs-xs); font-weight:900; text-align:right; }
    .theme-stock-inline-actions {
      justify-content:flex-start; flex-wrap:wrap; overflow:visible; container-type:normal; --chart-toolbar-height:30px;
    }
    .theme-stock-inline-actions .chart-check-row,
    .theme-stock-inline-actions .chart-period-row,
    .theme-stock-inline-actions .chart-controls { flex-wrap:wrap; }
    .theme-stock-inline-body { position:relative; min-height:300px; flex:1 1 auto; background:#000; border-radius:6px; overflow:hidden; }
    #themeStockInlineChart { display:block; width:100%; height:100%; min-height:300px; background:#000; cursor:crosshair; touch-action:none; }
    .theme-stock-inline-chart .chart-volume-resize { left:42px; right:62px; }
    .theme-stock-inline-chart .chart-legend { left:12px; top:10px; }
    .theme-stock-inline-chart .chart-tooltip { left:12px; top:40px; }
    .huke-metrics { display:grid; grid-template-columns:repeat(4, minmax(0, 1fr)); gap:10px; margin-bottom:18px; }
    .huke-metric { border:1px solid rgba(148,163,184,.18); border-radius:14px; padding:14px; background:rgba(255,255,255,.04); }
    .huke-metric .k { color:#9ca3af; font-size:var(--fs-xs); font-weight:900; }
    .huke-metric .v { margin-top:6px; font-size:clamp(16px, 2vw, 22px); font-weight:1000; overflow-wrap:anywhere; line-height:1.12; }
    .huke-rank-wrap { max-height:660px; overflow:auto; scrollbar-width:thin; }
    /* 상세 패널: 평소 숨김, 종목 클릭 시 표 오른쪽에 나란히 붙는 사이드 패널(팝업 아님). */
    .huke-rank-layout { display:flex; gap:14px; align-items:flex-start; }
    .huke-rank-layout .huke-rank-wrap { flex:1 1 auto; min-width:0; }
    .flow-detail-panel { display:none; flex:0 0 360px; width:360px; max-height:660px; overflow:auto; scrollbar-width:thin; border:1px solid rgba(148,163,184,.22); border-radius:12px; background:rgba(13,18,28,.85); padding:14px; }
    .flow-detail-panel.is-open { display:block; }
    .flow-detail-head { display:flex; justify-content:space-between; align-items:flex-start; gap:8px; margin-bottom:10px; position:sticky; top:-14px; background:linear-gradient(rgba(13,18,28,.98), rgba(13,18,28,.94)); padding-top:4px; z-index:2; }
    .flow-detail-title h4 { margin:0 0 2px; font-size:var(--fs-base); font-weight:800; }
    .flow-detail-empty { color:#64748b; font-size:var(--fs-sm); line-height:1.7; text-align:center; padding:34px 8px; }
    .flow-detail-table { width:100%; min-width:0; table-layout:fixed; border-collapse:collapse; font-size:var(--fs-xs); }  /* min-width:0 — 전역 table{min-width:980px} 무효화(패널 폭에 맞춤) */
    .flow-detail-table th, .flow-detail-table td { padding:6px 4px; text-align:right; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .flow-detail-table th:nth-child(1), .flow-detail-table td:nth-child(1) { width:64px; }
    .flow-detail-table td:first-child, .flow-detail-table th:first-child { position:sticky; left:0; background:rgba(13,18,28,.97); }
    .flow-detail-table th { color:#94a3b8; font-weight:700; border-bottom:1px solid rgba(148,163,184,.2); position:sticky; top:34px; background:rgba(13,18,28,.97); }
    .flow-detail-table td:first-child, .flow-detail-table th:first-child { text-align:left; color:#cbd5e1; font-weight:600; }
    .flow-detail-table tbody tr:not(:last-child) td { border-bottom:1px solid rgba(148,163,184,.08); }
    /* 순위 행 아래 인라인 종목 차트(클릭한 행 바로 밑에 삽입, 홈 차트급 툴바 포함) */
    .flow-chart-row > td { padding:6px 8px 14px; }
    .flow-inline-wrap { border:1px solid rgba(148,163,184,.18); border-radius:10px; background:rgba(2,6,23,.4); overflow:hidden; }
    .flow-inline-toolbar { display:flex; align-items:center; gap:12px; flex-wrap:wrap; padding:7px 10px; border-bottom:1px solid rgba(148,163,184,.12); }
    .flow-inline-group { display:flex; gap:4px; flex-wrap:wrap; }
    .flow-inline-toolbar .huke-filter { padding:3px 9px; font-size:var(--fs-xs); }
    .flow-inline-toolbar [data-inline-ma].is-active { color:var(--ma-color); border-color:var(--ma-color); }
    .flow-inline-legend { margin-left:auto; color:#9aa6b3; font-size:var(--fs-xs); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; max-width:52%; }
    .flow-inline-chart { position:relative; height:340px; }
    .huke-table { width:100%; min-width:820px; max-width:1320px; border-collapse:collapse; table-layout:fixed; }
    .huke-table th, .huke-table td { border-bottom:1px solid rgba(148,163,184,.14); padding:11px 8px; font-size:13.5px; overflow:hidden; text-overflow:ellipsis; }
    .huke-table th { color:#aab6c8; background:rgba(2,6,23,.42); }
    .huke-table th:first-child, .huke-table td:first-child { width:44px; }
    .huke-table th:nth-child(2), .huke-table td:nth-child(2) { width:158px; white-space:normal; }
    /* 고정 컬럼 폭을 내용에 맞게 조임: 앞(현재가/등락률) + 뒤(거래대금~연속일). 가운데 수급 컬럼들이 나머지를 균등 분배. */
    .huke-table th:nth-child(3), .huke-table td:nth-child(3) { width:116px; }  /* 현재가: "2,186,000원"까지 한 줄 수용 */
    .huke-table th:nth-child(4), .huke-table td:nth-child(4) { width:74px; }
    .huke-table th:nth-last-child(5), .huke-table td:nth-last-child(5) { width:84px; }
    .huke-table th:nth-last-child(4), .huke-table td:nth-last-child(4) { width:92px; }
    .huke-table th:nth-last-child(3), .huke-table td:nth-last-child(3) { width:92px; }
    .huke-table th:nth-last-child(2), .huke-table td:nth-last-child(2) { width:76px; }
    .huke-table th:last-child, .huke-table td:last-child { width:80px; }
    .flow-control-panel {
      display:flex; align-items:center; gap:12px; flex-wrap:wrap; min-width:0; overflow:visible;
      padding:10px 14px; border-bottom:1px solid rgba(148,163,184,.15); background:rgba(2,6,23,.18);
    }
    .flow-control-row { display:flex; gap:7px; align-items:center; margin:0; min-width:0; flex:0 0 auto; overflow:visible; }
    .flow-control-row strong { color:#9aa6b8; font-size:var(--fs-2xs); font-weight:700; letter-spacing:.2px; white-space:nowrap; flex:0 0 auto; }
    .flow-button-row { display:flex; gap:5px; flex-wrap:nowrap; align-items:center; min-width:0; overflow:hidden; }
    .flow-control-panel .huke-filter { height:28px; min-height:28px; padding:0 8px; font-size:var(--fs-2xs); flex:0 1 auto; max-width:74px; }
    .flow-dropdown { position:relative; flex:0 0 auto; }
    .flow-dropdown-trigger { display:inline-flex; align-items:center; gap:6px; max-width:none !important; white-space:nowrap; }
    .flow-dropdown-trigger::after { content:"\25be"; color:#94a3b8; font-size:10px; }
    .flow-dropdown.is-open .flow-dropdown-trigger { border-color:rgba(96,165,250,.75); color:#dbeafe; }
    .flow-dropdown-menu {
      position:absolute; top:calc(100% + 6px); left:0; z-index:50;
      display:none; flex-direction:column; gap:4px; min-width:max-content; padding:6px;
      border:1px solid rgba(148,163,184,.3); border-radius:10px; background:rgba(2,6,23,.98);
      box-shadow:0 12px 32px rgba(0,0,0,.55);
    }
    .flow-dropdown.is-open .flow-dropdown-menu { display:flex; }
    .flow-dropdown-menu .huke-filter { max-width:none !important; width:100%; justify-content:flex-start; text-align:left; }
    .flow-dropdown-subhead { padding:6px 8px 2px; margin-top:3px; border-top:1px solid rgba(148,163,184,.18); color:#64748b; font-size:var(--fs-2xs); font-weight:700; }
    .flow-dropdown-menu .huke-filter.flow-suboption { padding-left:18px; position:relative; }
    .flow-dropdown-menu .huke-filter.flow-suboption::before { content:"└"; position:absolute; left:7px; color:#64748b; }
    .flow-search {
      width:clamp(130px, 16vw, 220px); min-height:30px; padding:6px 10px; border-radius:9px;
      border:1px solid rgba(148,163,184,.24); background:rgba(255,255,255,.07); color:#f8fafc;
    }
    .flow-note { display:none; }
    .industry-flow-panel { margin-top:18px; }
    .industry-flow-controls {
      display:flex; align-items:center; gap:8px; flex-wrap:nowrap; min-width:0; overflow:hidden;
      padding:10px 14px; border-bottom:1px solid rgba(148,163,184,.15); background:rgba(2,6,23,.18);
    }
    .industry-flow-control-row {
      display:flex; align-items:center; gap:6px; min-width:0; flex:0 1 auto; overflow:hidden;
    }
    .industry-flow-control-row strong {
      color:#e5e7eb; font-size:var(--fs-xs); font-weight:1000; white-space:nowrap; flex:0 0 auto;
    }
    .industry-flow-controls .huke-filter { height:28px; min-height:28px; padding:0 8px; font-size:var(--fs-2xs); flex:0 1 auto; max-width:72px; }
    .industry-flow-date-row { display:flex; align-items:center; gap:5px; min-width:0; flex:0 1 260px; overflow:hidden; }
    .industry-flow-date-row input {
      width:clamp(104px, 10vw, 128px); height:30px; min-height:30px; padding:4px 8px; border-radius:9px;
      border:1px solid rgba(148,163,184,.24); background:rgba(255,255,255,.07); color:#e5e7eb; font-size:var(--fs-2xs);
    }
    .industry-flow-date-row span { color:#9ca3af; font-size:var(--fs-xs); font-weight:900; flex:0 0 auto; }
    .industry-flow-summary {
      display:flex; gap:8px; flex-wrap:wrap; align-items:center; padding:10px 14px;
      border-bottom:1px solid rgba(148,163,184,.12); background:rgba(15,23,42,.34);
    }
    .industry-flow-summary span {
      display:inline-flex; align-items:center; min-height:26px; padding:4px 9px; border-radius:999px;
      border:1px solid rgba(148,163,184,.18); background:rgba(2,6,23,.45); color:#cbd5e1; font-size:var(--fs-xs); font-weight:900;
    }
    .industry-flow-wrap {
      max-height:520px; overflow:auto; scrollbar-width:thin; background:rgba(2,6,23,.18);
    }
    .industry-flow-table { min-width:1260px; table-layout:auto; }
    .industry-flow-table th, .industry-flow-table td {
      padding:10px 9px; white-space:nowrap; text-align:right; font-variant-numeric:tabular-nums;
    }
    .industry-flow-table th:first-child, .industry-flow-table td:first-child {
      position:sticky; left:0; z-index:2; width:180px; min-width:180px; text-align:left;
      background:#08111f; box-shadow:1px 0 0 rgba(148,163,184,.16);
    }
    .industry-flow-table th:first-child { z-index:3; background:#0b1424; }
    .industry-flow-table th:nth-child(2), .industry-flow-table td:nth-child(2) { width:76px; text-align:center; }
    .industry-flow-name { display:block; max-width:160px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font-weight:1000; color:#f8fafc; }
    .industry-flow-code { display:block; margin-top:3px; color:#9ca3af; font-size:10px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
    .flow-badge {
      display:inline-flex; align-items:center; justify-content:center; margin-top:5px; padding:2px 7px;
      border-radius:7px; border:1px solid rgba(148,163,184,.22); color:#cbd5e1; font-size:10px; font-weight:900;
      background:rgba(15,23,42,.75);
    }
    .huke-stock-name { font-weight:1000; color:#f8fafc; }
    .huke-code { display:block; color:#9ca3af; font-size:var(--fs-2xs); margin-top:3px; }
    .huke-up { color:#fb7185; font-weight:900; }
    .huke-down { color:#60a5fa; font-weight:900; }
    .preferred-controls { padding:14px; border-bottom:1px solid rgba(148,163,184,.15); }
    .preferred-filter-row { display:grid; grid-template-columns:repeat(auto-fit, minmax(210px, 1fr)); gap:12px; align-items:start; }
    .preferred-filter-group { min-width:0; }
    .preferred-filter-title { margin:0 0 8px; color:#e5e7eb; font-size:var(--fs-xs); font-weight:1000; }
    .preferred-button-row { display:flex; gap:7px; flex-wrap:wrap; align-items:center; }
    .preferred-filter {
      width:auto; min-width:0; height:30px; padding:0 11px; border-radius:999px; border:1px solid rgba(148,163,184,.25);
      background:rgba(15,23,42,.62); color:#cbd5e1; font-size:var(--fs-xs); font-weight:900; box-shadow:none;
    }
    .preferred-filter.is-active { border-color:#60a5fa; background:rgba(37,99,235,.34); color:#eff6ff; }
    .preferred-search-row { margin-top:14px; display:flex; gap:14px; flex-wrap:wrap; align-items:center; }
    #preferredSearch {
      width:min(100%, 280px); height:36px; border-radius:9px; background:rgba(15,23,42,.72);
      border:1px solid rgba(148,163,184,.24); color:#e5e7eb; font-size:var(--fs-sm);
    }
    .preferred-check { display:inline-flex; align-items:center; gap:8px; color:#cbd5e1; font-size:var(--fs-xs); font-weight:900; }
    .preferred-check input { width:14px; height:14px; accent-color:#60a5fa; }
    .preferred-note { margin-top:12px; color:#9ca3af; font-size:var(--fs-xs); line-height:1.45; }
    .preferred-table-wrap { max-height:650px; overflow:auto; scrollbar-width:thin; }
    .preferred-table { width:100%; min-width:1040px; border-collapse:collapse; table-layout:fixed; }
    .preferred-table th, .preferred-table td { border-bottom:1px solid rgba(148,163,184,.14); padding:12px 10px; font-size:var(--fs-sm); vertical-align:middle; overflow:hidden; text-overflow:ellipsis; }
    .preferred-table th { color:#9ca3af; background:rgba(2,6,23,.48); text-align:right; position:sticky; top:0; z-index:2; }
    .preferred-table th:first-child, .preferred-table th:nth-child(2) { text-align:left; }
    .preferred-table td { text-align:right; }
    .preferred-table td:first-child, .preferred-table td:nth-child(2) { text-align:left; }
    .preferred-table tr { cursor:pointer; }
    .preferred-table tr:hover, .preferred-table tr.is-selected { background:rgba(59,130,246,.14); }
    .preferred-pair strong { display:block; color:#f8fafc; font-size:var(--fs-md); line-height:1.25; overflow:hidden; text-overflow:ellipsis; }
    .preferred-pair small { display:block; margin-top:4px; color:#9ca3af; font-size:var(--fs-2xs); line-height:1.35; overflow:hidden; text-overflow:ellipsis; }
    .preferred-price-main { display:block; color:#f8fafc; font-weight:1000; overflow:hidden; text-overflow:ellipsis; }
    .preferred-price-sub { display:block; margin-top:4px; color:#9ca3af; font-size:var(--fs-2xs); overflow:hidden; text-overflow:ellipsis; }
    .preferred-status-pill {
      display:inline-flex; align-items:center; justify-content:center; min-height:24px; padding:4px 9px; border-radius:999px;
      background:rgba(148,163,184,.13); color:#cbd5e1; font-size:var(--fs-2xs); font-weight:1000; white-space:nowrap;
    }
    .preferred-status-pill.expanded { background:rgba(244,63,94,.22); color:#fb7185; }
    .preferred-status-pill.watch { background:rgba(59,130,246,.20); color:#93c5fd; }
    .preferred-status-pill.missing { background:rgba(245,158,11,.18); color:#fcd34d; }
    .preferred-status-pill.compressed { background:rgba(16,185,129,.16); color:#34d399; }
    .preferred-detail {
      display:grid; grid-template-columns:minmax(0, 1fr) auto; gap:14px; align-items:center;
      margin-top:12px; padding:14px; border:1px solid rgba(148,163,184,.18); border-radius:16px; background:rgba(15,23,42,.52);
    }
    .preferred-detail h3 { margin:0 0 6px; font-size:16px; }
    .preferred-detail p { margin:0; color:#cbd5e1; font-size:var(--fs-sm); line-height:1.5; }
    .preferred-detail-actions { display:flex; gap:8px; flex-wrap:wrap; justify-content:flex-end; }
    .preferred-action {
      width:auto; height:34px; padding:0 13px; border-radius:999px; border:1px solid rgba(96,165,250,.45);
      background:rgba(37,99,235,.22); color:#eff6ff; font-size:var(--fs-xs); font-weight:1000; box-shadow:none;
    }
    .discovery-control-panel {
      margin-bottom:14px; border:1px solid rgba(148,163,184,.20); border-radius:16px;
      background:rgba(2,6,23,.28); overflow:hidden;
    }
    .discovery-filter-row {
      display:grid; grid-template-columns:84px minmax(0, 1fr) minmax(220px, 360px); gap:12px; align-items:center;
      padding:13px 14px; border-bottom:1px solid rgba(148,163,184,.12);
    }
    .discovery-filter-row:last-child { border-bottom:0; }
    .discovery-filter-row > strong { color:#f8fafc; font-size:var(--fs-sm); }
    .discovery-filter-group { display:flex; align-items:center; gap:8px; flex-wrap:wrap; min-width:0; }
    .discovery-filter, .discovery-action {
      width:auto; min-width:0; height:34px; padding:0 13px; border-radius:999px;
      border:1px solid rgba(148,163,184,.28); background:rgba(255,255,255,.06);
      color:#e5e7eb; font-size:var(--fs-xs); font-weight:1000; box-shadow:none; white-space:nowrap;
    }
    .discovery-filter.is-active { border-color:#60a5fa; background:rgba(37,99,235,.34); color:#eff6ff; }
    .discovery-action { border-color:rgba(96,165,250,.52); background:rgba(37,99,235,.24); }
    .discovery-search {
      width:100%; height:36px; border-radius:10px; border:1px solid rgba(148,163,184,.24);
      background:rgba(15,23,42,.76); color:#e5e7eb; font-size:var(--fs-sm);
    }
    .discovery-summary-strip {
      display:grid; grid-template-columns:repeat(4, minmax(0, 1fr)); gap:10px; margin-bottom:14px;
    }
    .discovery-summary-card {
      min-height:70px; border:1px solid rgba(148,163,184,.18); border-radius:14px;
      padding:12px; background:rgba(15,23,42,.48);
    }
    .discovery-summary-card span { display:block; color:#9ca3af; font-size:var(--fs-2xs); font-weight:900; }
    .discovery-summary-card strong { display:block; margin-top:7px; color:#f8fafc; font-size:22px; line-height:1; }
    .huke-discovery { display:grid; grid-template-columns:minmax(280px, .95fr) minmax(520px, 1.35fr) minmax(250px, .9fr); gap:12px; align-items:start; }
    .huke-list { max-height:650px; overflow:auto; padding-right:4px; scrollbar-width:thin; }
    .candidate-card {
      display:grid; grid-template-columns:minmax(0, 1fr) auto; gap:10px; padding:14px; margin-bottom:8px; text-align:left;
      border:1px solid rgba(148,163,184,.22); border-radius:12px; background:rgba(255,255,255,.04); box-shadow:none;
    }
    .candidate-card.is-active { border-color:#60a5fa; background:rgba(37,99,235,.24); }
    .candidate-card strong { display:block; color:#f8fafc; font-size:15px; line-height:1.25; }
    .candidate-card small { display:block; margin-top:5px; color:#9ca3af; font-size:var(--fs-2xs); line-height:1.35; }
    .candidate-tags { display:flex; gap:5px; flex-wrap:wrap; margin-top:9px; }
    .candidate-tags span {
      display:inline-flex; align-items:center; min-height:20px; padding:2px 7px; border-radius:999px;
      background:rgba(148,163,184,.13); color:#cbd5e1; font-size:10px; font-weight:900;
    }
    .score-pill { min-width:44px; max-width:64px; height:34px; border-radius:999px; display:grid; place-items:center; background:rgba(245,158,11,.23); color:#fcd34d; font-weight:1000; flex:0 0 auto; padding:0 8px; }
    .huke-chart-card { border:1px solid rgba(148,163,184,.18); border-radius:18px; padding:12px; background:rgba(2,6,23,.32); }
    #hukePreviewChart { width:100%; height:clamp(430px, 37vw, 560px); display:block; background:#000; border-radius:10px; }
    .discovery-chart-meta { display:grid; grid-template-columns:repeat(3, minmax(0, 1fr)); gap:10px; margin-top:12px; }
    .discovery-mini-card { border:1px solid rgba(148,163,184,.18); border-radius:12px; padding:11px; background:rgba(15,23,42,.52); }
    .discovery-mini-card strong { display:block; color:#f8fafc; font-size:var(--fs-sm); margin-bottom:5px; }
    .discovery-mini-card span { color:#cbd5e1; font-size:var(--fs-xs); line-height:1.4; }
    .discovery-legend { display:flex; gap:12px; flex-wrap:wrap; margin-top:12px; color:#cbd5e1; font-size:var(--fs-xs); }
    .discovery-legend span { display:inline-flex; align-items:center; gap:6px; }
    .discovery-legend span::before { content:""; width:18px; height:2px; border-radius:999px; background:var(--legend-color, #60a5fa); }
    .discovery-actions { display:flex; gap:8px; flex-wrap:wrap; margin-top:14px; }
    .condition-row { display:flex; justify-content:space-between; gap:10px; padding:16px 14px; border-bottom:1px solid rgba(148,163,184,.12); min-width:0; }
    .condition-row:last-child { border-bottom:0; }
    .condition-row strong { display:block; color:#f8fafc; font-size:var(--fs-md); }
    .condition-row small { display:block; color:#9ca3af; margin-top:5px; font-size:var(--fs-xs); line-height:1.35; }
    .condition-status { border-radius:999px; padding:5px 10px; font-size:var(--fs-xs); font-weight:1000; background:rgba(16,185,129,.15); color:#34d399; flex:0 0 auto; max-width:116px; }
    .condition-status.check { background:rgba(148,163,184,.13); color:#cbd5e1; }
    .condition-status.fail { background:rgba(244,63,94,.16); color:#fb7185; }
    .condition-builder { display:grid; grid-template-columns:repeat(5, minmax(0, 1fr)); gap:10px; align-items:stretch; }
    .condition-group {
      display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:8px; align-content:start;
      min-height:142px; border:1px solid rgba(148,163,184,.22); border-top-color:rgba(96,165,250,.95);
      border-radius:14px; padding:13px 14px; background:linear-gradient(180deg, rgba(15,23,42,.72), rgba(15,23,42,.42));
    }
    .condition-group:nth-child(2) { border-top-color:rgba(16,185,129,.95); }
    .condition-group:nth-child(3) { border-top-color:rgba(245,158,11,.95); }
    .condition-group:nth-child(4) { border-top-color:rgba(129,140,248,.95); }
    .condition-group:nth-child(5) { border-top-color:rgba(244,63,94,.95); }
    .condition-group h3 { grid-column:1 / -1; margin:0; font-size:var(--fs-md); line-height:1.15; }
    .condition-btn {
      height:30px; width:100%; border-radius:7px; border:1px solid rgba(148,163,184,.24);
      background:linear-gradient(180deg, rgba(255,255,255,.08), rgba(255,255,255,.04));
      color:#e5e7eb; font-size:var(--fs-xs); font-weight:1000; box-shadow:none; padding:0 8px;
    }
    .condition-btn.is-selected { border-color:#34d399; background:rgba(16,185,129,.16); color:#ecfdf5; }
    .chart-condition-panel { padding:0; overflow:hidden; }
    .chart-condition-panel > .huke-section-head { margin:0; padding:22px 18px 14px; align-items:flex-start; }
    .chart-condition-panel > .huke-section-head h2 { font-size:24px; }
    .chart-condition-top {
      padding:0 18px 18px; border-bottom:1px solid rgba(148,163,184,.16);
      background:linear-gradient(90deg, rgba(15,23,42,.44), rgba(2,6,23,.16));
    }
    .chart-condition-toggle {
      display:flex; justify-content:flex-end; gap:4px; padding:4px;
      border:1px solid rgba(148,163,184,.20); border-radius:999px; background:rgba(2,6,23,.46);
    }
    .chart-condition-row {
      display:grid; grid-template-columns:84px minmax(0, 1fr) minmax(260px, 380px); gap:12px; align-items:center;
      padding:8px 0;
    }
    .chart-condition-row strong { color:#f8fafc; font-size:var(--fs-sm); }
    .chart-condition-row .huke-code { text-align:right; }
    .chart-filter-group { display:flex; gap:7px; flex-wrap:wrap; align-items:center; min-width:0; }
    .chart-filter, .chart-range-tab, .chart-action {
      width:auto; min-width:0; height:30px; padding:0 12px; border-radius:999px;
      border:1px solid rgba(148,163,184,.28); background:rgba(255,255,255,.06);
      color:#e5e7eb; font-size:var(--fs-xs); font-weight:1000; box-shadow:none; white-space:nowrap;
    }
    .chart-filter.is-active, .chart-range-tab.is-active, .chart-action.primary {
      border-color:#60a5fa; background:rgba(37,99,235,.34); color:#eff6ff;
    }
    .chart-action { border-color:rgba(96,165,250,.42); background:rgba(37,99,235,.18); }
    .chart-selected-strip {
      display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-top:14px; padding:12px 14px;
      border:1px solid rgba(148,163,184,.14); border-radius:14px; background:rgba(2,6,23,.38);
    }
    .chart-selected-strip span {
      display:inline-flex; align-items:center; min-height:26px; padding:4px 10px; border-radius:999px;
      background:rgba(148,163,184,.13); color:#cbd5e1; font-size:var(--fs-xs); font-weight:900;
    }
    .chart-workspace { display:grid; grid-template-columns:minmax(360px, 40%) minmax(0, 1fr); gap:14px; margin-top:18px; }
    .chart-result-panel, .chart-preview-panel {
      border:1px solid rgba(148,163,184,.20); border-radius:18px; background:rgba(15,23,42,.34); overflow:hidden;
    }
    .chart-result-head, .chart-preview-head {
      display:flex; justify-content:space-between; gap:12px; align-items:flex-start; padding:18px 20px;
      border-bottom:1px solid rgba(148,163,184,.14);
    }
    .chart-result-head h3, .chart-preview-head h3 { margin:0; font-size:24px; line-height:1.1; letter-spacing:-.02em; }
    .chart-result-stats { display:grid; grid-template-columns:repeat(4, minmax(0, 1fr)); border-bottom:1px solid rgba(148,163,184,.14); }
    .chart-result-stat { padding:13px 10px; text-align:center; border-right:1px solid rgba(148,163,184,.12); }
    .chart-result-stat:last-child { border-right:0; }
    .chart-result-stat span { display:block; color:#9ca3af; font-size:var(--fs-2xs); font-weight:900; }
    .chart-result-stat strong { display:block; margin-top:6px; color:#f8fafc; font-size:20px; line-height:1; }
    .chart-result-list { max-height:620px; overflow:auto; padding:12px 14px; scrollbar-width:thin; }
    .chart-result-card {
      display:grid; grid-template-columns:minmax(0, 1fr) auto; gap:10px; width:100%; min-height:66px; margin-bottom:8px; padding:13px 14px;
      border:1px solid rgba(148,163,184,.24); border-radius:9px; background:rgba(255,255,255,.045); text-align:left; box-shadow:none;
    }
    .chart-result-card.is-active { border-color:#60a5fa; background:rgba(37,99,235,.28); }
    .chart-result-card strong { display:block; color:#f8fafc; font-size:15px; line-height:1.25; }
    .chart-result-card small { display:block; margin-top:6px; color:#9ca3af; font-size:var(--fs-2xs); line-height:1.35; }
    .chart-preview-panel { padding-bottom:14px; }
    .chart-preview-head { align-items:center; }
    .chart-range-tabs { display:flex; gap:6px; flex-wrap:wrap; justify-content:flex-end; }
    .condition-chart-wrap { padding:18px 20px 0; }
    #conditionPreviewChart { width:100%; height:clamp(420px, 36vw, 540px); display:block; background:#000; border-radius:10px; }
    .chart-preview-legend {
      display:flex; gap:12px; flex-wrap:wrap; padding:12px 20px 0; color:#cbd5e1; font-size:var(--fs-xs);
    }
    .chart-preview-legend span { display:inline-flex; align-items:center; gap:6px; }
    .chart-preview-legend span::before { content:""; width:18px; height:2px; background:var(--legend-color,#60a5fa); border-radius:999px; }
    .chart-preview-actions { display:flex; gap:8px; flex-wrap:wrap; padding:12px 20px 0; }
    .chart-diagnosis-grid { display:grid; grid-template-columns:repeat(3, minmax(0, 1fr)); gap:10px; padding:12px 20px 0; }
    .chart-diagnosis-card { border:1px solid rgba(148,163,184,.18); border-radius:10px; padding:12px; background:rgba(255,255,255,.04); min-height:78px; }
    .chart-diagnosis-card strong { display:block; margin-bottom:6px; color:#e5e7eb; font-size:var(--fs-xs); }
    .chart-diagnosis-card span { color:#f8fafc; font-size:var(--fs-sm); line-height:1.45; font-weight:800; }
    .huke-card-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(220px, 1fr)); gap:12px; }
    .huke-feature-card { border:1px solid rgba(148,163,184,.18); border-radius:16px; padding:16px; background:rgba(255,255,255,.04); min-height:120px; }
    .huke-feature-card h3 { margin:0 0 10px; }
    @media (max-width: 1200px) {
      .huke-discovery { grid-template-columns:1fr; }
      .discovery-filter-row { grid-template-columns:1fr; }
      .discovery-summary-strip, .discovery-chart-meta { grid-template-columns:repeat(2, minmax(0, 1fr)); }
      .chart-condition-row { grid-template-columns:1fr; }
      .chart-condition-row .huke-code { text-align:left; }
      .chart-workspace { grid-template-columns:1fr; }
      .chart-diagnosis-grid { grid-template-columns:repeat(2, minmax(0, 1fr)); }
      .condition-builder { grid-template-columns:repeat(2, minmax(0, 1fr)); }
      .huke-metrics { grid-template-columns:repeat(2, minmax(0, 1fr)); }
      .preferred-detail { grid-template-columns:1fr; }
      .preferred-detail-actions { justify-content:flex-start; }
      .theme-control-panel { grid-template-columns:repeat(2, minmax(0, 1fr)); }
    }
    @media (max-width: 1060px) {
      .dashboard-layout { grid-template-columns: 1fr; }
      .layout-resize-handle { display: none; }
      .dashboard-side { position: static; max-height: none; overflow: visible; padding-right: 0; }
      .dashboard-side .decision-grid { grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); }
      .market-index-grid { grid-template-columns: 1fr; }
      .huke-header { flex-wrap:wrap; }
      .huke-nav { justify-content:flex-start; }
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
      .grid, .agent-section-grid, .decision-grid { grid-template-columns: 1fr; }
      .chart-top { align-items:center; flex-direction:row; }
      .chart-actions { align-items:center; justify-content:flex-end; width:auto; }
      .chart-period-row, .chart-check-row, .chart-controls { justify-content:flex-start; }
      .chart-top { padding: 12px 14px; }
      .chart-period-picker select { min-width: 52px; max-width: 96px; }
      .chart-actions { gap:5px; }
      .chart-controls { gap: 5px; overflow: visible; padding-right: 0; }
      .chart-check { padding: 4px 7px; font-size: 11px; }
      .chart-controls select, .chart-reset { padding: 6px 8px; font-size: 11px; }
      .chart-wrap { height: min(48vh, 430px); min-height: 300px; }
      .report-disclosure > summary { padding: 14px 16px; }
      .section-title .hint { text-align: left; }
      .theme-control-panel { grid-template-columns:1fr; gap:10px; }
      .theme-control-buttons .huke-filter { height:28px; padding:0 10px; font-size:var(--fs-2xs); }
    }
    @media (max-width: 700px) {
      .chart-top, .market-index-top { padding:10px 8px; gap:6px; }
      .chart-title, .market-index-title { flex:0 0 auto; max-width:74px; gap:0; }
      .chart-title h2, .market-index-title h2 { font-size:16px; }
      .chart-sub, .market-index-title .market-index-status { display:none; }
      .chart-actions, .market-index-controls { gap:4px; justify-content:flex-end; }
      .chart-check-row, .chart-period-row, .chart-controls { gap:4px; flex:0 0 auto; }
      .chart-check { flex:0 0 auto; padding:0 6px; font-size:var(--fs-2xs); }
      .chart-period-picker, .market-index-picker { flex:0 0 auto; width:auto; font-size:0; gap:0; }
      .chart-period-picker select, .market-index-picker select {
        width:54px; min-width:54px; max-width:54px; padding-left:7px; padding-right:18px; font-size:var(--fs-2xs);
      }
      .chart-ma-menu, .chart-select-menu { flex:0 0 auto; }
      .chart-ma-button { width:68px; min-width:68px; max-width:68px; padding:0 7px; font-size:var(--fs-2xs); }
      .chart-select-button { width:76px; min-width:76px; max-width:76px; padding:0 7px; font-size:var(--fs-2xs); }
      .market-index-controls .chart-ma-button { width:68px; min-width:68px; max-width:68px; }
      .market-index-controls .chart-select-button { width:76px; min-width:76px; max-width:76px; }
      .flow-control-panel { gap:3px; padding:8px 6px; }
      .flow-control-row, .flow-control-row:first-child, .flow-control-row:last-of-type { flex:0 0 auto; gap:2px; overflow:visible; }
      .flow-control-row strong { display:none; }
      .flow-button-row { gap:2px; overflow:visible; }
      .flow-control-panel .huke-filter {
        flex:0 0 auto; max-width:none; height:24px; min-height:24px; padding:0 3px; font-size:9px;
      }
      .flow-search { width:52px; min-height:24px; padding:3px 5px; font-size:9px; }
    }
    @media (max-width: 560px) {
      .stock-header { align-items: flex-start; flex-direction: column; }
      .stock-price-wrap { text-align: left; }
      .discovery-summary-strip, .discovery-chart-meta { grid-template-columns:1fr; }
      .chart-result-stats, .chart-diagnosis-grid { grid-template-columns:1fr; }
    }
    @media (max-width: 420px) {
      .form { grid-template-columns: 1fr; }
      .chart-wrap { height: 340px; min-height: 280px; }
      .chart-controls { max-height: none; overflow: visible; padding-right: 0; }
    }
  </style>
  <!-- TradingView Lightweight Charts (오픈소스 캔들 엔진). CDN 차단/오프라인 시 window.LightweightCharts 미정의 → 기존 canvas drawChart로 폴백. -->
  <script src="https://cdn.jsdelivr.net/npm/lightweight-charts@4/dist/lightweight-charts.standalone.production.js"></script>
</head>
<body>
  <header class="huke-header">
    <button id="brandHomeShortcut" class="huke-brand" type="button" aria-label="홈으로 이동">
      <div class="huke-logo" aria-hidden="true">KR</div>
      <h1>KR Stock Agent</h1>
    </button>
    <nav id="hukeNav" class="huke-nav" aria-label="KR Stock Agent 기능">
      <button class="huke-tab is-active" type="button" data-terminal-tab="home" data-terminal-draggable="true">홈</button>
      <button class="huke-tab" type="button" data-terminal-tab="theme" data-terminal-draggable="true">테마맵</button>
      <button class="huke-tab" type="button" data-terminal-tab="flow" data-terminal-draggable="true">수급</button>
      <!-- 우선주 탭 임시 숨김: 괴리율 불량 쌍(예: 소프트센) 처리 보완 전까지 UI 비노출. 뷰/백엔드/JS 코드는 그대로 유지하므로, 구현 후 아래 한 줄만 주석 해제하면 복구됨.
      <button class="huke-tab" type="button" data-terminal-tab="preferred" data-terminal-draggable="true">우선주</button>
      -->
      <button class="huke-tab" type="button" data-terminal-tab="discovery" data-terminal-draggable="true">발굴·진단</button>
      <!-- 예측판·수학적모델·보고서 탭 임시 숨김: 미구현 상태라 UI 비노출. 뷰/백엔드/JS 코드는 유지하므로, 구현 후 아래 3줄만 주석 해제하면 복구됨.
      <button class="huke-tab" type="button" data-terminal-tab="forecast" data-terminal-draggable="true">예측판</button>
      <button class="huke-tab" type="button" data-terminal-tab="model" data-terminal-draggable="true">수학적모델</button>
      <button class="huke-tab" type="button" data-terminal-tab="report" data-terminal-draggable="true">보고서</button>
      -->
      <button class="huke-tab" type="button" data-terminal-tab="chart" data-terminal-draggable="true">차트분석</button>
      <button class="huke-tab" type="button" data-terminal-tab="settings" data-terminal-draggable="true">설정</button>
    </nav>
  </header>
  <main>
    <section id="hukeTerminal" class="huke-terminal hidden">
      <section class="huke-view" data-terminal-view="theme">
        <div class="huke-panel">
          <div class="huke-section-head">
            <div><h2>테마맵</h2></div>
            <span id="themeBadge" class="huke-chip">838종목</span>
          </div>
          <div class="huke-subpanel">
            <div class="huke-subbar">
              <h3>KOSPI 테마맵</h3>
              <div class="huke-tools">
                <span id="themeRealtime">실시간</span>
                <button id="themeRefreshButton" class="huke-filter" type="button">새로고침</button>
              </div>
            </div>
            <div class="theme-control-panel" id="themeControlPanel" aria-label="테마맵 설정">
              <div class="theme-control-group" data-control-key="view">
                <div class="theme-control-label">화면 방식</div>
                <div class="flow-dropdown" data-flow-dropdown="theme-view">
                  <button class="huke-filter flow-dropdown-trigger" type="button" aria-haspopup="listbox" aria-expanded="false"></button>
                  <div class="flow-dropdown-menu" role="listbox">
                    <button class="huke-filter is-active" type="button" data-theme-view="map">박스맵</button>
                    <button class="huke-filter" type="button" data-theme-view="list">표</button>
                    <button class="huke-filter" type="button" data-theme-view="both">박스맵 + 표</button>
                  </div>
                </div>
              </div>
              <div class="theme-control-group" data-control-key="group">
                <div class="theme-control-label">테마 분류</div>
                <div class="flow-dropdown" data-flow-dropdown="theme-group">
                  <button class="huke-filter flow-dropdown-trigger" type="button" aria-haspopup="listbox" aria-expanded="false"></button>
                  <div class="flow-dropdown-menu" role="listbox">
                    <button class="huke-filter is-active" type="button" data-theme-group="sector">대테마</button>
                    <button class="huke-filter" type="button" data-theme-group="business">세부테마</button>
                  </div>
                </div>
              </div>
              <div class="theme-control-group" data-control-key="sort">
                <div class="theme-control-label">배치 기준</div>
                <div class="flow-dropdown" data-flow-dropdown="theme-sort">
                  <button class="huke-filter flow-dropdown-trigger" type="button" aria-haspopup="listbox" aria-expanded="false"></button>
                  <div class="flow-dropdown-menu" role="listbox">
                    <button class="huke-filter is-active" type="button" data-theme-sort="hot">최근 핫</button>
                    <button class="huke-filter" type="button" data-theme-sort="amount">거래대금</button>
                    <button class="huke-filter" type="button" data-theme-sort="pct">등락률</button>
                    <button class="huke-filter" type="button" data-theme-sort="count">종목수</button>
                  </div>
                </div>
              </div>
              <div class="theme-control-group" data-control-key="size">
                <div class="theme-control-label">박스 크기 기준</div>
                <div class="flow-dropdown" data-flow-dropdown="theme-size">
                  <button class="huke-filter flow-dropdown-trigger" type="button" aria-haspopup="listbox" aria-expanded="false"></button>
                  <div class="flow-dropdown-menu" role="listbox">
                    <button class="huke-filter is-active" type="button" data-theme-size="amount">거래대금</button>
                    <button class="huke-filter" type="button" data-theme-size="amount20">20일 거래대금</button>
                    <button class="huke-filter" type="button" data-theme-size="amountChange">거래대금 증가율</button>
                    <button class="huke-filter" type="button" data-theme-size="volumeChange">거래량 증가율</button>
                  </div>
                </div>
              </div>
              <div class="theme-control-group" data-control-key="color">
                <div class="theme-control-label">색 기준</div>
                <div class="flow-dropdown" data-flow-dropdown="theme-color">
                  <button class="huke-filter flow-dropdown-trigger" type="button" aria-haspopup="listbox" aria-expanded="false"></button>
                  <div class="flow-dropdown-menu" role="listbox">
                    <button class="huke-filter is-active" type="button" data-theme-color="pct">등락률</button>
                    <button class="huke-filter" type="button" data-theme-color="relative">KOSPI 상대강도</button>
                    <button class="huke-filter" type="button" data-theme-color="newHigh">신고가 근접도</button>
                    <button class="huke-filter" type="button" data-theme-color="amountChange">거래대금 증가율</button>
                  </div>
                </div>
              </div>
            </div>
            <div id="themeSectorGrid" class="huke-grid"></div>
            <div id="themeList" class="theme-list hidden"></div>
            <div class="huke-subbar">
              <div>
                <h3 id="themeDetailTitle">세부 종목맵</h3>
                <div id="themeDetailMeta" class="theme-detail-meta">테마를 선택하세요</div>
              </div>
            </div>
            <div id="themeStockMap" class="theme-stock-map"></div>
          </div>
        </div>
      </section>

      <section class="huke-view" data-terminal-view="flow">
        <div class="huke-panel">
          <div class="huke-section-head">
            <div>
              <h2>수급</h2>
            </div>
            <span id="flowBadge" class="huke-chip">20D 순매수 · 연속</span>
          </div>
          <div class="huke-subpanel">
            <div class="huke-subbar">
              <h3 id="flowRankTitle">수급 순위</h3>
              <div class="huke-tools">
                <span id="flowCacheLabel">데이터 준비 중</span>
              </div>
            </div>
            <div class="flow-control-panel" id="flowControlPanel" aria-label="수급 필터">
              <div class="flow-control-row" data-flow-control-key="investor">
                <strong>투자자</strong>
                <div class="flow-dropdown" data-flow-dropdown="investor">
                  <button class="huke-filter flow-dropdown-trigger" type="button" aria-haspopup="listbox" aria-expanded="false"></button>
                  <div class="flow-dropdown-menu" role="listbox">
                    <button class="huke-filter" type="button" data-flow-investor="program">프로그램</button>
                    <button class="huke-filter is-active" type="button" data-flow-investor="foreign">외국인</button>
                    <button class="huke-filter" type="button" data-flow-investor="institution">기관</button>
                    <button class="huke-filter" type="button" data-flow-investor="individual">개인</button>
                    <div class="flow-dropdown-subhead" aria-hidden="true">기관 세부</div>
                    <button class="huke-filter flow-suboption" type="button" data-flow-investor="pension">연기금</button>
                    <div class="flow-dropdown-subhead" aria-hidden="true">동시 수급 (매수/매도로 양매수·양매도)</div>
                    <button class="huke-filter" type="button" data-flow-investor="combo_fi">외국인+기관</button>
                    <button class="huke-filter" type="button" data-flow-investor="combo_fip">외국인+기관+프로그램</button>
                  </div>
                </div>
              </div>
              <div class="flow-control-row" data-flow-control-key="period">
                <strong>기간</strong>
                <div class="flow-dropdown" data-flow-dropdown="period">
                  <button class="huke-filter flow-dropdown-trigger" type="button" aria-haspopup="listbox" aria-expanded="false"></button>
                  <div class="flow-dropdown-menu" role="listbox">
                    <button class="huke-filter" type="button" data-flow-period="1d">1D</button>
                    <button class="huke-filter" type="button" data-flow-period="5d">5D</button>
                    <button class="huke-filter is-active" type="button" data-flow-period="20d">20D</button>
                    <button class="huke-filter" type="button" data-flow-period="60d">60D</button>
                    <button class="huke-filter" type="button" data-flow-period="120d">120D</button>
                  </div>
                </div>
              </div>
              <div class="flow-control-row" data-flow-control-key="side">
                <strong>매수/매도</strong>
                <div class="flow-dropdown" data-flow-dropdown="side">
                  <button class="huke-filter flow-dropdown-trigger" type="button" aria-haspopup="listbox" aria-expanded="false"></button>
                  <div class="flow-dropdown-menu" role="listbox">
                    <button class="huke-filter" type="button" data-flow-side="all">전체</button>
                    <button class="huke-filter is-active" type="button" data-flow-side="buy">순매수</button>
                    <button class="huke-filter" type="button" data-flow-side="sell">순매도</button>
                  </div>
                </div>
              </div>
              <div class="flow-control-row" data-flow-control-key="basis">
                <strong>표시 기준</strong>
                <div class="flow-dropdown" data-flow-dropdown="basis">
                  <button class="huke-filter flow-dropdown-trigger" type="button" aria-haspopup="listbox" aria-expanded="false"></button>
                  <div class="flow-dropdown-menu" role="listbox">
                    <button class="huke-filter" type="button" data-flow-basis="quantity">수량</button>
                    <button class="huke-filter is-active" type="button" data-flow-basis="amount">금액</button>
                  </div>
                </div>
              </div>
              <div class="flow-control-row" data-flow-control-key="sort">
                <strong>정렬 기준</strong>
                <div class="flow-dropdown" data-flow-dropdown="sort">
                  <button class="huke-filter flow-dropdown-trigger" type="button" aria-haspopup="listbox" aria-expanded="false"></button>
                  <div class="flow-dropdown-menu" role="listbox">
                    <button class="huke-filter" type="button" data-flow-sort="quantity">수량/금액</button>
                    <button class="huke-filter" type="button" data-flow-sort="streak">연속일</button>
                    <button class="huke-filter" type="button" data-flow-sort="ratio">수급 비율</button>
                  </div>
                </div>
              </div>
              <div class="flow-control-row" data-flow-control-key="products">
                <strong>종류</strong>
                <button id="flowProductsToggle" class="huke-filter" type="button" data-flow-products-toggle aria-pressed="false">ETF 포함</button>
              </div>
              <div class="flow-control-row" data-flow-control-key="theme">
                <strong>테마</strong>
                <div class="flow-dropdown" data-flow-dropdown="theme">
                  <button class="huke-filter flow-dropdown-trigger" type="button" aria-haspopup="listbox" aria-expanded="false">전체</button>
                  <div class="flow-dropdown-menu" role="listbox">
                    <button class="huke-filter is-active" type="button" data-flow-theme="">전체</button>
                  </div>
                </div>
              </div>
              <div class="flow-control-row" data-flow-control-key="search">
                <strong>종목 검색</strong>
                <input id="flowSearch" class="flow-search" type="search" placeholder="종목명/코드/테마" autocomplete="off" />
              </div>
              <p id="flowNote" class="flow-note">수급 데이터를 준비 중입니다.</p>
            </div>
            <div class="huke-rank-layout">
              <div class="huke-rank-wrap">
                <table class="huke-table">
                  <thead><tr id="flowHeadRow"><th>순위</th><th>종목</th><th>현재가</th><th>등락률</th><th>외국인</th><th>거래량</th><th>전일 거래량</th><th>수급 비율</th><th>연속일</th></tr></thead>
                  <tbody id="flowRankRows"></tbody>
                </table>
              </div>
              <aside class="flow-detail-panel" id="flowDetailPanel" aria-live="polite">
                <div class="flow-detail-head">
                  <div class="flow-detail-title">
                    <h4 id="flowDetailName">종목 상세 수급</h4>
                    <span id="flowDetailSub" class="huke-code">순위에서 종목을 클릭하세요</span>
                  </div>
                </div>
                <div id="flowDetailBody" class="flow-detail-body">
                  <p class="flow-detail-empty">순위 목록에서 종목을 클릭하면<br>최근 2주 일별 수급이 여기 표시됩니다.</p>
                </div>
              </aside>
            </div>
          </div>
          <div class="huke-subpanel industry-flow-panel">
            <div class="huke-subbar">
              <div>
                <h3>시장/업종별 수급</h3>
                <span id="industryFlowMeta" class="huke-code">업종별 투자자 순매수 조회 대기 중</span>
              </div>
              <div class="huke-tools">
                <span id="industryFlowUnitBadge">금액(억원)</span>
                <button id="industryFlowRefresh" class="huke-filter" type="button">새로고침</button>
              </div>
            </div>
            <div class="industry-flow-controls">
              <div class="industry-flow-control-row">
                <strong>시장</strong>
                <div class="flow-button-row">
                  <button class="huke-filter is-active" type="button" data-industry-market="kospi">KOSPI</button>
                  <button class="huke-filter" type="button" data-industry-market="kosdaq">KOSDAQ</button>
                  <button class="huke-filter" type="button" data-industry-market="all">전체</button>
                </div>
              </div>
              <div class="industry-flow-control-row">
                <strong>단위</strong>
                <div class="flow-button-row">
                  <button class="huke-filter is-active" type="button" data-industry-unit="amount">금액</button>
                  <button class="huke-filter" type="button" data-industry-unit="qty">수량</button>
                </div>
              </div>
              <div class="industry-flow-control-row">
                <strong>거래소</strong>
                <div class="flow-button-row">
                  <button class="huke-filter is-active" type="button" data-industry-exchange="unified">통합</button>
                  <button class="huke-filter" type="button" data-industry-exchange="krx">KRX</button>
                  <button class="huke-filter" type="button" data-industry-exchange="nxt">NXT</button>
                </div>
              </div>
              <div class="industry-flow-control-row">
                <strong>기간</strong>
                <div class="flow-button-row">
                  <button class="huke-filter is-active" type="button" data-industry-period="1d">당일</button>
                  <button class="huke-filter" type="button" data-industry-period="5d">5D</button>
                  <button class="huke-filter" type="button" data-industry-period="20d">20D</button>
                </div>
              </div>
              <div class="industry-flow-date-row">
                <input id="industryFlowStart" type="date" aria-label="업종 수급 시작일" />
                <span>~</span>
                <input id="industryFlowEnd" type="date" aria-label="업종 수급 종료일" />
                <button class="huke-filter" type="button" data-industry-period="custom">적용</button>
              </div>
              <input id="industryFlowSearch" class="flow-search" type="search" placeholder="업종 검색" autocomplete="off" />
            </div>
            <div class="industry-flow-summary">
              <span id="industryFlowSummaryPersonal">개인 -</span>
              <span id="industryFlowSummaryForeign">외국인 -</span>
              <span id="industryFlowSummaryInstitution">기관계 -</span>
              <span id="industryFlowSummaryRows">0개 업종</span>
            </div>
            <div class="industry-flow-wrap">
              <table class="huke-table industry-flow-table">
                <thead id="industryFlowHead"></thead>
                <tbody id="industryFlowRows"></tbody>
              </table>
            </div>
          </div>
        </div>
      </section>

      <section class="huke-view" data-terminal-view="discovery">
        <div class="huke-panel">
          <div class="huke-section-head">
            <div>
              <h2>발굴·진단</h2>
            </div>
            <span id="discoveryBadge" class="huke-chip">추세 · 2일째 상승</span>
          </div>
          <div class="discovery-summary-strip">
            <div class="discovery-summary-card"><span>분석 완료</span><strong id="discoveryAnalyzed">0</strong></div>
            <div class="discovery-summary-card"><span>조건 통과</span><strong id="discoveryPassed">0</strong></div>
            <div class="discovery-summary-card"><span>최고 점수</span><strong id="discoveryBest">0</strong></div>
            <div class="discovery-summary-card"><span>제외된 종목</span><strong id="discoveryExcluded">0</strong></div>
          </div>
          <div class="discovery-control-panel">
            <div class="discovery-filter-row">
              <strong>실행 방식</strong>
              <div class="discovery-filter-group">
                <button class="discovery-filter is-active" type="button" data-discovery-filter="mode" data-discovery-value="scan">종목발굴</button>
                <button class="discovery-filter" type="button" data-discovery-filter="mode" data-discovery-value="hold">보유진단</button>
                <button class="discovery-filter" type="button" data-discovery-filter="mode" data-discovery-value="watch">관심진단</button>
              </div>
              <span class="huke-code">차트 조건으로 새 후보를 찾습니다.</span>
            </div>
            <div class="discovery-filter-row">
              <strong>전략 유형</strong>
              <div class="discovery-filter-group">
                <button class="discovery-filter" type="button" data-discovery-filter="preset" data-discovery-value="breakout">돌파</button>
                <button class="discovery-filter" type="button" data-discovery-filter="preset" data-discovery-value="pullback">눌림</button>
                <button class="discovery-filter is-active" type="button" data-discovery-filter="preset" data-discovery-value="trend">추세</button>
                <button class="discovery-filter" type="button" data-discovery-filter="preset" data-discovery-value="rs">RS 리더</button>
                <button class="discovery-filter" type="button" data-discovery-filter="preset" data-discovery-value="holding">보유 건강도</button>
              </div>
              <span id="discoveryPresetHint" class="huke-code">상대강도 · 추세정렬 · 거래량 확인</span>
            </div>
            <div class="discovery-filter-row">
              <strong>검색 범위</strong>
              <div class="discovery-filter-group">
                <span class="huke-code">시장</span>
                <button class="discovery-filter is-active" type="button" data-discovery-filter="market" data-discovery-value="all">ALL</button>
                <button class="discovery-filter" type="button" data-discovery-filter="market" data-discovery-value="kospi">KOSPI</button>
                <button class="discovery-filter" type="button" data-discovery-filter="market" data-discovery-value="kosdaq">KOSDAQ</button>
                <span class="huke-code">차트</span>
                <button class="discovery-filter is-active" type="button" data-discovery-filter="range" data-discovery-value="6m">6M</button>
                <button class="discovery-filter" type="button" data-discovery-filter="range" data-discovery-value="1y">1Y</button>
                <button class="discovery-filter" type="button" data-discovery-filter="range" data-discovery-value="3y">3Y</button>
                <button class="discovery-filter" type="button" data-discovery-filter="range" data-discovery-value="5y">5Y</button>
                <span class="huke-code">후보 수</span>
                <button class="discovery-filter" type="button" data-discovery-filter="limit" data-discovery-value="40">40</button>
                <button class="discovery-filter is-active" type="button" data-discovery-filter="limit" data-discovery-value="100">100</button>
                <button class="discovery-filter" type="button" data-discovery-filter="limit" data-discovery-value="300">300</button>
                <button class="discovery-filter" type="button" data-discovery-filter="limit" data-discovery-value="all">전체</button>
                <span class="huke-code">상승 신호</span>
                <button class="discovery-filter is-active" type="button" data-discovery-filter="signal" data-discovery-value="all">전체</button>
                <button class="discovery-filter" type="button" data-discovery-filter="signal" data-discovery-value="first_up">첫 상승</button>
                <button class="discovery-filter" type="button" data-discovery-filter="signal" data-discovery-value="two_up">2일째</button>
                <button class="discovery-filter" type="button" data-discovery-filter="signal" data-discovery-value="three_fail">3일째</button>
              </div>
              <button id="discoveryRun" class="discovery-action" type="button">발굴·진단 실행</button>
            </div>
            <div class="discovery-filter-row">
              <strong>검색</strong>
              <div class="discovery-filter-group"><input id="discoverySearch" class="discovery-search" type="search" placeholder="종목명/코드/테마"></div>
              <span id="discoveryLatest" class="huke-code">데이터 기준</span>
            </div>
          </div>
          <div class="huke-discovery">
            <div class="huke-subpanel">
              <div class="huke-subbar"><h3>후보 목록</h3><span id="discoveryCount" class="huke-chip">0개</span></div>
              <div id="discoveryList" class="huke-list"></div>
            </div>
            <div class="huke-chart-card">
              <div class="huke-subbar" style="padding:0 0 10px; border:0; flex-wrap:wrap; gap:8px;">
                <h3 id="discoveryTitle">-</h3>
                <span id="discoveryMeta" class="huke-chip">기준</span>
                <div class="chart-actions" style="flex:1 1 auto;">
                  <div class="chart-check-row">
                    <label class="chart-check"><input id="discChartLogScale" type="checkbox" /> 로그축</label>
                    <label class="chart-check"><input id="discChartCrosshair" type="checkbox" checked /> 마우스값</label>
                    <label class="chart-check"><input id="discChartVolume" type="checkbox" checked /> 거래량</label>
                  </div>
                  <div class="chart-controls">
                    <div id="discChartMaMenu" class="chart-ma-menu">
                      <button id="discChartMaMenuButton" class="chart-ma-button" type="button" aria-haspopup="true" aria-expanded="false"><span>이평선</span></button>
                      <div id="discChartMaOptions" class="chart-ma-options hidden" role="menu">
                        <div class="chart-ma-row"><label class="chart-check"><input id="discChartMA3" type="checkbox" /> MA3</label><input id="discChartMAColor3" class="ma-color-input" type="color" value="#fb7185" aria-label="MA3 색상" /></div>
                        <div class="chart-ma-row"><label class="chart-check"><input id="discChartMA5" type="checkbox" checked /> MA5</label><input id="discChartMAColor5" class="ma-color-input" type="color" value="#facc15" aria-label="MA5 색상" /></div>
                        <div class="chart-ma-row"><label class="chart-check"><input id="discChartMA10" type="checkbox" /> MA10</label><input id="discChartMAColor10" class="ma-color-input" type="color" value="#34d399" aria-label="MA10 색상" /></div>
                        <div class="chart-ma-row"><label class="chart-check"><input id="discChartMA20" type="checkbox" checked /> MA20</label><input id="discChartMAColor20" class="ma-color-input" type="color" value="#60a5fa" aria-label="MA20 색상" /></div>
                        <div class="chart-ma-row"><label class="chart-check"><input id="discChartMA50" type="checkbox" /> MA50</label><input id="discChartMAColor50" class="ma-color-input" type="color" value="#f97316" aria-label="MA50 색상" /></div>
                        <div class="chart-ma-row"><label class="chart-check"><input id="discChartMA60" type="checkbox" checked /> MA60</label><input id="discChartMAColor60" class="ma-color-input" type="color" value="#c084fc" aria-label="MA60 색상" /></div>
                        <div class="chart-ma-row"><label class="chart-check"><input id="discChartMA120" type="checkbox" /> MA120</label><input id="discChartMAColor120" class="ma-color-input" type="color" value="#22d3ee" aria-label="MA120 색상" /></div>
                        <div class="chart-ma-row"><label class="chart-check"><input id="discChartMA200" type="checkbox" /> MA200</label><input id="discChartMAColor200" class="ma-color-input" type="color" value="#e879f9" aria-label="MA200 색상" /></div>
                        <div class="chart-ma-row"><label class="chart-check"><input id="discChartMA244" type="checkbox" /> MA244</label><input id="discChartMAColor244" class="ma-color-input" type="color" value="#a3e635" aria-label="MA244 색상" /></div>
                      </div>
                    </div>
                    <div id="discChartIndMenu" class="chart-ma-menu">
                      <button id="discChartIndMenuButton" class="chart-ma-button" type="button" aria-haspopup="true" aria-expanded="false"><span>지표</span></button>
                      <div id="discChartIndOptions" class="chart-ma-options hidden" role="menu" aria-label="보조지표">
                        <div class="chart-ma-row"><label class="chart-check"><input id="discChartIndBollinger" type="checkbox" /> 볼린저밴드(20,2)</label><input id="discChartIndColorBollinger" class="ma-color-input" type="color" value="#38bdf8" aria-label="볼린저 색상" /></div>
                        <div class="chart-ma-row"><label class="chart-check"><input id="discChartIndRsi" type="checkbox" /> RSI(14)</label><input id="discChartIndColorRsi" class="ma-color-input" type="color" value="#f59e0b" aria-label="RSI 색상" /></div>
                        <div class="chart-ma-row"><label class="chart-check"><input id="discChartIndMacd" type="checkbox" /> MACD(12,26,9)</label><input id="discChartIndColorMacd" class="ma-color-input" type="color" value="#22d3ee" aria-label="MACD 색상" /></div>
                        <div class="chart-ma-row"><label class="chart-check"><input id="discChartIndStoch" type="checkbox" /> 스토캐스틱(14,3)</label><input id="discChartIndColorStoch" class="ma-color-input" type="color" value="#a78bfa" aria-label="스토캐스틱 색상" /></div>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
              <canvas id="hukePreviewChart"></canvas>
              <div class="discovery-legend">
                <span style="--legend-color:#2dd4bf">종가선</span>
                <span style="--legend-color:#fbbf24">MA20</span>
                <span style="--legend-color:#60a5fa">MA60</span>
                <span style="--legend-color:#a78bfa">MA120</span>
                <span style="--legend-color:#fb7185">저항/이탈</span>
              </div>
              <div class="discovery-chart-meta">
                <div class="discovery-mini-card"><strong>수급 확인</strong><span id="discoverySupply">수급 확인 필요</span></div>
                <div class="discovery-mini-card"><strong>프로그램 확인</strong><span id="discoveryProgram">프로그램 흐름 확인</span></div>
                <div class="discovery-mini-card"><strong>시장 비교</strong><span id="discoveryMarketCompare">KOSPI 비교</span></div>
              </div>
              <div class="discovery-actions">
                <button id="discoveryAnalyze" class="discovery-action" type="button">홈에서 분석</button>
                <button id="discoveryCopyToHome" class="discovery-action" type="button">검색창으로 보내기</button>
              </div>
            </div>
            <div class="huke-subpanel">
              <div class="huke-subbar"><h3>조건 통과 근거</h3><span id="conditionQuality" class="huke-chip">양호</span></div>
              <div id="conditionEvidence"></div>
            </div>
          </div>
        </div>
      </section>

      <section class="huke-view" data-terminal-view="chart">
        <div class="huke-panel chart-condition-panel">
          <div class="huke-section-head">
            <div>
              <h2>차트 조건 검색</h2>
            </div>
            <div class="chart-condition-toggle">
              <button class="chart-filter is-active" type="button" data-chart-operator="and">모두 충족</button>
              <button class="chart-filter" type="button" data-chart-operator="or">일부 충족</button>
              <button class="chart-filter" type="button" data-chart-operator="score">점수순</button>
            </div>
          </div>
          <div class="chart-condition-top">
            <div class="chart-condition-row">
              <strong>매매 관점</strong>
              <div class="chart-filter-group">
                <button class="chart-filter" type="button" data-chart-filter="style" data-chart-value="short">단기 스윙</button>
                <button class="chart-filter is-active" type="button" data-chart-filter="style" data-chart-value="mid">중기 추세</button>
                <button class="chart-filter" type="button" data-chart-filter="style" data-chart-value="long">장기 리더십</button>
              </div>
              <span id="chartConditionHint" class="huke-code">상대강도 3/6/12M · 추세 50/150/200D</span>
            </div>
            <div class="chart-condition-row">
              <strong>검색 기준</strong>
              <div class="chart-filter-group">
                <span class="huke-code">차트 봉</span>
                <button class="chart-filter is-active" type="button" data-chart-filter="candle" data-chart-value="daily">일봉</button>
                <button class="chart-filter" type="button" data-chart-filter="candle" data-chart-value="weekly">주봉</button>
                <span class="huke-code">분석 날짜</span>
                <button class="chart-filter is-active" type="button" data-chart-filter="basis" data-chart-value="today">오늘</button>
                <span class="huke-code">시장</span>
                <button class="chart-filter is-active" type="button" data-chart-filter="market" data-chart-value="kospi">KOSPI</button>
                <button class="chart-filter" type="button" data-chart-filter="market" data-chart-value="kosdaq">KOSDAQ</button>
                <button class="chart-filter" type="button" data-chart-filter="market" data-chart-value="all">ALL</button>
              </div>
              <span id="chartConditionScope" class="huke-code">KOSPI · 일봉 · 오늘</span>
            </div>
            <div id="conditionBuilder" class="condition-builder"></div>
            <div class="chart-selected-strip">
              <strong>선택한 조건</strong>
              <div id="selectedConditions" class="huke-tools"></div>
            </div>
          </div>
        </div>
        <div class="chart-workspace">
          <section class="chart-result-panel">
            <div class="chart-result-head">
              <div><h3>조건 통과 후보</h3><span id="chartResultLabel" class="huke-code">후보 목록</span></div>
              <span id="chartResultBadge" class="huke-chip">0개</span>
            </div>
            <div class="chart-result-stats">
              <div class="chart-result-stat"><span>분석 완료</span><strong id="chartAnalyzed">0</strong></div>
              <div class="chart-result-stat"><span>조건 통과</span><strong id="chartPassed">0</strong></div>
              <div class="chart-result-stat"><span>최고 점수</span><strong id="chartBest">0</strong></div>
              <div class="chart-result-stat"><span>제외된 종목</span><strong id="chartExcluded">0</strong></div>
            </div>
            <div id="chartConditionResults" class="chart-result-list"></div>
          </section>
          <section class="chart-preview-panel">
            <div class="chart-preview-head">
              <div>
                <h3 id="chartConditionTitle">-</h3>
                <span id="chartConditionMeta" class="huke-code">후보 없음</span>
              </div>
              <div class="chart-range-tabs">
                <button class="chart-range-tab" type="button" data-chart-filter="range" data-chart-value="1m">1M</button>
                <button class="chart-range-tab is-active" type="button" data-chart-filter="range" data-chart-value="3m">3M</button>
                <button class="chart-range-tab" type="button" data-chart-filter="range" data-chart-value="6m">6M</button>
                <button class="chart-range-tab" type="button" data-chart-filter="range" data-chart-value="1y">1Y</button>
                <button class="chart-range-tab" type="button" data-chart-filter="range" data-chart-value="3y">3Y</button>
                <button class="chart-range-tab" type="button" data-chart-filter="range" data-chart-value="5y">5Y</button>
                <button class="chart-range-tab" type="button" data-chart-filter="range" data-chart-value="10y">10Y</button>
                <button class="chart-range-tab" type="button" data-chart-filter="range" data-chart-value="20y">20Y</button>
              </div>
            </div>
            <div class="chart-actions" style="flex:1 1 auto; margin:6px 0 8px;">
              <div class="chart-check-row">
                <label class="chart-check"><input id="caChartLogScale" type="checkbox" /> 로그축</label>
                <label class="chart-check"><input id="caChartCrosshair" type="checkbox" checked /> 마우스값</label>
                <label class="chart-check"><input id="caChartVolume" type="checkbox" checked /> 거래량</label>
              </div>
              <div class="chart-controls">
                <div id="caChartMaMenu" class="chart-ma-menu">
                  <button id="caChartMaMenuButton" class="chart-ma-button" type="button" aria-haspopup="true" aria-expanded="false"><span>이평선</span></button>
                  <div id="caChartMaOptions" class="chart-ma-options hidden" role="menu">
                    <div class="chart-ma-row"><label class="chart-check"><input id="caChartMA3" type="checkbox" /> MA3</label><input id="caChartMAColor3" class="ma-color-input" type="color" value="#fb7185" aria-label="MA3 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="caChartMA5" type="checkbox" checked /> MA5</label><input id="caChartMAColor5" class="ma-color-input" type="color" value="#facc15" aria-label="MA5 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="caChartMA10" type="checkbox" /> MA10</label><input id="caChartMAColor10" class="ma-color-input" type="color" value="#34d399" aria-label="MA10 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="caChartMA20" type="checkbox" checked /> MA20</label><input id="caChartMAColor20" class="ma-color-input" type="color" value="#60a5fa" aria-label="MA20 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="caChartMA50" type="checkbox" /> MA50</label><input id="caChartMAColor50" class="ma-color-input" type="color" value="#f97316" aria-label="MA50 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="caChartMA60" type="checkbox" checked /> MA60</label><input id="caChartMAColor60" class="ma-color-input" type="color" value="#c084fc" aria-label="MA60 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="caChartMA120" type="checkbox" /> MA120</label><input id="caChartMAColor120" class="ma-color-input" type="color" value="#22d3ee" aria-label="MA120 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="caChartMA200" type="checkbox" /> MA200</label><input id="caChartMAColor200" class="ma-color-input" type="color" value="#e879f9" aria-label="MA200 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="caChartMA244" type="checkbox" /> MA244</label><input id="caChartMAColor244" class="ma-color-input" type="color" value="#a3e635" aria-label="MA244 색상" /></div>
                  </div>
                </div>
                <div id="caChartIndMenu" class="chart-ma-menu">
                  <button id="caChartIndMenuButton" class="chart-ma-button" type="button" aria-haspopup="true" aria-expanded="false"><span>지표</span></button>
                  <div id="caChartIndOptions" class="chart-ma-options hidden" role="menu" aria-label="보조지표">
                    <div class="chart-ma-row"><label class="chart-check"><input id="caChartIndBollinger" type="checkbox" /> 볼린저밴드(20,2)</label><input id="caChartIndColorBollinger" class="ma-color-input" type="color" value="#38bdf8" aria-label="볼린저 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="caChartIndRsi" type="checkbox" /> RSI(14)</label><input id="caChartIndColorRsi" class="ma-color-input" type="color" value="#f59e0b" aria-label="RSI 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="caChartIndMacd" type="checkbox" /> MACD(12,26,9)</label><input id="caChartIndColorMacd" class="ma-color-input" type="color" value="#22d3ee" aria-label="MACD 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="caChartIndStoch" type="checkbox" /> 스토캐스틱(14,3)</label><input id="caChartIndColorStoch" class="ma-color-input" type="color" value="#a78bfa" aria-label="스토캐스틱 색상" /></div>
                  </div>
                </div>
              </div>
            </div>
            <div class="condition-chart-wrap"><canvas id="conditionPreviewChart"></canvas></div>
            <div class="chart-preview-legend">
              <span style="--legend-color:#2dd4bf">종가선</span>
              <span style="--legend-color:#e5e7eb">KOSPI 비교</span>
              <span style="--legend-color:#fbbf24">MA20</span>
              <span style="--legend-color:#60a5fa">MA60</span>
              <span style="--legend-color:#a78bfa">MA120</span>
              <span style="--legend-color:#fb7185">저항/이탈 기준선</span>
            </div>
            <div class="chart-preview-actions">
              <button id="chartMarketCompare" class="chart-action" type="button">시장 비교</button>
              <button id="chartAnalyzeHome" class="chart-action primary" type="button">홈에서 분석</button>
              <button id="chartCopyToSearch" class="chart-action" type="button">검색창에 올리기</button>
            </div>
            <div class="chart-diagnosis-grid">
              <div class="chart-diagnosis-card"><strong>수급 확인</strong><span id="chartSupplyCheck">수급 확인 필요</span></div>
              <div class="chart-diagnosis-card"><strong>프로그램 확인</strong><span id="chartProgramCheck">프로그램 흐름 확인</span></div>
              <div class="chart-diagnosis-card"><strong>KOSPI 비교</strong><span id="chartMarketCheck">시장 비교 확인</span></div>
            </div>
          </section>
        </div>
      </section>

      <section class="huke-view" data-terminal-view="forecast">
        <div class="huke-panel"><div class="huke-section-head"><div><h2>예측판</h2></div></div><div id="forecastCards" class="huke-card-grid"></div></div>
      </section>
      <section class="huke-view" data-terminal-view="model">
        <div class="huke-panel"><div class="huke-section-head"><div><h2>수학적모델</h2></div></div><div id="modelCards" class="huke-card-grid"></div></div>
      </section>
      <section class="huke-view" data-terminal-view="preferred">
        <div class="huke-panel">
          <div class="huke-section-head">
            <div>
              <h2>우선주</h2>
            </div>
            <span id="preferredMarketBadge" class="huke-chip">KOSPI</span>
          </div>
          <div class="huke-metrics">
            <div class="huke-metric"><div class="k">비교 쌍</div><div id="preferredTotal" class="v">-</div></div>
            <div class="huke-metric"><div class="k">계산 가능</div><div id="preferredCalculable" class="v">-</div></div>
            <div class="huke-metric"><div class="k">괴리 확대</div><div id="preferredExpanded" class="v">-</div></div>
            <div class="huke-metric"><div class="k">자료 부족</div><div id="preferredMissing" class="v">-</div></div>
          </div>
          <div class="huke-subpanel">
            <div class="huke-subbar">
              <h3>보통주·우선주 괴리율</h3>
              <div class="huke-tools">
                <span id="preferredAsOf">기준</span>
                <button id="preferredRefresh" class="huke-filter" type="button">새로고침</button>
              </div>
            </div>
            <div class="preferred-controls">
              <div class="preferred-filter-row">
                <div class="preferred-filter-group">
                  <div class="preferred-filter-title">시장</div>
                  <div class="preferred-button-row">
                    <button class="preferred-filter is-active" type="button" data-preferred-filter="market" data-preferred-value="all">ALL</button>
                    <button class="preferred-filter" type="button" data-preferred-filter="market" data-preferred-value="kospi">KOSPI</button>
                    <button class="preferred-filter" type="button" data-preferred-filter="market" data-preferred-value="kosdaq">KOSDAQ</button>
                  </div>
                </div>
                <div class="preferred-filter-group">
                  <div class="preferred-filter-title">정렬 기준</div>
                  <div class="preferred-button-row">
                    <button class="preferred-filter is-active" type="button" data-preferred-filter="sort" data-preferred-value="gap_delta">평균 대비</button>
                    <button class="preferred-filter" type="button" data-preferred-filter="sort" data-preferred-value="current_gap">현재 괴리</button>
                    <button class="preferred-filter" type="button" data-preferred-filter="sort" data-preferred-value="trading_value">거래대금</button>
                    <button class="preferred-filter" type="button" data-preferred-filter="sort" data-preferred-value="name">이름</button>
                  </div>
                </div>
                <div class="preferred-filter-group">
                  <div class="preferred-filter-title">자료 상태</div>
                  <div class="preferred-button-row">
                    <button class="preferred-filter is-active" type="button" data-preferred-filter="quality" data-preferred-value="all">전체</button>
                    <button class="preferred-filter" type="button" data-preferred-filter="quality" data-preferred-value="good">우량</button>
                    <button class="preferred-filter" type="button" data-preferred-filter="quality" data-preferred-value="watch">주의</button>
                    <button class="preferred-filter" type="button" data-preferred-filter="quality" data-preferred-value="missing">자료 부족</button>
                  </div>
                </div>
                <div class="preferred-filter-group">
                  <div class="preferred-filter-title">괴리 확대폭</div>
                  <div class="preferred-button-row">
                    <button class="preferred-filter is-active" type="button" data-preferred-filter="spread" data-preferred-value="all">전체</button>
                    <button class="preferred-filter" type="button" data-preferred-filter="spread" data-preferred-value="above_avg">평균+</button>
                    <button class="preferred-filter" type="button" data-preferred-filter="spread" data-preferred-value="5p">5%p+</button>
                    <button class="preferred-filter" type="button" data-preferred-filter="spread" data-preferred-value="10p">10%p+</button>
                  </div>
                </div>
                <div class="preferred-filter-group">
                  <div class="preferred-filter-title">거래대금</div>
                  <div class="preferred-button-row">
                    <button class="preferred-filter is-active" type="button" data-preferred-filter="value" data-preferred-value="all">전체</button>
                    <button class="preferred-filter" type="button" data-preferred-filter="value" data-preferred-value="1eok">1억+</button>
                    <button class="preferred-filter" type="button" data-preferred-filter="value" data-preferred-value="10eok">10억+</button>
                  </div>
                </div>
              </div>
              <div class="preferred-search-row">
                <input id="preferredSearch" placeholder="종목명/코드 검색" autocomplete="off" />
                <label class="preferred-check"><input id="preferredShowMissing" type="checkbox" checked /> 자료 부족 항목 표시</label>
              </div>
              <div class="preferred-note">저장된 종목 가격과 일별 기준 평균 괴리율을 비교합니다. 거래대금이 낮거나 동일 거래일이 적은 쌍은 판정에 따로 표시합니다.</div>
            </div>
            <div class="preferred-table-wrap">
              <table class="preferred-table">
                <thead>
                  <tr>
                    <th>순위</th>
                    <th>쌍</th>
                    <th>보통주</th>
                    <th>우선주</th>
                    <th>현재 괴리</th>
                    <th>과거 평균</th>
                    <th>평균 대비</th>
                    <th>거래대금</th>
                    <th>판정</th>
                  </tr>
                </thead>
                <tbody id="preferredRows"></tbody>
              </table>
            </div>
          </div>
          <div id="preferredDetail" class="preferred-detail"></div>
        </div>
      </section>
      <section class="huke-view" data-terminal-view="report">
        <div class="huke-panel"><div class="huke-section-head"><div><h2>보고서</h2></div><span class="huke-chip">LLM 리서치 연결</span></div></div>
      </section>
      <section class="huke-view" data-terminal-view="settings">
        <div class="huke-panel">
          <div class="huke-section-head"><div><h2>설정</h2></div></div>
          <div class="huke-section-head"><div><h3>화면 스타일</h3></div></div>
          <div id="uiThemePicker" class="theme-picker">
            <button class="huke-filter" type="button" data-ui-theme="graphite">그래파이트</button>
            <button class="huke-filter" type="button" data-ui-theme="navy">네이비(기존)</button>
          </div>
          <div id="settingsCards" class="huke-card-grid"></div>
        </div>
      </section>
    </section>

    <section id="legacyHome" class="terminal-home is-active" data-terminal-view="home">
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
          <label for="llmEffort">추론 강도</label>
          <select id="llmEffort">
            <option value="minimal">minimal</option>
            <option value="low" selected>low</option>
            <option value="medium">medium</option>
            <option value="high">high</option>
          </select>
        </div>
        <div>
          <label for="cache">분석 방식</label>
          <select id="cache">
            <option value="false">새로 분석</option>
            <option value="true">저장된 결과 사용</option>
          </select>
        </div>
        <button id="run">검색 및 분석</button>
      </div>
    </section>

    <div id="status" class="panel hidden"></div>

    <section id="result">
      <div class="dashboard-layout">
        <div class="dashboard-main movable-zone" data-move-zone="dashboard-main" data-default-move-order='["market-index-panel","chart-panel","agent-research-panel","debate-panel-wrap","strategy-panel","markdown-report-panel"]'>
          <section id="chartPanel" class="panel chart-panel resizable-box" data-resize-id="chart-panel" data-move-id="chart-panel">
            <div class="chart-top">
              <div class="chart-title">
                <h2>차트</h2>
                <span id="chartSub" class="chart-sub">키움 차트</span>
              </div>
              <div class="chart-actions">
                <div class="chart-check-row" aria-label="차트 체크 설정">
                  <label class="chart-check"><input id="chartLogScale" type="checkbox" /> 로그축</label>
                  <label class="chart-check"><input id="chartCrosshair" type="checkbox" checked /> 마우스값</label>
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
                    <button id="chartMaMenuButton" class="chart-ma-button" type="button" aria-haspopup="true" aria-expanded="false"><span id="chartMaMenuText">이평선</span></button>
                    <div id="chartMaOptions" class="chart-ma-options hidden" role="menu">
                      <div class="chart-ma-row"><label class="chart-check"><input id="chartMA3" type="checkbox" /> MA3</label><input id="chartMAColor3" class="ma-color-input" type="color" value="#fb7185" title="MA3 색상" aria-label="MA3 색상" /></div>
                      <div class="chart-ma-row"><label class="chart-check"><input id="chartMA5" type="checkbox" checked /> MA5</label><input id="chartMAColor5" class="ma-color-input" type="color" value="#facc15" title="MA5 색상" aria-label="MA5 색상" /></div>
                      <div class="chart-ma-row"><label class="chart-check"><input id="chartMA10" type="checkbox" /> MA10</label><input id="chartMAColor10" class="ma-color-input" type="color" value="#34d399" title="MA10 색상" aria-label="MA10 색상" /></div>
                      <div class="chart-ma-row"><label class="chart-check"><input id="chartMA20" type="checkbox" checked /> MA20</label><input id="chartMAColor20" class="ma-color-input" type="color" value="#60a5fa" title="MA20 색상" aria-label="MA20 색상" /></div>
                      <div class="chart-ma-row"><label class="chart-check"><input id="chartMA50" type="checkbox" /> MA50</label><input id="chartMAColor50" class="ma-color-input" type="color" value="#f97316" title="MA50 색상" aria-label="MA50 색상" /></div>
                      <div class="chart-ma-row"><label class="chart-check"><input id="chartMA60" type="checkbox" checked /> MA60</label><input id="chartMAColor60" class="ma-color-input" type="color" value="#c084fc" title="MA60 색상" aria-label="MA60 색상" /></div>
                      <div class="chart-ma-row"><label class="chart-check"><input id="chartMA120" type="checkbox" /> MA120</label><input id="chartMAColor120" class="ma-color-input" type="color" value="#22d3ee" title="MA120 색상" aria-label="MA120 색상" /></div>
                      <div class="chart-ma-row"><label class="chart-check"><input id="chartMA200" type="checkbox" /> MA200</label><input id="chartMAColor200" class="ma-color-input" type="color" value="#e879f9" title="MA200 색상" aria-label="MA200 색상" /></div>
                      <div class="chart-ma-row"><label class="chart-check"><input id="chartMA244" type="checkbox" /> MA244</label><input id="chartMAColor244" class="ma-color-input" type="color" value="#a3e635" title="MA244 색상" aria-label="MA244 색상" /></div>
                    </div>
                  </div>
                  <div id="chartIndMenu" class="chart-ma-menu">
                    <button id="chartIndMenuButton" class="chart-ma-button" type="button" aria-haspopup="true" aria-expanded="false"><span id="chartIndMenuText">지표</span></button>
                    <div id="chartIndOptions" class="chart-ma-options hidden" role="menu" aria-label="보조지표">
                      <div class="chart-ma-row"><label class="chart-check"><input id="chartIndBollinger" type="checkbox" /> 볼린저밴드(20,2)</label><input id="chartIndColorBollinger" class="ma-color-input" type="color" value="#38bdf8" title="볼린저 색상" aria-label="볼린저 색상" /></div>
                      <div class="chart-ma-row"><label class="chart-check"><input id="chartIndRsi" type="checkbox" /> RSI(14)</label><input id="chartIndColorRsi" class="ma-color-input" type="color" value="#f59e0b" title="RSI 색상" aria-label="RSI 색상" /></div>
                      <div class="chart-ma-row"><label class="chart-check"><input id="chartIndMacd" type="checkbox" /> MACD(12,26,9)</label><input id="chartIndColorMacd" class="ma-color-input" type="color" value="#22d3ee" title="MACD 색상" aria-label="MACD 색상" /></div>
                      <div class="chart-ma-row"><label class="chart-check"><input id="chartIndStoch" type="checkbox" /> 스토캐스틱(14,3)</label><input id="chartIndColorStoch" class="ma-color-input" type="color" value="#a78bfa" title="스토캐스틱 색상" aria-label="스토캐스틱 색상" /></div>
                    </div>
                  </div>
                  <div id="chartVisibleMenu" class="chart-select-menu">
                    <button id="chartVisibleMenuButton" class="chart-select-button" type="button" aria-haspopup="true" aria-expanded="false"><span id="chartVisibleMenuText">봉 개수</span></button>
                    <div id="chartVisibleOptions" class="chart-select-options hidden" role="menu" aria-label="차트에 보일 봉 개수">
                      <button class="chart-select-option" type="button" role="menuitemradio" data-visible-count="30">30개</button>
                      <button class="chart-select-option" type="button" role="menuitemradio" data-visible-count="60">60개</button>
                      <button class="chart-select-option" type="button" role="menuitemradio" data-visible-count="120">120개</button>
                      <button class="chart-select-option" type="button" role="menuitemradio" data-visible-count="240">240개</button>
                      <button class="chart-select-option" type="button" role="menuitemradio" data-visible-count="300">300개</button>
                      <button class="chart-select-option" type="button" role="menuitemradio" data-visible-count="600">600개</button>
                      <button class="chart-select-option" type="button" role="menuitemradio" data-visible-count="all">전체</button>
                    </div>
                  </div>
                  <select id="chartVisible" class="hidden" title="차트에 보일 봉 개수" aria-hidden="true" tabindex="-1">
                    <option value="30">30개</option>
                    <option value="60">60개</option>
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
              <div id="priceChartLwc"></div>
              <div id="priceChartLwcLegend" class="price-chart-lwc-legend"></div>
              <div id="chartVolumeResize" class="chart-volume-resize" role="separator" aria-orientation="horizontal" aria-label="거래량 높이 조절" tabindex="0"></div>
              <div id="chartLegend" class="chart-legend"></div>
              <div id="chartTooltip" class="chart-tooltip hidden"></div>
              <div id="chartEmpty" class="chart-empty">차트 데이터 대기 중</div>
            </div>
          </section>

          <section id="marketIndexPanel" class="panel market-index-panel resizable-box" data-resize-id="market-index-panel" data-move-id="market-index-panel">
            <div class="market-index-top">
              <div class="market-index-title">
                <h2>증시 차트</h2>
                <span id="marketIndexStatus" class="market-index-status">코스피200 · 코스닥150 · 나스닥</span>
              </div>
              <form id="marketIndexAddForm" class="market-index-add" autocomplete="off">
                <input id="marketIndexAddInput" type="text" placeholder="이름·티커 입력 (예: 애플, 삼성전자, 코스피)" aria-label="증시 차트 종목·지수 추가" spellcheck="false" />
                <button type="submit" class="chart-action market-index-add-btn">추가</button>
              </form>
              <div class="market-index-controls">
                <label class="chart-check"><input id="marketIndexLogScale" type="checkbox" /> 로그축</label>
                <label class="chart-check"><input id="marketIndexCrosshair" type="checkbox" checked /> 마우스값</label>
                <label class="chart-check"><input id="marketIndexVolume" type="checkbox" checked /> 거래량</label>
                <label class="market-index-picker" for="marketIndexPeriodSelect">
                  주기
                  <select id="marketIndexPeriodSelect">
                    <option value="minute">분</option>
                    <option value="daily" selected>일</option>
                    <option value="weekly">주</option>
                    <option value="monthly">월</option>
                  </select>
                </label>
                <label class="market-index-picker" for="marketIndexScopeSelect">
                  간격
                  <select id="marketIndexScopeSelect"></select>
                </label>
                <select id="marketIndexIntervalSelect" class="hidden" title="증시 봉 선택" aria-hidden="true" tabindex="-1">
                  <option value="1m">1분봉</option>
                  <option value="5m">5분봉</option>
                  <option value="15m">15분봉</option>
                  <option value="60m">60분봉</option>
                  <option value="1d" selected>일봉</option>
                  <option value="1wk">주봉</option>
                  <option value="1mo">월봉</option>
                </select>
                <div id="marketIndexMaMenu" class="chart-ma-menu">
                  <button id="marketIndexMaMenuButton" class="chart-ma-button" type="button" aria-haspopup="true" aria-expanded="false"><span id="marketIndexMaMenuText">이평선</span></button>
                  <div id="marketIndexMaOptions" class="chart-ma-options hidden" role="menu">
                    <div class="chart-ma-row"><label class="chart-check"><input id="marketIndexMA3" type="checkbox" /> MA3</label><input id="marketIndexMAColor3" class="ma-color-input" type="color" value="#fb7185" title="MA3 색상" aria-label="MA3 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="marketIndexMA5" type="checkbox" checked /> MA5</label><input id="marketIndexMAColor5" class="ma-color-input" type="color" value="#facc15" title="MA5 색상" aria-label="MA5 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="marketIndexMA10" type="checkbox" /> MA10</label><input id="marketIndexMAColor10" class="ma-color-input" type="color" value="#34d399" title="MA10 색상" aria-label="MA10 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="marketIndexMA20" type="checkbox" checked /> MA20</label><input id="marketIndexMAColor20" class="ma-color-input" type="color" value="#60a5fa" title="MA20 색상" aria-label="MA20 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="marketIndexMA50" type="checkbox" /> MA50</label><input id="marketIndexMAColor50" class="ma-color-input" type="color" value="#f97316" title="MA50 색상" aria-label="MA50 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="marketIndexMA60" type="checkbox" checked /> MA60</label><input id="marketIndexMAColor60" class="ma-color-input" type="color" value="#c084fc" title="MA60 색상" aria-label="MA60 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="marketIndexMA120" type="checkbox" /> MA120</label><input id="marketIndexMAColor120" class="ma-color-input" type="color" value="#22d3ee" title="MA120 색상" aria-label="MA120 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="marketIndexMA200" type="checkbox" /> MA200</label><input id="marketIndexMAColor200" class="ma-color-input" type="color" value="#e879f9" title="MA200 색상" aria-label="MA200 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="marketIndexMA244" type="checkbox" /> MA244</label><input id="marketIndexMAColor244" class="ma-color-input" type="color" value="#a3e635" title="MA244 색상" aria-label="MA244 색상" /></div>
                  </div>
                </div>
                <div id="marketIndexIndMenu" class="chart-ma-menu">
                  <button id="marketIndexIndMenuButton" class="chart-ma-button" type="button" aria-haspopup="true" aria-expanded="false"><span id="marketIndexIndMenuText">지표</span></button>
                  <div id="marketIndexIndOptions" class="chart-ma-options hidden" role="menu" aria-label="보조지표">
                    <div class="chart-ma-row"><label class="chart-check"><input id="marketIndexIndBollinger" type="checkbox" /> 볼린저밴드(20,2)</label><input id="marketIndexIndColorBollinger" class="ma-color-input" type="color" value="#38bdf8" title="볼린저 색상" aria-label="볼린저 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="marketIndexIndRsi" type="checkbox" /> RSI(14)</label><input id="marketIndexIndColorRsi" class="ma-color-input" type="color" value="#f59e0b" title="RSI 색상" aria-label="RSI 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="marketIndexIndMacd" type="checkbox" /> MACD(12,26,9)</label><input id="marketIndexIndColorMacd" class="ma-color-input" type="color" value="#22d3ee" title="MACD 색상" aria-label="MACD 색상" /></div>
                    <div class="chart-ma-row"><label class="chart-check"><input id="marketIndexIndStoch" type="checkbox" /> 스토캐스틱(14,3)</label><input id="marketIndexIndColorStoch" class="ma-color-input" type="color" value="#a78bfa" title="스토캐스틱 색상" aria-label="스토캐스틱 색상" /></div>
                  </div>
                </div>
                <div id="marketIndexVisibleMenu" class="chart-select-menu">
                  <button id="marketIndexVisibleMenuButton" class="chart-select-button" type="button" aria-haspopup="true" aria-expanded="false"><span id="marketIndexVisibleMenuText">봉 개수</span></button>
                  <div id="marketIndexVisibleOptions" class="chart-select-options hidden" role="menu" aria-label="증시 차트에 보일 봉 개수">
                    <button class="chart-select-option" type="button" role="menuitemradio" data-market-visible-count="30">30개</button>
                    <button class="chart-select-option" type="button" role="menuitemradio" data-market-visible-count="60">60개</button>
                    <button class="chart-select-option" type="button" role="menuitemradio" data-market-visible-count="120">120개</button>
                    <button class="chart-select-option" type="button" role="menuitemradio" data-market-visible-count="240">240개</button>
                    <button class="chart-select-option" type="button" role="menuitemradio" data-market-visible-count="300">300개</button>
                    <button class="chart-select-option" type="button" role="menuitemradio" data-market-visible-count="600">600개</button>
                    <button class="chart-select-option" type="button" role="menuitemradio" data-market-visible-count="all">전체</button>
                  </div>
                </div>
                <select id="marketIndexVisible" class="hidden" title="증시 차트에 보일 봉 개수" aria-hidden="true" tabindex="-1">
                  <option value="30">30개</option>
                  <option value="60">60개</option>
                  <option value="120">120개</option>
                  <option value="240">240개</option>
                  <option value="300" selected>300개</option>
                  <option value="600">600개</option>
                  <option value="all">전체</option>
                </select>
              </div>
            </div>
            <div class="market-index-grid">
              <article class="market-index-card" data-index-id="kospi" role="button" tabindex="0" aria-pressed="true" aria-label="코스피200 증시차트 설정">
                <div class="market-index-head">
                  <div>
                    <div class="market-index-name">코스피200</div>
                    <div id="kospiMeta" class="market-index-status">KRX:KOSPI200</div>
                  </div>
                  <div>
                    <div id="kospiValue" class="market-index-value">-</div>
                    <div id="kospiChange" class="market-index-change neutral">-</div>
                  </div>
                </div>
                <div class="market-index-canvas-wrap">
                  <canvas id="kospiIndexChart"></canvas>
                  <div id="kospiIndexTooltip" class="chart-tooltip market-index-tooltip hidden"></div>
                  <div id="kospiEmpty" class="market-index-empty">차트 대기 중</div>
                </div>
              </article>
              <article class="market-index-card" data-index-id="kosdaq" role="button" tabindex="0" aria-pressed="false" aria-label="코스닥150 증시차트 설정">
                <div class="market-index-head">
                  <div>
                    <div class="market-index-name">코스닥150</div>
                    <div id="kosdaqMeta" class="market-index-status">KRX:KOSDAQ150</div>
                  </div>
                  <div>
                    <div id="kosdaqValue" class="market-index-value">-</div>
                    <div id="kosdaqChange" class="market-index-change neutral">-</div>
                  </div>
                </div>
                <div class="market-index-canvas-wrap">
                  <canvas id="kosdaqIndexChart"></canvas>
                  <div id="kosdaqIndexTooltip" class="chart-tooltip market-index-tooltip hidden"></div>
                  <div id="kosdaqEmpty" class="market-index-empty">차트 대기 중</div>
                </div>
              </article>
              <article class="market-index-card" data-index-id="nasdaq" role="button" tabindex="0" aria-pressed="false" aria-label="나스닥 증시차트 설정">
                <div class="market-index-head">
                  <div>
                    <div class="market-index-name">나스닥</div>
                    <div id="nasdaqMeta" class="market-index-status">NASDAQ:IXIC</div>
                  </div>
                  <div>
                    <div id="nasdaqValue" class="market-index-value">-</div>
                    <div id="nasdaqChange" class="market-index-change neutral">-</div>
                  </div>
                </div>
                <div class="market-index-canvas-wrap">
                  <canvas id="nasdaqIndexChart"></canvas>
                  <div id="nasdaqIndexTooltip" class="chart-tooltip market-index-tooltip hidden"></div>
                  <div id="nasdaqEmpty" class="market-index-empty">차트 대기 중</div>
                </div>
              </article>
            </div>
          </section>

          <section class="panel agent-research-panel" data-move-id="agent-research-panel">
            <div class="section-title">
              <h2>에이전트 리서치</h2>
            </div>
            <div id="agentSections" class="agent-section-grid movable-zone" data-move-zone="agent-sections"></div>
          </section>

          <section class="panel debate-panel-wrap" data-move-id="debate-panel-wrap">
            <div class="section-title">
              <h2>찬반 토론 / 1차 결론</h2>
            </div>
            <div id="debatePanel" class="decision-grid movable-zone" data-move-zone="debate-panel"></div>
          </section>

          <section class="panel resizable-box" data-resize-id="strategy-panel" data-move-id="strategy-panel">
            <div class="section-title">
              <h2>매매 기법</h2>
            </div>
            <div class="table-wrap">
              <table class="strategy-rules-table">
                <thead>
                  <tr>
                    <th>기법</th>
                    <th>판정</th>
                    <th>부합 점수</th>
                    <th>충족 신호</th>
                    <th>리스크·다음 확인</th>
                    <th>진입 조건</th>
                    <th>청산 조건</th>
                  </tr>
                </thead>
                <tbody id="rules"></tbody>
              </table>
            </div>
          </section>

          <details class="panel report-disclosure resizable-box" data-resize-id="markdown-report-panel" data-move-id="markdown-report-panel">
            <summary><span>전체 리포트</span></summary>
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
              </div>
            </div>
            <div class="section-title">
              <h2>요약</h2>
              <span id="symbol" class="hint"></span>
            </div>
            <div class="summary-stack movable-zone" data-move-zone="summary-stack">
              <div id="briefSummary" class="brief-summary hidden resizable-box" data-resize-id="brief-summary" data-move-id="brief-summary">
                <div class="section-title"><h2>정리</h2></div>
                <div id="summary"></div>
              </div>
              <div class="cards summary-cards movable-zone" data-move-zone="summary-cards" data-move-id="summary-cards-group">
                <div class="card resizable-box resizable-card" data-resize-id="summary-rating-card" data-move-id="summary-rating-card"><div class="k">최종 등급</div><div id="rating" class="v">-</div></div>
                <div class="card resizable-box resizable-card" data-resize-id="summary-risk-card" data-move-id="summary-risk-card"><div class="k">위험도</div><div id="risk" class="v">-</div></div>
              </div>
              <div class="supply-section" data-move-id="supply-section">
                <div class="section-title" style="margin-top:0; margin-bottom:8px;">
                  <h2>수급</h2>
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

          <section class="panel resizable-box" data-resize-id="evidence-panel" data-move-id="evidence-panel">
            <div class="section-title"><h2>핵심 근거</h2></div>
            <ul id="evidence"></ul>
          </section>
          <section class="panel resizable-box" data-resize-id="risks-panel" data-move-id="risks-panel">
            <div class="section-title"><h2>핵심 리스크</h2></div>
            <ul id="risks"></ul>
          </section>

          <section class="panel resizable-box" data-resize-id="related-stocks-panel" data-move-id="related-stocks-panel">
            <div class="section-title">
              <h2>관련주 맵</h2>
            </div>
            <div id="relatedStocks" class="decision-grid movable-zone" data-move-zone="related-stocks"></div>
          </section>

          <section class="panel resizable-box" data-resize-id="trader-scenario-panel" data-move-id="trader-scenario-panel">
            <div class="section-title">
              <h2>조건부 매매 시나리오</h2>
            </div>
            <div id="traderScenario" class="scenario-grid movable-zone" data-move-zone="trader-scenario"></div>
          </section>

          <section class="panel resizable-box" data-resize-id="risk-review-panel" data-move-id="risk-review-panel">
            <div class="section-title">
              <h2>리스크 검토</h2>
            </div>
            <div id="riskReviews" class="decision-grid movable-zone" data-move-zone="risk-reviews"></div>
          </section>
        </aside>
      </div>
    </section>
    </section>
  </main>
  <script>
    const $ = (id) => document.getElementById(id);
    function setTerminalSearchValue(value) {
      const input = $("terminalSearch");
      if (input) input.value = value || "";
    }
    function terminalQueryText() {
      const input = $("terminalSearch");
      if (input) return input.value || "";
      return $("query") ? $("query").value || "" : "";
    }
    const runBtn = $("run");
    const statusBox = $("status");
    const resultBox = $("result");
    const hukeState = {
      payload: null,
      tab: "home",
      flowSide: "buy",
      flow: {period: "20d", side: "buy", sort: "quantity", search: "", investor: "foreign", basis: "amount", includeProducts: false, theme: "", detailCode: "", detailName: "", chartCode: ""},
      flowPeriodTouched: false,
      industryFlow: {market: "kospi", unit: "amount", exchange: "unified", period: "1d", start: "", end: "", search: "", payload: null, loading: false},
      activeCandidate: 0,
      selectedTheme: "",
      themeChart: {code: "", name: "", loading: false, error: "", row: null, chart: null},
      themeSort: "hot",
      themeView: "map",
      themeGroup: "sector",
      themeSize: "amount",
      themeColor: "pct",
      selectedConditions: new Set(["추세강도"]),
      discovery: {mode: "scan", preset: "trend", market: "all", range: "6m", limit: "100", signal: "all", search: "", selectedCode: ""},
      chartAnalysis: {style: "mid", candle: "daily", basis: "today", market: "kospi", range: "3m", operator: "and", selectedCode: ""},
      preferred: {market: "all", sort: "gap_delta", quality: "all", spread: "all", value: "all", search: "", showMissing: true, selectedCode: ""}
    };
    const UI_THEME_KEY = "krStockAgent.uiTheme";
    const themeOrderKey = "krStockAgent.themeOrder";
    const themeSortKey = "krStockAgent.themeSort";
    const themeViewKey = "krStockAgent.themeView";
    const themeGroupKey = "krStockAgent.themeGroup";
    const themeSizeKey = "krStockAgent.themeSize";
    const themeColorKey = "krStockAgent.themeColor";
    const themeRealtimeIntervalMs = 60000;   // 활성(선택) 테마 등락률/거래대금 갱신 주기 = 60초
    const themeSweepIntervalMs = 300000;     // 전체 테마 한 바퀴(시세 sweep) + 수급 재조회 = 5분
    const THEME_QUOTE_READY_RATIO = 0.8; // 박스 숫자를 진짜로 보여주기 위한 최소 시세 커버리지
    const themeQuoteInFlight = new Set();
    const themeQuoteHydratedKeys = new Set();
    let themeRealtimeTimer = null;
    let themeSweepTimer = null;
    let themeRealtimeRefreshing = false;
    let themeSweepRunning = false;
    let themePrefetchRunning = false;
    let themePrefetchLastTs = 0;
    let themeMapReloading = false;
    let themeDragSource = null;
    let themeDragMoved = false;
    let themeDragSuppressClickUntil = 0;
    let themePointerDrag = null;
    let themeStockChartRequestId = 0;
    const terminalTabOrderKey = "krStockAgent.terminalTabOrder";
    let terminalTabDrag = null;
    let terminalTabDragMoved = false;
    let terminalTabDragSuppressClickUntil = 0;
    const discoveryPreviewChartCache = new Map();
    const discoveryPreviewChartInFlight = new Set();
    function applyUiTheme(theme) {
      const value = theme === "navy" ? "navy" : "graphite";
      if (value === "navy") document.body.dataset.theme = "navy";
      else delete document.body.dataset.theme;
      document.querySelectorAll("[data-ui-theme]").forEach(btn => btn.classList.toggle("is-active", btn.dataset.uiTheme === value));
      try { localStorage.setItem(UI_THEME_KEY, value); } catch (_) {}
    }
    try { applyUiTheme(localStorage.getItem(UI_THEME_KEY)); } catch (_) { applyUiTheme("graphite"); }
    document.querySelectorAll("[data-ui-theme]").forEach(btn => {
      btn.addEventListener("click", () => applyUiTheme(btn.dataset.uiTheme));
    });
    function normalizeThemeSort(value) {
      const text = String(value || "").trim();
      return ["hot", "amount", "pct", "count", "manual"].includes(text) ? text : "hot";
    }
    function normalizeThemeGroup(value) {
      const text = String(value || "").trim();
      return text === "business" ? "business" : "sector";
    }
    try {
      hukeState.themeSort = normalizeThemeSort(localStorage.getItem(themeSortKey));
      hukeState.themeView = localStorage.getItem(themeViewKey) || "map";
      hukeState.themeGroup = normalizeThemeGroup(localStorage.getItem(themeGroupKey));
      hukeState.themeSize = localStorage.getItem(themeSizeKey) || "amount";
      hukeState.themeColor = localStorage.getItem(themeColorKey) || "pct";
    } catch (_) {}

    function hukeFormatNumber(value) {
      const n = Number(value);
      return Number.isFinite(n) ? Math.round(n).toLocaleString("ko-KR") : "-";
    }
    function hukeFormatSigned(value, suffix = "") {
      const n = Number(value);
      if (!Number.isFinite(n)) return "-";
      return `${n > 0 ? "+" : ""}${Math.round(n).toLocaleString("ko-KR")}${suffix}`;
    }
    function hukeFormatPct(value) {
      const n = Number(value);
      return Number.isFinite(n) ? `${n > 0 ? "+" : ""}${n.toFixed(2)}%` : "-";
    }
    function hukeAmount(value) {
      const n = Number(value);
      if (!Number.isFinite(n)) return "-";
      return `${n.toLocaleString("ko-KR", {maximumFractionDigits: 1})}억`;
    }
    function hukeMarketCap(value) {
      // 시가총액(억 단위 입력)을 조/억으로 읽기 쉽게 포맷한다.
      const n = Number(value);
      if (!Number.isFinite(n) || n <= 0) return "";
      if (n >= 10000) {
        const jo = n / 10000;
        return `${jo.toLocaleString("ko-KR", {maximumFractionDigits: jo >= 100 ? 0 : 1})}조`;
      }
      return `${Math.round(n).toLocaleString("ko-KR")}억`;
    }
    function readThemeOrder() {
      try {
        const parsed = JSON.parse(localStorage.getItem(themeOrderKey) || "[]");
        return Array.isArray(parsed) ? parsed.filter(Boolean).map(String) : [];
      } catch (_) {
        return [];
      }
    }
    function writeThemeOrder(order) {
      try { localStorage.setItem(themeOrderKey, JSON.stringify(order)); } catch (_) {}
    }
    function writeThemeSort(sort) {
      try { localStorage.setItem(themeSortKey, sort); } catch (_) {}
    }
    function writeThemeDisplayState() {
      try {
        localStorage.setItem(themeViewKey, hukeState.themeView || "map");
        localStorage.setItem(themeGroupKey, hukeState.themeGroup || "sector");
        localStorage.setItem(themeSizeKey, hukeState.themeSize || "amount");
        localStorage.setItem(themeColorKey, hukeState.themeColor || "pct");
      } catch (_) {}
    }
    function updateThemeSortButtons() {
      document.querySelectorAll("[data-theme-sort]").forEach(button => {
        button.classList.toggle("is-active", button.dataset.themeSort === hukeState.themeSort);
      });
      document.querySelectorAll("[data-theme-view]").forEach(button => {
        button.classList.toggle("is-active", button.dataset.themeView === hukeState.themeView);
      });
      document.querySelectorAll("[data-theme-group]").forEach(button => {
        button.classList.toggle("is-active", button.dataset.themeGroup === hukeState.themeGroup);
      });
      document.querySelectorAll("[data-theme-size]").forEach(button => {
        button.classList.toggle("is-active", button.dataset.themeSize === hukeState.themeSize);
      });
      document.querySelectorAll("[data-theme-color]").forEach(button => {
        button.classList.toggle("is-active", button.dataset.themeColor === hukeState.themeColor);
      });
      updateFlowDropdownLabels();  // 테마 드롭다운 트리거 라벨을 선택값으로 동기화(수급 드롭다운과 공용).
    }
    function themeAmountChange(row) {
      const pct = Number(row.pct) || 0;
      const amount = Number(row.amount) || 0;
      const up = Number(row.up) || 0;
      const down = Number(row.down) || 0;
      const breadth = up + down > 0 ? ((up - down) / (up + down)) * 18 : 0;
      return (pct * 3.2) + Math.min(28, amount / 8) + breadth;
    }
    function themeVolumeChange(row) {
      const pct = Number(row.pct) || 0;
      const amount = Number(row.amount) || 0;
      const count = Math.max(1, Number(row.count) || 1);
      return (pct * 2.4) + Math.min(34, amount / Math.sqrt(count));
    }
    function themeNewHighScore(row) {
      const pct = Number(row.pct) || 0;
      const amount = Number(row.amount) || 0;
      const up = Number(row.up) || 0;
      const down = Number(row.down) || 0;
      const breadth = up + down > 0 ? (up / (up + down)) * 20 : 8;
      return Math.max(0, Math.min(100, 58 + pct * 3.2 + Math.min(14, amount / 15) + breadth));
    }
    function themeRelativeStrength(row) {
      const kospiProxy = 0.35;
      return (Number(row.pct) || 0) - kospiProxy;
    }
    function themeHotScore(row) {
      const pct = Number(row.pct) || 0;
      const amount = Math.max(0, Number(row.amount) || 0);
      const up = Math.max(0, Number(row.up) || 0);
      const down = Math.max(0, Number(row.down) || 0);
      const breadthTotal = up + down;
      const breadth = breadthTotal > 0 ? ((up - down) / breadthTotal) * 18 : 0;
      const liquidity = Math.min(38, Math.log10(amount + 1) * 9.5);
      const momentum = pct * 14;
      const participation = Math.min(14, Math.sqrt(up) * 2.4);
      return momentum + liquidity + breadth + participation;
    }
    function hasThemeNumber(row, key) {
      return Number.isFinite(Number(row?.[key]));
    }
    function isThemeRowQuoted(row) {
      // seed/placeholder(하드코딩 pct, quote_status 없음)와 실제 조회된 시세를 구분 — 실시세만 verified.
      return String(row && row.quote_status) === "verified";
    }
    function themeMetricAvailable(row, metric = hukeState.themeSize) {
      if (["amount", "amount20"].includes(metric)) return hasThemeNumber(row, "amount");
      if (["amountChange", "volumeChange"].includes(metric)) return hasThemeNumber(row, "amount") && hasThemeNumber(row, "pct");
      return hasThemeNumber(row, "amount");
    }
    function themeColorAvailable(row, metric = hukeState.themeColor) {
      if (metric === "newHigh") return hasThemeNumber(row, "amount") && hasThemeNumber(row, "pct");
      if (metric === "amountChange") return hasThemeNumber(row, "amount") && hasThemeNumber(row, "pct");
      return hasThemeNumber(row, "pct");
    }
    function themeMetricValue(row, metric = hukeState.themeSize) {
      if (!themeMetricAvailable(row, metric)) return 0.1;
      if (metric === "amount20") return (Number(row.amount) || 0) * 20;
      if (metric === "amountChange") return Math.max(0.1, themeAmountChange(row) + 25);
      if (metric === "volumeChange") return Math.max(0.1, themeVolumeChange(row) + 25);
      return Math.max(0.1, Number(row.amount) || 0);
    }
    function themeColorValue(row, metric = hukeState.themeColor) {
      if (!themeColorAvailable(row, metric)) return 0;
      if (metric === "relative") return themeRelativeStrength(row);
      if (metric === "newHigh") return themeNewHighScore(row) - 70;
      if (metric === "amountChange") return themeAmountChange(row);
      return Number(row.pct) || 0;
    }
    function themeMetricLabel(metric = hukeState.themeSize) {
      if (metric === "amount20") return "20일 거래대금";
      if (metric === "amountChange") return "거래대금 증가율";
      if (metric === "volumeChange") return "거래량 증가율";
      return "거래대금";
    }
    function themeColorLabel(metric = hukeState.themeColor) {
      if (metric === "relative") return "상대강도";
      if (metric === "newHigh") return "신고가 근접도";
      if (metric === "amountChange") return "거래대금 증가율";
      return "등락률";
    }
    function themeColorText(row) {
      const metric = hukeState.themeColor || "pct";
      if (!themeColorAvailable(row, metric)) {
        if (metric === "relative") return "상대강도 확인";
        if (metric === "newHigh") return "신고가 확인";
        if (metric === "amountChange") return "대금 변화 확인";
        return "등락률 확인";
      }
      if (metric === "newHigh") return `${Math.round(themeNewHighScore(row))}점`;
      return hukeFormatPct(themeColorValue(row, metric));
    }
    function themeSizeText(row) {
      const metric = hukeState.themeSize || "amount";
      if (!themeMetricAvailable(row, metric)) {
        if (metric === "amountChange") return "대금 변화 확인";
        if (metric === "volumeChange") return "거래량 확인";
        return "거래대금 확인";
      }
      if (metric === "amountChange") return hukeFormatPct(themeAmountChange(row));
      if (metric === "volumeChange") return hukeFormatPct(themeVolumeChange(row));
      return hukeAmount(themeMetricValue(row));
    }
    function themeTone(row) {
      if (!themeColorAvailable(row)) return "neutral";
      const value = themeColorValue(row);
      if (hukeState.themeColor === "newHigh") {
        if (value >= 10) return "hot";
        if (value < -18) return "cold";
        return "neutral";
      }
      if (value > 1.2) return "hot";
      if (value < -0.3) return "cold";
      return "neutral";
    }
    function themeCardVars(row, rows) {
      const values = rows.map(item => themeMetricValue(item)).filter(Number.isFinite);
      const max = Math.max(1, ...values);
      const ratio = Math.max(0, Math.min(1, themeMetricValue(row) / max));
      const span = ratio > 0.58 ? 2 : 1;
      const height = Math.round(104 + ratio * 34);
      return `--theme-card-span:${span};--theme-card-height:${height}px`;
    }
    function themeAggregateRow(name, rows, extra = {}) {
      const usable = rows.filter(Boolean);
      const amount = usable.reduce((sum, row) => sum + (Number(row.amount) || 0), 0);
      const count = usable.reduce((sum, row) => sum + Math.max(0, Number(row.count) || 0), 0) || usable.length;
      const up = usable.reduce((sum, row) => sum + Math.max(0, Number(row.up) || 0), 0);
      const down = usable.reduce((sum, row) => sum + Math.max(0, Number(row.down) || 0), 0);
      const quoteRows = usable.filter(row => hasThemeNumber(row, "pct"));
      const pctWeight = quoteRows.reduce((sum, row) => sum + ((Number(row.pct) || 0) * Math.max(0.1, Number(row.amount) || 0.1)), 0);
      const pctBase = quoteRows.reduce((sum, row) => sum + Math.max(0.1, Number(row.amount) || 0.1), 0);
      const leader = [...usable].sort((a, b) => (Number(b.amount) || 0) - (Number(a.amount) || 0))[0]?.leader || name;
      return {name, count, amount: Math.round(amount * 10) / 10, pct: pctBase > 0 ? pctWeight / pctBase : null, leader, up, down, ...extra};
    }
    function stocksForThemeKey(themeMap, key) {
      const rows = ((themeMap.theme_stocks || {})[key] || []);
      return rows.map(row => ({...row, _themeSourceName: key}));
    }
    function themeQuoteCoverage(stockRows) {
      // 박스 거래대금/등락률/상승하락은 종목 시세 합산이라, 시세가 충분히 안 들어오면
      // 가짜(서버 placeholder)거나 과소(부분합) 숫자가 된다. 커버리지로 게이팅한다.
      const quotable = (stockRows || []).filter(row => /^\d{6}$/.test(String(row.code || "")) && row.quote_status !== "unavailable");
      const live = quotable.filter(isThemeRowQuoted);
      const quoteTotal = quotable.length;
      const quoteLive = live.length;
      // 시세 API는 테마당 최대 48종목만 조회하므로 분모를 48로 캡(큰 테마가 영원히 '조회중' 되는 것 방지).
      const target = Math.min(quoteTotal, 48);
      const ready = quoteTotal === 0
        ? true
        : (target >= 5 ? quoteLive >= Math.ceil(target * THEME_QUOTE_READY_RATIO) : quoteLive >= target);
      return {quoteLive, quoteTotal, quotePending: quoteTotal > 0 && !ready};
    }
    function rowFromStockGroup(name, stockRows, extra = {}) {
      // 상승/하락·등락률·거래대금은 "실제 조회된 시세(verified)"만으로 계산한다(seed로 빨강/파랑 띄우지 않음).
      const quoteRows = stockRows.filter(row => isThemeRowQuoted(row) && hasThemeNumber(row, "pct"));
      const amount = quoteRows.reduce((sum, row) => sum + (Number(row.amount) || 0), 0);
      const pctWeight = quoteRows.reduce((sum, row) => sum + ((Number(row.pct) || 0) * Math.max(0.1, Number(row.amount) || 0.1)), 0);
      const pctBase = quoteRows.reduce((sum, row) => sum + Math.max(0.1, Number(row.amount) || 0.1), 0);
      const up = quoteRows.filter(row => Number(row.pct) >= 0).length;
      const down = quoteRows.filter(row => Number(row.pct) < 0).length;
      const leader = ([...quoteRows].sort((a, b) => (Number(b.amount) || 0) - (Number(a.amount) || 0))[0]
        || [...stockRows].sort((a, b) => (Number(b.amount) || 0) - (Number(a.amount) || 0))[0] || {}).name || name;
      const coverage = themeQuoteCoverage(stockRows);
      return {name, count: stockRows.length, amount: Math.round(amount * 10) / 10, pct: pctBase > 0 ? pctWeight / pctBase : null, leader, up, down, ...coverage, ...extra};
    }
    function themeLiveSectorRow(row, themeMap) {
      const rows = stocksForThemeKey(themeMap, row.name);
      const coverage = themeQuoteCoverage(rows);
      const liveRows = rows.filter(isThemeRowQuoted);
      if (!liveRows.length) return {...row, ...coverage};
      const aggregate = rowFromStockGroup(row.name, liveRows, {
        memberThemes: [row.name],
        groupKind: "sector",
        subtheme_count: row.subtheme_count,
      });
      return {
        ...row,
        amount: aggregate.amount,
        pct: aggregate.pct,
        leader: aggregate.leader || row.leader,
        up: aggregate.up,
        down: aggregate.down,
        live_rows: liveRows.length,
        ...coverage,
      };
    }
    function themeDisplaySectors(themeMap) {
      const base = (Array.isArray(themeMap?.sectors) ? themeMap.sectors : []).map(row => themeLiveSectorRow({...row, memberThemes: [row.name], groupKind: "sector"}, themeMap));
      if ((hukeState.themeGroup || "sector") === "business") {
        const themeStocks = themeMap?.theme_stocks || {};
        const baseNames = new Set(base.map(row => row.name));
        const keys = Object.keys(themeStocks).filter(key => {
          const rows = themeStocks[key] || [];
          if (!rows.length) return false;
          if (key.includes("/")) return true;
          return !Object.keys(themeStocks).some(other => other.startsWith(`${key}/`));
        });
        return keys.map(key => rowFromStockGroup(key, stocksForThemeKey(themeMap, key), {
          memberThemes: [key],
          groupKind: baseNames.has(key) ? "sector" : "business",
          subtheme_count: 1
        }));
      }
      return base;
    }
    function orderedThemeSectors(sectors) {
      const rows = [...sectors];
      const sort = normalizeThemeSort(hukeState.themeSort);
      if (sort === "hot") {
        return rows.sort((a, b) => themeHotScore(b) - themeHotScore(a) || (Number(b.amount) || 0) - (Number(a.amount) || 0));
      }
      if (sort === "pct") {
        return rows.sort((a, b) => (Number(b.pct) || 0) - (Number(a.pct) || 0));
      }
      if (sort === "count") {
        return rows.sort((a, b) => (Number(b.count) || 0) - (Number(a.count) || 0));
      }
      if (sort === "manual") {
        const order = readThemeOrder();
        if (order.length) {
          const index = new Map(order.map((name, idx) => [name, idx]));
          return rows.sort((a, b) => {
            const ai = index.has(a.name) ? index.get(a.name) : Number.MAX_SAFE_INTEGER;
            const bi = index.has(b.name) ? index.get(b.name) : Number.MAX_SAFE_INTEGER;
            return ai - bi || (Number(b.amount) || 0) - (Number(a.amount) || 0);
          });
        }
      }
      return rows.sort((a, b) => themeMetricValue(b) - themeMetricValue(a));
    }
    function setThemeSort(sort, render = true) {
      hukeState.themeSort = normalizeThemeSort(sort);
      writeThemeSort(hukeState.themeSort);
      updateThemeSortButtons();
      if (render) renderThemeMap(hukeState.payload?.theme_map || {});
    }
    function setThemeDisplay(key, value) {
      if (key === "view") hukeState.themeView = ["map", "list", "both"].includes(value) ? value : "map";
      if (key === "group") {
        hukeState.themeGroup = normalizeThemeGroup(value);
        hukeState.selectedTheme = "";
      }
      if (key === "size") {
        hukeState.themeSize = ["amount", "amount20", "amountChange", "volumeChange"].includes(value) ? value : "amount";
      }
      if (key === "color") hukeState.themeColor = ["pct", "relative", "newHigh", "amountChange"].includes(value) ? value : "pct";
      writeThemeDisplayState();
      updateThemeSortButtons();
      renderThemeMap(hukeState.payload?.theme_map || {});
      scheduleSaveUiState();
    }
    function saveThemeOrderFromGrid() {
      const order = Array.from($("themeSectorGrid").querySelectorAll(".theme-sector[data-theme-name]"))
        .map(card => card.dataset.themeName || "")
        .filter(Boolean);
      if (!order.length) return;
      writeThemeOrder(order);
      setThemeSort("manual", false);
    }
    function shouldInsertThemeBefore(event, target) {
      const rect = target.getBoundingClientRect();
      if (event.clientY < rect.top + rect.height * 0.35) return true;
      if (event.clientY > rect.top + rect.height * 0.65) return false;
      return event.clientX < rect.left + rect.width / 2;
    }
    function findThemePointerTarget(clientX, clientY, source) {
      const grid = $("themeSectorGrid");
      const cards = Array.from(grid.querySelectorAll(".theme-sector[data-theme-name]"))
        .filter(card => card !== source);
      let nearest = null;
      let nearestDistance = Number.POSITIVE_INFINITY;
      for (const card of cards) {
        const rect = card.getBoundingClientRect();
        if (clientX >= rect.left && clientX <= rect.right && clientY >= rect.top && clientY <= rect.bottom) {
          return card;
        }
        const dx = clientX - (rect.left + rect.width / 2);
        const dy = clientY - (rect.top + rect.height / 2);
        const distance = dx * dx + dy * dy;
        if (distance < nearestDistance) {
          nearest = card;
          nearestDistance = distance;
        }
      }
      return nearest;
    }
    function finishThemePointerDrag(event, cancelled = false) {
      if (!themePointerDrag) return;
      const {source, pointerId, active} = themePointerDrag;
      try {
        if (source.hasPointerCapture?.(pointerId)) source.releasePointerCapture(pointerId);
      } catch (_) {}
      source.classList.remove("is-theme-dragging", "is-theme-pointer-dragging");
      if (active) {
        themeDragSuppressClickUntil = Date.now() + 280;
        if (!cancelled && themeDragMoved) saveThemeOrderFromGrid();
      }
      themePointerDrag = null;
      themeDragSource = null;
      themeDragMoved = false;
      if (active && event?.preventDefault) event.preventDefault();
    }
    function hukeSetTab(tab) {
      hukeState.tab = tab || "home";
      document.querySelectorAll("[data-terminal-tab]").forEach(button => button.classList.toggle("is-active", button.dataset.terminalTab === hukeState.tab));
      document.querySelectorAll("[data-terminal-view]").forEach(view => view.classList.toggle("is-active", view.dataset.terminalView === hukeState.tab));
      $("hukeTerminal").classList.toggle("hidden", hukeState.tab === "home");
      if (hukeState.tab === "theme" && hukeState.payload) {
        renderThemeMap(hukeState.payload.theme_map || {});
        ensureThemeRealtimeTimer();
        refreshThemeRealtime({forceFresh: true});
        prefetchDisplayedThemeQuotes();
      }
      if (hukeState.tab === "chart" && hukeState.payload) renderConditionBuilder(hukeState.payload.chart_conditions);
      if (hukeState.tab === "discovery" && hukeState.payload) renderDiscovery();
      if (hukeState.tab === "preferred" && hukeState.payload) renderPreferredShares();
      if (hukeState.tab === "flow" && hukeState.payload) {
        renderFlowRows();
        loadIndustryFlow();
      }
      if (hukeState.tab === "home") {
        window.scrollTo({top: 0, behavior: "smooth"});
      }
    }
    function terminalTabButtons() {
      const nav = $("hukeNav");
      return nav ? Array.from(nav.querySelectorAll(".huke-tab[data-terminal-tab]")) : [];
    }
    function readTerminalTabOrder() {
      try {
        const parsed = JSON.parse(localStorage.getItem(terminalTabOrderKey) || "[]");
        return Array.isArray(parsed) ? parsed.filter(Boolean).map(String) : [];
      } catch (_) {
        return [];
      }
    }
    function writeTerminalTabOrder(order) {
      try { localStorage.setItem(terminalTabOrderKey, JSON.stringify(order)); } catch (_) {}
    }
    function applyTerminalTabOrder() {
      const nav = $("hukeNav");
      if (!nav) return;
      const buttons = terminalTabButtons();
      const byTab = new Map(buttons.map(button => [button.dataset.terminalTab || "", button]));
      const inserted = new Set();
      readTerminalTabOrder().forEach(tab => {
        const button = byTab.get(tab);
        if (!button || inserted.has(tab)) return;
        nav.appendChild(button);
        inserted.add(tab);
      });
      buttons.forEach(button => {
        const tab = button.dataset.terminalTab || "";
        if (!inserted.has(tab)) nav.appendChild(button);
      });
    }
    function saveTerminalTabOrder() {
      const order = terminalTabButtons()
        .map(button => button.dataset.terminalTab || "")
        .filter(Boolean);
      if (order.length) writeTerminalTabOrder(order);
    }
    function shouldInsertTerminalTabBefore(event, target) {
      const rect = target.getBoundingClientRect();
      if (event.clientY < rect.top + rect.height * 0.35) return true;
      if (event.clientY > rect.top + rect.height * 0.65) return false;
      return event.clientX < rect.left + rect.width / 2;
    }
    function findTerminalTabTarget(clientX, clientY, source) {
      const buttons = terminalTabButtons().filter(button => button !== source);
      let nearest = null;
      let nearestDistance = Number.POSITIVE_INFINITY;
      for (const button of buttons) {
        const rect = button.getBoundingClientRect();
        if (clientX >= rect.left && clientX <= rect.right && clientY >= rect.top && clientY <= rect.bottom) {
          return button;
        }
        const dx = clientX - (rect.left + rect.width / 2);
        const dy = clientY - (rect.top + rect.height / 2);
        const distance = dx * dx + dy * dy;
        if (distance < nearestDistance) {
          nearest = button;
          nearestDistance = distance;
        }
      }
      return nearest;
    }
    function updateTerminalTabDrag(event) {
      if (!terminalTabDrag || event.pointerId !== terminalTabDrag.pointerId) return;
      const nav = $("hukeNav");
      const {source, startX, startY} = terminalTabDrag;
      const dx = event.clientX - startX;
      const dy = event.clientY - startY;
      if (!terminalTabDrag.active) {
        if (Math.hypot(dx, dy) < 8) return;
        terminalTabDrag.active = true;
        terminalTabDragMoved = false;
        source.classList.add("is-terminal-tab-dragging");
        source.setAttribute("aria-grabbed", "true");
        if (nav) nav.classList.add("is-tab-reordering");
      }
      event.preventDefault();
      const target = findTerminalTabTarget(event.clientX, event.clientY, source);
      if (!target || !nav || target.parentElement !== nav) return;
      const next = shouldInsertTerminalTabBefore(event, target) ? target : target.nextSibling;
      if (next === source || next === source.nextSibling) return;
      nav.insertBefore(source, next);
      terminalTabDragMoved = true;
    }
    function finishTerminalTabDrag(event, cancelled = false) {
      if (!terminalTabDrag || event.pointerId !== terminalTabDrag.pointerId) return;
      const {source, pointerId, active} = terminalTabDrag;
      try {
        if (source.hasPointerCapture?.(pointerId)) source.releasePointerCapture(pointerId);
      } catch (_) {}
      source.classList.remove("is-terminal-tab-dragging");
      source.removeAttribute("aria-grabbed");
      $("hukeNav")?.classList.remove("is-tab-reordering");
      if (active) {
        terminalTabDragSuppressClickUntil = Date.now() + 260;
        if (!cancelled && terminalTabDragMoved) saveTerminalTabOrder();
        if (event?.preventDefault) event.preventDefault();
      }
      terminalTabDrag = null;
      terminalTabDragMoved = false;
    }
    function renderHukeDbLine(_data) {}
    function renderThemeMap(themeMap) {
      const sectors = orderedThemeSectors(themeDisplaySectors(themeMap));
      const firstTheme = sectors[0]?.name || "";
      const selectableNames = new Set(sectors.map(row => row.name));
      if (!hukeState.selectedTheme || !selectableNames.has(hukeState.selectedTheme)) {
        const fallback = selectableNames.has(themeMap?.selected_theme) ? themeMap.selected_theme : firstTheme;
        hukeState.selectedTheme = fallback || "";
      }
      $("themeBadge").textContent = `${hukeFormatNumber(themeMap?.summary?.stocks || 0)}종목`;
      const selectedQuoteRows = themeRowsForSelection(themeMap, hukeState.selectedTheme, sectors);
      const verifiedQuoteRows = selectedQuoteRows.filter(row => row.quote_status === "verified");
      const latestCollectedTime = verifiedQuoteRows
        .map(row => row.quote_collected_at || "")
        .filter(Boolean)
        .sort()
        .pop();
      const latestQuoteTime = verifiedQuoteRows
        .map(row => row.quote_time || row.quote_date || "")
        .filter(Boolean)
        .sort()
        .pop();
      const collectedText = latestCollectedTime ? `갱신 ${String(latestCollectedTime).slice(0, 19).replace("T", " ")}` : "";
      const quoteText = latestQuoteTime ? `시세 ${String(latestQuoteTime).slice(0, 19).replace("T", " ")}` : "";
      const timeText = [collectedText, quoteText].filter(Boolean).join(" · ");
      $("themeRealtime").textContent = timeText
        ? `${hukeState.selectedTheme} ${timeText} · ${hukeFormatNumber(verifiedQuoteRows.length)}/${hukeFormatNumber(selectedQuoteRows.length)}종목`
        : `세부맵 선택 시 실시간 조회 · ${hukeFormatNumber(sectors.length)}개`;
      updateThemeSortButtons();
      const view = hukeState.themeView || "map";
      $("themeSectorGrid").classList.toggle("hidden", view === "list");
      $("themeList").classList.toggle("hidden", view === "map");
      $("themeSectorGrid").innerHTML = sectors.map(row => {
        const active = row.name === hukeState.selectedTheme ? "is-active" : "";
        if (row.quotePending) {
          // 시세가 충분히 안 들어왔으면 가짜/과소 숫자 대신 조회 진행도를 보여준다.
          const live = Math.max(0, Number(row.quoteLive) || 0);
          const total = Math.max(live, Number(row.quoteTotal) || 0);
          const prog = total > 0 ? Math.max(4, Math.min(100, (live / total) * 100)) : 0;
          return `<button class="theme-sector neutral is-quote-pending ${active}" type="button" data-theme-draggable="true" data-theme-name="${escapeHtml(row.name)}" style="${themeCardVars(row, sectors)}">
            <strong><span>${escapeHtml(row.name)}</span><span>${hukeFormatNumber(row.count)}</span></strong>
            <div class="meta">시세 조회중<br>${hukeFormatNumber(live)}/${hukeFormatNumber(total)}종목</div>
            <div class="meta">대표 ${escapeHtml(row.leader)}</div>
            <div class="theme-bar"><span style="width:${prog}%"></span></div>
            <div class="meta">집계 대기 중</div>
          </button>`;
        }
        const tone = themeTone(row);
        const upCount = Math.max(0, Number(row.up) || 0);
        const downCount = Math.max(0, Number(row.down) || 0);
        const breadthTotal = upCount + downCount;
        const up = breadthTotal > 0 ? Math.max(0, Math.min(100, (upCount / breadthTotal) * 100)) : 0;
        return `<button class="theme-sector ${tone} ${active}" type="button" data-theme-draggable="true" data-theme-name="${escapeHtml(row.name)}" style="${themeCardVars(row, sectors)}">
          <strong><span>${escapeHtml(row.name)}</span><span>${hukeFormatNumber(row.count)}</span></strong>
          <div class="meta">${themeMetricLabel()} ${themeSizeText(row)}<br>${themeColorLabel()} ${themeColorText(row)}</div>
          <div class="meta">대표 ${escapeHtml(row.leader)}</div>
          <div class="theme-bar"><span style="width:${up}%"></span></div>
          <div class="meta">상승 ${hukeFormatNumber(upCount)} · 하락 ${hukeFormatNumber(downCount)}</div>
        </button>`;
      }).join("");
      renderThemeList(sectors);
      renderHukeThemeStocks(themeMap, sectors);
      ensureThemePrefetch(sectors);
    }
    function themeListStockDetailHtml(sectors, name) {
      const themeMap = hukeState.payload?.theme_map || {};
      const rows = themeRowsForSelection(themeMap, name, sectors);
      if (!rows.length) {
        return `<tr class="theme-list-detail"><td colspan="6"><div class="theme-list-detail-empty">종목 데이터가 없습니다.</div></td></tr>`;
      }
      const MAX = 60;
      const cells = rows.slice(0, MAX).map(stock => {
        const hasPct = hasThemeNumber(stock, "pct");
        const pctValue = Number(stock.pct);
        const tone = !hasPct ? "neutral" : (pctValue > 0.3 ? "hot" : pctValue < -0.3 ? "cold" : "neutral");
        const pct = hasPct ? hukeFormatPct(pctValue) : "-";
        const amt = hasThemeNumber(stock, "amount") ? hukeAmount(Number(stock.amount)) : "-";
        const price = Number(stock.price) > 0 ? `${hukeFormatNumber(Number(stock.price))}원` : "-";
        const cap = hukeMarketCap(stock.marketCap);
        return `<div class="theme-list-stock ${tone}">
          <span class="theme-list-stock-name">${escapeHtml(stock.name || "")}</span>
          <span class="theme-list-stock-meta">${price}${cap ? ` · 시총 ${cap}` : ""}</span>
          <span class="theme-list-stock-amt">${amt}</span>
          <span class="theme-list-stock-pct">${pct}</span>
        </div>`;
      }).join("");
      const more = rows.length > MAX ? `<div class="theme-list-more">외 ${hukeFormatNumber(rows.length - MAX)}개</div>` : "";
      return `<tr class="theme-list-detail"><td colspan="6"><div class="theme-list-detail-grid">${cells}</div>${more}</td></tr>`;
    }
    function renderThemeList(sectors) {
      const expandedSet = hukeState.themeListExpanded instanceof Set ? hukeState.themeListExpanded : new Set();
      $("themeList").innerHTML = `<div class="theme-list-wrap"><table class="theme-list-table">
        <thead><tr><th>테마</th><th>대표</th><th>종목</th><th>${escapeHtml(themeMetricLabel())}</th><th>${escapeHtml(themeColorLabel())}</th><th>상승/하락</th></tr></thead>
        <tbody>${sectors.map(row => {
          const active = row.name === hukeState.selectedTheme ? "is-active" : "";
          const expanded = expandedSet.has(row.name);
          const expandedClass = expanded ? " is-expanded" : "";
          const caret = `<span class="theme-list-caret">${expanded ? "▼" : "▶"}</span>`;
          const detail = expanded ? themeListStockDetailHtml(sectors, row.name) : "";
          if (row.quotePending) {
            const live = Math.max(0, Number(row.quoteLive) || 0);
            const total = Math.max(live, Number(row.quoteTotal) || 0);
            const pendingText = `조회중 ${hukeFormatNumber(live)}/${hukeFormatNumber(total)}`;
            return `<tr class="theme-list-row is-quote-pending ${active}${expandedClass}" data-theme-name="${escapeHtml(row.name)}">
              <td>${caret}${escapeHtml(row.name)}</td>
              <td>${escapeHtml(row.leader || "-")}</td>
              <td>${hukeFormatNumber(row.count)}</td>
              <td colspan="3">${pendingText}</td>
            </tr>${detail}`;
          }
          return `<tr class="theme-list-row ${active}${expandedClass}" data-theme-name="${escapeHtml(row.name)}">
            <td>${caret}${escapeHtml(row.name)}</td>
            <td>${escapeHtml(row.leader || "-")}</td>
            <td>${hukeFormatNumber(row.count)}</td>
            <td>${themeSizeText(row)}</td>
            <td>${themeColorText(row)}</td>
            <td>${hukeFormatNumber(row.up || 0)} / ${hukeFormatNumber(row.down || 0)}</td>
          </tr>${detail}`;
        }).join("")}</tbody>
      </table></div>`;
    }
    function themeRowsForSelection(themeMap, selected, sectors) {
      const sector = (sectors || []).find(row => row.name === selected) || {};
      const keys = Array.isArray(sector.memberThemes) && sector.memberThemes.length ? sector.memberThemes : [selected];
      const seen = new Set();
      const rows = [];
      keys.forEach(key => {
        stocksForThemeKey(themeMap, key).forEach(row => {
          const code = String(row.code || "");
          const identity = code || `${key}:${row.name}`;
          if (seen.has(identity)) return;
          seen.add(identity);
          rows.push(row);
        });
      });
      return rows.sort((a, b) => themeMetricValue(b) - themeMetricValue(a));
    }
    function themeRowsNeedQuote(rows) {
      return (rows || []).some(row => {
        const code = String(row?.code || "");
        if (!/^\d{6}$/.test(code)) return false;
        if (row.quote_status === "unavailable") return false;
        return row.quote_status !== "verified" || !hasThemeNumber(row, "price") || !hasThemeNumber(row, "pct") || !hasThemeNumber(row, "amount");
      });
    }
    function themeQuotePatch(row) {
      const patch = {};
      ["name", "price", "pct", "amount", "volume", "marketCap", "quote_status", "quote_source", "quote_date", "quote_time", "quote_market_status", "quote_delay_time", "quote_delay_name", "quote_amount_estimated", "quote_collected_at"].forEach(key => {
        if (row?.[key] !== undefined && row?.[key] !== null && row?.[key] !== "") patch[key] = row[key];
      });
      return patch;
    }
    function mergeThemeQuoteRows(themeMap, themeName, rows) {
      const themeStocks = themeMap?.theme_stocks || {};
      if (!themeName || !Array.isArray(rows)) return;
      const quoteByCode = new Map();
      rows.forEach(row => {
        const code = String(row?.code || "").trim();
        if (/^\d{6}$/.test(code)) quoteByCode.set(code, themeQuotePatch(row));
      });
      themeStocks[themeName] = rows;
      if (!quoteByCode.size) return;
      Object.keys(themeStocks).forEach(key => {
        themeStocks[key] = (themeStocks[key] || []).map(row => {
          const code = String(row?.code || "").trim();
          const patch = quoteByCode.get(code);
          return patch ? {...row, ...patch} : row;
        });
      });
    }
    async function refreshThemeQuoteRows(themeName, options = {}) {
      const themeMap = hukeState.payload?.theme_map || {};
      const themeStocks = themeMap.theme_stocks || {};
      const rows = themeStocks[themeName] || [];
      const forceFresh = Boolean(options.forceFresh);
      const renderAfterFetch = options.render !== false;
      if (!themeName || !rows.length || (!forceFresh && !themeRowsNeedQuote(rows)) || themeQuoteInFlight.has(themeName)) return;
      themeQuoteInFlight.add(themeName);
      try {
        const params = new URLSearchParams({theme: themeName});
        if (forceFresh) params.set("refresh", "1");
        const res = await fetch(`/api/theme-quotes?${params.toString()}`);
        const data = await res.json();
        if (!res.ok || !Array.isArray(data.rows)) return;
        const latestThemeMap = hukeState.payload?.theme_map || themeMap;
        mergeThemeQuoteRows(latestThemeMap, themeName, data.rows);
        if (renderAfterFetch && hukeState.tab === "theme") {
          renderThemeMap(latestThemeMap);
        }
      } catch (_) {
      } finally {
        themeQuoteInFlight.delete(themeName);
      }
    }
    async function refreshThemeQuoteBatch(themeNames, options = {}) {
      const themeMap = hukeState.payload?.theme_map || {};
      const themeStocks = themeMap.theme_stocks || {};
      const forceFresh = Boolean(options.forceFresh);
      const renderAfterFetch = options.render !== false;
      const names = [];
      (themeNames || []).forEach(name => {
        const key = String(name || "").trim();
        const rows = themeStocks[key] || [];
        if (!key || !rows.length || themeQuoteInFlight.has(key)) return;
        if (!forceFresh && !themeRowsNeedQuote(rows)) return;
        if (!names.includes(key)) names.push(key);
      });
      if (!names.length) return;
      names.forEach(name => themeQuoteInFlight.add(name));
      try {
        const params = new URLSearchParams({themes: names.join(",")});
        if (forceFresh) params.set("refresh", "1");
        const res = await fetch(`/api/theme-quotes/batch?${params.toString()}`);
        const data = await res.json();
        if (!res.ok || !Array.isArray(data.themes)) return;
        const latestThemeMap = hukeState.payload?.theme_map || themeMap;
        data.themes.forEach(item => {
          if (item?.theme && Array.isArray(item.rows)) mergeThemeQuoteRows(latestThemeMap, item.theme, item.rows);
        });
        if (renderAfterFetch && hukeState.tab === "theme") renderThemeMap(latestThemeMap);
      } catch (_) {
      } finally {
        names.forEach(name => themeQuoteInFlight.delete(name));
      }
    }
    function selectedThemeQuoteKeys(themeMap, selected, sector) {
      if (!themeMap?.theme_stocks || !selected) return [];
      const keys = Array.isArray(sector?.memberThemes) && sector.memberThemes.length ? sector.memberThemes : [selected];
      return keys
        .map(key => String(key || "").trim())
        .filter((key, index, list) => key && list.indexOf(key) === index && (themeMap.theme_stocks[key] || []).length);
    }
    function refreshSelectedThemeQuotes(themeMap, selected, sector, options = {}) {
      const keys = selectedThemeQuoteKeys(themeMap, selected, sector);
      if (!keys.length) return Promise.resolve();
      return refreshThemeQuoteBatch(keys, options);
    }
    function hydrateSelectedThemeQuotes(themeMap, selected, sector, rows) {
      if (!themeRowsNeedQuote(rows)) return false;
      const keys = selectedThemeQuoteKeys(themeMap, selected, sector);
      if (!keys.length) return false;
      const hydrationKey = `${selected}::${keys.join("|")}`;
      if (themeQuoteHydratedKeys.has(hydrationKey)) {
        return keys.some(key => themeQuoteInFlight.has(key));
      }
      themeQuoteHydratedKeys.add(hydrationKey);
      // 최초 진입은 캐시(토스 시총 5분·네이버 90초)를 활용해 빠르게 — 신선도는 주기적 realtime 폴링이 담당.
      refreshSelectedThemeQuotes(themeMap, selected, sector, {forceFresh: false, render: false}).finally(() => {
        if (hukeState.selectedTheme === selected) {
          const latestThemeMap = hukeState.payload?.theme_map || themeMap;
          renderThemeMap(latestThemeMap);
        }
      });
      return true;
    }
    function activeThemeSelection() {
      const themeMap = hukeState.payload?.theme_map || {};
      const sectors = orderedThemeSectors(themeDisplaySectors(themeMap));
      const selected = hukeState.selectedTheme || themeMap.selected_theme || sectors[0]?.name || "";
      const sector = sectors.find(row => row.name === selected) || {};
      return {themeMap, selected, sector};
    }
    async function refreshThemeRealtime(options = {}) {
      // 등락률/거래대금: 활성(선택) 테마만 60초마다 갱신. 전체 sweep은 refreshThemeSweep(5분)이 담당.
      const {themeMap, selected, sector} = activeThemeSelection();
      if (hukeState.tab !== "theme" || !themeMap?.theme_stocks || document.hidden || themeMapReloading) return;
      if (themeRealtimeRefreshing || !selected) return;
      const keys = selectedThemeQuoteKeys(themeMap, selected, sector);
      if (!keys.length) return;
      themeRealtimeRefreshing = true;
      try {
        await refreshThemeQuoteBatch(keys, {forceFresh: true});
      } finally {
        themeRealtimeRefreshing = false;
      }
    }
    async function refreshThemeSweep() {
      // 5분 주기: 전체 테마 등락률/거래대금 한 바퀴 + 활성 테마 수급(투자자 흐름) 재조회.
      const {themeMap, selected} = activeThemeSelection();
      if (hukeState.tab !== "theme" || !themeMap?.theme_stocks || document.hidden || themeMapReloading) return;
      if (themeSweepRunning) return;
      themeSweepRunning = true;
      try {
        await refreshDisplayedThemeQuotes(themeMap, {forceFresh: true});
        themeSupplyLoadedTheme = "";  // 수급 캐시 무효화 후 현재 테마 재조회
        if (selected) await maybeLoadThemeSupply(selected);
        if (hukeState.tab === "theme" && hukeState.payload) renderThemeMap(hukeState.payload.theme_map || themeMap);
      } finally {
        themeSweepRunning = false;
      }
    }
    function displayedThemeQuoteKeys(themeMap = hukeState.payload?.theme_map || {}) {
      if (!themeMap?.theme_stocks) return [];
      const sectors = orderedThemeSectors(themeDisplaySectors(themeMap));
      const keys = [];
      const push = key => {
        const clean = String(key || "").trim();
        if (!clean || keys.includes(clean)) return;
        if ((themeMap.theme_stocks[clean] || []).length) keys.push(clean);
      };
      sectors.forEach(row => {
        const memberThemes = Array.isArray(row.memberThemes) && row.memberThemes.length ? row.memberThemes : [row.name];
        memberThemes.forEach(push);
      });
      return keys;
    }
    async function refreshDisplayedThemeQuotes(themeMap = hukeState.payload?.theme_map || {}, options = {}) {
      const keys = displayedThemeQuoteKeys(themeMap);
      const chunkSize = Math.max(1, Math.min(16, Number(options.chunkSize) || 16));
      for (let idx = 0; idx < keys.length; idx += chunkSize) {
        await refreshThemeQuoteBatch(keys.slice(idx, idx + chunkSize), {forceFresh: Boolean(options.forceFresh), render: false});
      }
    }
    function themeKeyNeedsQuotes(themeMap, key) {
      return themeQuoteCoverage(stocksForThemeKey(themeMap, key)).quotePending;
    }
    async function prefetchDisplayedThemeQuotes() {
      // 탭 진입/렌더 시 전 테마 시세를 작은 청크로 당겨와 박스를 "조회중→완료"로 채운다.
      // 아직 안 채워진(pending) 테마는 라운드를 돌며 재시도 → 서버 일시 장애 후에도 자가복구.
      const tm = hukeState.payload?.theme_map || {};
      if (hukeState.tab !== "theme" || !tm.theme_stocks || themePrefetchRunning) return;
      themePrefetchRunning = true;
      themePrefetchLastTs = Date.now();
      try {
        const chunkSize = 6;
        for (let round = 0; round < 3; round += 1) {
          const themeMap = hukeState.payload?.theme_map || {};
          const allKeys = displayedThemeQuoteKeys(themeMap);
          const keys = round === 0 ? allKeys : allKeys.filter(key => themeKeyNeedsQuotes(themeMap, key));
          if (!keys.length) break;
          for (let idx = 0; idx < keys.length; idx += chunkSize) {
            if (hukeState.tab !== "theme") return;
            await refreshThemeQuoteBatch(keys.slice(idx, idx + chunkSize), {forceFresh: round > 0, render: true});
          }
        }
      } finally {
        themePrefetchRunning = false;
      }
    }
    function ensureThemePrefetch(sectors) {
      // 렌더 후 아직 "조회중"인 박스가 남아있으면 prefetch를 재시도(쿨다운 10초)해 자가복구한다.
      if (hukeState.tab !== "theme" || themePrefetchRunning) return;
      if (Date.now() - themePrefetchLastTs < 10000) return;
      if ((sectors || []).some(row => row && row.quotePending)) prefetchDisplayedThemeQuotes();
    }
    function renderThemeMapLoading(message) {
      const text = escapeHtml(message || "테마 실시간 시세 조회 중입니다.");
      $("themeSectorGrid").classList.remove("hidden");
      $("themeSectorGrid").innerHTML = `<div class="empty-note">${text}</div>`;
      $("themeList").classList.add("hidden");
      $("themeList").innerHTML = "";
      $("themeDetailTitle").textContent = "세부 종목맵";
      $("themeDetailMeta").textContent = text;
      $("themeStockMap").innerHTML = `<div class="empty-note">${text}</div>`;
    }
    async function reloadThemeMapWithQuotes(options = {}) {
      if (themeMapReloading) return;
      const button = $("themeRefreshButton");
      const previousText = button?.textContent || "새로고침";
      themeMapReloading = true;
      themeRealtimeRefreshing = true;
      if (button) {
          button.disabled = true;
          button.textContent = "조회중";
        }
      $("themeRealtime").textContent = "테마 실시간 시세 조회 중...";
      renderThemeMapLoading("테마 실시간 시세 조회 중입니다.");
      try {
        const data = await loadHukeTerminal({forceFresh: Boolean(options.forceFresh), render: false});
        const themeMap = data?.theme_map || hukeState.payload?.theme_map || {};
        await refreshDisplayedThemeQuotes(themeMap, {forceFresh: Boolean(options.forceFresh)});
        renderThemeMap(hukeState.payload?.theme_map || themeMap);
        ensureThemeRealtimeTimer();
      } finally {
        themeRealtimeRefreshing = false;
        themeMapReloading = false;
        if (button) {
          button.disabled = false;
          button.textContent = previousText;
        }
      }
    }
    function ensureThemeRealtimeTimer() {
      // 등락률/거래대금(활성 테마) 60초, 전체 sweep+수급 5분 — 두 주기 분리.
      if (!themeRealtimeTimer) themeRealtimeTimer = setInterval(refreshThemeRealtime, themeRealtimeIntervalMs);
      if (!themeSweepTimer) themeSweepTimer = setInterval(refreshThemeSweep, themeSweepIntervalMs);
    }
    const themeFlowInvestors = [
      ["program", "프로그램"],
      ["foreign", "외국인"],
      ["institution", "기관"],
      ["individual", "개인"],
    ];
    function themeStockCodeKey(value) {
      return String(value || "").trim().toUpperCase().replace(/^A/, "");
    }
    function themeStockFlowAmountText(value) {
      if (value === null || value === undefined || value === "") return "금액 확인";
      const n = Number(value);
      if (!Number.isFinite(n)) return "금액 확인";
      return `${n > 0 ? "+" : ""}${n.toLocaleString("ko-KR", {maximumFractionDigits: 1})}억`;
    }
    function themeStockFlowText(item) {
      const qtyText = item.qty === null ? "-주" : hukeFormatSigned(item.qty, "주");
      const amountText = themeStockFlowAmountText(item.amount);
      return `${item.fullLabel} ${qtyText}(${amountText})`;
    }
    function themeStockFlowCompactText(item) {
      const n = Number(item.amount);
      if (Number.isFinite(n)) return `${item.fullLabel} ${n > 0 ? "+" : ""}${n.toLocaleString("ko-KR", {maximumFractionDigits: 0})}억`;
      if (item.qty !== null && item.qty !== undefined) return `${item.fullLabel} ${hukeFormatSigned(item.qty, "주")}`;
      return `${item.fullLabel} -`;
    }
    function themeFlowQtyCompact(value) {
      // 큰 수량은 만/억주로 압축해 셀에 맞게 짧게 표시한다.
      if (value === null || value === undefined || !Number.isFinite(Number(value))) return "";
      const n = Number(value);
      const sign = n > 0 ? "+" : n < 0 ? "-" : "";
      const a = Math.abs(n);
      if (a >= 1e8) return `${sign}${(a / 1e8).toLocaleString("ko-KR", {maximumFractionDigits: 1})}억주`;
      if (a >= 1e4) return `${sign}${Math.round(a / 1e4).toLocaleString("ko-KR")}만주`;
      return `${sign}${Math.round(a).toLocaleString("ko-KR")}주`;
    }
    function themeStockFlowQtyAmountText(item) {
      // "수량주(금액억)" 값만 반환(라벨 제외 — 라벨/값을 별도 스팬으로 색 분리).
      const qtyText = themeFlowQtyCompact(item.qty);
      const n = Number(item.amount);
      const amtText = Number.isFinite(n) ? `${n > 0 ? "+" : ""}${n.toLocaleString("ko-KR", {maximumFractionDigits: 0})}억` : "";
      if (qtyText && amtText) return `${qtyText}(${amtText})`;
      if (qtyText) return qtyText;
      if (amtText) return amtText;
      return "-";
    }
    let themeSupplyByCode = new Map();
    let themeSupplyLoadedTheme = "";
    let themeSupplyInFlightTheme = "";
    async function maybeLoadThemeSupply(theme) {
      const name = String(theme || "").trim();
      if (!name || name === themeSupplyLoadedTheme || name === themeSupplyInFlightTheme) return;
      themeSupplyInFlightTheme = name;
      try {
        const res = await fetch(`/api/theme-supply?theme=${encodeURIComponent(name)}&ts=${Date.now()}`);
        const data = await res.json();
        if (res.ok && !data.error && Array.isArray(data.rows)) {
          data.rows.forEach(row => {
            const code = themeStockCodeKey(row?.code);
            if (code) themeSupplyByCode.set(code, row);
          });
          themeSupplyLoadedTheme = name;
          if (hukeState.tab === "theme" && hukeState.payload) renderHukeThemeStocks(hukeState.payload.theme_map || {});
        }
      } catch (_) {
      } finally {
        themeSupplyInFlightTheme = "";
      }
    }
    function themeFlowRowByCodeMap() {
      const map = new Map();
      flowRowsRaw().forEach(row => {
        const code = themeStockCodeKey(row?.code);
        if (code && row?.flow_exact && !map.has(code)) map.set(code, row);
      });
      // 종목별 실제 수급(/api/theme-supply)이 있으면 랭킹 조인보다 우선 적용
      themeSupplyByCode.forEach((row, code) => { if (row && row.flow_exact) map.set(code, row); });
      return map;
    }
    function themeStockFlowHtml(row, flowByCode, period) {
      const flowRow = flowByCode.get(themeStockCodeKey(row?.code));
      if (!flowRow?.flow_exact) {
        const title = `${String(period || "20d").toUpperCase()} 수급 · 실제 수급 데이터 없음`;
        return `<div class="theme-stock-flow missing" title="${escapeHtml(title)}"><span class="theme-stock-flow-segment neutral">수급 확인 필요</span></div>`;
      }
      const metric = flowRow ? flowPeriodMetric(flowRow, period) : null;
      const items = themeFlowInvestors.map(([key, fullLabel]) => {
        const qty = metric ? flowMetricQuantity(metric, key) : null;
        const amount = metric ? flowMetricAmountEok(metric, flowRow, key) : null;
        const tone = qty === null ? "neutral" : qty > 0 ? "hot" : qty < 0 ? "cold" : "neutral";
        return {fullLabel, qty, amount, tone};
      });
      // 프로그램·외국인·기관·개인 4개를 항상 같은 순서로 모두 노출(상세 수치는 hover 툴팁)
      const title = `${String(period || "20d").toUpperCase()} 수급 · ${items.map(themeStockFlowText).join(" · ")}`;
      return `<div class="theme-stock-flow" title="${escapeHtml(title)}">${items.map(item => (
        `<span class="theme-stock-flow-segment ${escapeHtml(item.tone)}"><span class="flow-label">${escapeHtml(item.fullLabel)}</span> <span class="flow-value">${escapeHtml(themeStockFlowQtyAmountText(item))}</span></span>`
      )).join("")}</div>`;
    }
    function renderHukeThemeStocks(themeMap = {}, displaySectors = null) {
      const sectors = Array.isArray(displaySectors) ? displaySectors : themeDisplaySectors(themeMap);
      const selected = hukeState.selectedTheme || themeMap?.selected_theme || sectors[0]?.name || "";
      maybeLoadThemeSupply(selected);
      const sector = sectors.find(row => row.name === selected) || {};
      const rows = themeRowsForSelection(themeMap, selected, sectors);
      const flowByCode = themeFlowRowByCodeMap();
      const flowPeriod = hukeState.flow?.period || "20d";
      // 개잡주 자동 필터: 시가총액 하한(억) 미만 종목은 세부맵에서 숨긴다.
      // 시총이 확인된 종목만 시총으로 판단하고, 시총 미확인 시 거래대금 하한으로 보조 판단한다.
      // 둘 다 미확인(미로딩)이면 유지해 시세 조회 후 다시 판단한다.
      const MIN_THEME_MARKETCAP_EOK = 1000; // 시총 1,000억 미만 = 개잡주(소형주 꼬리)
      const MIN_THEME_AMOUNT_EOK = 10;      // 시총 미확인 시 거래대금 보조 컷
      const visibleRows = rows.filter(row => {
        const cap = Number(row.marketCap);
        if (Number.isFinite(cap) && cap > 0) return cap >= MIN_THEME_MARKETCAP_EOK;
        const amt = Number(row.amount);
        return !Number.isFinite(amt) || amt <= 0 || amt >= MIN_THEME_AMOUNT_EOK;
      });
      const quoteLoading = rows.length && hydrateSelectedThemeQuotes(themeMap, selected, sector, rows);
      // 세부맵은 세부테마(subtheme)별 그룹으로 나눠 보여준다. 각 그룹/그룹 내부는 거래대금 내림차순이라
      // 주도주가 좌상단에 온다. 빈 subtheme·테마명과 동일한 subtheme·1종목뿐인 그룹은 '미분류'로 모아,
      // 예전처럼 신뢰할 수 없는 라벨('대표/주요' 등)이 헤더로 노출되지 않게 한다.
      const sortedRows = visibleRows.slice().sort((a, b) => (Number(b.amount) || 0) - (Number(a.amount) || 0));
      const themeLabelFromSubtheme = (subtheme) => {
        const raw = String(subtheme || "").trim();
        if (!raw || raw === selected) return "";
        const prefix = `${selected}/`;
        return raw.startsWith(prefix) ? raw.slice(prefix.length) : raw;
      };
      const UNCLASSIFIED_LABEL = "미분류";
      const makeGroup = (label) => ({label, rows: [], amount: 0, up: 0, down: 0});
      const addRowToGroup = (group, row) => {
        group.rows.push(row);
        group.amount += Number(row.amount) || 0;
        if (hasThemeNumber(row, "pct")) { if (Number(row.pct) >= 0) group.up += 1; else group.down += 1; }
      };
      // 라벨별로 종목을 모은다(정규화 후 빈 라벨은 곧장 미분류로).
      const groupByLabel = new Map();
      const unclassified = makeGroup(UNCLASSIFIED_LABEL);
      sortedRows.forEach(row => {
        const label = themeLabelFromSubtheme(row.subtheme);
        if (!label) { addRowToGroup(unclassified, row); return; }
        if (!groupByLabel.has(label)) groupByLabel.set(label, makeGroup(label));
        addRowToGroup(groupByLabel.get(label), row);
      });
      // 정규화 후 1종목뿐인 그룹은 미분류로 병합한다.
      const labeledGroups = [];
      groupByLabel.forEach(group => {
        if (group.rows.length <= 1) { group.rows.forEach(row => addRowToGroup(unclassified, row)); return; }
        labeledGroups.push(group);
      });
      // 미분류 제외 그룹은 거래대금 합 내림차순, 미분류는 항상 마지막.
      labeledGroups.sort((a, b) => (b.amount || 0) - (a.amount || 0));
      const groups = labeledGroups.slice();
      if (unclassified.rows.length) groups.push(unclassified);
      // 최종 그룹이 1개 이하이면 라벨 없는 단일 목록으로 폴백(주도주가 좌상단).
      let displayGroups;
      let multiGroup;
      if (groups.length <= 1) {
        const single = makeGroup("");
        sortedRows.forEach(row => addRowToGroup(single, row));
        displayGroups = [single];
        multiGroup = false;
      } else {
        displayGroups = groups;
        multiGroup = true;
      }
      $("themeDetailTitle").textContent = selected ? `${selected} 세부 종목맵` : "세부 종목맵";
      $("themeDetailMeta").textContent = selected
        ? `${hukeFormatNumber(sector.count || rows.length)}종목 · ${multiGroup ? `세부테마 ${hukeFormatNumber(displayGroups.length)}개 · ` : ""}대표 ${sector.leader || rows[0]?.name || "-"} · ${themeColorLabel()} ${themeColorText(sector)}`
        : "테마를 선택하세요";
      if (quoteLoading) {
        $("themeStockMap").innerHTML = `<div class="empty-note">시세 조회 중입니다.</div>`;
        return;
      }
      $("themeStockMap").innerHTML = displayGroups.length && visibleRows.length ? displayGroups.map(group => {
        const groupAmountText = group.amount > 0 ? hukeAmount(group.amount) : "거래대금 확인";
        const groupBreadthText = group.up + group.down > 0 ? `${hukeFormatNumber(group.up)}/${hukeFormatNumber(group.down)}` : "등락 확인";
        const cells = group.rows.map((row, idx) => {
          // 셀 크기를 통일해 정렬을 맞춘다. 거래대금 내림차순으로 이미 정렬돼 있어
          // 크기로 강조하지 않아도 주도주가 좌상단에 온다(빈 공간/홀 없이 격자 정렬).
          const span = 2;
          const rowspan = 1;
          const tone = themeTone(row);
          const code = String(row.code || "");
          const cleanCode = themeStockCodeKey(code);
          const chartState = hukeState.themeChart || {};
          const chartOpen = cleanCode && cleanCode === themeStockCodeKey(chartState.code);
          const chartClass = chartOpen ? ` is-chart-selected${chartState.loading ? " is-chart-loading" : ""}` : "";
          const priceValue = Number(row.price);
          const price = Number.isFinite(priceValue) && priceValue > 0 ? `${hukeFormatNumber(priceValue)}원` : "현재가 확인";
          const capText = hukeMarketCap(row.marketCap);
          const detail = capText ? `${price} · 시총 ${capText}` : price;
          const flowHtml = themeStockFlowHtml(row, flowByCode, flowPeriod);
          const cellHtml = `<button class="theme-stock-cell ${tone}${chartClass}" type="button" data-stock-code="${escapeHtml(code)}" data-stock-name="${escapeHtml(row.name)}" style="--span:${span};--rowspan:${rowspan}">
            <strong>${escapeHtml(row.name)}</strong>
            <small>${escapeHtml(detail)}</small>
            <small>${themeSizeText(row)} · ${themeColorText(row)}</small>
            ${flowHtml}
          </button>`;
          return chartOpen ? `${cellHtml}${themeStockInlineChartHtml(chartState, row)}` : cellHtml;
        }).join("");
        const headHtml = group.label
          ? `<div class="theme-subtheme-head"><span>${escapeHtml(group.label)}</span><span>${hukeFormatNumber(group.rows.length)}종목 · ${groupAmountText} · ${groupBreadthText}</span></div>`
          : "";
        return `<section class="theme-subtheme-group">
          ${headHtml}
          <div class="theme-subtheme-stocks">${cells}</div>
        </section>`;
      }).join("") : `<div class="empty-note">선택한 테마의 종목 데이터가 없습니다.</div>`;
      renderThemeStockInlineChart();
    }
    function normalizeChartVisibleCount(value, fallback = "300") {
      const text = String(value || "");
      return ["30", "60", "120", "240", "300", "600", "all"].includes(text) ? text : fallback;
    }
    function themeChartPeriodValue() {
      const value = String(hukeState.themeChart?.period || "daily");
      return periodOrder.includes(value) ? value : "daily";
    }
    function themeChartMinuteScopeValue() {
      const value = String(hukeState.themeChart?.minuteScope || selectedMinuteScope || "5");
      return minuteScopes.includes(value) ? value : "5";
    }
    function themeChartDailyScopeValue() {
      const value = String(hukeState.themeChart?.dailyScope || selectedDailyScope || "1");
      return dailyScopes.includes(value) ? value : "1";
    }
    function themeChartScopeValue(period = themeChartPeriodValue()) {
      return period === "daily" ? themeChartDailyScopeValue() : themeChartMinuteScopeValue();
    }
    function themeChartVisibleCountForFetch() {
      return normalizeChartVisibleCount(themeChartSettings.visibleCount, "300");
    }
    function themeChartRangeValue() {
      return themeChartVisibleCountForFetch() === "all" ? "20y" : "6m";
    }
    function themeChartPeriodLabel() {
      const period = themeChartPeriodValue();
      if (period === "minute") return `${themeChartMinuteScopeValue()}분봉`;
      if (period === "daily") return `${themeChartDailyScopeValue()}일봉`;
      return `${periodLabels[period] || "일"}봉`;
    }
    function themeChartCheckedAttr(value) {
      return value ? " checked" : "";
    }
    function themeChartScopeOptionsHtml(period = themeChartPeriodValue()) {
      const options = chartScopeOptions[period] || [];
      const current = themeChartScopeValue(period);
      return options.map(option => `<option value="${escapeHtml(option.scope)}" ${option.scope === current ? "selected" : ""}>${escapeHtml(option.label)}</option>`).join("");
    }
    function themeChartMaRowsHtml() {
      return maWindows.map(windowSize => `<div class="chart-ma-row"><label class="chart-check"><input id="themeChartMA${windowSize}" type="checkbox"${themeChartCheckedAttr(themeChartSettings[`ma${windowSize}`])} /> MA${windowSize}</label><input id="themeChartMAColor${windowSize}" class="ma-color-input" type="color" value="${escapeHtml(maColor(windowSize))}" title="MA${windowSize} 색상" aria-label="MA${windowSize} 색상" /></div>`).join("");
    }
    function themeChartIndRowsHtml() {
      const colors = themeChartSettings.indColors || {};
      return [
        ["Bollinger", "볼린저밴드(20,2)", colors.bollinger || "#38bdf8", themeChartSettings.bollinger],
        ["Rsi", "RSI(14)", colors.rsi || "#f59e0b", themeChartSettings.rsi],
        ["Macd", "MACD(12,26,9)", colors.macd || "#22d3ee", themeChartSettings.macd],
        ["Stoch", "스토캐스틱(14,3)", colors.stoch || "#a78bfa", themeChartSettings.stoch],
      ].map(([key, label, color, on]) => `<div class="chart-ma-row"><label class="chart-check"><input id="themeChartInd${key}" type="checkbox"${themeChartCheckedAttr(on)} /> ${label}</label><input id="themeChartIndColor${key}" class="ma-color-input" type="color" value="${escapeHtml(color)}" title="${label} 색상" aria-label="${label} 색상" /></div>`).join("");
    }
    function themeChartVisibleOptionsHtml() {
      return [
        ["30", "30개"],
        ["60", "60개"],
        ["120", "120개"],
        ["240", "240개"],
        ["300", "300개"],
        ["600", "600개"],
        ["all", "전체"]
      ].map(([value, label]) => `<button class="chart-select-option" type="button" role="menuitemradio" data-theme-visible-count="${value}">${label}</button>`).join("");
    }
    function themeStockInlineChartHtml(state, row) {
      const code = themeStockCodeKey(state?.code || row?.code || "");
      const name = String(state?.name || row?.name || code || "선택 종목").trim();
      const status = state?.loading ? "차트 조회 중" : (state?.error || state?.label || themeChartPeriodLabel());
      const period = themeChartPeriodValue();
      return `<div id="themeStockInlineChartPanel" class="theme-stock-inline-chart resizable-box" data-resize-id="theme-stock-inline-chart" data-resize-min="420" data-resize-lock-width="1" data-theme-stock-chart-code="${escapeHtml(code)}">
        <div class="theme-stock-inline-head">
          <span>${escapeHtml(name)}${code ? ` · ${escapeHtml(code)}` : ""}</span>
          <span id="themeStockInlineChartStatus">${escapeHtml(status)}</span>
        </div>
        <div class="chart-actions theme-stock-inline-actions" aria-label="세부 종목 차트 설정">
          <div class="chart-check-row" aria-label="차트 체크 설정">
            <label class="chart-check"><input id="themeChartLogScale" type="checkbox"${themeChartCheckedAttr(themeChartSettings.logScale)} /> 로그축</label>
            <label class="chart-check"><input id="themeChartCrosshair" type="checkbox"${themeChartCheckedAttr(themeChartSettings.crosshair)} /> 마우스값</label>
            <label class="chart-check"><input id="themeChartVolume" type="checkbox"${themeChartCheckedAttr(themeChartSettings.volume)} /> 거래량</label>
          </div>
          <div class="chart-period-row">
            <label class="chart-period-picker" for="themeChartPeriodSelect">
              주기
              <select id="themeChartPeriodSelect">${chartPeriodOptions.map(option => `<option value="${escapeHtml(option.period)}" ${option.period === period ? "selected" : ""}>${escapeHtml(option.label)}</option>`).join("")}</select>
            </label>
            <label id="themeChartScopePicker" class="chart-period-picker ${chartScopeOptions[period] ? "" : "hidden"}" for="themeChartScopeSelect">
              간격
              <select id="themeChartScopeSelect">${themeChartScopeOptionsHtml(period)}</select>
            </label>
          </div>
          <div class="chart-controls" aria-label="차트 보조 설정">
            <div id="themeChartMaMenu" class="chart-ma-menu">
              <button id="themeChartMaMenuButton" class="chart-ma-button" type="button" aria-haspopup="true" aria-expanded="false"><span id="themeChartMaMenuText">이평선</span></button>
              <div id="themeChartMaOptions" class="chart-ma-options hidden" role="menu">${themeChartMaRowsHtml()}</div>
            </div>
            <div id="themeChartIndMenu" class="chart-ma-menu">
              <button id="themeChartIndMenuButton" class="chart-ma-button" type="button" aria-haspopup="true" aria-expanded="false"><span id="themeChartIndMenuText">지표</span></button>
              <div id="themeChartIndOptions" class="chart-ma-options hidden" role="menu" aria-label="보조지표">${themeChartIndRowsHtml()}</div>
            </div>
            <div id="themeChartVisibleMenu" class="chart-select-menu">
              <button id="themeChartVisibleMenuButton" class="chart-select-button" type="button" aria-haspopup="true" aria-expanded="false"><span id="themeChartVisibleMenuText">봉 개수</span></button>
              <div id="themeChartVisibleOptions" class="chart-select-options hidden" role="menu" aria-label="세부 종목 차트에 보일 봉 개수">${themeChartVisibleOptionsHtml()}</div>
            </div>
            <select id="themeChartVisible" class="hidden" title="세부 종목 차트에 보일 봉 개수" aria-hidden="true" tabindex="-1">
              <option value="30">30개</option>
              <option value="60">60개</option>
              <option value="120">120개</option>
              <option value="240">240개</option>
              <option value="300">300개</option>
              <option value="600">600개</option>
              <option value="all">전체</option>
            </select>
            <button id="themeChartReset" class="chart-reset" type="button">초기화</button>
          </div>
        </div>
        <div class="theme-stock-inline-body">
          <canvas id="themeStockInlineChart"></canvas>
          <div id="themeStockInlineVolumeResize" class="chart-volume-resize" role="separator" aria-orientation="horizontal" aria-label="거래량 높이 조절" tabindex="0"></div>
          <div id="themeStockInlineLegend" class="chart-legend"></div>
          <div id="themeStockInlineTooltip" class="chart-tooltip hidden"></div>
          <div id="themeStockInlineEmpty" class="chart-empty hidden">차트 데이터 대기 중</div>
        </div>
      </div>`;
    }
    function updateThemeStockInlineChartGridSpan() {
      const panel = $("themeStockInlineChartPanel");
      if (!panel || !panel.parentElement) return;
      const parentStyles = getComputedStyle(panel.parentElement);
      const rowHeight = parseFloat(parentStyles.gridAutoRows || "166") || 166;
      const rowGap = parseFloat(parentStyles.rowGap || parentStyles.gap || "5") || 5;
      const height = panel.getBoundingClientRect().height;
      const span = Math.max(3, Math.ceil((height + rowGap) / Math.max(1, rowHeight + rowGap)));
      panel.style.gridRow = `span ${span}`;
      panel.style.gridColumn = "1 / -1";
    }
    function updateThemeChartVisibleMenuText() {
      const text = $("themeChartVisibleMenuText");
      if (text) text.textContent = "봉 개수";
      document.querySelectorAll("[data-theme-visible-count]").forEach(button => {
        const selected = button.dataset.themeVisibleCount === themeChartSettings.visibleCount;
        button.classList.toggle("is-selected", selected);
        button.setAttribute("aria-checked", String(selected));
      });
      const select = $("themeChartVisible");
      if (select) select.value = themeChartSettings.visibleCount;
    }
    function updateThemeChartMaMenuText() {
      const text = $("themeChartMaMenuText");
      if (text) text.textContent = "이평선";
    }
    function setThemeChartMaMenuOpen(open) {
      const menu = $("themeChartMaOptions");
      const button = $("themeChartMaMenuButton");
      if (!menu || !button) return;
      menu.classList.toggle("hidden", !open);
      button.setAttribute("aria-expanded", String(open));
      if (open) placeFloatingMenu(menu, button);
    }
    function setThemeChartVisibleMenuOpen(open) {
      const menu = $("themeChartVisibleOptions");
      const button = $("themeChartVisibleMenuButton");
      if (!menu || !button) return;
      menu.classList.toggle("hidden", !open);
      button.setAttribute("aria-expanded", String(open));
      if (open) placeFloatingMenu(menu, button, "right");
    }
    function setThemeChartIndMenuOpen(open) {
      const menu = $("themeChartIndOptions");
      const button = $("themeChartIndMenuButton");
      if (!menu || !button) return;
      menu.classList.toggle("hidden", !open);
      button.setAttribute("aria-expanded", String(open));
      if (open) placeFloatingMenu(menu, button);
    }
    function syncThemeChartControls() {
      const period = themeChartPeriodValue();
      const periodSelect = $("themeChartPeriodSelect");
      if (periodSelect) periodSelect.value = period;
      const scopePicker = $("themeChartScopePicker");
      const scopeSelect = $("themeChartScopeSelect");
      const scopeOptions = chartScopeOptions[period] || [];
      if (scopePicker) scopePicker.classList.toggle("hidden", !scopeOptions.length);
      if (scopeSelect) {
        scopeSelect.innerHTML = themeChartScopeOptionsHtml(period);
        if (scopeOptions.length) scopeSelect.value = themeChartScopeValue(period);
      }
      maWindows.forEach(windowSize => {
        const input = $(`themeChartMA${windowSize}`);
        if (input) input.checked = Boolean(themeChartSettings[`ma${windowSize}`]);
      });
      const volume = $("themeChartVolume");
      const crosshair = $("themeChartCrosshair");
      const logScale = $("themeChartLogScale");
      if (volume) volume.checked = Boolean(themeChartSettings.volume);
      if (crosshair) crosshair.checked = Boolean(themeChartSettings.crosshair);
      if (logScale) logScale.checked = Boolean(themeChartSettings.logScale);
      updateThemeChartMaMenuText();
      updateThemeChartVisibleMenuText();
      syncAllMaColorInputs();
    }
    function readThemeChartSettings() {
      maWindows.forEach(windowSize => {
        const input = $(`themeChartMA${windowSize}`);
        if (input) themeChartSettings[`ma${windowSize}`] = input.checked;
      });
      const volume = $("themeChartVolume");
      const crosshair = $("themeChartCrosshair");
      const logScale = $("themeChartLogScale");
      const visible = $("themeChartVisible");
      if (volume) themeChartSettings.volume = volume.checked;
      if (crosshair) themeChartSettings.crosshair = crosshair.checked;
      if (logScale) themeChartSettings.logScale = logScale.checked;
      if (visible) themeChartSettings.visibleCount = normalizeChartVisibleCount(visible.value, "300");
      const indMap = {Bollinger: "bollinger", Rsi: "rsi", Macd: "macd", Stoch: "stoch"};
      themeChartSettings.indColors = themeChartSettings.indColors || {};
      Object.keys(indMap).forEach(key => {
        const cb = $(`themeChartInd${key}`);
        if (cb) themeChartSettings[indMap[key]] = cb.checked;
        const col = $(`themeChartIndColor${key}`);
        if (col) themeChartSettings.indColors[indMap[key]] = col.value;
      });
      updateThemeChartMaMenuText();
      updateThemeChartVisibleMenuText();
    }
    function hideThemeChartTooltip() {
      const tooltip = $("themeStockInlineTooltip");
      if (tooltip) tooltip.classList.add("hidden");
    }
    function renderThemeStockInlineChart() {
      const state = hukeState.themeChart || {};
      const canvas = $("themeStockInlineChart");
      if (!canvas) return;
      const panel = $("themeStockInlineChartPanel");
      if (panel) installResizableBox(panel);
      syncThemeChartControls();
      if (state.row?.chart?.candles?.length) {
        themeChartDrawState = drawHukePreviewChart(state.row, "themeStockInlineChart", themeChartRangeValue(), themeChartPeriodValue(), {
          settings: themeChartSettings,
          visibleCount: themeChartSettings.visibleCount,
          volumeRatio: themeChartVolumeRatio,
          volumeResizeId: "themeStockInlineVolumeResize",
          legendId: "themeStockInlineLegend",
          tooltipId: "themeStockInlineTooltip",
          emptyId: "themeStockInlineEmpty"
        });
        updateThemeStockInlineChartGridSpan();
        return;
      }
      themeChartDrawState = null;
      updatePreviewLegend("themeStockInlineLegend", []);
      updatePreviewVolumeResizeHandle("themeStockInlineVolumeResize", null, themeChartSettings);
      setPreviewEmpty("themeStockInlineEmpty", state.loading ? "차트 조회 중" : (state.error || "차트 데이터 없음"), true);
      const {ctx, W, H} = setupCanvasPixels(canvas);
      ctx.clearRect(0, 0, W, H);
      ctx.fillStyle = "#000";
      ctx.fillRect(0, 0, W, H);
      ctx.fillStyle = "#9ca3af";
      ctx.font = "13px ui-sans-serif, system-ui";
      ctx.fillText(state.loading ? "차트 조회 중" : (state.error || "차트 데이터 없음"), 18, 28);
      updateThemeStockInlineChartGridSpan();
    }
    function setThemeStockChartLoading(button, code, name) {
      const cleanCode = themeStockCodeKey(code);
      const cleanName = String(name || "").trim();
      if (cleanCode || cleanName) {
        $("query").value = cleanCode || cleanName;
        setTerminalSearchValue(cleanCode || cleanName);
      }
      hukeState.themeChart = {
        ...(hukeState.themeChart || {}),
        code: cleanCode,
        name: cleanName,
        loading: true,
        error: "",
        row: null,
        chart: null,
        period: themeChartPeriodValue(),
        minuteScope: themeChartMinuteScopeValue(),
        dailyScope: themeChartDailyScopeValue()
      };
      renderHukeThemeStocks(hukeState.payload?.theme_map || {});
      renderThemeStockInlineChart();
      setTimeout(() => $("themeStockInlineChartPanel")?.scrollIntoView({block: "nearest", behavior: "smooth"}), 40);
    }
    async function fetchThemeStockChartForState() {
      const state = hukeState.themeChart || {};
      const code = themeStockCodeKey(state.code || "");
      const name = String(state.name || "").trim();
      if (!code) {
        renderThemeStockInlineChart();
        return;
      }
      const requestId = ++themeStockChartRequestId;
      const period = themeChartPeriodValue();
      const minuteScope = themeChartMinuteScopeValue();
      const dailyScope = themeChartDailyScopeValue();
      const venue = chartVenueValue();
      const visibleCount = themeChartVisibleCountForFetch();
      hukeState.themeChart = {...state, code, name, loading: true, error: "", period, minuteScope, dailyScope};
      renderHukeThemeStocks(hukeState.payload?.theme_map || {});
      renderThemeStockInlineChart();
      try {
        const res = await fetch(`/api/chart?symbol=${encodeURIComponent(code)}&minute_scope=${encodeURIComponent(minuteScope)}&daily_scope=${encodeURIComponent(dailyScope)}&chart_venue=${encodeURIComponent(venue)}&period=${encodeURIComponent(period)}&visible_count=${encodeURIComponent(visibleCount)}&ts=${Date.now()}`);
        const data = await res.json();
        if (requestId !== themeStockChartRequestId) return;
        if (!res.ok || data.error) throw new Error(data.error || "차트 조회 실패");
        const chart = data.chart || {};
        const row = rowWithLivePreviewChart({code, name, chart: {}}, chart, themeChartRangeValue(), period);
        const item = chart.periods?.[period] || chart.periods?.daily || chart.periods?.weekly || chart.periods?.minute || {};
        const label = item.label ? `${item.label} · ${item.candles?.length || 0}봉` : themeChartPeriodLabel();
        hukeState.themeChart = {code, name, loading: false, error: "", row, chart, label, period, minuteScope, dailyScope};
        renderHukeThemeStocks(hukeState.payload?.theme_map || {});
        renderThemeStockInlineChart();
      } catch (err) {
        if (requestId !== themeStockChartRequestId) return;
        hukeState.themeChart = {code, name, loading: false, error: "차트 조회 실패", row: null, chart: null, period, minuteScope, dailyScope};
        renderHukeThemeStocks(hukeState.payload?.theme_map || {});
        renderThemeStockInlineChart();
        console.warn("theme stock chart failed", err);
      }
    }
    function closeThemeStockChart() {
      themeStockChartRequestId++;  // 진행 중인 차트 요청 무효화
      hukeState.themeChart = {code: "", name: "", loading: false, error: "", row: null, chart: null};
      hideThemeChartTooltip();
      renderHukeThemeStocks(hukeState.payload?.theme_map || {});
      renderThemeStockInlineChart();
    }
    async function showThemeStockChart(button) {
      const code = themeStockCodeKey(button?.dataset?.stockCode || "");
      const name = String(button?.dataset?.stockName || "").trim();
      if (!code) {
        if (name) setTerminalSearchValue(name);
        return;
      }
      // 같은 종목을 다시 누르면 차트를 닫는다(토글)
      if (themeStockCodeKey(hukeState.themeChart?.code || "") === code) {
        closeThemeStockChart();
        return;
      }
      setThemeStockChartLoading(button, code, name);
      await fetchThemeStockChartForState();
    }
    function selectThemeChartPeriod(value) {
      const next = periodOrder.includes(String(value || "")) ? String(value || "") : "daily";
      hukeState.themeChart = {...(hukeState.themeChart || {}), period: next};
      hideThemeChartTooltip();
      fetchThemeStockChartForState();
      scheduleSaveUiState();
    }
    function selectThemeChartScope(value) {
      const period = themeChartPeriodValue();
      const scope = String(value || "");
      if (period === "daily") {
        hukeState.themeChart = {...(hukeState.themeChart || {}), dailyScope: dailyScopes.includes(scope) ? scope : "1"};
      } else {
        hukeState.themeChart = {...(hukeState.themeChart || {}), minuteScope: minuteScopes.includes(scope) ? scope : "5"};
      }
      hideThemeChartTooltip();
      fetchThemeStockChartForState();
      scheduleSaveUiState();
    }
    function selectThemeChartVisible(value) {
      const next = normalizeChartVisibleCount(value, "300");
      const select = $("themeChartVisible");
      if (select) select.value = next;
      themeChartSettings.visibleCount = next;
      setThemeChartVisibleMenuOpen(false);
      hideThemeChartTooltip();
      fetchThemeStockChartForState();
      scheduleSaveUiState();
    }
    function resetThemeChartSettings() {
      const next = createDefaultChartSettings("300");
      Object.keys(themeChartSettings).forEach(key => delete themeChartSettings[key]);
      Object.assign(themeChartSettings, next);
      themeChartVolumeRatio = 0.22;
      hideThemeChartTooltip();
      syncThemeChartControls();
      fetchThemeStockChartForState();
      scheduleSaveUiState();
    }
    function setThemeChartVolumeHeight(H, pad, height) {
      const min = Math.min(Math.max(42, H * 0.12), Math.max(42, H - pad.top - pad.bottom - 110));
      const max = Math.max(42, H - pad.top - pad.bottom - 110);
      const next = Math.max(min, Math.min(max, height));
      themeChartVolumeRatio = next / Math.max(1, H);
      scheduleSaveUiState();
    }
    function beginThemeChartVolumeResize(event) {
      if (event.button !== 0 || !themeChartDrawState || !themeChartSettings.volume) return;
      event.preventDefault();
      event.stopPropagation();
      const handle = $("themeStockInlineVolumeResize");
      if (handle) handle.classList.add("is-dragging");
      themeChartVolumeResizeDrag = {pointerId: event.pointerId};
      try { event.target.setPointerCapture(event.pointerId); } catch (_) {}
    }
    function updateThemeChartVolumeResize(event) {
      if (!themeChartVolumeResizeDrag || !themeChartDrawState) return;
      event.preventDefault();
      const canvas = $("themeStockInlineChart");
      if (!canvas) return;
      const rect = canvas.getBoundingClientRect();
      const handleY = event.clientY - rect.top;
      const nextVolH = themeChartDrawState.H - themeChartDrawState.pad.bottom - 4 - handleY;
      setThemeChartVolumeHeight(themeChartDrawState.H, themeChartDrawState.pad, nextVolH);
      renderThemeStockInlineChart();
    }
    function endThemeChartVolumeResize() {
      if (!themeChartVolumeResizeDrag) return;
      themeChartVolumeResizeDrag = null;
      const handle = $("themeStockInlineVolumeResize");
      if (handle) handle.classList.remove("is-dragging");
    }
    function updateThemeChartCrosshair(event) {
      if (!themeChartSettings.crosshair || !themeChartDrawState) return;
      const canvas = $("themeStockInlineChart");
      const tooltip = $("themeStockInlineTooltip");
      if (!canvas || !tooltip) return;
      renderThemeStockInlineChart();
      const state = themeChartDrawState;
      if (!state || !state.candles?.length) return;
      const rect = canvas.getBoundingClientRect();
      const x = event.clientX - rect.left;
      const idx = Math.max(0, Math.min(state.candles.length - 1, Math.round((x - state.pad.left - state.step / 2) / Math.max(1, state.step))));
      const candle = state.candles[idx];
      if (!candle) return;
      const cx = state.mapX(idx);
      const closeY = state.mapY(candle.close);
      const {ctx, scaleX, scaleY} = setupCanvasPixels(canvas);
      ctx.save();
      ctx.strokeStyle = "rgba(248,250,252,.58)";
      ctx.lineWidth = crispSize(1, Math.max(scaleX, scaleY));
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(crispPixel(cx, scaleX), state.priceTop);
      ctx.lineTo(crispPixel(cx, scaleX), state.volBottom);
      ctx.moveTo(state.pad.left, crispPixel(closeY, scaleY));
      ctx.lineTo(state.W - state.pad.right, crispPixel(closeY, scaleY));
      ctx.stroke();
      ctx.restore();
      tooltip.innerHTML = `<strong>${escapeHtml(candle.label || "")}</strong><div>시 ${formatNumber(candle.open)} · 고 ${formatNumber(candle.high)} · 저 ${formatNumber(candle.low)} · 종 ${formatNumber(candle.close)}</div><div>거래량 ${formatVolume(candle.volume)}</div>`;
      tooltip.style.left = `${Math.max(8, Math.min(state.W - 238, cx + 12))}px`;
      tooltip.style.top = `${Math.max(8, Math.min(state.H - 92, state.priceTop + 26))}px`;
      tooltip.classList.remove("hidden");
    }
    function leaveThemeStockInlineChart() {
      hideThemeChartTooltip();
      renderThemeStockInlineChart();
    }
    function zoomThemeChartWheel(event) {
      if (!event.target || event.target.id !== "themeStockInlineChart") return;
      event.preventDefault();
      const values = ["30", "60", "120", "240", "300", "600", "all"];
      const current = normalizeChartVisibleCount(themeChartSettings.visibleCount, "300");
      const index = Math.max(0, values.indexOf(current));
      const nextIndex = event.deltaY < 0 ? Math.max(0, index - 1) : Math.min(values.length - 1, index + 1);
      if (nextIndex !== index) selectThemeChartVisible(values[nextIndex]);
    }
    const flowInvestorMeta = {
      program: {label: "프로그램"},
      foreign: {label: "외국인"},
      institution: {label: "기관"},
      individual: {label: "개인"},
      pension: {label: "연기금"},
      combo_fi: {label: "외국인+기관"},
      combo_fip: {label: "외국인+기관+프로그램"}
    };
    // 동시 수급(combo): 매수=양매수(전원 순매수), 매도=양매도(전원 순매도). 표시값은 멤버 합산.
    const FLOW_COMBO_MEMBERS = {
      combo_fi: ["foreign", "institution"],
      combo_fip: ["foreign", "institution", "program"]
    };
    function flowComboMembers(investor = activeFlowInvestor()) {
      return FLOW_COMBO_MEMBERS[investor] || null;
    }
    function flowComboMemberBasisValues(metric, row, members, basis = activeFlowBasis()) {
      // 각 멤버의 표시기준 값 배열. 하나라도 데이터 없으면 null(동반 판정 불가 → 제외).
      const vals = members.map(m => flowMetricBasisValue(metric, row, m, basis));
      return vals.some(v => v === null || v === undefined) ? null : vals;
    }
    function flowSupplyColumns(investor = activeFlowInvestor()) {
      // 수급 컬럼: 콤보면 [합계 + 각 멤버], 단일이면 5주체(외국인/기관/개인/연기금/프로그램) 비교(합계 없음).
      const members = flowComboMembers(investor);
      if (members) {
        return [{key: investor, label: flowInvestorMeta[investor].label + " 합계"}]
          .concat(members.map(m => ({key: m, label: flowInvestorMeta[m].label})));
      }
      return ["foreign", "institution", "individual", "pension", "program"].map(k => ({key: k, label: flowInvestorMeta[k].label}));
    }
    function activeFlowInvestor() {
      const value = hukeState.flow?.investor || "foreign";
      return flowInvestorMeta[value] ? value : "foreign";
    }
    function activeFlowBasis() {
      return hukeState.flow?.basis === "amount" ? "amount" : "quantity";
    }
    function flowPeriodMetric(row, key = hukeState.flow.period) {
      return (row.periods && row.periods[key]) || {
        foreign: row.foreign,
        program: row.program,
        institution: row.institution,
        individual: row.individual,
        trend: row.trend,
        amounts: row.amounts,
        amount_unit: row.amount_unit,
        ratio: row.ratio,
        streak: row.streak,
        recent_exit: false
      };
    }
    function flowHasNumber(value) {
      if (value === null || value === undefined || value === "") return false;
      return Number.isFinite(Number(value));
    }
    function flowMetricQuantity(metric, investor = activeFlowInvestor()) {
      const members = flowComboMembers(investor);
      if (members) {  // 동반 수급: 멤버 수량 합산(하나라도 없으면 null).
        let sum = 0;
        for (const m of members) { const v = flowMetricQuantity(metric, m); if (v === null) return null; sum += v; }
        return sum;
      }
      if (!metric || !flowHasNumber(metric[investor])) return null;
      return Number(metric[investor]);
    }
    function flowMetricAmountEok(metric, row, investor = activeFlowInvestor()) {
      const members = flowComboMembers(investor);
      if (members) {  // 동반 수급: 멤버 금액(억) 합산(하나라도 없으면 null).
        let sum = 0;
        for (const m of members) { const v = flowMetricAmountEok(metric, row, m); if (v === null) return null; sum += v; }
        return sum;
      }
      const amounts = metric?.amounts || {};
      if (Object.prototype.hasOwnProperty.call(amounts, investor)) {
        if (!flowHasNumber(amounts[investor])) return null;
        const unit = metric?.amount_unit || row?.amount_unit || "million_krw";
        return unit === "million_krw" ? Number(amounts[investor]) / 100 : Number(amounts[investor]) / 100000000;
      }
      const qty = flowMetricQuantity(metric, investor);
      if (qty === null) return null;
      const price = Number(row?.price);
      if (!Number.isFinite(price) || price <= 0) return null;
      return qty * price / 100000000;
    }
    function flowMetricBasisValue(metric, row, investor = activeFlowInvestor(), basis = activeFlowBasis()) {
      return basis === "amount" ? flowMetricAmountEok(metric, row, investor) : flowMetricQuantity(metric, investor);
    }
    function flowFormatBasisValue(value, basis = activeFlowBasis()) {
      if (value === null || value === undefined || value === "") return "-";
      const n = Number(value);
      if (!Number.isFinite(n)) return "-";
      if (basis === "amount") {
        return `${n > 0 ? "+" : ""}${n.toLocaleString("ko-KR", {maximumFractionDigits: 1})}억`;
      }
      return hukeFormatSigned(n);
    }
    function flowMetricRatio(metric, investor = activeFlowInvestor()) {
      const members = flowComboMembers(investor);
      if (members) {  // 동반 수급: 멤버 수급비율 합산(같은 거래대금 분모라 합이 곧 합산 비율).
        let sum = 0, any = false;
        for (const m of members) { const v = flowMetricRatio(metric, m); if (v !== null) { sum += v; any = true; } }
        return any ? sum : null;
      }
      const ratios = metric?.ratios || {};
      const value = ratios[investor] ?? metric?.[`${investor}_ratio`] ?? (investor === "foreign" ? metric?.ratio : null);
      return flowHasNumber(value) ? Number(value) : null;
    }
    function flowMetricStreak(metric, investor = activeFlowInvestor()) {
      const members = flowComboMembers(investor);
      if (members) {  // 동반 연속일: 멤버 전원이 같은 방향이면 부호×min(연속일), 엇갈리면 0.
        const vals = members.map(m => flowMetricStreak(metric, m));
        if (vals.every(v => v > 0)) return Math.min(...vals.map(Math.abs));
        if (vals.every(v => v < 0)) return -Math.min(...vals.map(Math.abs));
        return 0;
      }
      const streaks = metric?.streaks || {};
      const value = streaks[investor] ?? metric?.[`${investor}_streak`] ?? (investor === "foreign" ? metric?.streak : null);
      return Number(value) || 0;
    }
    function flowMetricRecentExit(metric, investor = activeFlowInvestor()) {
      const exits = metric?.recent_exits || {};
      return Boolean(exits[investor] ?? metric?.[`${investor}_recent_exit`] ?? (investor === "foreign" ? metric?.recent_exit : false));
    }
    let _flowThemeRowsCache = {key: "", rows: []};
    function flowRowsRaw() {
      const flow = hukeState.payload?.flow || {};
      const base = Array.isArray(flow.rows) ? flow.rows : [...(flow.buy || []), ...(flow.sell || [])];
      const theme = hukeState.flow?.theme;
      if (!theme) return base;  // "전체" = 랭크스캔 수급 순위 그대로
      // 테마 선택: 그 테마 세부 종목으로 행 구성. 랭크스캔에 이미 있으면 그 행(수급 로드됨) 재사용,
      // 없는 멤버는 테마맵에서 채워넣고 maybeLoadFlowPeriods가 ka10059 수급을 지연 로드한다.
      // 같은 렌더 사이클 안에서 동일 객체를 돌려줘야 오버레이(수급 지연 로드)가 유지된다 → 메모이즈.
      const key = `${theme}|${base.length}|${flow.summary?.latest || ""}`;
      if (_flowThemeRowsCache.key === key) return _flowThemeRowsCache.rows;
      const byCode = new Map(base.map(r => [String(r.code || "").trim(), r]));
      const members = (hukeState.payload?.theme_map?.theme_stocks?.[theme]) || [];
      const rows = [];
      const seen = new Set();
      members.forEach(m => {
        const code = String(m.code || "").trim();
        if (!code || seen.has(code)) return;
        seen.add(code);
        rows.push(byCode.get(code) || {code, name: m.name || code, theme, subtheme: m.subtheme || "", price: m.price, pct: m.pct, change: 0});
      });
      _flowThemeRowsCache = {key, rows};
      return rows;
    }
    let flowPeriodInFlight = false;
    const flowPeriodCacheByCode = {};  // code -> {periods, price, pct, program:bool}
    function applyFlowPeriodOverlay(rows) {
      // 캐시된 ka10059 오버레이를 (새로고침으로 갈아끼워진) 행에도 매번 다시 입힌다.
      (rows || []).forEach(row => {
        const entry = flowPeriodCacheByCode[String(row.code || "").trim().toUpperCase()];
        if (!entry) return;
        if (entry.periods) mergeFlowPeriods(row, entry.periods);
        if (Number.isFinite(Number(entry.price)) && Number(entry.price) > 0) row.price = Number(entry.price);
        if (entry.pct !== null && entry.pct !== undefined && Number.isFinite(Number(entry.pct))) row.pct = Number(entry.pct);
      });
    }
    function mergeFlowPeriods(row, fetchedPeriods) {
      // ka10059 기반 진짜 기간값(외국인/기관/개인/연기금)으로 교체. 프로그램은 program=1로 받아왔을 때만 채워짐.
      const orig = row.periods || {};
      const merged = {};
      Object.keys(fetchedPeriods).forEach(p => {
        const f = Object.assign({}, fetchedPeriods[p]);
        const o = orig[p] || {};
        f.amounts = Object.assign({}, f.amounts || {});
        f.ratios = Object.assign({}, f.ratios || {});
        f.streaks = Object.assign({}, f.streaks || {});
        // 프로그램 1D는 ka90013 미로딩 시 rank-scan 원본값으로 폴백.
        if (p === "1d") {
          if (f.program === null || f.program === undefined) f.program = o.program ?? row.program ?? null;
          if (f.amounts.program === null || f.amounts.program === undefined) f.amounts.program = (o.amounts || {}).program ?? null;
        }
        merged[p] = f;
      });
      row.periods = merged;
    }
    async function maybeLoadFlowPeriods() {
      if (hukeState.tab !== "flow" || flowPeriodInFlight) return;
      const rows = flowRowsRaw();
      const codes = [];
      rows.forEach(row => {
        const c = String(row.code || "").trim().toUpperCase();
        // 6자리 숫자(일반주) + 영숫자 단축코드(ETF/ETN, 예: 0197X0) 모두 기간 데이터 조회.
        if (/^[0-9A-Z]{6}$/.test(c) && !codes.includes(c)) codes.push(c);
      });
      if (!codes.length) return;
      // 프로그램 투자자(또는 프로그램 포함 동시수급)를 볼 때만 ka90013까지 조회(비용 큼).
      // 표에 프로그램 컬럼이 있으면(단일=항상, 콤보=프로그램 포함 시) ka90013까지 로드.
      const needProgram = flowSupplyColumns().some(c => c.key === "program" || (flowComboMembers(c.key) || []).includes("program"));
      // 표시기준(수량/금액)에 맞는 콜만 받아 속도 2배. 기준이 바뀌면 해당 종목만 재조회.
      const basis = activeFlowBasis();
      // 아직 캐시 안 된(또는 기준/프로그램 데이터가 바뀐) 종목만 조회한다.
      const pending = codes.filter(c => {
        const e = flowPeriodCacheByCode[c];
        return !e || e.basis !== basis || (needProgram && !e.program);
      }).slice(0, 40);
      if (!pending.length) return;  // 전부 캐시됨 → applyFlowPeriodOverlay(렌더 시)로 충분
      flowPeriodInFlight = true;
      try {
        // 상위(보이는) 종목부터 작은 청크로 받아 즉시 렌더 → 체감 속도 향상(전체를 한 번에 기다리지 않음).
        const CHUNK = 8;
        for (let i = 0; i < pending.length; i += CHUNK) {
          const chunk = pending.slice(i, i + CHUNK);
          const url = `/api/flow-periods?codes=${encodeURIComponent(chunk.join(","))}&basis=${encodeURIComponent(basis)}` + (needProgram ? "&program=1" : "");
          const res = await fetch(url);
          const data = await res.json();
          if (res.ok && data && data.rows) {
            chunk.forEach(c => {
              const entry = data.rows[c];
              if (entry) flowPeriodCacheByCode[c] = {periods: entry.periods, price: entry.price, pct: entry.pct, program: Boolean(data.program_loaded), basis};
            });
            applyFlowPeriodOverlay(flowRowsRaw());
            if (hukeState.tab === "flow") renderFlowRows();
          }
        }
      } catch (_) {
      } finally {
        flowPeriodInFlight = false;
      }
      // 한 패스(최대 40종목) 후에도 남은 종목이 있으면 이어서 로드(테마 전 종목 나열 등 대상이 많을 때).
      if (hukeState.tab === "flow") setTimeout(maybeLoadFlowPeriods, 80);
    }
    function filteredFlowRows() {
      const state = hukeState.flow;
      const period = state.period || "20d";
      const side = state.side || hukeState.flowSide || "buy";
      const investor = activeFlowInvestor();
      const basis = activeFlowBasis();
      const text = String(state.search || "").trim().toLowerCase();
      const comboMembers = flowComboMembers(investor);
      const rows = flowRowsRaw().filter(row => {
        const metric = flowPeriodMetric(row, period);
        if (comboMembers) {
          // 동시 수급: 멤버 전원이 같은 방향이어야 통과. 매수=전원 순매수(양매수), 매도=전원 순매도(양매도).
          const vals = flowComboMemberBasisValues(metric, row, comboMembers, basis);
          if (!vals) return false;
          if (side === "buy" && !vals.every(v => v > 0)) return false;
          if (side === "sell" && !vals.every(v => v < 0)) return false;
          if (side === "all" && !(vals.every(v => v > 0) || vals.every(v => v < 0))) return false;
        } else {
          const value = flowMetricBasisValue(metric, row, investor, basis);
          // 전체(all) 모드에선 아직 수급이 로드 안 된 종목도 표시(값 "-", 로드되면 채워짐) — 테마 전 종목 나열용.
          if (value === null) return side === "all";
          if (side === "buy" && value < 0) return false;
          if (side === "sell" && value >= 0) return false;
        }
        if (text) {
          const haystack = [row.name, row.code, row.theme, row.subtheme, row.badge].join(" ").toLowerCase();
          if (!haystack.includes(text)) return false;
        }
        return true;
      });
      const sort = state.sort || "streak";
      const directional = (a, b, getter) => {
        const va = Number(getter(a)) || 0;
        const vb = Number(getter(b)) || 0;
        if (side === "sell") return va - vb;
        if (side === "buy") return vb - va;
        return Math.abs(vb) - Math.abs(va);
      };
      rows.sort((a, b) => {
        const ma = flowPeriodMetric(a, period);
        const mb = flowPeriodMetric(b, period);
        if (sort === "ratio") return directional(a, b, row => flowMetricRatio(flowPeriodMetric(row, period), investor));
        if (sort === "quantity") return directional(a, b, row => flowMetricBasisValue(flowPeriodMetric(row, period), row, investor, basis));
        const streakDiff = directional(a, b, row => flowMetricStreak(flowPeriodMetric(row, period), investor));
        return streakDiff || directional(a, b, row => flowMetricBasisValue(flowPeriodMetric(row, period), row, investor, basis));
      });
      return rows;
    }
    function populateFlowThemeMenu() {
      // 테마 드롭다운 옵션 = "전체" + base 테마(sectors). 데이터 로드 후 1회 채운다.
      const menu = document.querySelector('[data-flow-dropdown="theme"] .flow-dropdown-menu');
      if (!menu) return;
      const sectors = (hukeState.payload?.theme_map?.sectors || []).map(s => String(s.name || "")).filter(Boolean);
      if (!sectors.length || menu.dataset.filled === String(sectors.length)) return;
      menu.dataset.filled = String(sectors.length);
      menu.innerHTML = [`<button class="huke-filter" type="button" data-flow-theme="">전체</button>`]
        .concat(sectors.map(name => `<button class="huke-filter" type="button" data-flow-theme="${escapeHtml(name)}">${escapeHtml(name)}</button>`)).join("");
    }
    function updateFlowControls() {
      const state = hukeState.flow;
      populateFlowThemeMenu();
      document.querySelectorAll("[data-flow-theme]").forEach(button => button.classList.toggle("is-active", (button.dataset.flowTheme || "") === (state.theme || "")));
      document.querySelectorAll("[data-flow-period]").forEach(button => button.classList.toggle("is-active", button.dataset.flowPeriod === state.period));
      document.querySelectorAll("[data-flow-side]").forEach(button => button.classList.toggle("is-active", button.dataset.flowSide === state.side));
      document.querySelectorAll("[data-flow-sort]").forEach(button => button.classList.toggle("is-active", button.dataset.flowSort === state.sort));
      // 값 정렬(quantity) 옵션 라벨은 표시기준을 그대로 따라간다 → 금액순/수량순. 표시기준과 헷갈리지 않게.
      document.querySelectorAll('[data-flow-sort="quantity"]').forEach(button => {
        button.textContent = activeFlowBasis() === "amount" ? "금액순" : "수량순";
      });
      document.querySelectorAll("[data-flow-investor]").forEach(button => button.classList.toggle("is-active", button.dataset.flowInvestor === activeFlowInvestor()));
      document.querySelectorAll("[data-flow-basis]").forEach(button => button.classList.toggle("is-active", button.dataset.flowBasis === activeFlowBasis()));
      document.querySelectorAll("[data-flow-products-toggle]").forEach(button => {
        const on = Boolean(state.includeProducts);
        button.classList.toggle("is-active", on);
        button.setAttribute("aria-pressed", on ? "true" : "false");
        button.textContent = on ? "ETF 포함 ✓" : "ETF 포함";
      });
      if ($("flowSearch") && $("flowSearch").value !== state.search) $("flowSearch").value = state.search || "";
      updateFlowDropdownLabels();
    }
    function updateFlowDropdownLabels() {
      document.querySelectorAll(".flow-dropdown").forEach(dropdown => {
        const trigger = dropdown.querySelector(".flow-dropdown-trigger");
        const active = dropdown.querySelector(".flow-dropdown-menu .huke-filter.is-active") || dropdown.querySelector(".flow-dropdown-menu .huke-filter");
        if (trigger && active) trigger.textContent = active.textContent;
      });
    }
    function renderFlowRows() {
      const data = hukeState.payload || {};
      const flow = data.flow || {};
      const state = hukeState.flow;
      updateFlowControls();
      applyFlowPeriodOverlay(flowRowsRaw());  // 새로고침으로 갈린 base 행에 캐시된 ka10059 오버레이 재적용
      maybeLoadFlowPeriods();
      const rows = filteredFlowRows();
      const period = state.period || "20d";
      const investor = activeFlowInvestor();
      const basis = activeFlowBasis();
      const investorLabel = flowInvestorMeta[investor].label;
      const sideLabel = flowComboMembers(investor)
        ? (state.side === "sell" ? "양매도" : state.side === "all" ? "동반" : "양매수")
        : (state.side === "sell" ? "순매도" : state.side === "all" ? "전체" : "순매수");
      // 값(quantity) 정렬은 표시값을 그대로 따르므로 칩에 따로 안 적는다. 다른 축(연속일/비율/흐름)일 때만 "· OO순" 추가.
      const sortExtra = state.sort === "ratio" ? " · 수급비율순" : state.sort === "streak" ? " · 연속일순" : "";
      $("flowBadge").textContent = `${period.toUpperCase()} ${investorLabel} ${sideLabel} · ${basis === "amount" ? "금액(억)" : "수량(주)"}${sortExtra}`;
      $("flowRankTitle").textContent = state.theme ? `${investorLabel} 수급 · ${state.theme}` : `${investorLabel} 수급 순위`;
      // 수급 컬럼을 선택 투자자에 맞춰 동적 재구성(단일=1개, 콤보=합계+각 멤버).
      const supplyCols = flowSupplyColumns(investor);
      // 헤더는 주체명만(외국인/기관/…). 금액/수량 구분은 상단 배지·거래대금 열로 충분해 접미사 생략.
      if ($("flowHeadRow")) $("flowHeadRow").innerHTML =
        `<th>순위</th><th>종목</th><th>현재가</th><th>등락률</th>`
        + supplyCols.map(c => `<th>${escapeHtml(c.label)}</th>`).join("")
        + `<th>거래대금</th><th>거래량</th><th>전일 거래량</th><th>수급 비율</th><th>연속일</th>`;
      $("flowCacheLabel").textContent = state.theme
        ? `${escapeHtml(state.theme)} 세부 종목 · ${hukeFormatNumber(flowRowsRaw().length)}종목`
        : `데이터 기준 ${escapeHtml((flow.summary || {}).latest || "-")} · ${hukeFormatNumber(flowRowsRaw().length)}종목`;
      $("flowNote").textContent = "";
      $("flowRankRows").innerHTML = rows.length ? rows.map((row, idx) => {
        const metric = flowPeriodMetric(row, period);
        const qty = flowMetricQuantity(metric, investor);
        const ratio = flowMetricRatio(metric, investor);
        const streak = flowMetricStreak(metric, investor);
        const volume = metric && flowHasNumber(metric.volume) ? Number(metric.volume) : null;
        const prevVolume = metric && flowHasNumber(metric.prev_volume) ? Number(metric.prev_volume) : null;
        const tradeValue = metric && flowHasNumber(metric.trade_value) ? Number(metric.trade_value) : null;  // 백만원 → 억 = /100
        const up = Number(row.pct) >= 0;
        const priceValue = Number(row.price);
        const priceText = Number.isFinite(priceValue) && priceValue > 0 ? `${hukeFormatNumber(priceValue)}원` : "현재가 확인";
        const isCombo = Boolean(flowComboMembers(investor));
        const streakText = streak ? (isCombo ? `동반 ${Math.abs(streak)}일` : `${streak >= 0 ? "매수" : "매도"} ${Math.abs(streak)}일`) : "-";
        // 수급 셀도 헤더와 같은 동적 컬럼(합계+각 멤버 또는 단일).
        const supplyTds = supplyCols.map(c => {
          const v = flowMetricBasisValue(metric, row, c.key, basis);
          const cls = v === null ? "" : v >= 0 ? "huke-up" : "huke-down";
          return `<td class="${cls}">${flowFormatBasisValue(v, basis)}</td>`;
        }).join("");
        const ratioClass = qty === null ? "" : qty >= 0 ? "huke-up" : "huke-down";
        const streakClass = streak === 0 ? "" : streak >= 0 ? "huke-up" : "huke-down";
        return `<tr data-stock-code="${escapeHtml(row.code)}" data-stock-name="${escapeHtml(row.name)}">
          <td>${idx + 1}</td>
          <td><span class="huke-stock-name">${escapeHtml(row.name)}</span><span class="huke-code">${escapeHtml(row.theme || "")}${row.subtheme ? ` · ${escapeHtml(row.subtheme)}` : ""}</span></td>
          <td>${priceText}</td>
          <td class="${up ? "huke-up" : "huke-down"}">${hukeFormatPct(row.pct)}</td>
          ${supplyTds}
          <td>${tradeValue === null ? "-" : `${Math.round(tradeValue / 100).toLocaleString("ko-KR")}억`}</td>
          <td>${volume === null ? "-" : hukeFormatNumber(volume)}</td>
          <td>${prevVolume === null ? "-" : hukeFormatNumber(prevVolume)}</td>
          <td class="${ratioClass}">${Number.isFinite(ratio) ? `${ratio > 0 ? "+" : ""}${ratio.toFixed(2)}%` : "-"}</td>
          <td class="${streakClass}">${escapeHtml(streakText)}</td>
        </tr>`;
      }).join("") : `<tr><td colspan="${9 + supplyCols.length}" class="empty-note">조건에 맞는 수급 데이터가 없습니다.</td></tr>`;
      insertFlowChartRow();  // 재렌더로 지워진 인라인 차트 행 복원(chartCode 유지 시)
    }
    // 오른쪽 상세 패널: 순위에서 종목 클릭 → 최근 2주(10영업일) 일별 5주체 수급.
    const flowDetailCache = {};  // `${code}:${basis}` → /api/flow-daily 응답(표시기준 전환 시 재조회 없이 재활용)
    function flowDetailDate(ymd) {
      const s = String(ymd || "").replace(/\D/g, "");
      return s.length === 8 ? `${s.slice(4, 6)}/${s.slice(6, 8)}` : (ymd || "-");
    }
    function flowDetailCell(value, basis) {
      // 좁은 패널용 콤팩트 표기(단위는 부제에 명시). amount=백만원→억(정수), quantity=주(1만↑는 '만' 축약).
      if (value === null || value === undefined) return {text: "-", cls: ""};
      const v = basis === "amount" ? Number(value) / 100 : Number(value);
      if (!Number.isFinite(v)) return {text: "-", cls: ""};
      const cls = v > 0 ? "huke-up" : v < 0 ? "huke-down" : "";
      const sign = v > 0 ? "+" : v < 0 ? "-" : "";
      const a = Math.abs(v);
      const text = (basis === "quantity" && a >= 10000)
        ? `${sign}${Math.round(a / 10000).toLocaleString("ko-KR")}만`
        : `${sign}${Math.round(a).toLocaleString("ko-KR")}`;
      return {text, cls};
    }
    function renderFlowDetail(data, name) {
      const basis = data.basis || activeFlowBasis();
      const unitTxt = basis === "amount" ? "금액(억)" : "수량(주)";
      $("flowDetailName").textContent = name || hukeState.flow.detailName || data.code;
      $("flowDetailSub").textContent = `${escapeHtml(data.code)} · 최근 2주 일별 수급 · ${unitTxt}`;
      const rows = data.rows || [];
      if (!rows.length) { $("flowDetailBody").innerHTML = `<p class="flow-detail-empty">표시할 일별 수급이 없습니다.</p>`; return; }
      const body = rows.map(r => {
        const cells = ["foreign", "institution", "pension", "program"].map(k => {
          const f = flowDetailCell(r[k], basis);
          return `<td class="${f.cls}">${f.text}</td>`;
        }).join("");
        return `<tr><td>${flowDetailDate(r.date)}</td>${cells}</tr>`;
      }).join("");
      $("flowDetailBody").innerHTML = `<table class="flow-detail-table"><thead><tr>`
        + `<th>날짜</th><th>외국인</th><th>기관</th><th>연기금</th><th>프로그램</th>`
        + `</tr></thead><tbody>${body}</tbody></table>`;
    }
    async function loadFlowDetail(code, name) {
      if (!code) return;
      const state = hukeState.flow;
      state.detailCode = code;
      state.detailName = name || code;
      const panel = $("flowDetailPanel");
      if (panel) panel.classList.add("is-open");
      const basis = activeFlowBasis();
      $("flowDetailName").textContent = name || code;
      $("flowDetailSub").textContent = `${escapeHtml(code)} · 최근 2주 일별 수급`;
      const cacheKey = `${code}:${basis}`;
      if (flowDetailCache[cacheKey]) { renderFlowDetail(flowDetailCache[cacheKey], name); return; }
      $("flowDetailBody").innerHTML = `<p class="flow-detail-empty">불러오는 중…</p>`;
      try {
        const res = await fetch(`/api/flow-daily?code=${encodeURIComponent(code)}&days=10&basis=${encodeURIComponent(basis)}`);
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || "조회 실패");
        flowDetailCache[cacheKey] = data;
        if (state.detailCode === code && activeFlowBasis() === basis) renderFlowDetail(data, name);  // 마지막 선택만 반영(레이스 방지)
      } catch (err) {
        if (state.detailCode === code) $("flowDetailBody").innerHTML = `<p class="flow-detail-empty">수급을 불러오지 못했습니다.<br>${escapeHtml(String((err && err.message) || err))}</p>`;
      }
    }
    function refreshFlowDetailIfOpen() {
      const state = hukeState.flow;
      if (state.detailCode) loadFlowDetail(state.detailCode, state.detailName);
    }
    // 인라인 종목 차트: 순위에서 클릭한 행 바로 아래에 홈 차트급 기능(기간/MA/볼린저/레전드)으로 삽입(같은 행 재클릭 = 접기).
    const flowChartCache = {};  // `${code}:${period}` → 원본 candles
    const flowInlineOpts = {period: "daily", ma: {ma5: true, ma20: true, ma60: true, ma120: true}, bollinger: false};
    const FLOW_INLINE_MA = [["ma5", "MA5", "#f59e0b"], ["ma20", "MA20", "#22c55e"], ["ma60", "MA60", "#38bdf8"], ["ma120", "MA120", "#a78bfa"]];
    const FLOW_INLINE_PERIODS = [["minute", "분"], ["daily", "일"], ["weekly", "주"], ["monthly", "월"]];
    const FLOW_INLINE_VISIBLE = {minute: 120, daily: 120, weekly: 80, monthly: 60};
    let flowInlineLwc = null;   // {chart, code} — 재생성/제거 전 dispose용
    function disposeFlowInlineChart() {
      if (flowInlineLwc && flowInlineLwc.chart) { try { flowInlineLwc.chart.remove(); } catch (err) {} }
      flowInlineLwc = null;
      document.querySelectorAll("#flowRankRows .flow-chart-row").forEach(row => row.remove());
    }
    function flowInlineTime(t, minute) {
      const s = String(t || "");
      if (!minute) return s.length >= 8 ? `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}` : s;
      // 분봉 'YYYYMMDDHHMMSS'(KST) → UNIX 초(LWC intraday 형식)
      return Math.floor(Date.UTC(+s.slice(0, 4), +s.slice(4, 6) - 1, +s.slice(6, 8), +s.slice(8, 10), +s.slice(10, 12), +s.slice(12, 14) || 0) / 1000) - 9 * 3600;
    }
    function insertFlowChartRow() {
      disposeFlowInlineChart();
      const code = hukeState.flow.chartCode;
      if (!code) return;
      const anchor = document.querySelector(`#flowRankRows tr[data-stock-code="${code}"]`);
      if (!anchor) return;  // 필터/정렬로 행이 사라지면 다시 나타날 때 재삽입됨(renderFlowRows 말미 호출)
      const tr = document.createElement("tr");
      tr.className = "flow-chart-row";
      const periodBtns = FLOW_INLINE_PERIODS.map(([v, label]) =>
        `<button class="huke-filter${flowInlineOpts.period === v ? " is-active" : ""}" type="button" data-inline-period="${v}">${label}</button>`).join("");
      const maBtns = FLOW_INLINE_MA.map(([key, label, color]) =>
        `<button class="huke-filter${flowInlineOpts.ma[key] ? " is-active" : ""}" type="button" data-inline-ma="${key}" style="--ma-color:${color}">${label}</button>`).join("");
      const bbBtn = `<button class="huke-filter${flowInlineOpts.bollinger ? " is-active" : ""}" type="button" data-inline-bb>BB(20,2)</button>`;
      tr.innerHTML = `<td colspan="${9 + flowSupplyColumns().length}"><div class="flow-inline-wrap">
        <div class="flow-inline-toolbar">
          <div class="flow-inline-group">${periodBtns}</div>
          <div class="flow-inline-group">${maBtns}${bbBtn}</div>
          <span class="flow-inline-legend">-</span>
        </div>
        <div class="flow-inline-chart"><p class="flow-detail-empty">차트 불러오는 중…</p></div>
      </div></td>`;
      anchor.after(tr);
      // 툴바: 기간/MA/볼린저 토글 → 옵션 갱신 후 행 재구성(캐시 히트 시 즉시 리렌더)
      tr.querySelector(".flow-inline-toolbar").addEventListener("click", event => {
        const pBtn = event.target.closest("[data-inline-period]");
        const maBtn = event.target.closest("[data-inline-ma]");
        const bb = event.target.closest("[data-inline-bb]");
        if (pBtn) flowInlineOpts.period = pBtn.dataset.inlinePeriod;
        else if (maBtn) flowInlineOpts.ma[maBtn.dataset.inlineMa] = !flowInlineOpts.ma[maBtn.dataset.inlineMa];
        else if (bb) flowInlineOpts.bollinger = !flowInlineOpts.bollinger;
        else return;
        insertFlowChartRow();
      });
      const box = tr.querySelector(".flow-inline-chart");
      const legendEl = tr.querySelector(".flow-inline-legend");
      const period = flowInlineOpts.period;
      const cacheKey = `${code}:${period}`;
      if (flowChartCache[cacheKey]) { renderFlowInlineChart(box, legendEl, code, flowChartCache[cacheKey]); return; }
      fetch(`/api/chart?symbol=${encodeURIComponent(code)}&period=${encodeURIComponent(period)}&daily_scope=1&minute_scope=5&visible_count=${FLOW_INLINE_VISIBLE[period] || 120}&ts=${Date.now()}`)
        .then(res => res.json())
        .then(data => {
          const candles = ((((data || {}).chart || {}).periods || {})[period] || {}).candles || [];
          if (!candles.length) throw new Error("차트 데이터 없음");
          flowChartCache[cacheKey] = candles;
          if (hukeState.flow.chartCode === code && flowInlineOpts.period === period && box.isConnected) renderFlowInlineChart(box, legendEl, code, candles);
        })
        .catch(err => { if (box.isConnected) box.innerHTML = `<p class="flow-detail-empty">차트를 불러오지 못했습니다. ${escapeHtml(String((err && err.message) || err))}</p>`; });
    }
    function flowInlineBollinger(rows) {
      // 볼린저밴드(20, 2σ) — 홈 차트와 동일 스펙. 종가 기준 클라이언트 계산.
      const upper = [], mid = [], lower = [];
      for (let i = 19; i < rows.length; i++) {
        const win = rows.slice(i - 19, i + 1);
        const mean = win.reduce((sum, r) => sum + r.close, 0) / 20;
        const sd = Math.sqrt(win.reduce((sum, r) => sum + (r.close - mean) * (r.close - mean), 0) / 20);
        upper.push({time: rows[i].time, value: mean + 2 * sd});
        mid.push({time: rows[i].time, value: mean});
        lower.push({time: rows[i].time, value: mean - 2 * sd});
      }
      return {upper, mid, lower};
    }
    function renderFlowInlineChart(box, legendEl, code, candles) {
      if (!(window.LightweightCharts && LightweightCharts.createChart)) { box.innerHTML = `<p class="flow-detail-empty">차트 엔진을 불러오지 못했습니다.</p>`; return; }
      box.innerHTML = "";
      const minute = flowInlineOpts.period === "minute";
      const chart = LightweightCharts.createChart(box, {
        width: box.clientWidth || 800, height: 340,
        layout: {background: {type: "solid", color: "transparent"}, textColor: "#9aa6b3", fontSize: 11},
        grid: {vertLines: {color: "rgba(148,163,184,.08)"}, horzLines: {color: "rgba(148,163,184,.08)"}},
        rightPriceScale: {borderColor: "rgba(148,163,184,.22)", scaleMargins: {top: 0.08, bottom: 0.24}},
        timeScale: {borderColor: "rgba(148,163,184,.22)", rightOffset: 3, fixLeftEdge: true, fixRightEdge: true, timeVisible: minute, secondsVisible: false},
        crosshair: {mode: 0}
      });
      const candleSeries = chart.addCandlestickSeries({upColor: "#ef4444", downColor: "#3b82f6", borderUpColor: "#ef4444", borderDownColor: "#3b82f6", wickUpColor: "#ef4444", wickDownColor: "#3b82f6"});
      const volSeries = chart.addHistogramSeries({priceScaleId: "", priceFormat: {type: "volume"}});
      chart.priceScale("").applyOptions({scaleMargins: {top: 0.82, bottom: 0}});
      const rows = candles.map(c => {
        const row = {
          time: flowInlineTime(c.time, minute),
          open: Number(c.open), high: Number(c.high), low: Number(c.low), close: Number(c.close),
          volume: Number(c.volume) || 0, label: c.label || String(c.time || "")
        };
        FLOW_INLINE_MA.forEach(([key]) => { row[key] = Number(c[key]); });
        return row;
      }).filter(r => Number.isFinite(r.open) && Number.isFinite(r.close));
      candleSeries.setData(rows.map(r => ({time: r.time, open: r.open, high: r.high, low: r.low, close: r.close})));
      volSeries.setData(rows.map(r => ({time: r.time, value: r.volume, color: r.close >= r.open ? "rgba(239,68,68,.45)" : "rgba(59,130,246,.45)"})));
      FLOW_INLINE_MA.forEach(([key, label, color]) => {
        if (!flowInlineOpts.ma[key]) return;
        const data = rows.filter(r => Number.isFinite(r[key])).map(r => ({time: r.time, value: r[key]}));
        if (data.length) chart.addLineSeries({color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false}).setData(data);
      });
      if (flowInlineOpts.bollinger && rows.length >= 20) {
        const bb = flowInlineBollinger(rows);
        chart.addLineSeries({color: "#38bdf8", lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false}).setData(bb.upper);
        chart.addLineSeries({color: "rgba(148,163,184,.7)", lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false}).setData(bb.mid);
        chart.addLineSeries({color: "#38bdf8", lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false}).setData(bb.lower);
      }
      // 크로스헤어 레전드: 날짜 · 시/고/저/종 · 등락% · 거래량 (기본 = 마지막 봉)
      const byTime = new Map(rows.map((r, i) => [typeof r.time === "object" ? JSON.stringify(r.time) : String(r.time), i]));
      const legendText = idx => {
        const r = rows[idx];
        if (!r) return "-";
        const prev = rows[idx - 1];
        const pct = prev && prev.close ? (r.close - prev.close) / prev.close * 100 : null;
        const pctTxt = pct === null ? "" : ` (${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%)`;
        return `${r.label}  시 ${hukeFormatNumber(r.open)}  고 ${hukeFormatNumber(r.high)}  저 ${hukeFormatNumber(r.low)}  종 ${hukeFormatNumber(r.close)}${pctTxt}  거래량 ${hukeFormatNumber(r.volume)}`;
      };
      if (legendEl) {
        legendEl.textContent = legendText(rows.length - 1);
        chart.subscribeCrosshairMove(param => {
          if (!param || !param.time) { legendEl.textContent = legendText(rows.length - 1); return; }
          const idx = byTime.get(typeof param.time === "object" ? JSON.stringify(param.time) : String(param.time));
          if (idx !== undefined) legendEl.textContent = legendText(idx);
        });
      }
      const n = Math.min(FLOW_INLINE_VISIBLE[flowInlineOpts.period] || 120, rows.length);
      chart.timeScale().setVisibleLogicalRange({from: rows.length - n - 0.5, to: rows.length - 0.5});
      flowInlineLwc = {chart, code};
    }
    function industryFlowDateForInput(value) {
      const digits = String(value || "").replace(/\D/g, "");
      return digits.length === 8 ? `${digits.slice(0, 4)}-${digits.slice(4, 6)}-${digits.slice(6, 8)}` : "";
    }
    function industryFlowDateFromInput(value) {
      return String(value || "").replace(/\D/g, "").slice(0, 8);
    }
    function industryFlowCompactDate(value) {
      const digits = String(value || "").replace(/\D/g, "");
      return digits.length === 8 ? `${digits.slice(4, 6)}/${digits.slice(6, 8)}` : "-";
    }
    function updateIndustryFlowControls() {
      const state = hukeState.industryFlow;
      document.querySelectorAll("[data-industry-market]").forEach(button => {
        button.classList.toggle("is-active", button.dataset.industryMarket === state.market);
      });
      document.querySelectorAll("[data-industry-unit]").forEach(button => {
        button.classList.toggle("is-active", button.dataset.industryUnit === state.unit);
      });
      document.querySelectorAll("[data-industry-exchange]").forEach(button => {
        button.classList.toggle("is-active", button.dataset.industryExchange === state.exchange);
      });
      document.querySelectorAll("[data-industry-period]").forEach(button => {
        button.classList.toggle("is-active", button.dataset.industryPeriod === state.period);
      });
      if ($("industryFlowStart")) $("industryFlowStart").value = industryFlowDateForInput(state.start);
      if ($("industryFlowEnd")) $("industryFlowEnd").value = industryFlowDateForInput(state.end);
    }
    function industryFlowSignedClass(value) {
      const n = Number(value);
      if (!Number.isFinite(n) || n === 0) return "";
      return n > 0 ? "huke-up" : "huke-down";
    }
    function industryFlowValueText(value, unit = hukeState.industryFlow.unit) {
      const n = Number(value);
      if (!Number.isFinite(n)) return "-";
      if (unit === "qty") {
        return `${n > 0 ? "+" : ""}${Math.round(n).toLocaleString("ko-KR")}천주`;
      }
      // ka10051 금액은 이미 '억' 단위(키움 HTS [0797] 금액(억) 기준). 추가 환산 없이 그대로 표시.
      return `${n > 0 ? "+" : ""}${Math.round(n).toLocaleString("ko-KR")}억`;
    }
    function industryFlowRows(payload = hukeState.industryFlow.payload) {
      const text = String(hukeState.industryFlow.search || "").trim().toLowerCase();
      const rows = Array.isArray(payload?.rows) ? payload.rows : [];
      if (!text) return rows;
      return rows.filter(row => [row.name, row.code, row.market].some(value => String(value || "").toLowerCase().includes(text)));
    }
    function renderIndustryFlow(payload = hukeState.industryFlow.payload) {
      updateIndustryFlowControls();
      const state = hukeState.industryFlow;
      const columns = Array.isArray(payload?.columns) ? payload.columns : [];
      const rows = industryFlowRows(payload);
      const unitLabel = payload?.unit_label || (state.unit === "qty" ? "수량(천주)" : "금액(억원)");
      $("industryFlowUnitBadge").textContent = state.unit === "qty" ? "수량(천주)" : "금액(억원)";
      const start = payload?.start_date || state.start || "";
      const end = payload?.end_date || state.end || "";
      if (start) state.start = start;
      if (end) state.end = end;
      const dateText = start && end && start !== end ? `${industryFlowCompactDate(start)}~${industryFlowCompactDate(end)}` : industryFlowCompactDate(end || start);
      const warnings = Array.isArray(payload?.warnings) ? payload.warnings.filter(Boolean) : [];
      const statusText = state.loading
        ? "조회 중"
        : payload?.status === "empty"
          ? "데이터 없음"
          : `${escapeHtml(payload?.market_label || "KOSPI")} · ${escapeHtml(payload?.exchange_label || "통합")} · ${escapeHtml(dateText)} · ${hukeFormatNumber(payload?.business_days || 0)}영업일`;
      $("industryFlowMeta").textContent = warnings.length ? `${statusText} · ${warnings[0]}` : statusText;
      const totals = payload?.summary?.totals || {};
      $("industryFlowSummaryPersonal").textContent = `개인 ${industryFlowValueText(totals.individual, state.unit)}`;
      $("industryFlowSummaryForeign").textContent = `외국인 ${industryFlowValueText(totals.foreign, state.unit)}`;
      $("industryFlowSummaryInstitution").textContent = `기관계 ${industryFlowValueText(totals.institution_total, state.unit)}`;
      $("industryFlowSummaryRows").textContent = `${hukeFormatNumber(rows.length)}개 업종`;
      $("industryFlowHead").innerHTML = `<tr><th>업종명</th><th>시장</th>${columns.map(col => `<th>${escapeHtml(col.label)}</th>`).join("")}</tr>`;
      if (state.loading && !payload) {
        $("industryFlowRows").innerHTML = `<tr><td colspan="${Math.max(3, columns.length + 2)}" class="empty-note">업종 수급 조회 중입니다.</td></tr>`;
        return;
      }
      if (!rows.length) {
        $("industryFlowRows").innerHTML = `<tr><td colspan="${Math.max(3, columns.length + 2)}" class="empty-note">조건에 맞는 업종 수급 데이터가 없습니다.</td></tr>`;
        return;
      }
      $("industryFlowRows").innerHTML = rows.map(row => {
        const values = row.values || {};
        return `<tr>
          <td><span class="industry-flow-name">${escapeHtml(row.name || "-")}</span><span class="industry-flow-code">${escapeHtml(row.code || "")}${row.days ? ` · ${hukeFormatNumber(row.days)}일 누적` : ""}</span></td>
          <td>${escapeHtml(row.market || "-")}</td>
          ${columns.map(col => {
            const value = values[col.key];
            return `<td class="${industryFlowSignedClass(value)}">${industryFlowValueText(value, state.unit)}</td>`;
          }).join("")}
        </tr>`;
      }).join("");
    }
    async function loadIndustryFlow(options = {}) {
      const state = hukeState.industryFlow;
      if (state.loading && !options.forceFresh) return;
      state.loading = true;
      renderIndustryFlow(state.payload);
      try {
        const params = new URLSearchParams({
          market: state.market || "kospi",
          unit: state.unit || "amount",
          exchange: state.exchange || "unified",
          period: state.period || "1d",
          ts: String(Date.now())
        });
        const start = industryFlowDateFromInput($("industryFlowStart")?.value) || state.start || "";
        const end = industryFlowDateFromInput($("industryFlowEnd")?.value) || state.end || "";
        if (start) params.set("start", start);
        if (end) params.set("end", end);
        if (options.forceFresh) params.set("refresh", "1");
        const res = await fetch(`/api/industry-flow?${params.toString()}`);
        const payload = await res.json();
        if (!res.ok || payload.error) throw new Error(payload.error || "업종 수급 조회 실패");
        state.payload = payload;
        state.start = payload.start_date || start;
        state.end = payload.end_date || end;
      } catch (err) {
        console.warn("industry flow failed", err);
        state.payload = {
          status: "empty",
          columns: state.payload?.columns || [],
          rows: [],
          summary: {totals: {}},
          warnings: [err.message || String(err)],
          unit_label: state.unit === "qty" ? "수량(천주)" : "금액(억원)"
        };
      } finally {
        state.loading = false;
        renderIndustryFlow(state.payload);
      }
    }
    function discoveryMovingAverage(values, size) {
      return values.map((value, idx) => {
        const start = Math.max(0, idx - size + 1);
        const slice = values.slice(start, idx + 1);
        return slice.reduce((sum, item) => sum + item, 0) / Math.max(1, slice.length);
      });
    }
    function discoveryFilteredRows() {
      const discovery = (hukeState.payload || {}).discovery || {};
      const state = hukeState.discovery;
      const text = String(state.search || "").trim().toLowerCase();
      const allRows = Array.isArray(discovery.candidates) ? discovery.candidates : [];
      let rows = allRows.filter(row => {
        const modes = Array.isArray(row.modes) ? row.modes.map(item => String(item).toLowerCase()) : [];
        if (state.mode && !modes.includes(state.mode)) return false;
        if (state.market !== "all" && String(row.market || "").toLowerCase() !== state.market) return false;
        if (state.signal !== "all" && String(row.signal || "") !== state.signal) return false;
        if (state.preset === "breakout" && !["first_up", "two_up", "trend"].includes(String(row.signal || ""))) return false;
        if (state.preset === "pullback" && !(String(row.signal || "") === "pullback" || Number(row.pct) < 0)) return false;
        if (state.preset === "rs" && Number(row.score) < 80) return false;
        // 추세: 추세정렬(점수 양호) + 상승 흐름. 보유 건강도: 수급 강해 보유진단 대상(hold 모드).
        if (state.preset === "trend" && !(Number(row.score) >= 70 && Number(row.streak) > 0)) return false;
        if (state.preset === "holding" && !modes.includes("hold")) return false;
        if (text && ![row.name, row.code, row.theme, row.market].some(value => String(value || "").toLowerCase().includes(text))) return false;
        return true;
      });
      rows.sort((a, b) => (Number(b.score) || 0) - (Number(a.score) || 0));
      if (state.limit !== "all") rows = rows.slice(0, Number(state.limit) || 100);
      return rows;
    }
    function drawDiscoveryLine(ctx, points, x, y, color, width = 1.4, dash = []) {
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      ctx.setLineDash(dash);
      ctx.beginPath();
      points.forEach((value, idx) => {
        if (!Number.isFinite(Number(value))) return;
        idx ? ctx.lineTo(x(idx), y(Number(value))) : ctx.moveTo(x(idx), y(Number(value)));
      });
      ctx.stroke();
      ctx.restore();
    }
    function aggregatePreviewCandlesToWeekly(candles) {
      const source = Array.isArray(candles) ? candles.filter(Boolean) : [];
      const grouped = [];
      for (let start = 0; start < source.length; start += 5) {
        const group = source.slice(start, start + 5);
        if (!group.length) continue;
        const first = group[0];
        const last = group[group.length - 1];
        const highs = group.map(candle => Number(candle.high)).filter(Number.isFinite);
        const lows = group.map(candle => Number(candle.low)).filter(Number.isFinite);
        grouped.push({
          ...last,
          time: last.time || first.time,
          label: last.label || first.label,
          open: Number(first.open),
          high: highs.length ? Math.max(...highs) : Number(last.high),
          low: lows.length ? Math.min(...lows) : Number(last.low),
          close: Number(last.close),
          volume: group.reduce((sum, candle) => sum + (Number(candle.volume) || 0), 0)
        });
      }
      return grouped;
    }
    function previewVisibleBars(rangeValue, candlePeriod = "daily", visibleValue = "") {
      const normalized = String(visibleValue || "").toLowerCase();
      if (normalized === "all") return 10000;
      const requested = Number(normalized);
      if (Number.isFinite(requested) && requested > 0) return Math.round(requested);
      return chartRangeBars(rangeValue, candlePeriod);
    }
    function previewMaWindows(settings = null) {
      if (!settings) return [20, 60, 120];
      return maWindows.filter(windowSize => settings[`ma${windowSize}`]);
    }
    function setPreviewEmpty(emptyId, text = "", visible = false) {
      if (!emptyId) return;
      const empty = $(emptyId);
      if (!empty) return;
      empty.textContent = text || "";
      empty.classList.toggle("hidden", !visible);
    }
    function updatePreviewLegend(legendId, maItems) {
      if (!legendId) return;
      const legend = $(legendId);
      if (!legend) return;
      legend.innerHTML = maItems.length ? maItems.map(windowSize => `<span class="legend-pill" style="color:${escapeHtml(maColor(windowSize))}">MA${windowSize}</span>`).join("") : "";
    }
    function updatePreviewVolumeResizeHandle(handleId, state, settings) {
      if (!handleId) return;
      const handle = $(handleId);
      if (!handle) return;
      const visible = Boolean(state && settings?.volume !== false && Number.isFinite(state.volumeSeparatorY));
      handle.classList.toggle("is-visible", visible);
      if (!visible) return;
      handle.style.left = `${state.pad.left}px`;
      handle.style.right = `${state.pad.right}px`;
      handle.style.top = `${state.volumeSeparatorY}px`;
      handle.setAttribute("aria-valuemin", String(Math.round(state.volumeBounds.min)));
      handle.setAttribute("aria-valuemax", String(Math.round(state.volumeBounds.max)));
      handle.setAttribute("aria-valuenow", String(Math.round(state.volH)));
    }
    function drawHukePreviewChart(row, canvasId = "hukePreviewChart", rangeValue = hukeState.discovery.range, candlePeriod = "daily", options = {}) {
      const canvas = $(canvasId);
      if (!canvas) return;
      const {ctx, W, H, scaleX, scaleY} = setupCanvasPixels(canvas);
      const hairline = crispSize(1, Math.max(scaleX, scaleY));
      ctx.clearRect(0, 0, W, H);
      ctx.fillStyle = "#000";
      ctx.fillRect(0, 0, W, H);
      const allCandles = Array.isArray(row?.chart?.candles) ? row.chart.candles : [];
      const settings = options.settings || null;
      const period = periodOrder.includes(String(candlePeriod || "")) ? String(candlePeriod || "") : (candlePeriod === "weekly" ? "weekly" : "daily");
      const requestedBars = previewVisibleBars(rangeValue, period, options.visibleCount || settings?.visibleCount || "");
      const sourcePeriod = String(row?.chart?.period || period);
      const aggregateWeekly = period === "weekly" && sourcePeriod !== "weekly";
      const sourceCount = aggregateWeekly ? Math.max(requestedBars * 5, requestedBars) : requestedBars;
      const sourceCandles = allCandles.slice(-sourceCount).map(item => ({...item}));
      const rawCandles = aggregateWeekly ? aggregatePreviewCandlesToWeekly(sourceCandles).slice(-requestedBars) : sourceCandles.slice(-requestedBars);
      if (!rawCandles.length) {
        setPreviewEmpty(options.emptyId, "차트 데이터 없음", true);
        updatePreviewLegend(options.legendId, []);
        updatePreviewVolumeResizeHandle(options.volumeResizeId, null, settings);
        ctx.fillStyle = "#9ca3af";
        ctx.font = "13px ui-sans-serif";
        ctx.fillText("차트 데이터 없음", W / 2 - 45, H / 2);
        return null;
      }
      setPreviewEmpty(options.emptyId, "", false);
      const rawCloses = rawCandles.map(item => Number(item.close));
      maWindows.forEach(windowSize => {
        const values = discoveryMovingAverage(rawCloses, windowSize);
        rawCandles.forEach((item, idx) => {
          item[`ma${windowSize}`] = values[idx];
        });
      });
      if (chartIndicatorsActive(settings)) recomputeChartIndicators(rawCandles);
      const showVolume = !settings || settings.volume !== false;
      const activeMa = previewMaWindows(settings);
      const pad = {
        left: W < 560 ? 36 : 42,
        right: W < 560 ? 56 : 62,
        top: 14,
        bottom: 20
      };
      const volumeBounds = {
        min: Math.min(Math.max(42, H * 0.12), Math.max(42, H - pad.top - pad.bottom - 110)),
        max: Math.max(42, H - pad.top - pad.bottom - 110)
      };
      const ratio = Number(options.volumeRatio);
      const {oscKeys, OSC_H, OSC_GAP, oscBlock} = oscBlockHeight(settings, H);
      const volH = showVolume ? Math.max(volumeBounds.min, Math.min(volumeBounds.max, Math.round(H * (Number.isFinite(ratio) && ratio > 0 ? ratio : 0.24)))) : 0;
      const priceBottom = Math.max(pad.top + 60, (showVolume ? H - pad.bottom - volH - 10 : H - pad.bottom) - oscBlock);
      const priceTop = pad.top;
      const priceH = Math.max(80, priceBottom - priceTop);
      const plotW = Math.max(10, W - pad.left - pad.right);
      const display = aggregateDisplayCandles(rawCandles, plotW, scaleX);
      const candles = display.candles;
      const priceValues = [];
      candles.forEach(candle => {
        ["open", "high", "low", "close", ...activeMa.map(windowSize => `ma${windowSize}`)].forEach(key => {
          const value = Number(candle[key]);
          if (Number.isFinite(value) && value > 0) priceValues.push(value);
        });
        if (settings && settings.bollinger) {
          [candle.bbUpper, candle.bbLower].forEach(value => { const n = Number(value); if (Number.isFinite(n) && n > 0) priceValues.push(n); });
        }
      });
      const minP = Math.min(...priceValues);
      const maxP = Math.max(...priceValues);
      const pPad = Math.max((maxP - minP) * 0.08, maxP * 0.005, 1);
      const axisMin = minP - pPad;
      const axisMax = maxP + pPad;
      const useLogScale = Boolean(settings?.logScale && Number.isFinite(axisMin) && Number.isFinite(axisMax) && axisMin > 0 && axisMax > 0);
      const axisLow = useLogScale ? Math.log(axisMin) : axisMin;
      const axisHigh = useLogScale ? Math.log(axisMax) : axisMax;
      const axisRange = Math.max(axisHigh - axisLow, 0.000001);
      const maxVol = Math.max(...candles.map(candle => Number(candle.volume) || 0), 1);
      const step = plotW / Math.max(candles.length, 1);
      const bodyW = kiwoomCandleBodyWidth(step, 14, scaleX);
      const mapX = idx => pad.left + idx * step + step / 2;
      const mapY = price => {
        const value = Number(price);
        if (!Number.isFinite(value)) return priceBottom;
        const axisValue = useLogScale ? Math.log(Math.max(value, 0.000001)) : value;
        return priceTop + (axisHigh - axisValue) / axisRange * priceH;
      };
      const volTop = showVolume ? priceBottom + 12 : priceBottom;
      const volBottom = showVolume ? volTop + volH : priceBottom;
      const oscPanes = buildOscPanesFrom(oscKeys, showVolume ? volBottom : priceBottom, OSC_H, OSC_GAP);
      const chartBottom = oscPanes.length ? oscPanes[oscPanes.length - 1].bottom : (showVolume ? volBottom : priceBottom);
      const volumeSeparatorY = showVolume ? priceBottom + 6 : null;
      ctx.strokeStyle = "rgba(148,163,184,.16)";
      ctx.lineWidth = hairline;
      ctx.font = "11px ui-sans-serif, system-ui";
      ctx.fillStyle = "#cbd5e1";
      ctx.textAlign = "left";
      for (let i = 0; i <= 5; i += 1) {
        const yy = crispPixel(priceTop + priceH * i / 5, scaleY);
        const axisLabel = axisHigh - axisRange * i / 5;
        const priceLabel = useLogScale ? Math.exp(axisLabel) : axisLabel;
        ctx.beginPath(); ctx.moveTo(pad.left, yy); ctx.lineTo(W - pad.right, yy); ctx.stroke();
        ctx.fillText(formatNumber(priceLabel), W - pad.right + 8, yy + 4);
      }
      for (let i = 0; i <= 4; i += 1) {
        const idx = Math.floor((candles.length - 1) * i / 4);
        const xx = crispPixel(mapX(idx), scaleX);
        ctx.beginPath(); ctx.moveTo(xx, priceTop); ctx.lineTo(xx, chartBottom); ctx.stroke();
        ctx.fillStyle = "#cbd5e1";
        ctx.fillText(String(candles[idx]?.label || ""), Math.max(6, Math.min(W - 54, xx - 22)), H - 7);
      }
      drawChartDaySeparators(ctx, candles, {period, mapX, step, priceTop, volBottom: chartBottom, scaleX, scaleY});
      candles.forEach((candle, idx) => {
        const x = mapX(idx);
        const cx = crispPixel(x, scaleX);
        const open = Number(candle.open);
        const close = Number(candle.close);
        const high = Number(candle.high);
        const low = Number(candle.low);
        const up = close >= open;
        const color = up ? "#ef4444" : "#3b82f6";
        ctx.strokeStyle = color;
        ctx.fillStyle = color;
        ctx.lineWidth = hairline;
        ctx.beginPath();
        ctx.moveTo(cx, crispPixel(mapY(high), scaleY));
        ctx.lineTo(cx, crispPixel(mapY(low), scaleY));
        ctx.stroke();
        const rawY1 = mapY(Math.max(open, close));
        const rawY2 = mapY(Math.min(open, close));
        const {bodyX, bodyWidth} = drawKiwoomCandleBody(ctx, x, rawY1, rawY2, bodyW, step, color, scaleX, scaleY);
        if (showVolume) {
          const vh = (Number(candle.volume) || 0) / maxVol * (volBottom - volTop);
          ctx.fillStyle = up ? "rgba(239,68,68,.58)" : "rgba(59,130,246,.62)";
          ctx.fillRect(bodyX, crispRect(volBottom - vh, scaleY), bodyWidth, crispSize(vh, scaleY));
        }
      });
      activeMa.forEach(windowSize => {
        drawLine(ctx, candles.map(candle => candle[`ma${windowSize}`]), maColor(windowSize), mapX, mapY, {scaleX, scaleY});
      });
      drawBollingerOverlay(ctx, candles, settings, mapX, mapY, scaleX, scaleY);
      ctx.strokeStyle = "rgba(148,163,184,.18)";
      ctx.lineWidth = hairline;
      const separatorY = crispPixel(priceBottom + 6, scaleY);
      if (showVolume) {
        ctx.beginPath(); ctx.moveTo(pad.left, separatorY); ctx.lineTo(W - pad.right, separatorY); ctx.stroke();
      }
      oscPanes.forEach(pane => drawOscillatorPane(ctx, pane, {candles, mapX, bodyW, pad, W, hairline, scaleX, scaleY, indColors: (settings && settings.indColors) || {}}));
      updatePreviewLegend(options.legendId, activeMa);
      const state = {canvasId, candles, allCandles: rawCandles, mapX, mapY, pad, W, H, priceTop, priceBottom, volTop, volBottom, oscPanes, chartBottom, volH, volumeBounds, volumeSeparatorY, step, plotW, period, scaleX, scaleY, useLogScale};
      updatePreviewVolumeResizeHandle(options.volumeResizeId, state, settings);
      return state;
    }
    function discoveryPreviewVisibleCount(rangeValue) {
      const value = String(rangeValue || "").toLowerCase();
      if (value === "1m") return "60";
      if (value === "3m") return "120";
      if (value === "6m") return "240";
      if (value === "1y") return "300";
      return "600";
    }
    function rowWithLivePreviewChart(row, chart, rangeValue, period = "daily") {
      const periods = chart && chart.periods ? chart.periods : {};
      const item = periods[period] || periods.daily || periods.weekly || periods.minute || Object.values(periods)[0] || {};
      const candles = Array.isArray(item.candles) ? item.candles.map(candle => ({...candle})) : [];
      if (!candles.length) return row;
      const rawCloses = candles.map(candle => Number(candle.close));
      [20, 60, 120].forEach(windowSize => {
        const values = discoveryMovingAverage(rawCloses, windowSize);
        candles.forEach((candle, idx) => {
          candle[`ma${windowSize}`] = values[idx];
        });
      });
      const recent = candles.slice(-40);
      const highs = recent.map(candle => Number(candle.high)).filter(Number.isFinite);
      const lows = recent.map(candle => Number(candle.low)).filter(Number.isFinite);
      const resistance = highs.length ? Math.max(...highs) * 1.03 : Number(row?.chart?.resistance);
      const support = lows.length ? Math.min(...lows) * 0.97 : Number(row?.chart?.support);
      return {
        ...row,
        chart: {
          ...(row?.chart || {}),
          source: chart.source || "kiwoom_chart",
          basis: item.label || chart.default_period || String(rangeValue || "").toUpperCase(),
          period,
          candles,
          resistance: Number.isFinite(resistance) ? Number(resistance.toFixed(2)) : row?.chart?.resistance,
          support: Number.isFinite(support) ? Number(support.toFixed(2)) : row?.chart?.support
        }
      };
    }
    function readDiscoveryChartSettings() {
      maWindows.forEach(w => { const el = $(`discChartMA${w}`); if (el) discoveryChartSettings[`ma${w}`] = el.checked; });
      const v = $("discChartVolume"); if (v) discoveryChartSettings.volume = v.checked;
      const cr = $("discChartCrosshair"); if (cr) discoveryChartSettings.crosshair = cr.checked;
      const lg = $("discChartLogScale"); if (lg) discoveryChartSettings.logScale = lg.checked;
      const indMap = {Bollinger: "bollinger", Rsi: "rsi", Macd: "macd", Stoch: "stoch"};
      discoveryChartSettings.indColors = discoveryChartSettings.indColors || {};
      Object.keys(indMap).forEach(k => {
        const cb = $(`discChartInd${k}`); if (cb) discoveryChartSettings[indMap[k]] = cb.checked;
        const col = $(`discChartIndColor${k}`); if (col) discoveryChartSettings.indColors[indMap[k]] = col.value;
      });
    }
    function setDiscChartMaMenuOpen(open) {
      const m = $("discChartMaOptions"), b = $("discChartMaMenuButton");
      if (!m || !b) return;
      m.classList.toggle("hidden", !open); b.setAttribute("aria-expanded", String(open));
      if (open) placeFloatingMenu(m, b);
    }
    function setDiscChartIndMenuOpen(open) {
      const m = $("discChartIndOptions"), b = $("discChartIndMenuButton");
      if (!m || !b) return;
      m.classList.toggle("hidden", !open); b.setAttribute("aria-expanded", String(open));
      if (open) placeFloatingMenu(m, b);
    }
    function redrawDiscoveryChart() {
      // 현재 선택된 발굴 종목의 차트를 새 설정으로 다시 그린다.
      const rows = discoveryFilteredRows();
      const active = rows.find(r => r.code === hukeState.discovery.selectedCode) || rows[0];
      if (active) loadDiscoveryPreviewChart(active, "hukePreviewChart", hukeState.discovery.range, () => hukeState.tab === "discovery");
    }
    function loadDiscoveryPreviewChart(row, canvasId = "hukePreviewChart", rangeValue = hukeState.discovery.range, isCurrent = null, period = "daily") {
      const code = normalizeClientSymbol(row?.code);
      if (!code) return;
      const chartPeriod = period === "weekly" ? "weekly" : "daily";
      const cacheKey = `${code}:${String(rangeValue || "6m").toLowerCase()}:${chartPeriod}`;
      const drawOpts = {settings: canvasId === "hukePreviewChart" ? discoveryChartSettings : (canvasId === "conditionPreviewChart" ? chartAnalysisChartSettings : null)};
      const cached = discoveryPreviewChartCache.get(cacheKey);
      if (cached) {
        if (!isCurrent || isCurrent()) drawHukePreviewChart(cached, canvasId, rangeValue, "daily", drawOpts);
        return;
      }
      if (discoveryPreviewChartInFlight.has(cacheKey)) return;
      discoveryPreviewChartInFlight.add(cacheKey);
      const visibleCount = discoveryPreviewVisibleCount(rangeValue);
      fetch(`/api/chart?symbol=${encodeURIComponent(code)}&period=${encodeURIComponent(chartPeriod)}&daily_scope=1&minute_scope=5&chart_venue=${encodeURIComponent(chartVenueValue())}&visible_count=${encodeURIComponent(visibleCount)}&ts=${Date.now()}`)
        .then(res => res.json().then(data => ({ok: res.ok, data})))
        .then(({ok, data}) => {
          if (!ok || data.error || !data.chart) throw new Error(data.error || "차트 조회 실패");
          const liveRow = rowWithLivePreviewChart(row, data.chart, rangeValue, chartPeriod);
          discoveryPreviewChartCache.set(cacheKey, liveRow);
          if (!isCurrent || isCurrent()) drawHukePreviewChart(liveRow, canvasId, rangeValue, "daily", drawOpts);
        })
        .catch(err => console.warn("discovery preview chart failed", err))
        .finally(() => discoveryPreviewChartInFlight.delete(cacheKey));
    }
    function renderDiscoveryFilters() {
      const state = hukeState.discovery;
      document.querySelectorAll("[data-discovery-filter]").forEach(button => {
        const key = button.dataset.discoveryFilter;
        const value = button.dataset.discoveryValue;
        button.classList.toggle("is-active", String(state[key] || "") === String(value || ""));
      });
      const search = $("discoverySearch");
      if (search && search.value !== state.search) search.value = state.search;
      const hints = {
        breakout: "돌파 · 거래량 · 저항 돌파 확인",
        pullback: "눌림 · 지지선 · 손익비 확인",
        trend: "상대강도 · 추세정렬 · 거래량 확인",
        rs: "시장 대비 강도 · 신고가 근접",
        holding: "보유 종목 유지/감량 근거 확인"
      };
      $("discoveryPresetHint").textContent = hints[state.preset] || "조건 조합 확인";
    }
    function renderDiscovery() {
      const discovery = (hukeState.payload || {}).discovery || {};
      const summary = discovery.summary || {};
      renderDiscoveryFilters();
      $("discoveryAnalyzed").textContent = hukeFormatNumber(summary.analyzed || 0);
      $("discoveryPassed").textContent = hukeFormatNumber(summary.pass || 0);
      $("discoveryBest").textContent = hukeFormatNumber(summary.best || 0);
      $("discoveryExcluded").textContent = hukeFormatNumber(summary.excluded || 0);
      $("discoveryBadge").textContent = summary.badge || "발굴·진단";
      $("discoveryLatest").textContent = `데이터 기준 ${String(summary.latest || (hukeState.payload || {}).collected_at || "").slice(0, 19).replace("T", " ")}`;
      const rows = discoveryFilteredRows();
      if (!rows.some(row => row.code === hukeState.discovery.selectedCode)) {
        hukeState.discovery.selectedCode = rows[0]?.code || "";
        hukeState.activeCandidate = 0;
      }
      const active = rows.find(row => row.code === hukeState.discovery.selectedCode) || rows[0] || {};
      $("discoveryCount").textContent = `${hukeFormatNumber(rows.length)}개`;
      $("discoveryList").innerHTML = rows.length ? rows.map((row, idx) => {
        const activeClass = row.code === active.code ? "is-active" : "";
        const tags = (row.tags || []).slice(0, 3).map(tag => `<span>${escapeHtml(tag)}</span>`).join("");
        return `<button class="candidate-card ${activeClass}" type="button" data-candidate-index="${idx}" data-candidate-code="${escapeHtml(row.code)}">
          <span>
            <strong>${idx + 1}. ${escapeHtml(row.name)}</strong>
            <small>${escapeHtml(row.code)} · ${escapeHtml(row.market || "")} · ${escapeHtml(row.theme || "")} · ${hukeFormatPct(row.pct)}</small>
            <span class="candidate-tags">${tags}</span>
          </span>
          <span class="score-pill">${hukeFormatNumber(row.score)}</span>
        </button>`;
      }).join("") : `<div class="empty-note">조건에 맞는 후보가 없습니다. 필터를 넓혀보세요.</div>`;
      $("discoveryTitle").textContent = active.name || "-";
      $("discoveryMeta").textContent = active.code ? `${active.code} · ${active.setup || active.judgment || "진단"}` : "후보 없음";
      $("discoverySupply").textContent = active.checks?.supply || "수급 확인 필요";
      $("discoveryProgram").textContent = active.checks?.program || "프로그램 흐름 확인";
      $("discoveryMarketCompare").textContent = active.chart
        ? `${active.chart.benchmark || "KOSPI"} 대비 ${hukeFormatPct(active.chart.relative_return)} · 기준 ${active.chart.basis || hukeState.discovery.range.toUpperCase()}`
        : "시장 비교 확인";
      $("conditionQuality").textContent = active.judgment || "양호";
      const conditions = Array.isArray(active.conditions) ? active.conditions : (discovery.conditions || []);
      $("conditionEvidence").innerHTML = conditions.length ? conditions.map(row => `<div class="condition-row">
        <div><strong>${escapeHtml(row.label || row.name)}</strong><small>${escapeHtml(row.name)} · ${escapeHtml(row.note)}</small></div>
        <span class="condition-status ${String(row.status).toLowerCase()}">${escapeHtml(row.status)} · ${escapeHtml(row.score)}</span>
      </div>`).join("") : `<div class="empty-note">조건 근거가 없습니다.</div>`;
      drawHukePreviewChart(active);
      loadDiscoveryPreviewChart(active, "hukePreviewChart", hukeState.discovery.range, () => hukeState.tab === "discovery" && hukeState.discovery.selectedCode === active.code);
    }
    function chartConditionStateLabel() {
      const state = hukeState.chartAnalysis;
      const styleLabel = ({short: "단기 스윙", mid: "중기 추세", long: "장기 리더십"}[state.style] || "중기 추세");
      const candleLabel = ({daily: "일봉", weekly: "주봉"}[state.candle] || "일봉");
      const marketLabel = state.market === "all" ? "ALL" : state.market.toUpperCase();
      const basisLabel = ({today: "오늘"}[state.basis] || "오늘");
      return {styleLabel, candleLabel, marketLabel, basisLabel};
    }
    function chartConditionPeriod() {
      return hukeState.chartAnalysis.candle === "weekly" ? "weekly" : "daily";
    }
    function chartRangeBars(rangeValue, candle = hukeState.chartAnalysis.candle) {
      const daily = {"1m": 22, "3m": 66, "6m": 126, "1y": 180, "3y": 360, "5y": 520, "10y": 760, "20y": 1000};
      const weekly = {"1m": 4, "3m": 13, "6m": 26, "1y": 52, "3y": 156, "5y": 260, "10y": 520, "20y": 1040};
      const map = candle === "weekly" ? weekly : daily;
      return map[String(rangeValue || "3m").toLowerCase()] || (candle === "weekly" ? 13 : 66);
    }
    function chartConditionBarsForState() {
      return chartRangeBars(hukeState.chartAnalysis.range, hukeState.chartAnalysis.candle);
    }
    function chartConditionBasisAdjustment(row) {
      const basis = hukeState.chartAnalysis.basis || "today";
      if (basis !== "today") return 0;
      const pct = Number(row.pct) || 0;
      const streak = Number(row.streak) || 0;
      return Math.max(-8, Math.min(8, pct * 0.8 + Math.max(-4, Math.min(4, streak * 0.25))));
    }
    function chartConditionCandleAdjustment(row) {
      if (hukeState.chartAnalysis.candle !== "weekly") return 0;
      const score = Number(row.score) || 0;
      const adx = Number(row.adx) || 0;
      const streak = Number(row.streak) || 0;
      const longTrendBonus = score >= 80 ? 4 : score >= 70 ? 2 : -4;
      return longTrendBonus + Math.max(-6, Math.min(6, (adx - 45) / 10)) + Math.max(-5, Math.min(5, streak / 4));
    }
    function chartConditionRuleScore(row, item) {
      const conditions = Array.isArray(row.conditions) ? row.conditions : [];
      const findScore = (name, fallback = 0) => {
        const matched = conditions.find(entry => entry.name === name);
        if (!matched) return fallback;
        const score = Number(matched.score);
        return matched.status === "PASS" ? Math.max(70, score || 70) : (score || fallback);
      };
      const score = Math.max(0, Math.min(100, (Number(row.score) || 0) + chartConditionBasisAdjustment(row) + chartConditionCandleAdjustment(row)));
      const adx = Math.max(0, Math.min(100, (Number(row.adx) || 0) + (hukeState.chartAnalysis.candle === "weekly" ? 4 : 0)));
      const pct = Number(row.pct) || 0;
      const signal = String(row.signal || "");
      const streak = Number(row.streak) || 0;
      const marketScore = Math.max(45, Math.min(100, score + (String(row.market).toUpperCase() === "KOSPI" ? 2 : 0)));
      const map = {
        "지수동행": marketScore,
        "시장체력": marketScore - 4,
        "섹터주도": Math.max(45, Math.min(100, score + (row.theme ? 5 : 0))),
        "시장변동성": Math.max(45, Math.min(100, 90 - Math.max(0, Math.abs(pct) - 4) * 6)),
        "상대강도": findScore("relative_strength", score),
        "추세정렬": findScore("trend_template", score),
        "52주신고가": Math.max(40, Math.min(100, score + Math.max(0, pct) * 2)),
        "추세강도": Math.max(findScore("trend_template", score), adx),
        "박스권돌파": ["first_up", "two_up", "trend"].includes(signal) ? Math.max(74, score) : Math.max(35, score - 16),
        "눌림목": signal === "pullback" || pct < 0 ? Math.max(72, score) : Math.max(40, score - 10),
        "거래량확인": findScore("volume_confirmation", score),
        "손익비": Math.max(45, Math.min(100, 68 + score * 0.25 - Math.max(0, pct - 7) * 4)),
        "무효화선": Math.max(45, Math.min(100, 70 + score * 0.2)),
        "ATR위험": Math.max(35, Math.min(100, 86 - Math.max(0, Math.abs(pct) - 5) * 7)),
        "돌파실패": signal === "three_fail" ? 35 : Math.max(60, score - 8),
        "추세약화": streak < 0 ? 40 : Math.max(62, score - 6),
        "과열": findScore("overheat_exclusion", 70),
        "유동성부족": findScore("liquidity_exclusion", 70),
        "장기하락": streak < -5 ? 30 : Math.max(62, score - 10),
        "데이터불량": findScore("data_quality_exclusion", 90)
      };
      const value = Number(map[item]);
      return Number.isFinite(value) ? value : score;
    }
    function chartCandidatePassesStyle(row) {
      const state = hukeState.chartAnalysis;
      const score = Math.max(0, Math.min(100, (Number(row.score) || 0) + chartConditionBasisAdjustment(row) + chartConditionCandleAdjustment(row)));
      const adx = Math.max(0, Math.min(100, (Number(row.adx) || 0) + (state.candle === "weekly" ? 4 : 0)));
      const signal = String(row.signal || "");
      if (state.style === "short") return state.candle === "weekly" ? score >= 70 : (score >= 66 || ["first_up", "two_up", "pullback"].includes(signal));
      if (state.style === "long") return score >= (state.candle === "weekly" ? 76 : 80) && adx >= (state.candle === "weekly" ? 54 : 58);
      return score >= (state.candle === "weekly" ? 68 : 70);
    }
    function chartConditionRows() {
      const config = (hukeState.payload || {}).chart_conditions || {};
      const selected = Array.from(hukeState.selectedConditions);
      const state = hukeState.chartAnalysis;
      const rows = Array.isArray(config.candidates) ? config.candidates : [];
      return rows.map(row => {
        const scores = selected.map(item => chartConditionRuleScore(row, item));
        const passCount = scores.filter(score => score >= 70).length;
        const avgScore = scores.length ? scores.reduce((sum, score) => sum + score, 0) / scores.length : Number(row.score) || 0;
        const displayScore = Math.max(0, Math.min(100, Math.round(avgScore)));
        return {...row, selected_pass: passCount, selected_total: scores.length, selected_score: displayScore, display_bars: chartConditionBarsForState()};
      }).filter(row => {
        if (state.market !== "all" && String(row.market || "").toLowerCase() !== state.market) return false;
        if (!chartCandidatePassesStyle(row)) return false;
        if (!selected.length) return true;
        if (state.operator === "or") return row.selected_pass > 0;
        if (state.operator === "score") return row.selected_score >= 65;
        return row.selected_pass === row.selected_total;
      }).sort((a, b) => {
        if (state.operator === "score") return (Number(b.selected_score) || 0) - (Number(a.selected_score) || 0);
        return (Number(b.score) || 0) - (Number(a.score) || 0);
      });
    }
    function activeChartConditionRow(rows = chartConditionRows()) {
      if (!rows.some(row => row.code === hukeState.chartAnalysis.selectedCode)) {
        hukeState.chartAnalysis.selectedCode = rows[0]?.code || "";
      }
      return rows.find(row => row.code === hukeState.chartAnalysis.selectedCode) || rows[0] || {};
    }
    function renderConditionBuilder(config = {}) {
      const groups = Array.isArray(config.groups) ? config.groups : [];
      const summary = config.summary || {};
      const state = hukeState.chartAnalysis;
      const labels = chartConditionStateLabel();
      document.querySelectorAll("[data-chart-filter]").forEach(button => {
        const key = button.dataset.chartFilter;
        const value = button.dataset.chartValue;
        button.classList.toggle("is-active", String(state[key] || "") === String(value || ""));
      });
      document.querySelectorAll("[data-chart-operator]").forEach(button => {
        button.classList.toggle("is-active", button.dataset.chartOperator === state.operator);
      });
      $("conditionBuilder").innerHTML = groups.map(group => `<article class="condition-group">
        <h3>${escapeHtml(group.name)}</h3>
        ${(group.items || []).map(item => `<button class="condition-btn ${hukeState.selectedConditions.has(item) ? "is-selected" : ""}" type="button" data-condition-item="${escapeHtml(item)}">${escapeHtml(item)}</button>`).join("")}
      </article>`).join("");
      const selected = Array.from(hukeState.selectedConditions);
      $("selectedConditions").innerHTML = [
        `<span>${escapeHtml(labels.styleLabel)} · 조건 ${selected.length}개</span>`,
        `<span>${escapeHtml(labels.marketLabel)} · ${escapeHtml(labels.candleLabel)} · ${escapeHtml(state.range.toUpperCase())} · ${escapeHtml(labels.basisLabel)}</span>`,
        ...selected.map((item, idx) => `<span>조건${idx + 1} · ${escapeHtml(item)}</span>`)
      ].join("");
      $("chartConditionHint").textContent = state.style === "short"
        ? "단기 돌파·눌림 · 거래량 확인"
        : state.style === "long"
          ? "장기 리더십 · 신고가/시장대비 강도"
          : "상대강도 3/6/12M · 추세 50/150/200D";
      $("chartConditionScope").textContent = `${labels.marketLabel} · ${labels.candleLabel} · ${labels.basisLabel}`;
      const rows = chartConditionRows();
      const active = activeChartConditionRow(rows);
      $("chartAnalyzed").textContent = hukeFormatNumber(summary.analyzed || rows.length);
      $("chartPassed").textContent = hukeFormatNumber(rows.length);
      $("chartBest").textContent = hukeFormatNumber(Math.max(...rows.map(row => Number(row.score) || 0), 0));
      $("chartExcluded").textContent = hukeFormatNumber(Math.max(0, (summary.analyzed || rows.length) - rows.length));
      $("chartResultLabel").textContent = `${labels.marketLabel} · ${labels.candleLabel} · ${labels.styleLabel} · ${hukeFormatNumber(rows.length)}개`;
      $("chartResultBadge").textContent = `${hukeFormatNumber(rows.length)}개`;
      $("chartConditionResults").innerHTML = rows.length ? rows.map((row, idx) => {
        const activeClass = row.code === active.code ? "is-active" : "";
        return `<button class="chart-result-card ${activeClass}" type="button" data-chart-candidate-index="${idx}" data-chart-candidate-code="${escapeHtml(row.code)}">
          <span>
            <strong>${idx + 1}. ${escapeHtml(row.name)}</strong>
            <small>${escapeHtml(row.code)} · ADX ${escapeHtml(row.adx)} · ${escapeHtml(row.display_bars || row.bars)}봉 · ${escapeHtml(labels.candleLabel)} · ${escapeHtml(row.setup || "")}</small>
          </span>
          <span class="score-pill">${hukeFormatNumber(state.operator === "score" ? row.selected_score : row.score)}</span>
        </button>`;
      }).join("") : `<div class="empty-note">조건에 맞는 차트 후보가 없습니다. 일부 조건 충족 또는 점수순으로 넓혀보세요.</div>`;
      $("chartConditionTitle").textContent = active.name || "-";
      $("chartConditionMeta").textContent = active.code
        ? `${labels.candleLabel} 기준 후보 · ${active.selected_score || active.score || 0}점 · ${active.code} · 순위 ${active.rank || "-"}`
        : "후보 없음";
      $("chartSupplyCheck").textContent = active.checks?.supply || "수급 확인 필요";
      $("chartProgramCheck").textContent = active.checks?.program || "프로그램 흐름 확인";
      $("chartMarketCheck").textContent = active.compare
        ? `벤치마크 참고 · 종목 ${hukeFormatPct(active.compare.relative_return)} · ${active.compare.market || labels.marketLabel}`
        : "시장 비교 확인";
      const previewPeriod = chartConditionPeriod();
      drawHukePreviewChart(active, "conditionPreviewChart", state.range, previewPeriod, {settings: chartAnalysisChartSettings});
      loadDiscoveryPreviewChart(active, "conditionPreviewChart", state.range, () => hukeState.tab === "chart" && hukeState.chartAnalysis.selectedCode === active.code && chartConditionPeriod() === previewPeriod, previewPeriod);
    }
    function redrawChartAnalysisChart() {
      const active = activeChartConditionRow();
      if (active && active.code) loadDiscoveryPreviewChart(active, "conditionPreviewChart", hukeState.chartAnalysis.range, () => hukeState.tab === "chart", chartConditionPeriod());
    }
    // 미리보기 차트 툴바(이평선/지표/체크) 공용 와이어링. prefix 예: "caChart".
    function wirePreviewChartToolbar(prefix, settings, redrawFn) {
      function read() {
        maWindows.forEach(w => { const el = $(`${prefix}MA${w}`); if (el) settings[`ma${w}`] = el.checked; });
        const v = $(`${prefix}Volume`); if (v) settings.volume = v.checked;
        const cr = $(`${prefix}Crosshair`); if (cr) settings.crosshair = cr.checked;
        const lg = $(`${prefix}LogScale`); if (lg) settings.logScale = lg.checked;
        const indMap = {Bollinger: "bollinger", Rsi: "rsi", Macd: "macd", Stoch: "stoch"};
        settings.indColors = settings.indColors || {};
        Object.keys(indMap).forEach(k => { const cb = $(`${prefix}Ind${k}`); if (cb) settings[indMap[k]] = cb.checked; const col = $(`${prefix}IndColor${k}`); if (col) settings.indColors[indMap[k]] = col.value; });
      }
      function setMenu(which, open) { const m = $(`${prefix}${which}Options`), b = $(`${prefix}${which}MenuButton`); if (!m || !b) return; m.classList.toggle("hidden", !open); b.setAttribute("aria-expanded", String(open)); if (open) placeFloatingMenu(m, b); }
      [...maWindows.map(w => `${prefix}MA${w}`), `${prefix}Volume`, `${prefix}Crosshair`, `${prefix}LogScale`, `${prefix}IndBollinger`, `${prefix}IndRsi`, `${prefix}IndMacd`, `${prefix}IndStoch`, ...["Bollinger", "Rsi", "Macd", "Stoch"].map(k => `${prefix}IndColor${k}`)].forEach(id => {
        const el = $(id); if (!el) return;
        el.addEventListener(el.type === "color" ? "input" : "change", () => { read(); redrawFn(); });
        if (el.type === "color") el.addEventListener("click", e => e.stopPropagation());
      });
      maWindows.forEach(w => { const col = $(`${prefix}MAColor${w}`); if (col) { col.addEventListener("input", e => { applyMaColor(w, e.target.value); redrawFn(); }); col.addEventListener("click", e => e.stopPropagation()); } });
      const maBtn = $(`${prefix}MaMenuButton`); if (maBtn) { maBtn.addEventListener("click", e => { e.preventDefault(); e.stopPropagation(); setMenu("Ma", $(`${prefix}MaOptions`).classList.contains("hidden")); }); $(`${prefix}MaOptions`).addEventListener("click", e => e.stopPropagation()); }
      const indBtn = $(`${prefix}IndMenuButton`); if (indBtn) { indBtn.addEventListener("click", e => { e.preventDefault(); e.stopPropagation(); setMenu("Ind", $(`${prefix}IndOptions`).classList.contains("hidden")); }); $(`${prefix}IndOptions`).addEventListener("click", e => e.stopPropagation()); }
      return {closeMenus: () => { setMenu("Ma", false); setMenu("Ind", false); }};
    }
    function preferredWon(value) {
      const n = Number(value);
      return Number.isFinite(n) ? `${Math.round(n).toLocaleString("ko-KR")}원` : "-";
    }
    function preferredTradingValue(value) {
      const n = Number(value);
      if (!Number.isFinite(n)) return "-";
      if (Math.abs(n) < 1) return `${Math.round(n * 10000).toLocaleString("ko-KR")}만`;
      return `${n.toLocaleString("ko-KR", {maximumFractionDigits: 1})}억`;
    }
    function preferredMetricRows() {
      return Array.isArray(hukeState.payload?.preferred?.rows) ? hukeState.payload.preferred.rows : [];
    }
    function preferredMatchesFilter(row) {
      const state = hukeState.preferred;
      if (state.market !== "all" && String(row.market || "").toLowerCase() !== state.market) return false;
      if (state.quality !== "all" && String(row.quality || "") !== state.quality) return false;
      if (!state.showMissing && row.missing) return false;
      const delta = Number(row.gap_delta_pct);
      if (state.spread === "above_avg" && !(delta > 0)) return false;
      if (state.spread === "5p" && !(delta >= 5)) return false;
      if (state.spread === "10p" && !(delta >= 10)) return false;
      const value = Number(row.trading_value) || 0;
      if (state.value === "1eok" && value < 1) return false;
      if (state.value === "10eok" && value < 10) return false;
      const text = String(state.search || "").trim().toLowerCase();
      if (text) {
        const haystack = [
          row.common_code, row.common_name, row.preferred_code, row.preferred_name, row.market, row.status
        ].join(" ").toLowerCase();
        if (!haystack.includes(text)) return false;
      }
      return true;
    }
    function sortedPreferredRows(rows) {
      const state = hukeState.preferred;
      const copy = [...rows];
      copy.sort((a, b) => {
        if (state.sort === "name") return String(a.common_name || "").localeCompare(String(b.common_name || ""), "ko-KR");
        const key = state.sort === "current_gap" ? "current_gap_pct" : state.sort === "trading_value" ? "trading_value" : "gap_delta_pct";
        return (Number(b[key]) || -999) - (Number(a[key]) || -999);
      });
      return copy;
    }
    function updatePreferredFilterButtons() {
      document.querySelectorAll("[data-preferred-filter]").forEach(button => {
        const key = button.dataset.preferredFilter;
        const value = button.dataset.preferredValue;
        button.classList.toggle("is-active", String(hukeState.preferred[key] || "") === String(value || ""));
      });
      if ($("preferredShowMissing")) $("preferredShowMissing").checked = !!hukeState.preferred.showMissing;
      if ($("preferredSearch") && $("preferredSearch").value !== hukeState.preferred.search) $("preferredSearch").value = hukeState.preferred.search;
    }
    function renderPreferredDetail(row) {
      if (!row) {
        $("preferredDetail").innerHTML = `<div><h3>선택한 우선주 없음</h3><p>표에서 우선주 쌍을 선택하면 보통주·우선주 분석 연결을 사용할 수 있습니다.</p></div>`;
        return;
      }
      const notes = (row.notes || []).length ? ` · ${escapeHtml((row.notes || []).join(" · "))}` : "";
      $("preferredDetail").innerHTML = `
        <div>
          <h3>${escapeHtml(row.common_name)} / ${escapeHtml(row.preferred_name)}</h3>
          <p>현재 괴리 ${hukeFormatPct(row.current_gap_pct)} · 평균 대비 ${hukeFormatPct(row.gap_delta_pct)} · 거래대금 ${preferredTradingValue(row.trading_value)} · 자료 상태 ${escapeHtml(row.quality_label)} ${escapeHtml(row.grade || "")}${notes}</p>
        </div>
        <div class="preferred-detail-actions">
          <button class="preferred-action" type="button" data-preferred-analyze="${escapeHtml(row.preferred_code)}">우선주 분석</button>
          <button class="preferred-action" type="button" data-preferred-analyze="${escapeHtml(row.common_code)}">보통주 분석</button>
        </div>`;
    }
    function renderPreferredShares() {
      const data = hukeState.payload?.preferred || {};
      const summary = data.summary || {};
      const rows = sortedPreferredRows(preferredMetricRows().filter(preferredMatchesFilter));
      if (!hukeState.preferred.selectedCode && rows[0]) hukeState.preferred.selectedCode = rows[0].preferred_code;
      if (hukeState.preferred.selectedCode && !rows.some(row => row.preferred_code === hukeState.preferred.selectedCode)) {
        hukeState.preferred.selectedCode = rows[0]?.preferred_code || "";
      }
      $("preferredTotal").textContent = hukeFormatNumber(summary.total || 0);
      $("preferredCalculable").textContent = hukeFormatNumber(summary.calculable || 0);
      $("preferredExpanded").textContent = hukeFormatNumber(summary.expanded || 0);
      $("preferredMissing").textContent = hukeFormatNumber(summary.missing || 0);
      $("preferredMarketBadge").textContent = hukeState.preferred.market === "all"
        ? `전체 · ${hukeFormatNumber(rows.length)}쌍`
        : `${hukeState.preferred.market.toUpperCase()} · ${hukeFormatNumber(rows.length)}쌍`;
      $("preferredAsOf").textContent = `기준일 ${escapeHtml(data.as_of || "-")} · 비교 쌍 ${hukeFormatNumber(rows.length)}`;
      updatePreferredFilterButtons();
      $("preferredRows").innerHTML = rows.length ? rows.map((row, idx) => {
        const selected = row.preferred_code === hukeState.preferred.selectedCode ? "is-selected" : "";
        const deltaClass = Number(row.gap_delta_pct) >= 0 ? "huke-up" : "huke-down";
        return `<tr class="${selected}" data-preferred-code="${escapeHtml(row.preferred_code)}" data-common-code="${escapeHtml(row.common_code)}">
          <td>${idx + 1}</td>
          <td class="preferred-pair">
            <strong>${escapeHtml(row.common_name)} / ${escapeHtml(row.preferred_name)}</strong>
            <small>${escapeHtml(row.market)} · 동일 거래일 ${hukeFormatNumber(row.same_days)}개 · ${escapeHtml((row.notes || []).join(" · ") || "데이터 양호")}</small>
          </td>
          <td><span class="preferred-price-main">${escapeHtml(row.common_code)}</span><span class="preferred-price-sub">${preferredWon(row.common_price)}</span></td>
          <td><span class="preferred-price-main">${escapeHtml(row.preferred_code)}</span><span class="preferred-price-sub">${preferredWon(row.preferred_price)}</span></td>
          <td>${hukeFormatPct(row.current_gap_pct)}</td>
          <td>${hukeFormatPct(row.average_gap_pct)}</td>
          <td class="${deltaClass}">${hukeFormatPct(row.gap_delta_pct)}</td>
          <td>${preferredTradingValue(row.trading_value)}</td>
          <td><span class="preferred-status-pill ${escapeHtml(row.status_tone)}">${escapeHtml(row.status)}</span><span class="preferred-price-sub">${escapeHtml(row.quality_label)} ${escapeHtml(row.grade || "")}</span></td>
        </tr>`;
      }).join("") : `<tr><td colspan="9" class="empty-note">조건에 맞는 우선주 쌍이 없습니다.</td></tr>`;
      renderPreferredDetail(rows.find(row => row.preferred_code === hukeState.preferred.selectedCode) || rows[0]);
    }
    function renderHukeCards(targetId, cards) {
      $(targetId).innerHTML = (cards || []).map(card => `<article class="huke-feature-card"><h3>${escapeHtml(card.name)}</h3><strong>${escapeHtml(card.value)}</strong><p>${escapeHtml(card.note)}</p></article>`).join("");
    }
    function setHukePayload(data) {
      hukeState.payload = data || {};
      themeQuoteHydratedKeys.clear();
      const payloadFlowPeriod = hukeState.payload?.flow?.summary?.period;
      if (payloadFlowPeriod && !hukeState.flowPeriodTouched) hukeState.flow.period = payloadFlowPeriod;
    }
    function renderHukeTerminal(data) {
      setHukePayload(data);
      renderHukeDbLine(hukeState.payload);
      renderThemeMap(hukeState.payload.theme_map || {});
      renderFlowRows();
      renderDiscovery();
      renderConditionBuilder(hukeState.payload.chart_conditions || {});
      renderPreferredShares();
      renderHukeCards("forecastCards", (hukeState.payload.forecast || {}).cards);
      renderHukeCards("modelCards", [
        {name: "상대강도", value: "3/6/12M", note: "시장 대비 강도와 최고점 회복률"},
        {name: "추세", value: "50/150/200D", note: "중기 추세정렬과 신고가 근접도"},
        {name: "리스크", value: "ATR·유동성", note: "변동성과 거래대금 기반 제외 조건"},
      ]);
      renderHukeCards("settingsCards", Object.entries(hukeState.payload.settings || {}).map(([name, value]) => ({name, value, note: "저장된 웹 사용 상태와 함께 유지"})));
      if (hukeState.tab === "flow") loadIndustryFlow();
    }
    async function loadHukeTerminal(options = {}) {
      try {
        const query = terminalQueryText();
        const params = new URLSearchParams({query, live: "1", ts: String(Date.now())});
        if (options && options.forceFresh) params.set("refresh", "1");
        if (hukeState.flow && hukeState.flow.includeProducts) params.set("etf", "1");
        const res = await fetch(`/api/huke-terminal?${params.toString()}`);
        const data = await res.json();
        if (!res.ok || data.error) throw new Error(data.error || "터미널 조회 실패");
        if (options && options.render === false) setHukePayload(data);
        else renderHukeTerminal(data);
        if (data.live_status === "refreshing" && !window.terminalLiveRefreshTimer) {
          window.terminalLiveRefreshTimer = setTimeout(() => {
            window.terminalLiveRefreshTimer = null;
            loadHukeTerminal();
          }, 2400);
        }
        return data;
      } catch (err) {
        console.warn("huke terminal failed", err);
        return null;
      }
    }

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
    function createTabSessionId() {
      const state = history.state && typeof history.state === "object" ? history.state : {};
      if (state.krStockAgentTabSessionId) {
        try { sessionStorage.setItem("krStockAgent.tabSessionId", state.krStockAgentTabSessionId); } catch (_) {}
        return state.krStockAgentTabSessionId;
      }
      const generated = (window.crypto && crypto.randomUUID)
        ? crypto.randomUUID()
        : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
      try {
        history.replaceState({...state, krStockAgentTabSessionId: generated}, document.title);
      } catch (_) {}
      try {
        sessionStorage.setItem("krStockAgent.tabSessionId", generated);
      } catch (_) {
      }
      return generated;
    }
    const tabSessionId = createTabSessionId();
    window.krStockAgentTabSessionId = tabSessionId;
    document.documentElement.dataset.tabSessionId = tabSessionId;
    function tabStorageKey(base) {
      return `${base}.${tabSessionId}`;
    }
    const dashboardSideWidthKey = tabStorageKey("krStockAgent.dashboardSideWidth");
    const boxHeightsKey = tabStorageKey("krStockAgent.boxHeights");
    const boxSizesKey = tabStorageKey("krStockAgent.boxSizes");
    const boxOrderKey = tabStorageKey("krStockAgent.boxOrder");
    const legacyBoxPositionsKey = "krStockAgent.boxPositions";
    const uiStateKey = tabStorageKey("krStockAgent.uiState.v1");
    const marketIndexCacheKey = "krStockAgent.marketIndexChartCache.v1";
    const snapshotDbName = "krStockAgent.uiSnapshot";
    const snapshotStoreName = "snapshots";
    const analysisSnapshotKey = tabStorageKey("lastAnalysis");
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
      fitAllBoxBounds(document.querySelector(".dashboard-layout") || document);
      if (chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
      if (marketIndexPayload && marketIndexPayload.items) renderMarketIndexCharts(marketIndexPayload);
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
      if (size.width === null) delete map[id].width;
      if (size.height === null) delete map[id].height;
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
    function isColumnFillBox(box) {
      const parent = box && box.parentElement;
      return Boolean(parent && (parent.classList.contains("dashboard-main") || parent.classList.contains("dashboard-side")));
    }
    function isWidthLockedBox(box) {
      return Boolean(box && box.dataset && box.dataset.resizeLockWidth === "1");
    }
    function isShrinkOnlyBox(box) {
      return Boolean(box && box.classList && box.classList.contains("resizable-card"));
    }
    function isAutoHeightBox(box) {
      return Boolean(box && box.id === "marketIndexPanel");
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
      if (isWidthLockedBox(box)) {
        box.style.width = "";
        if (box.id === "themeStockInlineChartPanel") box.style.gridColumn = "1 / -1";
        return;
      }
      if (isColumnFillBox(box)) {
        box.style.width = "";
        clearBoxColumnSpan(box);
        return;
      }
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
      if (isWidthLockedBox(box)) {
        box.style.width = "";
        if (box.id === "themeStockInlineChartPanel") box.style.gridColumn = "1 / -1";
      } else if (isColumnFillBox(box)) {
        box.style.width = "";
        clearBoxColumnSpan(box);
      } else if (isGridChild(box)) {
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
      if (isAutoHeightBox(box)) {
        box.style.height = "";
      } else if (Number.isFinite(height) && height > 0) {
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
        if (Number.isFinite(savedHeight) && savedHeight > 0 && !isAutoHeightBox(box)) {
          box.style.height = `${clampBoxHeight(box, savedHeight)}px`;
        }
        if (Number.isFinite(savedColumns) && savedColumns > 0 && isGridChild(box)) {
          applyBoxColumnSpan(box, savedColumns);
        } else if (Number.isFinite(savedWidth) && savedWidth > 0 && !isColumnFillBox(box) && !isGridChild(box) && !isNarrowLayout()) {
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
        if (!isAutoHeightBox(box)) box.style.height = `${clampBoxHeight(box, nextHeight)}px`;
      }
      updateBoxFixedState(box);
      if (box.id === "chartPanel" && chartPayload && activeChartPeriod) {
        drawChart(activeChartPeriod);
      }
      if (box.id === "themeStockInlineChartPanel") {
        updateThemeStockInlineChartGridSpan();
        renderThemeStockInlineChart();
      }
    }
    function endBoxResize() {
      if (!boxResizeState) return;
      const box = boxResizeState.box;
      const id = boxResizeState.id;
      if (id) {
        const rect = box.getBoundingClientRect();
        writeBoxSize(id, {
          width: isColumnFillBox(box) || isWidthLockedBox(box) ? null : rect.width,
          height: isAutoHeightBox(box) ? null : rect.height,
          columns: box.dataset.gridSpan,
        });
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
      if (box.id === "themeStockInlineChartPanel") renderThemeStockInlineChart();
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
      if (!Array.isArray(order) || !order.length) {
        restoreDefaultBoxOrder(zone);
        return;
      }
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
      let text = displayText(value).replace(/\s*\[[^\]]+\]\s*$/g, "").trim();
      const replacements = [
        [/\bsame_theme\b/g, "같은 테마"],
        [/\bsame_sector\b/g, "같은 업종"],
        [/\bnews_peer\b/g, "뉴스 비교군"],
        [/\btheme_peer\b/g, "테마 비교군"],
        [/\bbull_researcher\b/g, "상방 논리"],
        [/\bbear_researcher\b/g, "하방 논리"],
        [/\bresearch_manager\b/g, "1차 결론"],
        [/\bresearch manager\b/g, "1차 결론"],
        [/\bmarket_analyst\b/g, "시장/수급/차트"],
        [/\bnews_sentiment_analyst\b/g, "뉴스/공시/심리"],
        [/\btheme_peer_analyst\b/g, "테마/관련주"],
        [/\bstrategy_analyst\b/g, "전략"],
        [/\bfundamental_analyst\b/g, "실적/품질"],
        [/\bbuy_watch\b/g, "매수 후보 관찰"],
        [/\bnot_enough_data\b/g, "자료 부족"],
        [/\bwatch\b/g, "관찰"],
        [/\bavoid\b/g, "회피"],
        [/\bsummary에서\s*/g, "요약상 "],
        [/\bsummary\b/g, "요약"],
        [/(?<![A-Za-z0-9_])breakout\s*=\s*false(?![A-Za-z0-9_])/g, "돌파 조건 미충족"],
        [/(?<![A-Za-z0-9_])breakout\s*=\s*true(?![A-Za-z0-9_])/g, "돌파 조건 충족"],
        [/(?<![A-Za-z0-9_])passed\s*=\s*false(?![A-Za-z0-9_])/g, "조건 미충족"],
        [/(?<![A-Za-z0-9_])passed\s*=\s*true(?![A-Za-z0-9_])/g, "조건 충족"],
        [/(?<![A-Za-z0-9_])passed false(?![A-Za-z0-9_])/g, "조건 미충족"],
        [/(?<![A-Za-z0-9_])daily_breakout\s*=\s*false(?![A-Za-z0-9_])/g, "일봉 돌파 아님"],
        [/(?<![A-Za-z0-9_])daily_breakout\s*=\s*true(?![A-Za-z0-9_])/g, "일봉 돌파"],
        [/\bprevious_high\b/g, "이전 고점"],
        [/\bprev_high\b/g, "이전 고점"],
        [/\bhigh\s+([0-9,]+원)을/g, "이전 고점 $1을"],
        [/현재가\s+([0-9,]+원)은/g, "현재가는 $1으로"],
        [/외국인프로그램/g, "외국인·프로그램"],
        [/관계\s*=\s*medium/g, "관계=보통"],
        [/관계\s*=\s*high/g, "관계=높음"],
        [/관계\s*=\s*low/g, "관계=낮음"],
        [/\bneutral\b/g, "중립"],
        [/\bbullish\b/g, "상방"],
        [/\bbearish\b/g, "하방"],
        [/\bBull\b/g, "상방"],
        [/\bBear\b/g, "하방"],
        [/\bpayload\b/g, "현재 자료"],
      ];
      replacements.forEach(([pattern, label]) => {
        text = text.replace(pattern, label);
      });
      return text;
    }
    const visibleSectionLabels = ["시장/수급/차트", "뉴스/공시/심리", "테마/관련주", "전략", "실적/품질", "상방 논리", "하방 논리", "1차 결론"];
    function escapeRegExpText(value) {
      return String(value || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    }
    function stripLeadingSectionLabel(value, sectionLabel = "") {
      let text = cleanDisplayText(value);
      const labels = [sectionLabel, ...visibleSectionLabels].filter(Boolean);
      labels.forEach(label => {
        text = text.replace(new RegExp(`^${escapeRegExpText(label)}\\s*[:：-]\\s*`), "");
      });
      return text.trim();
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
    function briefSummaryHtml(rows, fallback) {
      const cleanRows = Array.isArray(rows) ? rows.filter(row => row && Array.isArray(row.items) && row.items.length) : [];
      if (!cleanRows.length) return fallback ? `<p>${escapeHtml(cleanDisplayText(fallback))}</p>` : "";
      if (cleanRows.every(row => !String(row.label || "").trim())) {
        const items = [];
        cleanRows.forEach(row => row.items.forEach(item => {
          const text = cleanDisplayText(item);
          if (text && !items.includes(text)) items.push(text);
        }));
        return items.map(item => `<p>${escapeHtml(item)}</p>`).join("");
      }
      return `<dl class="brief-summary-list">${cleanRows.map(row => `<div class="brief-summary-row ${escapeHtml(row.tone || "")}"><dt>${escapeHtml(row.label || "항목")}</dt><dd>${textList(row.items, "없음")}</dd></div>`).join("")}</dl>`;
    }
    function badge(verdict) {
      const label = verdictBadgeText(verdict);
      const cls = String(label || "자료 부족").replace(/\s+/g, "");
      return `<span class="badge ${escapeHtml(cls)}">${escapeHtml(label || "자료 부족")}</span>`;
    }
    function verdictBadgeText(verdict) {
      const map = {
        "좋음": "충족",
        "일부좋음": "부분 충족",
        "나쁨": "미충족",
        "관망": "관찰",
        "자료부족": "자료 부족",
      };
      return map[verdict] || cleanDisplayText(verdict) || "자료 부족";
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
      const map = {aggressive: "공격", neutral: "중립", conservative: "보수", bull: "상방", bear: "하방", bull_researcher: "상방", bear_researcher: "하방", research_manager: "1차 결론"};
      return map[value] || value || "-";
    }
    function statusLabel(value) {
      const map = {
        buy_watch: "매수 후보 관찰",
        watch_to_buy: "매수 전환 관찰",
        watch: "관찰",
        avoid: "회피",
        not_enough_data: "자료 부족",
        bullish: "상방",
        bearish: "하방",
        neutral: "중립",
        unknown: "미확인"
      };
      return map[value] || cleanDisplayText(value) || "-";
    }
    function riskLevelLabel(value) {
      const map = {high: "높음", medium: "보통", low: "낮음", unknown: "미확인"};
      return map[value] || cleanDisplayText(value) || "-";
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
    function agentSummaryHtml(agents, pending, sectionLabel = "") {
      const summaries = agents
        .filter(report => report && report.summary)
        .slice(0, 2)
        .map(report => {
          const label = agentLabel(report.agent);
          const summary = stripLeadingSectionLabel(report.summary, sectionLabel);
          const prefix = agents.length > 1 && label && label !== sectionLabel ? `${escapeHtml(label)}: ` : "";
          return `<li>${prefix}${escapeHtml(summary || cleanDisplayText(report.summary))}</li>`;
        });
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
            ${agentSummaryHtml(agents, pending, section.label || section.id || "")}
            ${agents.length
              ? agentEvidenceDetail(agents)
              : `<div class="empty-note">${escapeHtml(pending ? "분석 중" : "에이전트 결과 없음")}</div>`}
          </div>`;
      }).join("") : `<div class="empty-note">${escapeHtml(pending ? "분석 중" : "에이전트 결과 없음")}</div>`;
    }
    function relatedNumber(value) {
      if (value === null || value === undefined) return null;
      const text = String(value).replace(/,/g, "").trim();
      if (!text) return null;
      const number = Number(text);
      return Number.isFinite(number) ? number : null;
    }
    function relatedCompactNumber(value, digits = 0) {
      return Number(value).toLocaleString("ko-KR", {maximumFractionDigits: digits});
    }
    function relatedTone(value) {
      const number = relatedNumber(value);
      if (number === null) return "missing";
      if (number > 0) return "good";
      if (number < 0) return "bad";
      return "neutral";
    }
    function relatedPriceText(item) {
      const price = relatedNumber(item.price ?? item.current_price ?? item.closePrice);
      return price === null ? "확인 필요" : `${relatedCompactNumber(price)}원`;
    }
    function relatedPctText(item) {
      const pct = relatedNumber(item.pct ?? item.change_pct ?? item.fluctuationsRatio);
      return pct === null ? "확인 필요" : `${pct > 0 ? "+" : ""}${relatedCompactNumber(pct, 2)}%`;
    }
    function relatedAmountText(item) {
      const rawAmount = relatedNumber(item.amount ?? item.trading_value ?? item.accumulated_trading_value);
      if (rawAmount === null) return "확인 필요";
      const eok = Math.abs(rawAmount) > 1000000 ? rawAmount / 100000000 : rawAmount;
      return `${relatedCompactNumber(eok, 1)}억`;
    }
    function relatedQtyText(value) {
      const qty = relatedNumber(value);
      if (qty === null) return "";
      return `${qty > 0 ? "+" : ""}${relatedCompactNumber(qty)}주`;
    }
    function relatedSupplySource(item) {
      const supply = item.supply && typeof item.supply === "object" ? item.supply : {};
      const flow = item.flow && typeof item.flow === "object" ? item.flow : {};
      const flowSnapshot = item.flow_snapshot && typeof item.flow_snapshot === "object" ? item.flow_snapshot : {};
      return {...supply, ...flow, ...flowSnapshot, ...item};
    }
    function relatedFirstNumber(source, keys) {
      for (const key of keys) {
        const number = relatedNumber(source[key]);
        if (number !== null) return number;
      }
      return null;
    }
    function relatedSupplyBaseLabel(value) {
      return String(value || "").replace(/\(.*/, "").trim() || "수급";
    }
    function relatedSupplyItems(item) {
      const summary = Array.isArray(item.supply_summary) ? item.supply_summary : [];
      const fromSummary = summary
        .filter(row => row && row.display)
        .slice(0, 4)
        .map(row => ({label: relatedSupplyBaseLabel(row.label), display: row.display, tone: row.tone || relatedTone(row.qty)}));
      if (fromSummary.length) return fromSummary;
      const source = relatedSupplySource(item);
      const rows = [
        ["프로그램", ["program_net_buy_qty", "program_net_buy_quantity", "program_net_buy", "program"]],
        ["외국인", ["foreign_net_buy_qty", "foreign_net_buy_quantity", "foreign_net_buy", "foreign"]],
        ["기관", ["institution_net_buy_qty", "institution_net_buy_quantity", "institution_net_buy", "institution"]],
        ["개인", ["individual_net_buy_qty", "individual_net_buy_quantity", "individual_net_buy", "individual"]],
      ];
      return rows.map(([label, keys]) => {
        const qty = relatedFirstNumber(source, keys);
        return {label, display: relatedQtyText(qty), tone: relatedTone(qty)};
      }).filter(row => row.display).slice(0, 4);
    }
    function relatedNewsArray(value) {
      if (Array.isArray(value)) return value;
      if (value && typeof value === "object" && Array.isArray(value.items)) return value.items;
      if (value && typeof value === "object" && Array.isArray(value.news_items)) return value.news_items;
      if (typeof value === "string" && value.trim()) return [value];
      return [];
    }
    function relatedNewsItems(item) {
      return [
        ...relatedNewsArray(item.news_items),
        ...relatedNewsArray(item.news),
        ...relatedNewsArray(item.headlines),
        ...relatedNewsArray(item.disclosures),
      ].filter(Boolean).slice(0, 5);
    }
    function relatedNewsText(item) {
      if (item && typeof item === "object") {
        const title = cleanDisplayText(item.title || item.headline || item.summary || item.text || item.body || item.name || "");
        const source = cleanDisplayText(item.source || item.publisher || item.media || "");
        const date = cleanDisplayText(item.datetime || item.date || item.published_at || item.time || "");
        return [title, source, date].filter(Boolean).join(" · ");
      }
      return cleanDisplayText(item);
    }
    function renderRelatedStocks(items, caveats = [], pending = false) {
      const rows = Array.isArray(items) ? items : [];
      const notes = Array.isArray(caveats) ? caveats : [];
      const noteHtml = notes.length
        ? `<article class="decision-card resizable-box resizable-card" data-resize-id="related-caveats" data-move-id="related-caveats"><h3>주의</h3><ul class="mini-list">${listHtml(notes, {stripRefs: true, empty: "없음"})}</ul></article>`
        : "";
      $("relatedStocks").innerHTML = rows.length ? rows.slice(0, 12).map(item => {
        const code = item.symbol || item.code || "";
        const name = item.name || code || "관련주";
        const pctTone = relatedTone(item.pct ?? item.change_pct ?? item.fluctuationsRatio);
        const supply = relatedSupplyItems(item);
        const news = relatedNewsItems(item).map(relatedNewsText).filter(Boolean);
        return `
          <article class="decision-card resizable-box resizable-card" data-resize-id="related-${resizeAttr(code || name)}" data-move-id="related-${resizeAttr(code || name)}">
            <h3>${escapeHtml(name)}${code ? ` <span class="muted">${escapeHtml(code)}</span>` : ""}</h3>
            <div class="related-stock-metrics">
              <div><span>주가</span><strong>${escapeHtml(relatedPriceText(item))}</strong></div>
              <div><span>등락률</span><strong class="${escapeHtml(pctTone)}">${escapeHtml(relatedPctText(item))}</strong></div>
              <div><span>거래대금</span><strong>${escapeHtml(relatedAmountText(item))}</strong></div>
            </div>
            <div class="related-stock-supply">
              ${supply.length
                ? supply.map(row => `<span class="related-supply-pill ${escapeHtml(row.tone || "missing")}"><span>${escapeHtml(row.label)} ${escapeHtml(row.display)}</span></span>`).join("")
                : `<span class="related-supply-pill missing"><span>수급 확인 필요</span></span>`}
            </div>
            ${detailHtml("뉴스 보기", `
              <ul class="mini-list">${listHtml(news, {stripRefs: true, empty: "관련 뉴스 없음"})}</ul>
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
          <div class="agent-section-meta">${escapeHtml(statusLabel(item.rating || item.role || ""))} ${item.confidence !== undefined ? `· ${escapeHtml(confidenceText(item.confidence))}` : ""}</div>
          <p class="agent-summary">${escapeHtml(cleanDisplayText(item.thesis || item.summary || "요약 없음"))}</p>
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
          <div class="agent-section-meta">위험도 ${escapeHtml(riskLevelLabel(item.risk_level))} · ${escapeHtml(confidenceText(item.confidence))}</div>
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
    const defaultMaColors = {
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
    const maColors = {...defaultMaColors};
    let chartPayload = {};
    let marketIndexPayload = {};
    let marketIndexInFlight = false;
    let marketIndexPendingForceFresh = false;
    let marketIndexAutoRefreshTimer = null;
    let marketIndexTickTimer = null;
    let marketIndexTickInFlight = false;
    let marketIndexTickWarned = false;
    const marketIndexAutoRefreshMs = 1000;
    const marketIndexSyncRefreshMs = 15000;
    const marketIndexIds = ["kospi", "kosdaq", "nasdaq"];
    const marketIndexLabels = {kospi: "코스피200", kosdaq: "코스닥150", nasdaq: "나스닥"};
    let customMarketItems = [];
    let customMarketSymbols = [];
    let customMarketTimer = null;
    const marketIndexChartStates = {};
    const marketIndexViews = {};
    const marketIndexIntervalOptions = {
      "1m": {label: "1분봉", range: "1d"},
      "5m": {label: "5분봉", range: "5d"},
      "15m": {label: "15분봉", range: "5d"},
      "60m": {label: "60분봉", range: "1mo"},
      "1d": {label: "일봉", range: "6mo"},
      "1wk": {label: "주봉", range: "1y"},
      "1mo": {label: "월봉", range: "2y"}
    };
    const marketIndexPeriodOptions = {
      minute: [
        {interval: "1m", label: "1분"},
        {interval: "5m", label: "5분"},
        {interval: "15m", label: "15분"},
        {interval: "60m", label: "60분"}
      ],
      daily: [{interval: "1d", label: "1일"}],
      weekly: [{interval: "1wk", label: "1주"}],
      monthly: [{interval: "1mo", label: "1월"}]
    };
    const marketIndexPeriodByInterval = Object.fromEntries(
      Object.entries(marketIndexPeriodOptions).flatMap(([period, options]) => options.map(option => [option.interval, period]))
    );
    let activeChartPeriod = "";
    let chartDrawState = null;
    const chartViews = {};
    function createDefaultChartSettings(visibleCount = "300") {
      // 보조지표는 기본 OFF(켜야 패널/오버레이 생김 → 현재 차트 동작 보존).
      const settings = {volume: true, crosshair: true, logScale: false, visibleCount, bollinger: false, rsi: false, macd: false, stoch: false};
      maWindows.forEach(windowSize => {
        settings[`ma${windowSize}`] = defaultMaWindows.has(windowSize);
      });
      return settings;
    }
    const chartSettings = createDefaultChartSettings("300");
    const themeChartSettings = createDefaultChartSettings("300");
    const discoveryChartSettings = createDefaultChartSettings("300");  // 발굴·진단 차트도 동일 이평선/지표 지원
    const chartAnalysisChartSettings = createDefaultChartSettings("300");  // 차트분석 미리보기 차트도 동일 지원
    function createMarketIndexSettings() {
      const settings = {volume: true, crosshair: true, logScale: false, visibleCount: "300", interval: "1d", bollinger: false, rsi: false, macd: false, stoch: false};
      maWindows.forEach(windowSize => {
        settings[`ma${windowSize}`] = defaultMaWindows.has(windowSize);
      });
      return settings;
    }
    const marketIndexSettingsById = Object.fromEntries(marketIndexIds.map(id => [id, createMarketIndexSettings()]));
    let activeMarketIndexId = "kospi";
    let marketIndexSettings = marketIndexSettingsById[activeMarketIndexId];
    let chartDrag = null;
    let marketIndexDrag = null;
    let chartVolumeRatio = 0.22;
    let themeChartVolumeRatio = 0.22;
    let chartVolumeResizeDrag = null;
    let themeChartVolumeResizeDrag = null;
    let themeChartDrawState = null;
    let currentChartSymbol = "";
    let currentSupplySymbol = "";
    let currentSupplyAsOfDate = "";
    let lastSupplyHistoryKey = "";
    let supplyHistoryInFlightKey = "";
    let chartTickTimer = null;
    let chartSyncTimer = null;
    let chartTickInFlight = false;
    let chartSyncInFlight = false;
    let pendingChartSyncPeriod = "";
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
    function formatIndexNumber(value) {
      const n = Number(value);
      if (!Number.isFinite(n)) return "-";
      return n.toLocaleString("ko-KR", {minimumFractionDigits: 2, maximumFractionDigits: 2});
    }
    function setupCanvasPixels(canvas) {
      const rect = canvas.getBoundingClientRect();
      const ratio = Math.max(1, window.devicePixelRatio || 1);
      const width = Math.max(1, Math.round(rect.width * ratio));
      const height = Math.max(1, Math.round(rect.height * ratio));
      if (canvas.width !== width) canvas.width = width;
      if (canvas.height !== height) canvas.height = height;
      const ctx = canvas.getContext("2d");
      const scaleX = width / Math.max(1, rect.width);
      const scaleY = height / Math.max(1, rect.height);
      ctx.setTransform(scaleX, 0, 0, scaleY, 0, 0);
      ctx.imageSmoothingEnabled = false;
      return {ctx, W: rect.width, H: rect.height, scaleX, scaleY};
    }
    function crispPixel(value, scale) {
      const n = Number(value);
      const s = Math.max(1, Number(scale) || 1);
      return Number.isFinite(n) ? (Math.round(n * s) + 0.5) / s : 0;
    }
    function crispSize(value, scale) {
      const n = Number(value);
      const s = Math.max(1, Number(scale) || 1);
      return Number.isFinite(n) ? Math.max(1 / s, Math.round(n * s) / s) : 1 / s;
    }
    function crispRect(value, scale) {
      const n = Number(value);
      const s = Math.max(1, Number(scale) || 1);
      return Number.isFinite(n) ? Math.round(n * s) / s : 0;
    }
    function setMarketIndexStatus(text, tone = "") {
      const el = $("marketIndexStatus");
      el.textContent = text || "";
      el.className = `market-index-status ${tone || ""}`.trim();
    }
    function marketIndexTone(value) {
      const n = Number(value);
      if (!Number.isFinite(n)) return "neutral";
      return n > 0 ? "good" : (n < 0 ? "bad" : "neutral");
    }
    function normalizeMarketIndexId(id) {
      const value = String(id || "").trim();
      return marketIndexIds.includes(value) ? value : "kospi";
    }
    function marketIndexSettingsFor(id = activeMarketIndexId) {
      const key = normalizeMarketIndexId(id);
      return marketIndexSettingsById[key] || marketIndexSettingsById.kospi;
    }
    function activeMarketIndexSettings() {
      activeMarketIndexId = normalizeMarketIndexId(activeMarketIndexId);
      marketIndexSettings = marketIndexSettingsFor(activeMarketIndexId);
      return marketIndexSettings;
    }
    function marketIndexIntervalValue(id = activeMarketIndexId) {
      const settings = marketIndexSettingsFor(id);
      const value = marketIndexIntervalOptions[settings.interval] ? settings.interval : "1d";
      settings.interval = value;
      if (normalizeMarketIndexId(id) === activeMarketIndexId) {
        const legacySelect = $("marketIndexIntervalSelect");
        if (legacySelect && legacySelect.value !== value) legacySelect.value = value;
      }
      return value;
    }
    function marketIndexIntervalLabel(value = marketIndexIntervalValue()) {
      return (marketIndexIntervalOptions[value] || marketIndexIntervalOptions["1d"]).label;
    }
    function marketIndexRangeForInterval(value = marketIndexIntervalValue()) {
      return (marketIndexIntervalOptions[value] || marketIndexIntervalOptions["1d"]).range;
    }
    function marketIndexPeriodForInterval(interval) {
      return marketIndexPeriodByInterval[interval] || "daily";
    }
    function renderMarketIndexScopeSelect(period, selectedInterval = "") {
      const select = $("marketIndexScopeSelect");
      if (!select) return;
      const options = marketIndexPeriodOptions[period] || marketIndexPeriodOptions.daily;
      const selected = options.some(option => option.interval === selectedInterval) ? selectedInterval : options[0].interval;
      select.innerHTML = options.map(option => `<option value="${option.interval}">${option.label}</option>`).join("");
      select.value = selected;
    }
    function marketIndexIntervalFromControls() {
      const period = $("marketIndexPeriodSelect").value;
      const scope = $("marketIndexScopeSelect").value;
      const options = marketIndexPeriodOptions[period] || marketIndexPeriodOptions.daily;
      return options.some(option => option.interval === scope) ? scope : options[0].interval;
    }
    function syncMarketIndexControls() {
      const settings = activeMarketIndexSettings();
      maWindows.forEach(windowSize => {
        const input = $(`marketIndexMA${windowSize}`);
        if (input) input.checked = Boolean(settings[`ma${windowSize}`]);
      });
      $("marketIndexVolume").checked = Boolean(settings.volume);
      $("marketIndexCrosshair").checked = Boolean(settings.crosshair);
      $("marketIndexLogScale").checked = Boolean(settings.logScale);
      $("marketIndexVisible").value = settings.visibleCount || "300";
      $("marketIndexIndBollinger").checked = Boolean(settings.bollinger);
      $("marketIndexIndRsi").checked = Boolean(settings.rsi);
      $("marketIndexIndMacd").checked = Boolean(settings.macd);
      $("marketIndexIndStoch").checked = Boolean(settings.stoch);
      const interval = marketIndexIntervalValue(activeMarketIndexId);
      const period = marketIndexPeriodForInterval(interval);
      $("marketIndexPeriodSelect").value = period;
      renderMarketIndexScopeSelect(period, interval);
      updateMarketIndexMaMenuText();
      updateMarketIndexVisibleMenuText();
      updateActiveMarketIndexCard();
    }
    function updateActiveMarketIndexCard() {
      document.querySelectorAll(".market-index-card[data-index-id]").forEach(card => {
        const selected = card.dataset.indexId === activeMarketIndexId;
        card.classList.toggle("is-active", selected);
        card.setAttribute("aria-pressed", String(selected));
      });
    }
    function setActiveMarketIndexId(id) {
      const next = normalizeMarketIndexId(id);
      const changed = next !== activeMarketIndexId;
      activeMarketIndexId = next;
      syncMarketIndexControls();
      hideMarketIndexTooltips();
      if (changed) scheduleSaveUiState();
    }
    function normalizeMaColor(value, fallback = "#cbd5e1") {
      const text = String(value || "").trim();
      return /^#[0-9a-fA-F]{6}$/.test(text) ? text.toLowerCase() : fallback;
    }
    function maColor(windowSize) {
      return normalizeMaColor(maColors[windowSize], defaultMaColors[windowSize] || "#cbd5e1");
    }
    function maColorInputIds(windowSize) {
      return [`chartMAColor${windowSize}`, `marketIndexMAColor${windowSize}`, `themeChartMAColor${windowSize}`];
    }
    function syncMaColorInputs(windowSize) {
      const color = maColor(windowSize);
      maColorInputIds(windowSize).forEach(id => {
        const input = $(id);
        if (input && input.value !== color) input.value = color;
      });
    }
    function syncAllMaColorInputs() {
      maWindows.forEach(windowSize => syncMaColorInputs(windowSize));
    }
    function collectMaColorState() {
      return Object.fromEntries(maWindows.map(windowSize => [windowSize, maColor(windowSize)]));
    }
    function restoreMaColorState(state = {}) {
      if (!state || typeof state !== "object") {
        syncAllMaColorInputs();
        return;
      }
      maWindows.forEach(windowSize => {
        maColors[windowSize] = normalizeMaColor(state[windowSize], defaultMaColors[windowSize] || "#cbd5e1");
      });
      syncAllMaColorInputs();
    }
    function hideMarketIndexTooltips() {
      marketIndexIds.forEach(indexId => {
        const tooltip = $(`${indexId}IndexTooltip`);
        if (tooltip) tooltip.classList.add("hidden");
      });
    }
    function applyMaColor(windowSize, value) {
      const next = normalizeMaColor(value, defaultMaColors[windowSize] || "#cbd5e1");
      const changed = maColors[windowSize] !== next;
      maColors[windowSize] = next;
      syncMaColorInputs(windowSize);
      if (!changed) return;
      $("chartTooltip").classList.add("hidden");
      hideThemeChartTooltip();
      hideMarketIndexTooltips();
      if (chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
      if (hukeState.themeChart?.row?.chart?.candles?.length) renderThemeStockInlineChart();
      if (marketIndexPayload && marketIndexPayload.items) renderMarketIndexCharts(marketIndexPayload);
      scheduleSaveUiState();
    }
    function readMarketIndexSettings() {
      const settings = activeMarketIndexSettings();
      maWindows.forEach(windowSize => {
        const input = $(`marketIndexMA${windowSize}`);
        if (input) settings[`ma${windowSize}`] = input.checked;
      });
      settings.volume = $("marketIndexVolume").checked;
      settings.crosshair = $("marketIndexCrosshair").checked;
      settings.logScale = $("marketIndexLogScale").checked;
      settings.visibleCount = $("marketIndexVisible").value || "300";
      settings.interval = marketIndexIntervalFromControls();
      settings.bollinger = $("marketIndexIndBollinger").checked;
      settings.rsi = $("marketIndexIndRsi").checked;
      settings.macd = $("marketIndexIndMacd").checked;
      settings.stoch = $("marketIndexIndStoch").checked;
      settings.indColors = {
        bollinger: $("marketIndexIndColorBollinger").value || "#38bdf8",
        rsi: $("marketIndexIndColorRsi").value || "#f59e0b",
        macd: $("marketIndexIndColorMacd").value || "#22d3ee",
        stoch: $("marketIndexIndColorStoch").value || "#a78bfa",
      };
      marketIndexSettings = settings;
      updateMarketIndexMaMenuText();
      updateMarketIndexVisibleMenuText();
    }
    function setMarketIndexIndMenuOpen(open) {
      $("marketIndexIndOptions").classList.toggle("hidden", !open);
      $("marketIndexIndMenuButton").setAttribute("aria-expanded", String(open));
      if (open) placeFloatingMenu($("marketIndexIndOptions"), $("marketIndexIndMenuButton"));
    }
    function updateMarketIndexMaMenuText() {
      $("marketIndexMaMenuText").textContent = "이평선";
    }
    function setMarketIndexMaMenuOpen(open) {
      $("marketIndexMaOptions").classList.toggle("hidden", !open);
      $("marketIndexMaMenuButton").setAttribute("aria-expanded", String(open));
      if (open) placeFloatingMenu($("marketIndexMaOptions"), $("marketIndexMaMenuButton"));
    }
    function updateMarketIndexVisibleMenuText() {
      const settings = activeMarketIndexSettings();
      $("marketIndexVisibleMenuText").textContent = "봉 개수";
      document.querySelectorAll("[data-market-visible-count]").forEach(button => {
        const selected = button.dataset.marketVisibleCount === settings.visibleCount;
        button.classList.toggle("is-selected", selected);
        button.setAttribute("aria-checked", String(selected));
      });
    }
    function setMarketIndexVisibleMenuOpen(open) {
      $("marketIndexVisibleOptions").classList.toggle("hidden", !open);
      $("marketIndexVisibleMenuButton").setAttribute("aria-expanded", String(open));
      if (open) placeFloatingMenu($("marketIndexVisibleOptions"), $("marketIndexVisibleMenuButton"), "right");
    }
    function marketIndexDefaultVisibleCount(total, id = activeMarketIndexId) {
      const settings = marketIndexSettingsFor(id);
      if (settings.visibleCount === "all") return total;
      const requested = Number(settings.visibleCount) || 300;
      return Math.max(1, Math.min(total, requested));
    }
    function marketIndexMaxVisibleForWidth(plotW, total, id = activeMarketIndexId) {
      return marketIndexDefaultVisibleCount(total, id);
    }
    function clampMarketIndexView(view, total, plotW = null, id = activeMarketIndexId) {
      const maxVisible = marketIndexMaxVisibleForWidth(plotW, total, id);
      const visible = Math.max(1, Math.min(total, maxVisible, view.end - view.start));
      const wasAtRightEdge = view.end >= total;
      let start = wasAtRightEdge ? total - visible : Math.max(0, Math.min(total - visible, view.start));
      start = Math.max(0, start);
      return {start, end: start + visible};
    }
    function ensureMarketIndexView(id, candles, plotW = null) {
      const total = candles.length;
      const key = chartDataKey(candles);
      const settings = marketIndexSettingsFor(id);
      let view = marketIndexViews[id];
      if (!view) {
        const visible = marketIndexDefaultVisibleCount(total, id);
        view = {start: Math.max(0, total - visible), end: total, dataKey: key, total, visiblePreset: settings.visibleCount};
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
          const presetVisible = marketIndexDefaultVisibleCount(total, id);
          view = {start: Math.max(0, total - presetVisible), end: total, dataKey: key, total, visiblePreset: settings.visibleCount};
        }
      } else if (view.visiblePreset !== "custom" && view.visiblePreset !== settings.visibleCount) {
        const visible = marketIndexDefaultVisibleCount(total, id);
        view = {start: Math.max(0, total - visible), end: total, dataKey: key, total, visiblePreset: settings.visibleCount};
      } else if (view.visiblePreset !== "custom") {
        const visible = marketIndexDefaultVisibleCount(total, id);
        view = {start: Math.max(0, total - visible), end: total, dataKey: key, total, visiblePreset: settings.visibleCount};
      } else {
        view = {...view, dataKey: key, total};
      }
      const clamped = clampMarketIndexView(view, total, plotW, id);
      marketIndexViews[id] = {...view, ...clamped};
      return marketIndexViews[id];
    }
    function resetMarketIndexViews(id = "") {
      if (id) delete marketIndexViews[id];
      else Object.keys(marketIndexViews).forEach(key => delete marketIndexViews[key]);
      if (marketIndexPayload && marketIndexPayload.items) renderMarketIndexCharts(marketIndexPayload);
    }
    function selectMarketIndexVisible(value) {
      const next = ["30", "60", "120", "240", "300", "600", "all"].includes(String(value || "")) ? String(value) : "300";
      $("marketIndexVisible").value = next;
      readMarketIndexSettings();
      setMarketIndexVisibleMenuOpen(false);
      scheduleSaveUiState();
      resetMarketIndexViews(activeMarketIndexId);
    }
    function marketIndexMovingAverage(candles, idx, windowSize) {
      if (idx + 1 < windowSize) return null;
      let sum = 0;
      for (let offset = idx - windowSize + 1; offset <= idx; offset += 1) {
        const value = Number(candles[offset] && candles[offset].close);
        if (!Number.isFinite(value)) return null;
        sum += value;
      }
      return sum / windowSize;
    }
    function drawMarketIndexChart(item) {
      const id = item && item.id;
      const canvas = id ? $(`${id}IndexChart`) : null;
      const empty = id ? $(`${id}Empty`) : null;
      const tooltip = id ? $(`${id}IndexTooltip`) : null;
      if (!canvas) return;
      const allCandles = Array.isArray(item && item.candles) ? item.candles : [];
      const {ctx, W, H, scaleX, scaleY} = setupCanvasPixels(canvas);
      const hairline = crispSize(1, Math.max(scaleX, scaleY));
      ctx.clearRect(0, 0, W, H);
      if (!allCandles.length) {
        if (empty) empty.textContent = "차트 데이터 없음";
        if (tooltip) tooltip.classList.add("hidden");
        if (id) delete marketIndexChartStates[id];
        return;
      }
      const settings = marketIndexSettingsFor(id);
      if (chartIndicatorsActive(settings) && !allCandles._indDone) { recomputeChartIndicators(allCandles); try { allCandles._indDone = true; } catch (_) {} }
      const pad = {left: 6, right: 48, top: 10, bottom: 22};
      const plotW = Math.max(1, W - pad.left - pad.right);
      const view = ensureMarketIndexView(id, allCandles, plotW);
      const selectedMaWindows = maWindows.filter(windowSize => settings[`ma${windowSize}`]);
      const maSeries = {};
      selectedMaWindows.forEach(windowSize => {
        maSeries[windowSize] = allCandles.map((_, idx) => marketIndexMovingAverage(allCandles, idx, windowSize)).slice(view.start, view.end);
      });
      const viewCandles = allCandles.slice(view.start, view.end).map((candle, idx) => {
        const next = {...candle};
        selectedMaWindows.forEach(windowSize => {
          const value = Number((maSeries[windowSize] || [])[idx]);
          next[`ma${windowSize}`] = Number.isFinite(value) ? value : null;
        });
        return next;
      });
      const display = aggregateDisplayCandles(viewCandles, plotW, scaleX);
      const candles = display.candles;
      selectedMaWindows.forEach(windowSize => {
        maSeries[windowSize] = candles.map(candle => candle[`ma${windowSize}`]);
      });
      if (empty) empty.textContent = "";
      const {oscKeys, OSC_H, OSC_GAP, oscBlock} = oscBlockHeight(settings, H);
      const volH = settings.volume ? Math.max(34, Math.min(54, H * 0.22)) : 0;
      const priceTop = pad.top;
      const volBlock = settings.volume ? (volH + 12) : 0;
      const priceBottom = Math.max(priceTop + 70, H - pad.bottom - volBlock - oscBlock);
      const priceH = Math.max(1, priceBottom - priceTop);
      const volTop = settings.volume ? priceBottom + 12 : priceBottom;
      const volBottom = settings.volume ? volTop + volH : priceBottom;
      const oscPanes = buildOscPanesFrom(oscKeys, settings.volume ? volBottom : priceBottom, OSC_H, OSC_GAP);
      const chartBottom = oscPanes.length ? oscPanes[oscPanes.length - 1].bottom : (settings.volume ? volBottom : priceBottom);
      const prices = [];
      candles.forEach(candle => {
        ["open", "high", "low", "close"].forEach(key => {
          const value = Number(candle[key]);
          if (Number.isFinite(value)) prices.push(value);
        });
        if (settings.bollinger) {
          [candle.bbUpper, candle.bbLower].forEach(value => { const n = Number(value); if (Number.isFinite(n)) prices.push(n); });
        }
      });
      selectedMaWindows.forEach(windowSize => {
        (maSeries[windowSize] || []).forEach(value => {
          const number = Number(value);
          if (Number.isFinite(number)) prices.push(number);
        });
      });
      const minP = Math.min(...prices);
      const maxP = Math.max(...prices);
      const useLogScale = Boolean(settings.logScale && Number.isFinite(minP) && Number.isFinite(maxP) && minP > 0 && maxP > 0);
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
        const pPad = Math.max((maxP - minP) * 0.08, Math.abs(maxP) * 0.002, 0.5);
        axisMin = minP - pPad;
        axisMax = maxP + pPad;
      }
      const axisRange = Math.max(axisMax - axisMin, 0.000001);
      const step = plotW / Math.max(candles.length, 1);
      const bodyW = kiwoomCandleBodyWidth(step, 10, scaleX);
      const mapX = idx => pad.left + idx * step + step / 2;
      const mapY = value => {
        const number = Number(value);
        if (!Number.isFinite(number) || (useLogScale && number <= 0)) return priceBottom;
        const mapped = useLogScale ? Math.log(number) : number;
        return priceTop + (axisMax - mapped) / axisRange * priceH;
      };
      const maxVol = Math.max(...candles.map(candle => Number(candle.volume) || 0), 1);

      ctx.fillStyle = "#000";
      ctx.fillRect(0, 0, W, H);
      ctx.strokeStyle = "rgba(148,163,184,.16)";
      ctx.lineWidth = hairline;
      ctx.font = "11px ui-sans-serif, system-ui";
      ctx.fillStyle = "#cbd5e1";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (let i = 0; i <= 4; i += 1) {
        const y = crispPixel(priceTop + priceH * i / 4, scaleY);
        const axisValue = axisMax - axisRange * i / 4;
        const price = useLogScale ? Math.exp(axisValue) : axisValue;
        ctx.beginPath();
        ctx.moveTo(pad.left, y);
        ctx.lineTo(W - pad.right, y);
        ctx.stroke();
        ctx.fillText(formatIndexNumber(price), W - pad.right + 5, y);
      }
      const xTicks = Math.min(4, Math.max(1, candles.length - 1));
      ctx.textBaseline = "alphabetic";
      for (let i = 0; i <= xTicks; i += 1) {
        const idx = Math.min(candles.length - 1, Math.floor((candles.length - 1) * i / xTicks));
        const x = crispPixel(mapX(idx), scaleX);
        ctx.beginPath();
        ctx.moveTo(x, priceTop);
        ctx.lineTo(x, chartBottom);
        ctx.stroke();
        ctx.fillText(String(candles[idx].label || ""), Math.max(4, Math.min(W - 62, x - 20)), H - 6);
      }
      candles.forEach((candle, idx) => {
        const x = mapX(idx);
        const cx = crispPixel(x, scaleX);
        const open = Number(candle.open);
        const high = Number(candle.high);
        const low = Number(candle.low);
        const close = Number(candle.close);
        if (![open, high, low, close].every(Number.isFinite)) return;
        const up = close >= open;
        const color = up ? "#ef4444" : "#3b82f6";
        ctx.strokeStyle = color;
        ctx.fillStyle = color;
        ctx.lineWidth = hairline;
        ctx.beginPath();
        ctx.moveTo(cx, crispPixel(mapY(high), scaleY));
        ctx.lineTo(cx, crispPixel(mapY(low), scaleY));
        ctx.stroke();
        const rawY1 = mapY(Math.max(open, close));
        const rawY2 = mapY(Math.min(open, close));
        const {bodyX, bodyWidth} = drawKiwoomCandleBody(ctx, x, rawY1, rawY2, bodyW, step, color, scaleX, scaleY);
        if (settings.volume) {
          const volume = Number(candle.volume) || 0;
          const vh = (volume / maxVol) * Math.max(1, volBottom - volTop);
          ctx.fillStyle = up ? "rgba(239,68,68,.56)" : "rgba(59,130,246,.60)";
          ctx.fillRect(bodyX, crispRect(volBottom - vh, scaleY), bodyWidth, crispSize(vh, scaleY));
        }
      });
      selectedMaWindows.forEach(windowSize => {
        drawLine(ctx, maSeries[windowSize] || [], maColor(windowSize), mapX, mapY, {scaleX, scaleY});
      });
      drawBollingerOverlay(ctx, candles, settings, mapX, mapY, scaleX, scaleY);
      if (settings.volume) {
        ctx.strokeStyle = "rgba(148,163,184,.22)";
        ctx.lineWidth = hairline;
        const y = crispPixel(priceBottom + 6, scaleY);
        ctx.beginPath();
        ctx.moveTo(pad.left, y);
        ctx.lineTo(W - pad.right, y);
        ctx.stroke();
      }
      oscPanes.forEach(pane => drawOscillatorPane(ctx, pane, {candles, mapX, bodyW, pad, W, hairline, scaleX, scaleY, indColors: settings.indColors || {}}));
      const last = candles[candles.length - 1];
      const lastClose = Number(last.close);
      if (Number.isFinite(lastClose)) {
        const y = crispPixel(mapY(lastClose), scaleY);
        ctx.strokeStyle = "rgba(226,232,240,.34)";
        ctx.lineWidth = hairline;
        ctx.setLineDash([3, 4]);
        ctx.beginPath();
        ctx.moveTo(pad.left, y);
        ctx.lineTo(W - pad.right, y);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = Number(last.close) >= Number(last.open) ? "#fca5a5" : "#93c5fd";
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(formatIndexNumber(lastClose), W - pad.right + 5, y);
      }
      marketIndexChartStates[id] = {item, allCandles, candles, view, mapX, mapY, pad, W, H, plotW, priceTop, priceBottom, volTop, volBottom, oscPanes, chartBottom, step, panStep: step / Math.max(1, display.groupSize), displayGroupSize: display.groupSize, scaleX, scaleY};
    }
    function marketIndexItemById(id) {
      const items = Array.isArray(marketIndexPayload.items) ? marketIndexPayload.items : [];
      return items.find(item => item.id === id);
    }
    function updateMarketIndexCrosshair(event, id) {
      const state = marketIndexChartStates[id];
      const canvas = $(`${id}IndexChart`);
      const tooltip = $(`${id}IndexTooltip`);
      if (!state || !canvas || !tooltip) return;
      if (!marketIndexSettingsFor(id).crosshair) {
        tooltip.classList.add("hidden");
        return;
      }
      const rect = canvas.getBoundingClientRect();
      const x = event.clientX - rect.left;
      const y = event.clientY - rect.top;
      const {candles, pad, W, step, mapX, priceTop, chartBottom} = state;
      if (x < pad.left || x > W - pad.right || y < priceTop || y > chartBottom) {
        tooltip.classList.add("hidden");
        drawMarketIndexChart(state.item);
        return;
      }
      const idx = Math.max(0, Math.min(candles.length - 1, Math.floor((x - pad.left) / Math.max(1, step))));
      const candle = candles[idx];
      drawMarketIndexChart(state.item);
      const nextState = marketIndexChartStates[id] || state;
      const ctx = canvas.getContext("2d");
      ctx.setTransform(nextState.scaleX, 0, 0, nextState.scaleY, 0, 0);
      ctx.lineWidth = crispSize(1, Math.max(nextState.scaleX, nextState.scaleY));
      const cx = crispPixel(mapX(idx), nextState.scaleX);
      const cy = crispPixel(y, nextState.scaleY);
      ctx.strokeStyle = "rgba(226,232,240,.35)";
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(cx, priceTop);
      ctx.lineTo(cx, chartBottom);
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(pad.left, cy);
      ctx.lineTo(W - pad.right, cy);
      ctx.stroke();
      ctx.setLineDash([]);
      const up = Number(candle.close) >= Number(candle.open);
      tooltip.classList.remove("hidden");
      tooltip.innerHTML = `
        <strong>${escapeHtml(candle.label || candle.time || "")}</strong>
        <div>시가 ${formatIndexNumber(candle.open)} · 고가 ${formatIndexNumber(candle.high)}</div>
        <div>저가 ${formatIndexNumber(candle.low)} · 종가 <span style="color:${up ? "#fca5a5" : "#93c5fd"}">${formatIndexNumber(candle.close)}</span></div>
        <div>거래량 ${formatVolume(candle.volume)}</div>`;
    }
    function leaveMarketIndexChart(id) {
      const tooltip = $(`${id}IndexTooltip`);
      if (tooltip) tooltip.classList.add("hidden");
      const item = marketIndexItemById(id);
      if (item) drawMarketIndexChart(item);
    }
    function zoomMarketIndexWheel(event, id) {
      const state = marketIndexChartStates[id];
      if (!state) return;
      event.preventDefault();
      const {allCandles, view, pad, plotW} = state;
      const total = allCandles.length;
      if (total <= 1) return;
      const rect = event.currentTarget.getBoundingClientRect();
      const x = event.clientX - rect.left;
      const focusRatio = Math.max(0, Math.min(1, (x - pad.left) / Math.max(1, plotW)));
      const visible = Math.max(1, view.end - view.start);
      const minVisible = Math.min(total, 20);
      const maxVisible = marketIndexMaxVisibleForWidth(plotW, total, id);
      const factor = event.deltaY < 0 ? 0.92 : 1.08;
      const newVisible = Math.max(minVisible, Math.min(total, maxVisible, Math.round(visible * factor)));
      const focusIndex = view.start + focusRatio * visible;
      let start = Math.round(focusIndex - focusRatio * newVisible);
      let end = start + newVisible;
      if (start < 0) { end -= start; start = 0; }
      if (end > total) { start -= end - total; end = total; }
      start = Math.max(0, start);
      marketIndexViews[id] = {...view, start, end, visiblePreset: "custom"};
      const tooltip = $(`${id}IndexTooltip`);
      if (tooltip) tooltip.classList.add("hidden");
      scheduleSaveUiState();
      drawMarketIndexChart(state.item);
    }
    function beginMarketIndexPan(event, id) {
      const state = marketIndexChartStates[id];
      if (!state || event.button !== 0) return;
      event.preventDefault();
      marketIndexDrag = {id, startX: event.clientX, view: {...state.view}, step: Math.max(1, state.panStep || state.step)};
      event.currentTarget.classList.add("dragging");
    }
    function updateMarketIndexPan(event, id) {
      if (!marketIndexDrag || marketIndexDrag.id !== id) return false;
      const state = marketIndexChartStates[id];
      if (!state) return false;
      const total = state.allCandles.length;
      const visible = marketIndexDrag.view.end - marketIndexDrag.view.start;
      const shift = Math.round((event.clientX - marketIndexDrag.startX) / marketIndexDrag.step);
      let start = marketIndexDrag.view.start - shift;
      let end = start + visible;
      if (start < 0) { end -= start; start = 0; }
      if (end > total) { start -= end - total; end = total; }
      start = Math.max(0, start);
      marketIndexViews[id] = {...marketIndexDrag.view, start, end, visiblePreset: "custom"};
      const tooltip = $(`${id}IndexTooltip`);
      if (tooltip) tooltip.classList.add("hidden");
      scheduleSaveUiState();
      drawMarketIndexChart(state.item);
      return true;
    }
    function endMarketIndexPan() {
      if (!marketIndexDrag) return;
      const canvas = $(`${marketIndexDrag.id}IndexChart`);
      if (canvas) canvas.classList.remove("dragging");
      marketIndexDrag = null;
    }
    function clearMarketIndexChart(id) {
      const canvas = $(`${id}IndexChart`);
      const tooltip = $(`${id}IndexTooltip`);
      if (tooltip) tooltip.classList.add("hidden");
      if (!canvas) return;
      const {ctx, W, H} = setupCanvasPixels(canvas);
      ctx.clearRect(0, 0, W, H);
      delete marketIndexChartStates[id];
    }
    function renderMarketIndexCharts(payload = marketIndexPayload) {
      marketIndexPayload = payload || {};
      const items = Array.isArray(marketIndexPayload.items) ? marketIndexPayload.items : [];
      const renderItems = items.concat(Array.isArray(customMarketItems) ? customMarketItems : []);
      renderItems.forEach(item => {
        const id = item.id;
        if (!id || !$(`${id}Value`)) return;  // 카드 DOM이 없으면 건너뜀(커스텀 카드 안전장치)
        const summary = item.summary || {};
        const changePct = Number(summary.change_pct);
        const tone = marketIndexTone(changePct);
        $(`${id}Value`).textContent = formatIndexNumber(summary.close);
        $(`${id}Change`).textContent = Number.isFinite(changePct)
          ? `${changePct > 0 ? "+" : ""}${changePct.toFixed(2)}%`
          : "-";
        $(`${id}Change`).className = `market-index-change ${tone}`;
        $(`${id}Meta`).textContent = `${item.symbol || ""}${summary.latest_label ? ` · ${summary.latest_label}` : ""}`;
        drawMarketIndexChart(item);
      });
      const warningCount = Array.isArray(marketIndexPayload.warnings) ? marketIndexPayload.warnings.length : 0;
      const collected = marketIndexPayload.collected_at ? formatTickClock(marketIndexPayload.collected_at) : "";
      const selectedIntervals = new Set(marketIndexIds.map(id => marketIndexIntervalValue(id)));
      const intervalLabel = selectedIntervals.size === 1 ? marketIndexIntervalLabel(Array.from(selectedIntervals)[0]) : "개별 설정";
      setMarketIndexStatus(warningCount ? `일부 조회 실패 ${warningCount}건` : `코스피200 · 코스닥150 · 나스닥 · ${intervalLabel}${collected ? ` · ${collected}` : ""}`);
    }
    const customMarketKey = "krStockAgent.customMarketSymbols";
    const customMarketSymbolRe = /^[A-Z0-9]{1,16}:[A-Z0-9._-]{1,24}$/;
    function normalizeCustomMarketSymbol(value) {
      const text = String(value || "").trim().toUpperCase();
      return customMarketSymbolRe.test(text) ? text : "";
    }
    function customMarketId(symbol) {
      return "tv_" + String(symbol || "").replace(/[^A-Za-z0-9]+/g, "_").replace(/^_+|_+$/g, "").toLowerCase();
    }
    function loadCustomMarketSymbols() {
      try {
        const parsed = JSON.parse(localStorage.getItem(customMarketKey) || "[]");
        customMarketSymbols = Array.isArray(parsed) ? parsed.map(normalizeCustomMarketSymbol).filter(Boolean) : [];
      } catch (_) {
        customMarketSymbols = [];
      }
      customMarketSymbols = [...new Set(customMarketSymbols)].slice(0, 8);
    }
    function saveCustomMarketSymbols() {
      try { localStorage.setItem(customMarketKey, JSON.stringify(customMarketSymbols)); } catch (_) {}
    }
    function ensureCustomMarketCard(symbol) {
      const id = customMarketId(symbol);
      if ($(`${id}IndexChart`)) return id;
      const grid = document.querySelector("#marketIndexPanel .market-index-grid");
      if (!grid) return id;
      const card = document.createElement("article");
      card.className = "market-index-card market-index-card-custom";
      card.dataset.indexId = id;
      card.dataset.customSymbol = symbol;
      card.innerHTML = `
        <button class="market-index-remove" type="button" title="삭제" aria-label="${escapeHtml(symbol)} 삭제">×</button>
        <div class="market-index-head">
          <div>
            <div class="market-index-name">${escapeHtml(symbol)}</div>
            <div id="${id}Meta" class="market-index-status">${escapeHtml(symbol)}</div>
          </div>
          <div>
            <div id="${id}Value" class="market-index-value">-</div>
            <div id="${id}Change" class="market-index-change neutral">-</div>
          </div>
        </div>
        <div class="market-index-canvas-wrap">
          <canvas id="${id}IndexChart"></canvas>
          <div id="${id}IndexTooltip" class="chart-tooltip market-index-tooltip hidden"></div>
          <div id="${id}Empty" class="market-index-empty">차트 대기 중</div>
        </div>`;
      grid.appendChild(card);
      const canvas = $(`${id}IndexChart`);
      if (canvas) {
        canvas.addEventListener("mousemove", event => { if (!updateMarketIndexPan(event, id)) updateMarketIndexCrosshair(event, id); });
        canvas.addEventListener("mouseleave", () => leaveMarketIndexChart(id));
        canvas.addEventListener("wheel", event => zoomMarketIndexWheel(event, id), {passive: false});
        canvas.addEventListener("mousedown", event => beginMarketIndexPan(event, id));
      }
      return id;
    }
    function removeCustomMarketSymbol(symbol) {
      const target = normalizeCustomMarketSymbol(symbol) || String(symbol || "").trim().toUpperCase();
      customMarketSymbols = customMarketSymbols.filter(s => s !== target);
      saveCustomMarketSymbols();
      const id = customMarketId(target);
      customMarketItems = customMarketItems.filter(item => item && item.id !== id);
      const card = document.querySelector(`#marketIndexPanel .market-index-card[data-index-id="${id}"]`);
      if (card) card.remove();
      renderMarketIndexCharts(marketIndexPayload);
    }
    async function refreshCustomMarketCharts() {
      if (!customMarketSymbols.length) { customMarketItems = []; return; }
      const interval = marketIndexIntervalValue("kospi");
      const range = marketIndexRangeForInterval(interval);
      try {
        const params = new URLSearchParams({symbols: customMarketSymbols.join(","), range, interval, ts: String(Date.now())});
        const res = await fetch(`/api/market-chart/custom?${params.toString()}`);
        const data = await res.json();
        if (res.ok && !data.error && Array.isArray(data.items)) {
          customMarketItems = data.items;
          renderMarketIndexCharts(marketIndexPayload);
        }
      } catch (_) {}
    }
    function addCustomMarketSymbol(rawValue) {
      const symbol = normalizeCustomMarketSymbol(rawValue);
      if (!symbol) { setMarketIndexStatus("티커 형식: 거래소:심볼 (예: NASDAQ:AAPL)", "error"); return false; }
      if (customMarketSymbols.includes(symbol)) { setMarketIndexStatus(`${symbol}은(는) 이미 추가됨`); return false; }
      if (customMarketSymbols.length >= 8) { setMarketIndexStatus("증시 차트는 최대 8개까지 추가할 수 있습니다", "error"); return false; }
      customMarketSymbols.push(symbol);
      saveCustomMarketSymbols();
      ensureCustomMarketCard(symbol);
      refreshCustomMarketCharts();
      return true;
    }
    let customMarketResolving = false;
    async function addMarketSymbolFromInput(rawValue) {
      const raw = String(rawValue || "").trim();
      if (!raw || customMarketResolving) return false;
      const input = $("marketIndexAddInput");
      // 빠른 경로: 이미 TradingView 티커 형식이면 LLM 없이 바로 추가
      if (normalizeCustomMarketSymbol(raw)) {
        if (addCustomMarketSymbol(raw) && input) input.value = "";
        return true;
      }
      if (customMarketSymbols.length >= 8) { setMarketIndexStatus("증시 차트는 최대 8개까지 추가할 수 있습니다", "error"); return false; }
      // LLM 경로: 자유 텍스트 -> 심볼 추론
      customMarketResolving = true;
      setMarketIndexStatus(`'${raw}' 검색 중...`);
      try {
        const res = await fetch(`/api/market-symbol/resolve?q=${encodeURIComponent(raw)}&ts=${Date.now()}`);
        const data = await res.json();
        if (!res.ok || data.error || !data.symbol) {
          setMarketIndexStatus((data && data.error) || `'${raw}' 검색 실패`, "error");
          return false;
        }
        if (addCustomMarketSymbol(data.symbol)) {
          if (input) input.value = "";
          setMarketIndexStatus(`${data.display_name || data.symbol} 추가됨${data.validated === false ? " (데이터 미확인)" : ""}`);
        }
        return true;
      } catch (_) {
        setMarketIndexStatus("검색 실패", "error");
        return false;
      } finally {
        customMarketResolving = false;
      }
    }
    function initCustomMarketCharts() {
      loadCustomMarketSymbols();
      customMarketSymbols.forEach(ensureCustomMarketCard);
      const form = $("marketIndexAddForm");
      if (form) {
        form.addEventListener("submit", event => {
          event.preventDefault();
          const input = $("marketIndexAddInput");
          addMarketSymbolFromInput(input ? input.value : "");
        });
      }
      const grid = document.querySelector("#marketIndexPanel .market-index-grid");
      if (grid) {
        grid.addEventListener("click", event => {
          const btn = event.target.closest(".market-index-remove");
          if (!btn) return;
          event.preventDefault();
          event.stopPropagation();
          const card = btn.closest(".market-index-card[data-custom-symbol]");
          if (card) removeCustomMarketSymbol(card.dataset.customSymbol);
        });
      }
      if (customMarketSymbols.length) refreshCustomMarketCharts();
      if (customMarketTimer) clearInterval(customMarketTimer);
      customMarketTimer = setInterval(() => { if (document.visibilityState === "visible") refreshCustomMarketCharts(); }, 20000);
    }
    function marketIndexFetchPlans() {
      const byInterval = new Map();
      marketIndexIds.forEach(id => {
        const interval = marketIndexIntervalValue(id);
        if (!byInterval.has(interval)) byInterval.set(interval, {interval, range: marketIndexRangeForInterval(interval)});
      });
      return Array.from(byInterval.values());
    }
    function latestCollectedAt(values) {
      return values.map(value => value && value.collected_at).filter(Boolean).sort().pop() || "";
    }
    function marketIndexPlanCacheKey(plan) {
      return `${plan.range || ""}|${plan.interval || ""}`;
    }
    function readMarketIndexCache() {
      try {
        const parsed = JSON.parse(localStorage.getItem(marketIndexCacheKey) || "{}");
        return parsed && typeof parsed === "object" ? parsed : {};
      } catch (_) {
        return {};
      }
    }
    function writeMarketIndexCacheEntry(plan, data) {
      if (!plan || !data || !Array.isArray(data.items)) return;
      try {
        const cache = readMarketIndexCache();
        cache[marketIndexPlanCacheKey(plan)] = {saved_at: Date.now(), data};
        const entries = Object.entries(cache).sort((a, b) => Number(b[1]?.saved_at || 0) - Number(a[1]?.saved_at || 0));
        localStorage.setItem(marketIndexCacheKey, JSON.stringify(Object.fromEntries(entries.slice(0, 12))));
      } catch (_) {}
    }
    function buildMarketIndexPayloadFromResponses(plans, responses) {
      const dataByInterval = new Map(responses.map(entry => [entry.plan.interval, entry.data]));
      const items = marketIndexIds.map(id => {
        const interval = marketIndexIntervalValue(id);
        const data = dataByInterval.get(interval) || {};
        const item = (Array.isArray(data.items) ? data.items : []).find(candidate => candidate.id === id);
        if (item) return {...item, interval, range: data.range || marketIndexRangeForInterval(interval)};
        return {
          id,
          label: marketIndexLabels[id] || id,
          symbol: "",
          candles: [],
          summary: {},
          status: "error",
          interval,
          range: marketIndexRangeForInterval(interval)
        };
      });
      return {
        source: "tradingview_chart",
        range: plans.length === 1 ? plans[0].range : "mixed",
        interval: plans.length === 1 ? plans[0].interval : "mixed",
        items,
        warnings: responses.flatMap(entry => Array.isArray(entry.data.warnings) ? entry.data.warnings : []),
        collected_at: latestCollectedAt(responses.map(entry => entry.data))
      };
    }
    function renderCachedMarketIndexCharts(plans) {
      const cache = readMarketIndexCache();
      const maxAgeMs = 12 * 60 * 60 * 1000;
      const responses = plans.map(plan => {
        const entry = cache[marketIndexPlanCacheKey(plan)];
        if (!entry || !entry.data || Date.now() - Number(entry.saved_at || 0) > maxAgeMs) return null;
        return {plan, data: entry.data};
      });
      if (responses.some(entry => !entry)) return false;
      renderMarketIndexCharts(buildMarketIndexPayloadFromResponses(plans, responses));
      return true;
    }
    function marketIndexShouldAutoRefresh() {
      const liveIntervals = new Set(["1m", "5m", "15m", "60m", "1d"]);
      return marketIndexIds.some(id => liveIntervals.has(marketIndexIntervalValue(id)));
    }
    function marketIndexTickDate(summary, fallbackTime = "") {
      const raw = String((summary && summary.latest_time) || "").trim();
      if (/^\d{8,14}$/.test(raw)) {
        const y = Number(raw.slice(0, 4));
        const m = Number(raw.slice(4, 6)) - 1;
        const d = Number(raw.slice(6, 8));
        const h = raw.length >= 10 ? Number(raw.slice(8, 10)) : 0;
        const minute = raw.length >= 12 ? Number(raw.slice(10, 12)) : 0;
        const second = raw.length >= 14 ? Number(raw.slice(12, 14)) : 0;
        const dt = new Date(y, m, d, h, minute, second, 0);
        if (!Number.isNaN(dt.getTime())) return dt;
      }
      const fallback = new Date(fallbackTime || Date.now());
      return Number.isNaN(fallback.getTime()) ? new Date() : fallback;
    }
    function marketIndexTickBucket(summary, interval, fallbackTime = "", lastTime = "") {
      const value = String(interval || "1d");
      if (value === "1wk" || value === "1mo") return String(lastTime || "");
      const dt = marketIndexTickDate(summary, fallbackTime);
      if (["1m", "5m", "15m", "60m"].includes(value)) {
        const minuteScope = value === "60m" ? 60 : Number(value.replace("m", "")) || 1;
        return ymdhmss(dt, minuteScope).slice(0, 12);
      }
      return ymd(dt);
    }
    function marketIndexTickCandleLabel(bucket, interval) {
      const period = marketIndexPeriodForInterval(interval);
      if (period === "minute") return candleLabel(bucket, "minute");
      if (period === "monthly" && String(bucket || "").length >= 6) return `${String(bucket).slice(2, 4)}/${String(bucket).slice(4, 6)}`;
      return candleLabel(bucket, "daily");
    }
    function applyMarketIndexTickItem(tickItem, collectedAt = "") {
      if (!tickItem || !tickItem.id) return false;
      if (!marketIndexPayload || typeof marketIndexPayload !== "object") marketIndexPayload = {};
      if (!Array.isArray(marketIndexPayload.items)) marketIndexPayload.items = [];
      let item = marketIndexPayload.items.find(candidate => candidate && candidate.id === tickItem.id);
      if (!item) {
        item = {
          id: tickItem.id,
          label: tickItem.label || marketIndexLabels[tickItem.id] || tickItem.id,
          symbol: tickItem.symbol || "",
          color: tickItem.color || "",
          candles: [],
          summary: {}
        };
        marketIndexPayload.items.push(item);
      }
      const previousSummary = item.summary || {};
      const rawSummary = tickItem.summary || {};
      const nextSummary = {...previousSummary, ...rawSummary};
      const price = Number(rawSummary.close);
      const previousClose = Number(rawSummary.previous_close ?? previousSummary.previous_close);
      if (Number.isFinite(price) && price > 0) {
        nextSummary.close = price;
        const candles = Array.isArray(item.candles) ? item.candles : [];
        item.candles = candles;
        if (candles.length) {
          const interval = marketIndexIntervalValue(tickItem.id);
          let candle = candles[candles.length - 1];
          const lastTime = String(candle.time || "");
          const bucket = marketIndexTickBucket(rawSummary, interval, collectedAt, lastTime);
          if (bucket && (!lastTime || bucket >= lastTime)) {
            if (["1m", "5m", "15m", "60m", "1d"].includes(interval) && lastTime && bucket > lastTime) {
              const base = Number(candle.close) || price;
              candle = {
                time: bucket,
                label: marketIndexTickCandleLabel(bucket, interval),
                open: base,
                high: Math.max(base, price),
                low: Math.min(base, price),
                close: price,
                volume: Number.isFinite(Number(rawSummary.volume)) ? Number(rawSummary.volume) : 0,
                live_interpolated: true
              };
              candles.push(candle);
            } else {
              const open = Number(candle.open);
              candle.close = price;
              candle.high = Math.max(Number(candle.high) || price, price, Number.isFinite(open) ? open : price);
              candle.low = Math.min(Number(candle.low) || price, price, Number.isFinite(open) ? open : price);
              if (Number.isFinite(Number(rawSummary.volume))) candle.volume = Number(rawSummary.volume);
              candle.live_interpolated = true;
            }
            nextSummary.candle_count = candles.length;
          }
        }
      }
      if (Number.isFinite(previousClose) && previousClose > 0) {
        nextSummary.previous_close = previousClose;
        if (!Number.isFinite(Number(nextSummary.change)) && Number.isFinite(price)) {
          nextSummary.change = Number((price - previousClose).toFixed(2));
        }
        if (!Number.isFinite(Number(nextSummary.change_pct)) && Number.isFinite(Number(nextSummary.change))) {
          nextSummary.change_pct = Number(((Number(nextSummary.change) / previousClose) * 100).toFixed(2));
        }
      }
      item.summary = nextSummary;
      item.symbol = tickItem.symbol || item.symbol;
      item.color = tickItem.color || item.color;
      item.status = tickItem.status || item.status || "ok";
      item.collected_at = collectedAt || tickItem.collected_at || item.collected_at;
      return true;
    }
    function applyMarketIndexTickPayload(data = {}) {
      const items = Array.isArray(data.items) ? data.items : [];
      if (!items.length) return;
      const changed = items.map(item => applyMarketIndexTickItem(item, data.collected_at || "")).some(Boolean);
      if (data.collected_at) marketIndexPayload.collected_at = data.collected_at;
      marketIndexPayload.warnings = Array.isArray(data.warnings) ? data.warnings : [];
      if (changed) renderMarketIndexCharts(marketIndexPayload);
    }
    async function fetchMarketIndexTick() {
      if (document.visibilityState !== "visible" || marketIndexTickInFlight || !marketIndexShouldAutoRefresh()) return;
      marketIndexTickInFlight = true;
      try {
        const res = await fetch(`/api/market-chart/tick?ts=${Date.now()}`);
        const data = await res.json();
        if (!res.ok || data.error) throw new Error(data.error || "증시 현재가 조회 실패");
        applyMarketIndexTickPayload(data);
        marketIndexTickWarned = false;
      } catch (err) {
        if (!marketIndexTickWarned) {
          console.warn("market index tick failed", err);
          marketIndexTickWarned = true;
        }
      } finally {
        marketIndexTickInFlight = false;
      }
    }
    function refreshMarketIndexChartsNow() {
      if (document.visibilityState !== "visible" || !marketIndexShouldAutoRefresh()) return;
      loadMarketIndexCharts({forceFresh: true, quiet: true});
    }
    function startMarketIndexAutoRefresh() {
      if (marketIndexAutoRefreshTimer) clearInterval(marketIndexAutoRefreshTimer);
      if (marketIndexTickTimer) clearInterval(marketIndexTickTimer);
      fetchMarketIndexTick();
      marketIndexTickTimer = setInterval(fetchMarketIndexTick, marketIndexAutoRefreshMs);
      marketIndexAutoRefreshTimer = setInterval(refreshMarketIndexChartsNow, marketIndexSyncRefreshMs);
    }
    async function loadMarketIndexCharts(options = {}) {
      const forceFresh = Boolean(options && options.forceFresh);
      const quiet = Boolean(options && options.quiet);
      if (marketIndexInFlight) {
        if (forceFresh) marketIndexPendingForceFresh = true;
        return;
      }
      marketIndexInFlight = true;
      const plans = marketIndexFetchPlans();
      const label = plans.length === 1 ? marketIndexIntervalLabel(plans[0].interval) : "개별 설정";
      const renderedCache = forceFresh ? Boolean(Array.isArray(marketIndexPayload.items) && marketIndexPayload.items.length) : renderCachedMarketIndexCharts(plans);
      if (!quiet) setMarketIndexStatus(renderedCache ? `이전 증시 차트 보여주는 중 · ${label} 갱신 중...` : `증시 차트 ${label} 조회 중...`);
      try {
        const responses = await Promise.all(plans.map(async plan => {
          const params = new URLSearchParams({range: plan.range, interval: plan.interval, ts: String(Date.now())});
          if (forceFresh) params.set("fresh", "1");
          const res = await fetch(`/api/market-chart?${params.toString()}`);
          const data = await res.json();
          if (!res.ok || data.error) throw new Error(data.error || "증시 차트 조회 실패");
          writeMarketIndexCacheEntry(plan, data);
          return {plan, data};
        }));
        renderMarketIndexCharts(buildMarketIndexPayloadFromResponses(plans, responses));
      } catch (err) {
        if (renderedCache) {
          if (!quiet) setMarketIndexStatus(`이전 증시 차트 보여주는 중 · 새 조회 실패`);
          return;
        }
        setMarketIndexStatus(err && err.message ? err.message : "증시 차트 조회 실패", "error");
        marketIndexIds.forEach(id => {
          const empty = $(`${id}Empty`);
          if (empty) empty.textContent = "조회 실패";
          clearMarketIndexChart(id);
        });
      } finally {
        marketIndexInFlight = false;
        if (marketIndexPendingForceFresh) {
          marketIndexPendingForceFresh = false;
          loadMarketIndexCharts({forceFresh: true, quiet: true});
        }
      }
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
        if (currentChartSymbol && (!chartPayload.periods || !chartPayload.periods.minute || chartNeedsMoreCandles("minute"))) fetchChartSync("minute");
        else renderChart(chartPayload, false);
        startChartRealtime(true);
      } else if (nextPeriod === "daily") {
        if (currentChartSymbol && (!chartPayload.periods || !chartPayload.periods.daily || chartNeedsMoreCandles("daily"))) fetchChartSync("daily");
        else renderChart(chartPayload, false);
        startChartRealtime(true);
      } else {
        if (currentChartSymbol && (!chartPayload.periods || !chartPayload.periods[nextPeriod] || chartNeedsMoreCandles(nextPeriod))) fetchChartSync(nextPeriod);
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
    function chartVisibleCountForFetch() {
      const value = String((chartSettings && chartSettings.visibleCount) || $("chartVisible").value || "300");
      return ["30", "60", "120", "240", "300", "600", "all"].includes(value) ? value : "300";
    }
    function requestedChartVisibleCount() {
      const value = chartVisibleCountForFetch();
      if (value === "all") return Infinity;
      const requested = Number(value);
      return Number.isFinite(requested) && requested > 0 ? requested : 300;
    }
    function activeChartCandleCount(period = activeChartPeriod) {
      const item = chartPayload && chartPayload.periods && chartPayload.periods[period];
      const candles = item && Array.isArray(item.candles) ? item.candles : [];
      return candles.length;
    }
    function chartNeedsMoreCandles(period = activeChartPeriod) {
      const requested = requestedChartVisibleCount();
      return Number.isFinite(requested) && activeChartCandleCount(period) > 0 && activeChartCandleCount(period) < requested;
    }
    function chartMaxVisibleForWidth(plotW, total) {
      return defaultVisibleCount(total);
    }
    function clampChartView(view, total, plotW = null) {
      const maxVisible = chartMaxVisibleForWidth(plotW, total);
      const visible = Math.max(1, Math.min(total, maxVisible, view.end - view.start));
      const wasAtRightEdge = view.end >= total;
      let start = wasAtRightEdge ? total - visible : Math.max(0, Math.min(total - visible, view.start));
      start = Math.max(0, start);
      return {start, end: start + visible};
    }
    function ensureChartView(period, candles, plotW = null) {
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
      } else if (view.visiblePreset !== "custom") {
        const visible = defaultVisibleCount(total);
        view = {start: Math.max(0, total - visible), end: total, dataKey: key, total, visiblePreset: chartSettings.visibleCount};
      } else {
        view = {...view, dataKey: key, total};
      }
      const clamped = clampChartView(view, total, plotW);
      chartViews[period] = {...view, ...clamped};
      return chartViews[period];
    }
    function resetChartView(period = activeChartPeriod) {
      if (period) delete chartViews[period];
      priceLwcPendingFit = true;  // LWC 경로: 초기화 시 가시 구간 재적합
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
      chartSettings.bollinger = $("chartIndBollinger").checked;
      chartSettings.rsi = $("chartIndRsi").checked;
      chartSettings.macd = $("chartIndMacd").checked;
      chartSettings.stoch = $("chartIndStoch").checked;
      chartSettings.indColors = {
        bollinger: $("chartIndColorBollinger").value || "#38bdf8",
        rsi: $("chartIndColorRsi").value || "#f59e0b",
        macd: $("chartIndColorMacd").value || "#22d3ee",
        stoch: $("chartIndColorStoch").value || "#a78bfa",
      };
      updateMaMenuText();
      updateChartVisibleMenuText();
    }
    function selectedMaLabels() {
      return maWindows.filter(windowSize => $(`chartMA${windowSize}`).checked).map(windowSize => `MA${windowSize}`);
    }
    function updateMaMenuText() {
      $("chartMaMenuText").textContent = "이평선";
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
    function setIndMenuOpen(open) {
      $("chartIndOptions").classList.toggle("hidden", !open);
      $("chartIndMenuButton").setAttribute("aria-expanded", String(open));
      if (open) placeFloatingMenu($("chartIndOptions"), $("chartIndMenuButton"));
    }
    function updateChartVisibleMenuText() {
      $("chartVisibleMenuText").textContent = "봉 개수";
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
      const next = ["30", "60", "120", "240", "300", "600", "all"].includes(String(value || "")) ? String(value) : "300";
      $("chartVisible").value = next;
      readChartSettings();
      setChartVisibleMenuOpen(false);
      scheduleSaveUiState();
      resetChartView(activeChartPeriod);
      if (currentChartSymbol && chartNeedsMoreCandles(activeChartPeriod)) fetchChartSync(activeChartPeriod || "minute");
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
    function emaSeries(values, period) {
      const out = new Array(values.length).fill(null);
      const k = 2 / (period + 1);
      let prev = null, seed = 0, seeded = 0;
      for (let i = 0; i < values.length; i++) {
        const v = Number(values[i]);
        if (!Number.isFinite(v)) { out[i] = prev; continue; }
        if (prev === null) {
          seed += v; seeded++;
          if (seeded >= period) { prev = seed / period; out[i] = prev; }
        } else {
          prev = v * k + prev * (1 - k); out[i] = prev;
        }
      }
      return out;
    }
    function rsiFromAvg(gain, loss) {
      if (loss === 0) return gain === 0 ? 50 : 100;
      const rs = gain / loss;
      return Number((100 - 100 / (1 + rs)).toFixed(2));
    }
    // 보조지표(볼린저/RSI/MACD/스토캐스틱)를 전체 캔들에 계산해 둔다(줌/집계에서도 ...last로 유지).
    function recomputeChartIndicators(candles) {
      if (!Array.isArray(candles) || !candles.length) return;
      const closes = candles.map(c => Number(c.close));
      const highs = candles.map(c => Number(c.high));
      const lows = candles.map(c => Number(c.low));
      const n = candles.length;
      // 볼린저밴드 (20, 2σ)
      const bbN = 20, bbK = 2;
      let sum = 0, sumsq = 0;
      for (let i = 0; i < n; i++) {
        const v = Number.isFinite(closes[i]) ? closes[i] : 0;
        sum += v; sumsq += v * v;
        if (i >= bbN) { const old = Number.isFinite(closes[i - bbN]) ? closes[i - bbN] : 0; sum -= old; sumsq -= old * old; }
        if (i + 1 >= bbN) {
          const mean = sum / bbN;
          const sd = Math.sqrt(Math.max(0, sumsq / bbN - mean * mean));
          candles[i].bbMid = Number(mean.toFixed(2));
          candles[i].bbUpper = Number((mean + bbK * sd).toFixed(2));
          candles[i].bbLower = Number((mean - bbK * sd).toFixed(2));
        } else { candles[i].bbMid = candles[i].bbUpper = candles[i].bbLower = null; }
      }
      // RSI (14, Wilder)
      const rN = 14;
      let avgGain = 0, avgLoss = 0;
      for (let i = 0; i < n; i++) {
        if (i === 0) { candles[i].rsi = null; continue; }
        const ch = closes[i] - closes[i - 1];
        const gain = ch > 0 ? ch : 0, loss = ch < 0 ? -ch : 0;
        if (i <= rN) {
          avgGain += gain; avgLoss += loss;
          if (i === rN) { avgGain /= rN; avgLoss /= rN; candles[i].rsi = rsiFromAvg(avgGain, avgLoss); }
          else candles[i].rsi = null;
        } else {
          avgGain = (avgGain * (rN - 1) + gain) / rN;
          avgLoss = (avgLoss * (rN - 1) + loss) / rN;
          candles[i].rsi = rsiFromAvg(avgGain, avgLoss);
        }
      }
      // MACD (12, 26, 9)
      const emaFast = emaSeries(closes, 12);
      const emaSlow = emaSeries(closes, 26);
      const macdLine = closes.map((_, i) => (emaFast[i] != null && emaSlow[i] != null) ? emaFast[i] - emaSlow[i] : null);
      const signal = emaSeries(macdLine.map(v => v == null ? NaN : v), 9);
      for (let i = 0; i < n; i++) {
        candles[i].macd = macdLine[i] != null ? Number(macdLine[i].toFixed(3)) : null;
        candles[i].macdSignal = (signal[i] != null && Number.isFinite(signal[i])) ? Number(signal[i].toFixed(3)) : null;
        candles[i].macdHist = (candles[i].macd != null && candles[i].macdSignal != null) ? Number((candles[i].macd - candles[i].macdSignal).toFixed(3)) : null;
      }
      // 스토캐스틱 (%K 14, %D 3)
      const kN = 14, dN = 3;
      const rawK = new Array(n).fill(null);
      for (let i = 0; i < n; i++) {
        if (i + 1 < kN) continue;
        let hh = -Infinity, ll = Infinity;
        for (let j = i - kN + 1; j <= i; j++) { hh = Math.max(hh, highs[j]); ll = Math.min(ll, lows[j]); }
        rawK[i] = hh > ll ? ((closes[i] - ll) / (hh - ll)) * 100 : 0;
      }
      for (let i = 0; i < n; i++) {
        candles[i].stochK = rawK[i] != null ? Number(rawK[i].toFixed(2)) : null;
        if (rawK[i] != null && i + 1 >= kN + dN - 1) {
          let s = 0, cnt = 0;
          for (let j = i - dN + 1; j <= i; j++) { if (rawK[j] != null) { s += rawK[j]; cnt++; } }
          candles[i].stochD = cnt ? Number((s / cnt).toFixed(2)) : null;
        } else candles[i].stochD = null;
      }
    }
    function recomputeAllChartIndicators(payload) {
      const periods = (payload && payload.periods) || {};
      Object.keys(periods).forEach(key => {
        const item = periods[key];
        if (item && Array.isArray(item.candles)) recomputeChartIndicators(item.candles);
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
      recomputeChartIndicators(candles);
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
      }
      if (chartPayload && chartPayload.periods) {
        const changed = ["minute", "daily"].some(period => applyTickToPeriod(period, tick));
        if (changed && redraw && activeChartPeriod) drawChart(activeChartPeriod);
      }
    }
    async function fetchChartSync(periodOverride = "") {
      if (!currentChartSymbol) return;
      const requestedPeriod = periodOverride || activeChartPeriod || "minute";
      if (chartSyncInFlight) {
        pendingChartSyncPeriod = requestedPeriod;
        return;
      }
      chartSyncInFlight = true;
      try {
        const scope = chartMinuteScopeValue();
        const dayScope = chartDailyScopeValue();
        const venue = chartVenueValue();
        const period = requestedPeriod;
        const visibleCount = chartVisibleCountForFetch();
        const res = await fetch(`/api/chart?symbol=${encodeURIComponent(currentChartSymbol)}&minute_scope=${encodeURIComponent(scope)}&daily_scope=${encodeURIComponent(dayScope)}&chart_venue=${encodeURIComponent(venue)}&period=${encodeURIComponent(period)}&visible_count=${encodeURIComponent(visibleCount)}&ts=${Date.now()}`);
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
        if (pendingChartSyncPeriod) {
          const nextPeriod = pendingChartSyncPeriod;
          pendingChartSyncPeriod = "";
          fetchChartSync(nextPeriod);
        }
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
    function collectIndicatorState(settings) {
      return {bollinger: Boolean(settings && settings.bollinger), rsi: Boolean(settings && settings.rsi), macd: Boolean(settings && settings.macd), stoch: Boolean(settings && settings.stoch)};
    }
    function applyIndicatorState(settings, ind) {
      if (!settings || !ind) return;
      ["bollinger", "rsi", "macd", "stoch"].forEach(key => { if (typeof ind[key] === "boolean") settings[key] = ind[key]; });
    }
    function collectMarketIndexSettingsState() {
      return Object.fromEntries(marketIndexIds.map(id => {
        const settings = marketIndexSettingsFor(id);
        const ma = {};
        maWindows.forEach(windowSize => {
          ma[windowSize] = Boolean(settings[`ma${windowSize}`]);
        });
        return [id, {
          interval: marketIndexIntervalValue(id),
          crosshair: Boolean(settings.crosshair),
          volume: Boolean(settings.volume),
          logScale: Boolean(settings.logScale),
          visibleCount: settings.visibleCount || "300",
          indicators: collectIndicatorState(settings),
          ma
        }];
      }));
    }
    function collectThemeChartSettingsState() {
      const ma = {};
      maWindows.forEach(windowSize => {
        ma[windowSize] = Boolean(themeChartSettings[`ma${windowSize}`]);
      });
      return {
        period: themeChartPeriodValue(),
        minuteScope: themeChartMinuteScopeValue(),
        dailyScope: themeChartDailyScopeValue(),
        crosshair: Boolean(themeChartSettings.crosshair),
        volume: Boolean(themeChartSettings.volume),
        logScale: Boolean(themeChartSettings.logScale),
        visibleCount: themeChartSettings.visibleCount || "300",
        volumeRatio: themeChartVolumeRatio,
        indicators: collectIndicatorState(themeChartSettings),
        ma
      };
    }
    function collectUiState() {
      const ma = {};
      maWindows.forEach(windowSize => {
        const input = $(`chartMA${windowSize}`);
        if (input) ma[windowSize] = input.checked;
      });
      const activeMarketSettings = activeMarketIndexSettings();
      return {
        cache: $("cache").value || "false",
        llmModel: selectedLlmModel(),
        llmEffort: $("llmEffort").value || "low",
        maColors: collectMaColorState(),
        chart: {
          crosshair: $("chartCrosshair").checked,
          volume: $("chartVolume").checked,
          logScale: $("chartLogScale").checked,
          visibleCount: $("chartVisible").value || chartSettings.visibleCount,
          indicators: {
            bollinger: $("chartIndBollinger").checked,
            rsi: $("chartIndRsi").checked,
            macd: $("chartIndMacd").checked,
            stoch: $("chartIndStoch").checked,
          },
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
        marketIndex: {
          activeId: activeMarketIndexId,
          settings: collectMarketIndexSettingsState(),
          interval: marketIndexIntervalValue(activeMarketIndexId),
          crosshair: $("marketIndexCrosshair").checked,
          volume: $("marketIndexVolume").checked,
          logScale: $("marketIndexLogScale").checked,
          visibleCount: $("marketIndexVisible").value || activeMarketSettings.visibleCount,
          ma: Object.fromEntries(maWindows.map(windowSize => [windowSize, Boolean(activeMarketSettings[`ma${windowSize}`])]))
        },
        theme: {
          view: hukeState.themeView || "map",
          group: hukeState.themeGroup || "sector",
          size: hukeState.themeSize || "amount",
          color: hukeState.themeColor || "pct",
          chart: collectThemeChartSettingsState()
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
      $("query").value = "";
      setTerminalSearchValue("");
      if (restoredUiState && typeof restoredUiState === "object") delete restoredUiState.query;
      if (restoredUiState.cache && Array.from($("cache").options).some(option => option.value === restoredUiState.cache)) $("cache").value = restoredUiState.cache;
      restoreLlmModel(restoredUiState.llmModel || localStorage.getItem("krStockAgent.llmModel"));
      if (restoredUiState.llmEffort && ["minimal", "low", "medium", "high"].includes(restoredUiState.llmEffort)) $("llmEffort").value = restoredUiState.llmEffort;
      const theme = restoredUiState.theme || {};
      if (["map", "list", "both"].includes(String(theme.view || ""))) hukeState.themeView = String(theme.view);
      if (theme.group !== undefined) hukeState.themeGroup = normalizeThemeGroup(theme.group);
      if (["amount", "amount20", "amountChange", "volumeChange"].includes(String(theme.size || ""))) hukeState.themeSize = String(theme.size);
      if (["pct", "relative", "newHigh", "amountChange"].includes(String(theme.color || ""))) hukeState.themeColor = String(theme.color);
      updateThemeSortButtons();
      const themeChart = theme.chart || {};
      if (periodOrder.includes(String(themeChart.period || ""))) hukeState.themeChart.period = String(themeChart.period);
      if (minuteScopes.includes(String(themeChart.minuteScope || ""))) hukeState.themeChart.minuteScope = String(themeChart.minuteScope);
      if (dailyScopes.includes(String(themeChart.dailyScope || ""))) hukeState.themeChart.dailyScope = String(themeChart.dailyScope);
      if (typeof themeChart.crosshair === "boolean") themeChartSettings.crosshair = themeChart.crosshair;
      if (typeof themeChart.volume === "boolean") themeChartSettings.volume = themeChart.volume;
      if (typeof themeChart.logScale === "boolean") themeChartSettings.logScale = themeChart.logScale;
      if (themeChart.visibleCount !== undefined) themeChartSettings.visibleCount = normalizeChartVisibleCount(themeChart.visibleCount, themeChartSettings.visibleCount || "300");
      if (Number.isFinite(Number(themeChart.volumeRatio)) && Number(themeChart.volumeRatio) > 0) {
        themeChartVolumeRatio = Math.max(0.12, Math.min(0.48, Number(themeChart.volumeRatio)));
      }
      applyIndicatorState(themeChartSettings, themeChart.indicators);
      maWindows.forEach(windowSize => {
        if (themeChart.ma && typeof themeChart.ma[windowSize] === "boolean") themeChartSettings[`ma${windowSize}`] = themeChart.ma[windowSize];
      });
      const chart = restoredUiState.chart || {};
      restoreMaColorState(restoredUiState.maColors || chart.maColors || {});
      if (typeof chart.crosshair === "boolean") $("chartCrosshair").checked = chart.crosshair;
      if (typeof chart.volume === "boolean") $("chartVolume").checked = chart.volume;
      if (typeof chart.logScale === "boolean") $("chartLogScale").checked = chart.logScale;
      if (chart.visibleCount && Array.from($("chartVisible").options).some(option => option.value === chart.visibleCount)) $("chartVisible").value = chart.visibleCount;
      maWindows.forEach(windowSize => {
        if (chart.ma && typeof chart.ma[windowSize] === "boolean") $(`chartMA${windowSize}`).checked = chart.ma[windowSize];
      });
      const ind = chart.indicators || {};
      if (typeof ind.bollinger === "boolean") $("chartIndBollinger").checked = ind.bollinger;
      if (typeof ind.rsi === "boolean") $("chartIndRsi").checked = ind.rsi;
      if (typeof ind.macd === "boolean") $("chartIndMacd").checked = ind.macd;
      if (typeof ind.stoch === "boolean") $("chartIndStoch").checked = ind.stoch;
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
      const marketIndex = restoredUiState.marketIndex || {};
      if (marketIndex.settings && typeof marketIndex.settings === "object") {
        marketIndexIds.forEach(id => {
          const saved = marketIndex.settings[id] || {};
          const settings = marketIndexSettingsFor(id);
          if (marketIndexIntervalOptions[String(saved.interval || "")]) settings.interval = String(saved.interval);
          if (typeof saved.crosshair === "boolean") settings.crosshair = saved.crosshair;
          if (typeof saved.volume === "boolean") settings.volume = saved.volume;
          if (typeof saved.logScale === "boolean") settings.logScale = saved.logScale;
          if (saved.visibleCount && ["30", "60", "120", "240", "300", "600", "all"].includes(String(saved.visibleCount))) settings.visibleCount = String(saved.visibleCount);
          applyIndicatorState(settings, saved.indicators);
          maWindows.forEach(windowSize => {
            if (saved.ma && typeof saved.ma[windowSize] === "boolean") settings[`ma${windowSize}`] = saved.ma[windowSize];
          });
        });
      } else {
        marketIndexIds.forEach(id => {
          const settings = marketIndexSettingsFor(id);
          if (marketIndexIntervalOptions[String(marketIndex.interval || "")]) settings.interval = String(marketIndex.interval);
          if (typeof marketIndex.crosshair === "boolean") settings.crosshair = marketIndex.crosshair;
          if (typeof marketIndex.volume === "boolean") settings.volume = marketIndex.volume;
          if (typeof marketIndex.logScale === "boolean") settings.logScale = marketIndex.logScale;
          if (marketIndex.visibleCount && ["30", "60", "120", "240", "300", "600", "all"].includes(String(marketIndex.visibleCount))) settings.visibleCount = String(marketIndex.visibleCount);
          applyIndicatorState(settings, marketIndex.indicators);
          maWindows.forEach(windowSize => {
            if (marketIndex.ma && typeof marketIndex.ma[windowSize] === "boolean") settings[`ma${windowSize}`] = marketIndex.ma[windowSize];
          });
        });
      }
      if (marketIndexIds.includes(String(marketIndex.activeId || ""))) activeMarketIndexId = String(marketIndex.activeId);
      syncMarketIndexControls();
      readChartSettings();
      readMarketIndexSettings();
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
      recomputeAllChartIndicators(chartPayload);  // 보조지표(볼린저/RSI/MACD/스토캐스틱) 계산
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
      const {ctx, W, H} = setupCanvasPixels(canvas);
      ctx.clearRect(0, 0, W, H);
      updateChartVolumeResizeHandle(null);
    }
    function drawLine(ctx, points, color, mapX, mapY, scale = null) {
      const scaleX = scale && Number(scale.scaleX) ? Number(scale.scaleX) : null;
      const scaleY = scale && Number(scale.scaleY) ? Number(scale.scaleY) : null;
      ctx.strokeStyle = color;
      ctx.lineWidth = scaleX && scaleY ? crispSize(1, Math.max(scaleX, scaleY)) : 1;
      ctx.lineJoin = "miter";
      ctx.lineCap = "butt";
      ctx.beginPath();
      let started = false;
      points.forEach((value, idx) => {
        if (value === null || value === undefined || !Number.isFinite(Number(value))) return;
        const rawX = mapX(idx);
        const rawY = mapY(Number(value));
        const x = scaleX ? crispPixel(rawX, scaleX) : rawX;
        const y = scaleY ? crispPixel(rawY, scaleY) : rawY;
        if (!started) { ctx.moveTo(x, y); started = true; }
        else ctx.lineTo(x, y);
      });
      if (started) ctx.stroke();
    }
    function oscLabelText(key) {
      return key === "rsi" ? "RSI(14)" : key === "macd" ? "MACD(12,26,9)" : key === "stoch" ? "Stoch(14,3)" : key;
    }
    function enabledOscKeys(settings) {
      const keys = [];
      if (settings && settings.rsi) keys.push("rsi");
      if (settings && settings.macd) keys.push("macd");
      if (settings && settings.stoch) keys.push("stoch");
      return keys;
    }
    function oscBlockHeight(settings, H) {
      const oscKeys = enabledOscKeys(settings);
      const OSC_H = Math.max(46, Math.min(96, Math.round(H * 0.15)));
      const OSC_GAP = 12;
      return {oscKeys, OSC_H, OSC_GAP, oscBlock: oscKeys.length * (OSC_GAP + OSC_H)};
    }
    function buildOscPanesFrom(oscKeys, startY, OSC_H, OSC_GAP) {
      let cursor = startY;
      const panes = [];
      (oscKeys || []).forEach(key => {
        const top = cursor + OSC_GAP;
        const bottom = top + OSC_H;
        panes.push({key, top, bottom});
        cursor = bottom;
      });
      return panes;
    }
    function chartIndicatorsActive(settings) {
      return Boolean(settings && (settings.bollinger || settings.rsi || settings.macd || settings.stoch));
    }
    function drawBollingerOverlay(ctx, candles, settings, mapX, mapY, scaleX, scaleY) {
      if (!settings || !settings.bollinger) return;
      const color = (settings.indColors && settings.indColors.bollinger) || "#38bdf8";
      drawLine(ctx, candles.map(c => c.bbUpper), color, mapX, mapY, {scaleX, scaleY});
      drawLine(ctx, candles.map(c => c.bbLower), color, mapX, mapY, {scaleX, scaleY});
      drawLine(ctx, candles.map(c => c.bbMid), "rgba(148,163,184,.7)", mapX, mapY, {scaleX, scaleY});
    }
    function drawOscillatorPane(ctx, pane, opts) {
      const {candles, mapX, bodyW, pad, W, hairline, scaleX, scaleY, indColors} = opts;
      const key = pane.key, top = pane.top, bottom = pane.bottom;
      const h = Math.max(1, bottom - top);
      const left = pad.left, right = W - pad.right;
      ctx.save();
      ctx.font = "10px ui-sans-serif, system-ui";
      ctx.strokeStyle = "rgba(148,163,184,.18)";
      ctx.lineWidth = hairline;
      ctx.beginPath(); ctx.moveTo(left, crispPixel(top - 7, scaleY)); ctx.lineTo(right, crispPixel(top - 7, scaleY)); ctx.stroke();
      ctx.fillStyle = "#94a3b8";
      ctx.fillText(oscLabelText(key), left + 2, top + 10);
      if (key === "rsi" || key === "stoch") {
        const yOf = v => top + (100 - Number(v)) / 100 * h;
        [key === "rsi" ? 70 : 80, 50, key === "rsi" ? 30 : 20].forEach((lvl, gi) => {
          const y = crispPixel(yOf(lvl), scaleY);
          ctx.strokeStyle = gi === 1 ? "rgba(148,163,184,.12)" : "rgba(148,163,184,.22)";
          ctx.setLineDash(gi === 1 ? [] : [3, 3]);
          ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(right, y); ctx.stroke();
          ctx.setLineDash([]);
          ctx.fillStyle = "#64748b"; ctx.fillText(String(lvl), right + 6, y + 3);
        });
        if (key === "rsi") {
          drawLine(ctx, candles.map(c => c.rsi), indColors.rsi || "#f59e0b", mapX, yOf, {scaleX, scaleY});
        } else {
          drawLine(ctx, candles.map(c => c.stochK), indColors.stoch || "#a78bfa", mapX, yOf, {scaleX, scaleY});
          drawLine(ctx, candles.map(c => c.stochD), "#f472b6", mapX, yOf, {scaleX, scaleY});
        }
      } else if (key === "macd") {
        let mx = 0;
        candles.forEach(c => ["macd", "macdSignal", "macdHist"].forEach(k => { const v = Number(c[k]); if (Number.isFinite(v)) mx = Math.max(mx, Math.abs(v)); }));
        mx = mx || 1;
        const yOf = v => top + (mx - Number(v)) / (2 * mx) * h;
        const zy = crispPixel(yOf(0), scaleY);
        ctx.strokeStyle = "rgba(148,163,184,.18)";
        ctx.beginPath(); ctx.moveTo(left, zy); ctx.lineTo(right, zy); ctx.stroke();
        ctx.fillStyle = "#64748b"; ctx.fillText("0", right + 6, zy + 3);
        candles.forEach((c, idx) => {
          const v = Number(c.macdHist);
          if (!Number.isFinite(v)) return;
          const x = mapX(idx);
          const y0 = yOf(0), y1 = yOf(v);
          ctx.fillStyle = v >= 0 ? "rgba(239,68,68,.5)" : "rgba(59,130,246,.5)";
          ctx.fillRect(crispRect(x - bodyW / 2, scaleX), crispRect(Math.min(y0, y1), scaleY), crispSize(bodyW, scaleX), crispSize(Math.abs(y1 - y0), scaleY));
        });
        drawLine(ctx, candles.map(c => c.macd), indColors.macd || "#22d3ee", mapX, yOf, {scaleX, scaleY});
        drawLine(ctx, candles.map(c => c.macdSignal), "#f97316", mapX, yOf, {scaleX, scaleY});
      }
      ctx.restore();
    }
    function candleDateKey(candle) {
      const digits = String(candle && candle.time || "").replace(/\D/g, "");
      if (digits.length >= 8) return digits.slice(0, 8);
      const label = String(candle && candle.label || "");
      const match = label.match(/\d{2}\/\d{2}/);
      return match ? match[0] : "";
    }
    function drawChartDaySeparators(ctx, candles, state) {
      if (!Array.isArray(candles) || candles.length < 2 || state.period !== "minute") return;
      ctx.save();
      ctx.strokeStyle = "rgba(248,113,113,.62)";
      ctx.lineWidth = crispSize(1.2, Math.max(state.scaleX, state.scaleY));
      ctx.setLineDash([2, 4]);
      for (let idx = 1; idx < candles.length; idx += 1) {
        const prevDay = candleDateKey(candles[idx - 1]);
        const day = candleDateKey(candles[idx]);
        if (!prevDay || !day || prevDay === day) continue;
        const x = crispPixel(state.mapX(idx) - state.step / 2, state.scaleX);
        ctx.beginPath();
        ctx.moveTo(x, state.priceTop);
        ctx.lineTo(x, state.volBottom);
        ctx.stroke();
      }
      ctx.restore();
    }
    function aggregateDisplayCandles(candles, plotW, scaleX = 1) {
      const source = Array.isArray(candles) ? candles : [];
      const pixelWidth = Math.max(1, Number(plotW) || 1) * Math.max(1, Number(scaleX) || 1);
      const maxBars = Math.max(1, Math.floor(pixelWidth));
      if (source.length <= maxBars) return {candles: source, groupSize: 1, maxBars};
      const groupSize = Math.max(1, Math.ceil(source.length / maxBars));
      const aggregated = [];
      for (let start = 0; start < source.length; start += groupSize) {
        const group = source.slice(start, start + groupSize).filter(Boolean);
        if (!group.length) continue;
        const first = group[0];
        const last = group[group.length - 1];
        const open = Number(first.open);
        const close = Number(last.close);
        const highs = group.map(candle => Number(candle.high)).filter(Number.isFinite);
        const lows = group.map(candle => Number(candle.low)).filter(Number.isFinite);
        const volume = group.reduce((sum, candle) => sum + (Number(candle.volume) || 0), 0);
        const firstLabel = String(first.label || first.time || "");
        const lastLabel = String(last.label || last.time || "");
        const candle = {
          ...last,
          open: Number.isFinite(open) ? open : Number(last.open),
          high: highs.length ? Math.max(...highs) : Number(last.high),
          low: lows.length ? Math.min(...lows) : Number(last.low),
          close: Number.isFinite(close) ? close : Number(last.close),
          volume,
          label: firstLabel && lastLabel && firstLabel !== lastLabel ? `${firstLabel}~${lastLabel}` : (lastLabel || firstLabel),
          display_aggregated: true,
          source_count: group.length,
          source_start_index: start,
          source_end_index: start + group.length - 1
        };
        maWindows.forEach(windowSize => {
          const value = Number(last[`ma${windowSize}`]);
          candle[`ma${windowSize}`] = Number.isFinite(value) ? value : null;
        });
        aggregated.push(candle);
      }
      return {candles: aggregated, groupSize, maxBars};
    }
    function kiwoomCandleBodyWidth(step, maxWidth = 14, scaleX = 1) {
      const slot = Math.max(0, Number(step) || 0);
      const onePixel = 1 / Math.max(1, Number(scaleX) || 1);
      if (slot < 1.6) return onePixel;
      if (slot < 3) return Math.max(onePixel, Math.min(2, slot * 0.7));
      return Math.max(2, Math.min(maxWidth, slot * 0.58));
    }
    function kiwoomCandleMinBodyHeight(step, scaleY = 1) {
      return 1 / Math.max(1, Number(scaleY) || 1);
    }
    function drawKiwoomCandleBody(ctx, x, rawY1, rawY2, bodyW, step, color, scaleX, scaleY) {
      const minBodyH = kiwoomCandleMinBodyHeight(step, scaleY);
      let y1 = rawY1;
      let bh = Math.max(0, rawY2 - rawY1);
      if (bh < minBodyH) {
        const center = (rawY1 + rawY2) / 2;
        y1 = center - minBodyH / 2;
        bh = minBodyH;
      }
      const bodyX = crispRect(x - bodyW / 2, scaleX);
      const bodyY = crispRect(y1, scaleY);
      const bodyWidth = crispSize(bodyW, scaleX);
      const bodyHeight = crispSize(bh, scaleY);
      ctx.fillStyle = color;
      ctx.fillRect(bodyX, bodyY, bodyWidth, bodyHeight);
      return {bodyX, bodyY, bodyWidth, bodyHeight};
    }
    // ===== TradingView Lightweight Charts 이관 (메인 priceChart 전용, Phase 1) =====
    // CDN(window.LightweightCharts)이 로드된 경우에만 LWC 경로를 쓰고, 없으면/실패하면 기존 canvas drawChart로 폴백한다.
    let priceLwc = null;             // {chart, candle, volume, ma:{}, bb:{}, intraday, viewKey, candleByKey}
    let priceLwcPendingFit = false;  // resetChartView 등에서 강제 재적합 요청
    let lwcDisabled = false;         // 런타임 렌더 실패 시 세션 동안 캔버스로 안전 폴백
    function lwcAvailable() {
      return !lwcDisabled && !!(window.LightweightCharts && typeof window.LightweightCharts.createChart === "function");
    }
    function lwcTimeForCandle(candle, intraday) {
      // 캔들 time: 분봉=yyyymmddhhmmss(14자리, KST), 일/주=yyyymmdd(8자리), 월=yyyymm(6자리 가능), 년=yyyy(4자리 가능).
      const digits = String((candle && candle.time) || "").replace(/\D/g, "");
      if (intraday) {
        if (digits.length < 12) return null;
        const y = +digits.slice(0, 4), mo = +digits.slice(4, 6), d = +digits.slice(6, 8);
        const h = +digits.slice(8, 10), mi = +digits.slice(10, 12), s = digits.length >= 14 ? +digits.slice(12, 14) : 0;
        // KST 벽시계를 UTC로 인코딩 → LWC가 UTC로 그려도 시간축에 KST 시각이 그대로 보인다. (분봉은 UNIX 초 정수)
        const ms = Date.UTC(y, mo - 1, d, h, mi, s);
        return Number.isFinite(ms) ? Math.floor(ms / 1000) : null;
      }
      if (digits.length >= 8) return {year: +digits.slice(0, 4), month: +digits.slice(4, 6), day: +digits.slice(6, 8)};
      if (digits.length === 6) return {year: +digits.slice(0, 4), month: +digits.slice(4, 6), day: 1};
      if (digits.length === 4) return {year: +digits.slice(0, 4), month: 1, day: 1};
      return null;
    }
    function lwcTimeKey(t) {
      if (t == null) return "";
      if (typeof t === "number") return String(t);
      if (typeof t === "object") return `${t.year}-${t.month}-${t.day}`;
      return String(t);
    }
    function lwcTimeCompare(a, b) {
      const va = typeof a === "number" ? a : (a.year * 10000 + a.month * 100 + a.day);
      const vb = typeof b === "number" ? b : (b.year * 10000 + b.month * 100 + b.day);
      return va - vb;
    }
    function destroyPriceLwc() {
      if (priceLwc && priceLwc.chart) {
        try { priceLwc.chart.remove(); } catch (e) {}
      }
      priceLwc = null;
    }
    function createPriceLwc(intraday) {
      const el = $("priceChartLwc");
      const LWC = window.LightweightCharts;
      const chart = LWC.createChart(el, {
        autoSize: true,
        layout: {background: {type: "solid", color: "#000"}, textColor: "#cbd5e1", fontSize: 11},
        grid: {vertLines: {color: "rgba(148,163,184,.08)"}, horzLines: {color: "rgba(148,163,184,.12)"}},
        rightPriceScale: {borderColor: "rgba(148,163,184,.22)", scaleMargins: {top: 0.08, bottom: 0.26}},
        timeScale: {borderColor: "rgba(148,163,184,.22)", timeVisible: intraday, secondsVisible: false, rightOffset: 6, fixLeftEdge: true, fixRightEdge: true, lockVisibleTimeRangeOnResize: true},
        crosshair: {mode: LWC.CrosshairMode.Normal},
        localization: {locale: "ko-KR"}
      });
      const candle = chart.addCandlestickSeries({
        upColor: "#ef4444", downColor: "#3b82f6",
        borderUpColor: "#ef4444", borderDownColor: "#3b82f6",
        wickUpColor: "#ef4444", wickDownColor: "#3b82f6",
        priceLineVisible: false, lastValueVisible: true
      });
      const volume = chart.addHistogramSeries({priceFormat: {type: "volume"}, priceScaleId: "", lastValueVisible: false, priceLineVisible: false});
      volume.priceScale().applyOptions({scaleMargins: {top: 0.8, bottom: 0}});
      priceLwc = {chart, candle, volume, ma: {}, bb: {}, intraday, viewKey: "", candleByKey: {}};
      chart.subscribeCrosshairMove(param => updatePriceLwcLegend(param));
      return priceLwc;
    }
    function restoreCanvasChartVisibility() {
      const canvas = $("priceChart"); if (canvas) canvas.classList.remove("lwc-hidden");
      const el = $("priceChartLwc"); if (el) el.style.display = "none";
      const legend = $("priceChartLwcLegend"); if (legend) legend.style.display = "none";
      const canvasLegend = $("chartLegend"); if (canvasLegend) canvasLegend.style.display = "";
    }
    function syncPriceLwcMa(rows) {
      const lwc = priceLwc;
      maWindows.forEach(w => {
        const active = !!chartSettings[`ma${w}`];
        if (active) {
          if (!lwc.ma[w]) {
            lwc.ma[w] = lwc.chart.addLineSeries({color: maColor(w), lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false});
          } else {
            lwc.ma[w].applyOptions({color: maColor(w)});
          }
          const data = [];
          rows.forEach(({t, c}) => { const v = Number(c[`ma${w}`]); if (Number.isFinite(v) && v > 0) data.push({time: t, value: v}); });
          lwc.ma[w].setData(data);
        } else if (lwc.ma[w]) {
          try { lwc.chart.removeSeries(lwc.ma[w]); } catch (e) {}
          delete lwc.ma[w];
        }
      });
    }
    function syncPriceLwcBollinger(rows) {
      const lwc = priceLwc;
      const indColors = chartSettings.indColors || {};
      const specs = [["bbUpper", indColors.bollinger || "#38bdf8"], ["bbLower", indColors.bollinger || "#38bdf8"], ["bbMid", "rgba(148,163,184,.7)"]];
      if (chartSettings.bollinger) {
        specs.forEach(([field, color]) => {
          if (!lwc.bb[field]) {
            lwc.bb[field] = lwc.chart.addLineSeries({color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false});
          } else {
            lwc.bb[field].applyOptions({color});
          }
          const data = [];
          rows.forEach(({t, c}) => { const v = Number(c[field]); if (Number.isFinite(v) && v > 0) data.push({time: t, value: v}); });
          lwc.bb[field].setData(data);
        });
      } else {
        Object.keys(lwc.bb).forEach(field => { try { lwc.chart.removeSeries(lwc.bb[field]); } catch (e) {} delete lwc.bb[field]; });
      }
    }
    function applyPriceLwcVisibleRange(total) {
      const ts = priceLwc.chart.timeScale();
      const vc = chartSettings.visibleCount;
      if (vc === "all" || !total) { ts.fitContent(); return; }
      const n = Math.max(1, Math.min(total, Number(vc) || 300));
      ts.setVisibleLogicalRange({from: total - n - 0.5, to: total - 0.5});
    }
    function updatePriceLwcSub(item, period, allCandles) {
      const sub = $("chartSub");
      if (!sub) return;
      const liveText = lastChartTick && lastChartTick.current_price ? ` · 실시간 ${formatNumber(lastChartTick.current_price)}원 ${formatTickClock(lastChartTick.collected_at)}` : "";
      sub.textContent = `${chartPayload.symbol || ""} · ${item.label || period} · ${allCandles.length}봉 · ${item.api_id || ""} · ${item.collected_at || chartPayload.collected_at || ""}${liveText}`;
    }
    function updatePriceLwcLegend(param) {
      const legend = $("priceChartLwcLegend");
      if (!legend || !priceLwc) return;
      let c = null;
      if (param && param.time != null) c = priceLwc.candleByKey[lwcTimeKey(param.time)] || null;
      if (!c) {
        const item = chartPayload.periods && chartPayload.periods[activeChartPeriod];
        const arr = item && item.candles ? item.candles : [];
        c = arr[arr.length - 1] || null;
      }
      if (!c) { legend.innerHTML = ""; return; }
      const up = Number(c.close) >= Number(c.open);
      const col = up ? "#ef4444" : "#3b82f6";
      const parts = [`<span class="legend-pill">${escapeHtml(c.label || c.time || "")}</span>`,
        `<span class="legend-pill" style="color:${col}">O ${formatNumber(c.open)} H ${formatNumber(c.high)} L ${formatNumber(c.low)} C ${formatNumber(c.close)}</span>`];
      if (chartSettings.volume) parts.push(`<span class="legend-pill">Vol ${formatNumber(c.volume)}</span>`);
      maWindows.forEach(w => {
        if (chartSettings[`ma${w}`]) { const v = Number(c[`ma${w}`]); if (Number.isFinite(v)) parts.push(`<span class="legend-pill" style="color:${maColor(w)}">MA${w} ${formatNumber(v)}</span>`); }
      });
      legend.innerHTML = parts.join("");
    }
    function renderPriceLwc(period) {
      const item = chartPayload.periods && chartPayload.periods[period];
      const allCandles = item && item.candles ? item.candles : [];
      const el = $("priceChartLwc");
      const legend = $("priceChartLwcLegend");
      const empty = $("chartEmpty");
      if (!el) throw new Error("priceChartLwc container missing");
      // 캔버스 및 캔버스용 오버레이 숨기고 LWC 표시
      $("priceChart").classList.add("lwc-hidden");
      el.style.display = "block";
      const canvasLegend = $("chartLegend"); if (canvasLegend) canvasLegend.style.display = "none";
      const canvasTooltip = $("chartTooltip"); if (canvasTooltip) canvasTooltip.classList.add("hidden");
      const volResize = $("chartVolumeResize"); if (volResize) volResize.classList.remove("is-visible");
      if (!allCandles.length) {
        if (empty) empty.textContent = "차트 데이터 없음";
        if (priceLwc) { try { priceLwc.candle.setData([]); priceLwc.volume.setData([]); } catch (e) {} }
        if (legend) legend.style.display = "none";
        return;
      }
      if (empty) empty.textContent = "";
      readChartSettings();
      recomputeMovingAverages(allCandles);  // 서버 maN 보정 + 실시간 append 대비(캔버스 경로와 동일 계산 재사용)
      const intraday = period === "minute";
      if (!priceLwc || priceLwc.intraday !== intraday) { destroyPriceLwc(); createPriceLwc(intraday); }
      else { priceLwc.chart.applyOptions({timeScale: {timeVisible: intraday, secondsVisible: false}}); }
      const lwc = priceLwc;
      // 시간 매핑 + 오름차순 정렬 + 중복 제거(LWC는 유일·오름차순 time 요구)
      const mapped = [];
      allCandles.forEach(c => { const t = lwcTimeForCandle(c, intraday); if (t != null) mapped.push({t, c}); });
      mapped.sort((a, b) => lwcTimeCompare(a.t, b.t));
      const rows = [];
      const byKey = {};
      const candleData = [], volData = [];
      mapped.forEach(({t, c}) => {
        const key = lwcTimeKey(t);
        if (key in byKey) return;
        const o = Number(c.open), h = Number(c.high), l = Number(c.low), cl = Number(c.close);
        if (![o, h, l, cl].every(Number.isFinite)) return;
        byKey[key] = c;
        rows.push({t, c});
        candleData.push({time: t, open: o, high: h, low: l, close: cl});
        const up = cl >= o;
        volData.push({time: t, value: Number(c.volume) || 0, color: up ? "rgba(239,68,68,.5)" : "rgba(59,130,246,.5)"});
      });
      lwc.candleByKey = byKey;
      lwc.candle.setData(candleData);
      if (chartSettings.volume) { lwc.volume.setData(volData); lwc.volume.applyOptions({visible: true}); }
      else { lwc.volume.setData([]); lwc.volume.applyOptions({visible: false}); }
      lwc.chart.priceScale("right").applyOptions({mode: chartSettings.logScale ? window.LightweightCharts.PriceScaleMode.Logarithmic : window.LightweightCharts.PriceScaleMode.Normal});
      syncPriceLwcMa(rows);
      syncPriceLwcBollinger(rows);
      const viewKey = `${chartPayload.symbol || ""}|${period}|${chartSettings.visibleCount}`;
      if (priceLwcPendingFit || viewKey !== lwc.viewKey) {
        applyPriceLwcVisibleRange(candleData.length);
        lwc.viewKey = viewKey;
        priceLwcPendingFit = false;
      }
      updatePriceLwcSub(item, period, allCandles);
      if (legend) legend.style.display = "flex";
      updatePriceLwcLegend(null);
    }
    function drawChart(period) {
      if (lwcAvailable()) {
        try { renderPriceLwc(period); return; }
        catch (err) { console.error("LWC 렌더 실패 → 캔버스 폴백", err); lwcDisabled = true; destroyPriceLwc(); }
      }
      restoreCanvasChartVisibility();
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
      empty.textContent = "";
      const {ctx, W, H, scaleX, scaleY} = setupCanvasPixels(canvas);
      const hairline = crispSize(1, Math.max(scaleX, scaleY));
      ctx.clearRect(0, 0, W, H);
      const pad = {left: 58, right: 76, top: 44, bottom: 30};
      const volumeBounds = chartVolumeHeightBounds(H, pad);
      const volH = chartSettings.volume ? chartVolumeHeight(H, pad) : 0;
      // 가격 패널 아래로 거래량 + 활성 오실레이터(RSI/MACD/스토캐스틱) 패널을 세로로 쌓는다.
      const oscKeys = [];
      if (chartSettings.rsi) oscKeys.push("rsi");
      if (chartSettings.macd) oscKeys.push("macd");
      if (chartSettings.stoch) oscKeys.push("stoch");
      const OSC_H = Math.max(60, Math.min(110, Math.round(H * 0.16)));
      const OSC_GAP = 14;
      const volBlock = chartSettings.volume ? (18 + volH) : 0;
      const oscBlock = oscKeys.length * (OSC_GAP + OSC_H);
      const priceBottom = Math.max(pad.top + 80, H - pad.bottom - volBlock - oscBlock);
      const priceTop = pad.top;
      const priceH = Math.max(120, priceBottom - priceTop);
      const plotW = Math.max(10, W - pad.left - pad.right);
      const view = ensureChartView(period, allCandles, plotW);
      const viewCandles = allCandles.slice(view.start, view.end);
      const display = aggregateDisplayCandles(viewCandles, plotW, scaleX);
      const candles = display.candles;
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
      const bodyW = kiwoomCandleBodyWidth(step, 14, scaleX);
      const mapX = idx => pad.left + idx * step + step / 2;
      const axisRange = Math.max(axisMax - axisMin, 0.000001);
      const mapY = price => {
        const value = Number(price);
        if (!Number.isFinite(value) || (useLogScale && value <= 0)) return priceBottom;
        const mapped = useLogScale ? Math.log(value) : value;
        return priceTop + (axisMax - mapped) / axisRange * priceH;
      };
      const chartBottom = H - pad.bottom;
      let paneCursor = priceBottom;
      let volTop = priceBottom;
      let volBottom = priceBottom;
      if (chartSettings.volume) { volTop = priceBottom + 18; volBottom = volTop + volH; paneCursor = volBottom; }
      const oscPanes = [];
      oscKeys.forEach(key => {
        const top = paneCursor + OSC_GAP;
        const bottom = top + OSC_H;
        oscPanes.push({key, top, bottom});
        paneCursor = bottom;
      });
      const volumeSeparatorY = chartSettings.volume ? priceBottom + 9 : null;

      ctx.fillStyle = "#000";
      ctx.fillRect(0, 0, W, H);
      ctx.strokeStyle = "rgba(148,163,184,.16)";
      ctx.lineWidth = hairline;
      ctx.font = "11px ui-sans-serif, system-ui";
      ctx.fillStyle = "#cbd5e1";
      for (let i = 0; i <= 5; i++) {
        const y = crispPixel(priceTop + priceH * i / 5, scaleY);
        const axisValue = axisMax - axisRange * i / 5;
        const price = useLogScale ? Math.exp(axisValue) : axisValue;
        ctx.beginPath(); ctx.moveTo(pad.left, y); ctx.lineTo(W - pad.right, y); ctx.stroke();
        ctx.fillText(formatNumber(price), W - pad.right + 8, y + 4);
      }
      for (let i = 0; i <= 4; i++) {
        const idx = Math.floor((candles.length - 1) * i / 4);
        const x = crispPixel(mapX(idx), scaleX);
        ctx.beginPath(); ctx.moveTo(x, priceTop); ctx.lineTo(x, chartBottom); ctx.stroke();
        ctx.fillText(String(candles[idx].label || ""), Math.max(6, x - 28), H - 10);
      }
      drawChartDaySeparators(ctx, candles, {period, mapX, step, priceTop, volBottom: chartBottom, scaleX, scaleY});
      candles.forEach((c, idx) => {
        const x = mapX(idx);
        const cx = crispPixel(x, scaleX);
        const o = Number(c.open), h = Number(c.high), l = Number(c.low), close = Number(c.close);
        const up = close >= o;
        const color = up ? "#ef4444" : "#3b82f6";
        ctx.strokeStyle = color;
        ctx.fillStyle = color;
        ctx.lineWidth = hairline;
        ctx.beginPath();
        ctx.moveTo(cx, crispPixel(mapY(h), scaleY));
        ctx.lineTo(cx, crispPixel(mapY(l), scaleY));
        ctx.stroke();
        const rawY1 = mapY(Math.max(o, close));
        const rawY2 = mapY(Math.min(o, close));
        const {bodyX, bodyWidth} = drawKiwoomCandleBody(ctx, x, rawY1, rawY2, bodyW, step, color, scaleX, scaleY);
        if (chartSettings.volume) {
          const v = Number(c.volume) || 0;
          const vh = (v / maxVol) * (volBottom - volTop);
          ctx.fillStyle = up ? "rgba(239,68,68,.58)" : "rgba(59,130,246,.62)";
          ctx.fillRect(bodyX, crispRect(volBottom - vh, scaleY), bodyWidth, crispSize(vh, scaleY));
        }
      });
      maWindows.forEach(windowSize => {
        if (chartSettings[`ma${windowSize}`]) drawLine(ctx, candles.map(c => c[`ma${windowSize}`]), maColor(windowSize), mapX, mapY, {scaleX, scaleY});
      });
      const indColors = chartSettings.indColors || {};
      if (chartSettings.bollinger) {
        const bbColor = indColors.bollinger || "#38bdf8";
        drawLine(ctx, candles.map(c => c.bbUpper), bbColor, mapX, mapY, {scaleX, scaleY});
        drawLine(ctx, candles.map(c => c.bbLower), bbColor, mapX, mapY, {scaleX, scaleY});
        drawLine(ctx, candles.map(c => c.bbMid), "rgba(148,163,184,.7)", mapX, mapY, {scaleX, scaleY});
      }
      if (chartSettings.volume) {
        ctx.strokeStyle = "rgba(148,163,184,.18)";
        ctx.lineWidth = hairline;
        const y = crispPixel(priceBottom + 9, scaleY);
        ctx.beginPath(); ctx.moveTo(pad.left, y); ctx.lineTo(W - pad.right, y); ctx.stroke();
      }
      oscPanes.forEach(pane => drawOscillatorPane(ctx, pane, {candles, mapX, step, bodyW, pad, W, hairline, scaleX, scaleY, indColors}));

      const summary = item.summary || {};
      const liveText = lastChartTick && lastChartTick.current_price ? ` · 실시간 ${formatNumber(lastChartTick.current_price)}원 ${formatTickClock(lastChartTick.collected_at)}` : "";
      $("chartSub").textContent = `${chartPayload.symbol || ""} · ${item.label || period} · ${view.start + 1}-${view.end}/${allCandles.length} · ${item.api_id || ""} · ${item.collected_at || chartPayload.collected_at || ""}${liveText}`;
      const legendParts = [
        `<span class="legend-pill">O ${formatNumber(summary.open)} H ${formatNumber(summary.high)} L ${formatNumber(summary.low)} C ${formatNumber(summary.close)}</span>`,
      ];
      maWindows.forEach(windowSize => {
        if (chartSettings[`ma${windowSize}`]) {
          legendParts.push(`<span class="legend-pill" style="color:${maColor(windowSize)}">MA${windowSize} ${formatNumber(summary[`ma${windowSize}`])}</span>`);
        }
      });
      $("chartLegend").innerHTML = `
        ${legendParts.join("")}`;
      chartDrawState = {candles, allCandles, view, mapX, mapY, minP, maxP, axisMin, axisMax, useLogScale, pad, W, H, priceTop, priceBottom, volTop, volBottom, volH, volumeBounds, volumeSeparatorY, oscPanes, chartBottom, step, panStep: step / Math.max(1, display.groupSize), displayGroupSize: display.groupSize, plotW, period, scaleX, scaleY};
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
      const {candles, pad, W, H, step, mapX, mapY, volTop, volBottom, chartBottom} = chartDrawState;
      if (x < pad.left || x > W - pad.right || y < pad.top || y > H - pad.bottom) {
        $("chartTooltip").classList.add("hidden");
        drawChart(activeChartPeriod);
        return;
      }
      const idx = Math.max(0, Math.min(candles.length - 1, Math.floor((x - pad.left) / step)));
      const c = candles[idx];
      drawChart(activeChartPeriod);
      const nextState = chartDrawState || {};
      const ctx = canvas.getContext("2d");
      const scaleX = nextState.scaleX || 1;
      const scaleY = nextState.scaleY || 1;
      ctx.setTransform(scaleX, 0, 0, scaleY, 0, 0);
      ctx.lineWidth = crispSize(1, Math.max(scaleX, scaleY));
      const cx = crispPixel(mapX(idx), scaleX);
      const cy = crispPixel(y, scaleY);
      ctx.strokeStyle = "rgba(226,232,240,.35)";
      ctx.setLineDash([4,4]);
      ctx.beginPath(); ctx.moveTo(cx, pad.top); ctx.lineTo(cx, chartBottom || volBottom); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(pad.left, cy); ctx.lineTo(W - pad.right, cy); ctx.stroke();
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
      const maxVisible = chartMaxVisibleForWidth(plotW, total);
      const factor = event.deltaY < 0 ? 0.92 : 1.08;
      const newVisible = Math.max(minVisible, Math.min(total, maxVisible, Math.round(visible * factor)));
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
      const {view, step, panStep, period} = chartDrawState;
      chartDrag = {startX: event.clientX, view: {...view}, step: Math.max(1, panStep || step), period};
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
      $("symbol").textContent = "";
      $("rating").textContent = decision.final_rating || (pending ? "분석 중" : "-");
      $("risk").textContent = decision.risk_level ? riskLevelLabel(decision.risk_level) : (pending ? "분석 중" : "-");
      const brief = decision.summary || data.summary || (pending ? "분석 중" : "");
      const briefRows = Array.isArray(data.brief_summary) ? data.brief_summary : [];
      $("summary").innerHTML = briefSummaryHtml(briefRows, brief);
      $("briefSummary").classList.toggle("hidden", !brief && !briefRows.length);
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
      const ruleRows = data.short_term_rule_summary || [];
      $("rules").innerHTML = ruleRows.length ? ruleRows.map(row => {
        // best_for = 이 기법이 먹히는 장세/종목. confidence(0~1) = 진짜 신뢰도(score는 부합 점수).
        const bestFor = cleanDisplayText(row.best_for || "");
        const conf = Number(row.confidence);
        const confHtml = Number.isFinite(conf) && conf > 0 ? `<span class="rule-sub">신뢰 ${Math.round(conf * 100)}%</span>` : "";
        // risks가 비면 must_check_next(다음 확인)로 폴백해 죽은 열을 살린다.
        const riskItems = (row.bad_or_missing_reasons || []).length
          ? row.bad_or_missing_reasons
          : (row.must_check_next || []).map(item => `다음 확인: ${item}`);
        // 분류(group)는 대부분 기법명의 축약 중복이라 열 대신 기법명 옆 작은 태그로만 표시.
        const groupTag = row.group && row.group !== "기타" ? `<span class="rule-tag">${escapeHtml(row.group)}</span>` : "";
        return `
        <tr>
          <td><strong>${escapeHtml(row.name)}</strong>${groupTag}${bestFor ? `<span class="rule-sub">${escapeHtml(bestFor)}</span>` : ""}</td>
          <td>${badge(row.verdict)}${confHtml}</td>
          <td>${escapeHtml(row.score)}</td>
          <td>${textList(row.good_reasons, "확인 부족")}</td>
          <td>${textList(riskItems, "없음")}</td>
          <td>${escapeHtml(cleanDisplayText(row.entry || "-"))}</td>
          <td>${escapeHtml(cleanDisplayText(row.exit || "-"))}</td>
        </tr>`;
      }).join("") : `<tr><td colspan="7">${escapeHtml(pending ? "분석 중" : "결과 없음")}</td></tr>`;
      $("markdown").textContent = data.markdown ? cleanDisplayText(data.markdown) : (pending ? "분석 중" : "");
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
    const analysisSessionKey = "krStockAgent.analysisClientSessionId";
    const analysisClientSessionId = (() => {
      try {
        let value = sessionStorage.getItem(analysisSessionKey);
        if (!value) {
          value = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
          sessionStorage.setItem(analysisSessionKey, value);
        }
        return value;
      } catch (_) {
        return `${Date.now()}-${Math.random().toString(36).slice(2)}`;
      }
    })();
    let activeAnalysisJobId = "";
    let activeAnalysisRunId = 0;
    let activeAnalysisController = null;
    function nextAnalysisRunId() {
      activeAnalysisRunId += 1;
      return activeAnalysisRunId;
    }
    function isActiveAnalysis(runId, jobId = "") {
      return runId === activeAnalysisRunId && (!jobId || !activeAnalysisJobId || jobId === activeAnalysisJobId);
    }
    async function cancelActiveAnalysis() {
      const jobId = activeAnalysisJobId;
      activeAnalysisJobId = "";
      if (activeAnalysisController) {
        activeAnalysisController.abort();
        activeAnalysisController = null;
      }
      if (!jobId) return;
      try {
        await fetch("/api/analyze/cancel", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({job_id: jobId})
        });
      } catch (_) {}
    }
    async function pollJob(jobId, runId) {
      let lastPartial = "";
      while (true) {
        await sleep(1000);
        if (!isActiveAnalysis(runId, jobId)) return;
        const res = await fetch(`/api/analyze/job?job_id=${encodeURIComponent(jobId)}`);
        const job = await res.json();
        if (!isActiveAnalysis(runId, jobId)) return;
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
            if (!isActiveAnalysis(runId, jobId)) return;
            render(job.partial);
            lastPartial = partialKey;
          }
        }
        if (job.status === "done") {
          if (!isActiveAnalysis(runId, jobId)) return;
          setStatus("", "hidden");
          render(job.result || job.partial);
          activeAnalysisJobId = "";
          return;
        }
        if (job.status === "canceled") return;
        if (job.status === "error") {
          throw new Error(job.error || job.message || "분석 실패");
        }
        if (!isActiveAnalysis(runId, jobId)) return;
        setStatus(job.message || "분석 중");
      }
    }
    async function analyze() {
      const query = $("query").value.trim();
      if (!query) {
        setStatus("검색어, 종목명 또는 6자리 코드를 입력하세요.", "error");
        return;
      }
      const runId = nextAnalysisRunId();
      await cancelActiveAnalysis();
      const controller = new AbortController();
      activeAnalysisController = controller;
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
            chart_visible_count: chartVisibleCountForFetch(),
            chart_venue: chartVenueValue(),
            llm_model: llmModel,
            llm_reasoning_effort: llmEffort,
            use_llm_router: true,
            analysis_engine: "llm",
            client_session_id: analysisClientSessionId,
            client_run_id: runId,
            async: true
          }),
          signal: controller.signal
        });
        const data = await res.json();
        if (!isActiveAnalysis(runId)) return;
        if (!res.ok || data.error) throw new Error(data.error || "분석 실패");
        if (data.job_id) {
          activeAnalysisJobId = data.job_id;
          if (data.partial && isActiveAnalysis(runId, data.job_id)) render(data.partial);
          await pollJob(data.job_id, runId);
          return;
        }
        if (data.partial) render(data.partial);
        setStatus("", "hidden");
        render(data);
      } catch (err) {
        if (err && err.name === "AbortError") return;
        if (isActiveAnalysis(runId)) setStatus(err.message || String(err), "error");
      } finally {
        if (isActiveAnalysis(runId)) activeAnalysisController = null;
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
        scheduleSaveUiState();
      });
    });
    maWindows.forEach(windowSize => {
      maColorInputIds(windowSize).forEach(id => {
        const input = $(id);
        if (!input) return;
        input.addEventListener("input", event => applyMaColor(windowSize, event.target.value));
        input.addEventListener("change", event => applyMaColor(windowSize, event.target.value));
        input.addEventListener("click", event => event.stopPropagation());
      });
    });
    syncAllMaColorInputs();
    syncMarketIndexControls();
    updateMaMenuText();
    updateChartVisibleMenuText();
    updateMarketIndexMaMenuText();
    updateMarketIndexVisibleMenuText();
    $("chartMaMenuButton").addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      setMaMenuOpen($("chartMaOptions").classList.contains("hidden"));
    });
    $("chartMaOptions").addEventListener("click", event => event.stopPropagation());
    ["chartIndBollinger", "chartIndRsi", "chartIndMacd", "chartIndStoch", "chartIndColorBollinger", "chartIndColorRsi", "chartIndColorMacd", "chartIndColorStoch"].forEach(id => {
      const el = $(id);
      if (!el) return;
      const evt = el.type === "color" ? "input" : "change";
      el.addEventListener(evt, () => {
        readChartSettings();
        $("chartTooltip").classList.add("hidden");
        if (chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
        scheduleSaveUiState();
      });
      if (el.type === "color") el.addEventListener("click", event => event.stopPropagation());
    });
    $("chartIndMenuButton").addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      setIndMenuOpen($("chartIndOptions").classList.contains("hidden"));
    });
    $("chartIndOptions").addEventListener("click", event => event.stopPropagation());
    // 발굴·진단 차트 툴바(이평선/지표/체크) — 다른 차트와 동일하게 동작.
    [...maWindows.map(w => `discChartMA${w}`), "discChartVolume", "discChartCrosshair", "discChartLogScale", "discChartIndBollinger", "discChartIndRsi", "discChartIndMacd", "discChartIndStoch", ...["Bollinger", "Rsi", "Macd", "Stoch"].map(k => `discChartIndColor${k}`)].forEach(id => {
      const el = $(id);
      if (!el) return;
      el.addEventListener(el.type === "color" ? "input" : "change", () => { readDiscoveryChartSettings(); redrawDiscoveryChart(); });
      if (el.type === "color") el.addEventListener("click", event => event.stopPropagation());
    });
    maWindows.forEach(w => {
      const col = $(`discChartMAColor${w}`);
      if (col) { col.addEventListener("input", e => { applyMaColor(w, e.target.value); redrawDiscoveryChart(); }); col.addEventListener("click", e => e.stopPropagation()); }
    });
    if ($("discChartMaMenuButton")) {
      $("discChartMaMenuButton").addEventListener("click", e => { e.preventDefault(); e.stopPropagation(); setDiscChartMaMenuOpen($("discChartMaOptions").classList.contains("hidden")); });
      $("discChartMaOptions").addEventListener("click", e => e.stopPropagation());
    }
    if ($("discChartIndMenuButton")) {
      $("discChartIndMenuButton").addEventListener("click", e => { e.preventDefault(); e.stopPropagation(); setDiscChartIndMenuOpen($("discChartIndOptions").classList.contains("hidden")); });
      $("discChartIndOptions").addEventListener("click", e => e.stopPropagation());
    }
    // 차트분석 미리보기 차트 툴바(공용 헬퍼).
    const caChartToolbar = wirePreviewChartToolbar("caChart", chartAnalysisChartSettings, redrawChartAnalysisChart);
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
    [...maWindows.map(windowSize => `marketIndexMA${windowSize}`), "marketIndexVolume", "marketIndexCrosshair", "marketIndexLogScale"].forEach(id => {
      $(id).addEventListener("change", () => {
        readMarketIndexSettings();
        hideMarketIndexTooltips();
        const item = marketIndexItemById(activeMarketIndexId);
        if (item) drawMarketIndexChart(item);
        scheduleSaveUiState();
      });
    });
    $("marketIndexMaMenuButton").addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      setMarketIndexMaMenuOpen($("marketIndexMaOptions").classList.contains("hidden"));
    });
    $("marketIndexMaOptions").addEventListener("click", event => event.stopPropagation());
    ["marketIndexIndBollinger", "marketIndexIndRsi", "marketIndexIndMacd", "marketIndexIndStoch", "marketIndexIndColorBollinger", "marketIndexIndColorRsi", "marketIndexIndColorMacd", "marketIndexIndColorStoch"].forEach(id => {
      const el = $(id);
      if (!el) return;
      el.addEventListener(el.type === "color" ? "input" : "change", () => {
        readMarketIndexSettings();
        hideMarketIndexTooltips();
        const item = marketIndexItemById(activeMarketIndexId);
        if (item) { if (Array.isArray(item.candles)) { try { item.candles._indDone = false; } catch (_) {} } drawMarketIndexChart(item); }
        scheduleSaveUiState();
      });
      if (el.type === "color") el.addEventListener("click", event => event.stopPropagation());
    });
    $("marketIndexIndMenuButton").addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      setMarketIndexIndMenuOpen($("marketIndexIndOptions").classList.contains("hidden"));
    });
    $("marketIndexIndOptions").addEventListener("click", event => event.stopPropagation());
    $("marketIndexVisibleMenuButton").addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      setMarketIndexVisibleMenuOpen($("marketIndexVisibleOptions").classList.contains("hidden"));
    });
    $("marketIndexVisibleOptions").addEventListener("click", event => {
      const button = event.target.closest("[data-market-visible-count]");
      if (!button) return;
      event.preventDefault();
      event.stopPropagation();
      selectMarketIndexVisible(button.dataset.marketVisibleCount);
    });
    window.addEventListener("click", event => {
      if (!$("chartMaMenu").contains(event.target)) setMaMenuOpen(false);
      if (!$("chartIndMenu").contains(event.target)) setIndMenuOpen(false);
      if ($("discChartMaMenu") && !$("discChartMaMenu").contains(event.target)) setDiscChartMaMenuOpen(false);
      if ($("discChartIndMenu") && !$("discChartIndMenu").contains(event.target)) setDiscChartIndMenuOpen(false);
      if ($("caChartMaMenu") && !$("caChartMaMenu").contains(event.target) && $("caChartIndMenu") && !$("caChartIndMenu").contains(event.target)) caChartToolbar.closeMenus();
      if (!$("chartVisibleMenu").contains(event.target)) setChartVisibleMenuOpen(false);
      if (!$("marketIndexMaMenu").contains(event.target)) setMarketIndexMaMenuOpen(false);
      if (!$("marketIndexIndMenu").contains(event.target)) setMarketIndexIndMenuOpen(false);
      if (!$("marketIndexVisibleMenu").contains(event.target)) setMarketIndexVisibleMenuOpen(false);
    });
    window.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        setMaMenuOpen(false);
        setChartVisibleMenuOpen(false);
        setMarketIndexMaMenuOpen(false);
        setMarketIndexVisibleMenuOpen(false);
      }
    });
    $("chartPeriodSelect").addEventListener("change", event => selectChartPeriod(event.target.value));
    $("chartScopeSelect").addEventListener("change", event => selectChartScope(event.target.value));
    $("chartVisible").addEventListener("change", () => {
      readChartSettings();
      resetChartView(activeChartPeriod);
    });
    $("chartReset").addEventListener("click", () => resetChartView(activeChartPeriod));
    $("marketIndexVisible").addEventListener("change", () => {
      readMarketIndexSettings();
      resetMarketIndexViews(activeMarketIndexId);
      scheduleSaveUiState();
    });
    window.addEventListener("resize", () => {
      const current = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--dashboard-side-width"));
      if (Number.isFinite(current)) applyDashboardSideWidth(current, true);
      fitAllBoxBounds(document);
      scheduleSupplyHistoryFit();
      if (chartPayload && activeChartPeriod) drawChart(activeChartPeriod);
      if (hukeState.themeChart?.row?.chart?.candles?.length) renderThemeStockInlineChart();
      if (marketIndexPayload && marketIndexPayload.items) renderMarketIndexCharts(marketIndexPayload);
    });
    // 증시 차트는 캔버스라 컨테이너 크기가 바뀌면 비트맵이 늘어나 찌그러진다.
    // ResizeObserver로 실제 크기 변화 후(레이아웃 확정) 다시 그려 왜곡/잔상을 없앤다.
    (function observeMarketIndexResize() {
      if (!window.ResizeObserver) return;
      const target = document.querySelector("#marketIndexPanel .market-index-grid") || $("marketIndexPanel");
      if (!target) return;
      let raf = 0;
      const observer = new ResizeObserver(() => {
        if (raf) return;
        raf = requestAnimationFrame(() => {
          raf = 0;
          if (marketIndexPayload && marketIndexPayload.items) renderMarketIndexCharts(marketIndexPayload);
        });
      });
      observer.observe(target);
    })();
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        fetchMarketIndexTick();
        refreshMarketIndexChartsNow();
      }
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
    $("marketIndexPeriodSelect").addEventListener("change", event => {
      const period = event.target.value;
      const options = marketIndexPeriodOptions[period] || marketIndexPeriodOptions.daily;
      renderMarketIndexScopeSelect(period, options[0].interval);
      readMarketIndexSettings();
      resetMarketIndexViews(activeMarketIndexId);
      loadMarketIndexCharts();
      scheduleSaveUiState();
    });
    $("marketIndexScopeSelect").addEventListener("change", () => {
      readMarketIndexSettings();
      resetMarketIndexViews(activeMarketIndexId);
      loadMarketIndexCharts();
      scheduleSaveUiState();
    });
    $("marketIndexIntervalSelect").addEventListener("change", () => {
      const value = $("marketIndexIntervalSelect").value;
      if (marketIndexIntervalOptions[value]) {
        marketIndexSettingsFor(activeMarketIndexId).interval = value;
        syncMarketIndexControls();
      }
      resetMarketIndexViews(activeMarketIndexId);
      loadMarketIndexCharts();
      scheduleSaveUiState();
    });
    marketIndexIds.forEach(id => {
      const card = document.querySelector(`.market-index-card[data-index-id="${id}"]`);
      if (card) {
        card.addEventListener("click", () => setActiveMarketIndexId(id));
        card.addEventListener("keydown", event => {
          if (event.key !== "Enter" && event.key !== " ") return;
          event.preventDefault();
          setActiveMarketIndexId(id);
        });
      }
      const canvas = $(`${id}IndexChart`);
      canvas.addEventListener("mousemove", event => {
        if (!updateMarketIndexPan(event, id)) updateMarketIndexCrosshair(event, id);
      });
      canvas.addEventListener("mouseleave", () => leaveMarketIndexChart(id));
      canvas.addEventListener("wheel", event => zoomMarketIndexWheel(event, id), {passive: false});
      canvas.addEventListener("mousedown", event => {
        setActiveMarketIndexId(id);
        beginMarketIndexPan(event, id);
      });
    });
    window.addEventListener("mouseup", endMarketIndexPan);
    initCustomMarketCharts();
    applyTerminalTabOrder();
    $("hukeNav").addEventListener("pointerdown", event => {
      if (event.button !== 0) return;
      const button = event.target.closest(".huke-tab[data-terminal-draggable]");
      if (!button) return;
      terminalTabDrag = {
        source: button,
        pointerId: event.pointerId,
        startX: event.clientX,
        startY: event.clientY,
        active: false
      };
      try { button.setPointerCapture(event.pointerId); } catch (_) {}
    });
    window.addEventListener("pointermove", updateTerminalTabDrag);
    window.addEventListener("pointerup", event => finishTerminalTabDrag(event));
    window.addEventListener("pointercancel", event => finishTerminalTabDrag(event, true));
    document.querySelectorAll("[data-terminal-tab]").forEach(button => {
      button.addEventListener("click", event => {
        if (Date.now() < terminalTabDragSuppressClickUntil) {
          event.preventDefault();
          return;
        }
        hukeSetTab(button.dataset.terminalTab);
      });
    });
    $("brandHomeShortcut").addEventListener("click", () => hukeSetTab("home"));
    document.querySelectorAll("[data-preferred-filter]").forEach(button => {
      button.addEventListener("click", () => {
        const key = button.dataset.preferredFilter;
        if (!key) return;
        hukeState.preferred[key] = button.dataset.preferredValue || "all";
        hukeState.preferred.selectedCode = "";
        renderPreferredShares();
      });
    });
    $("preferredSearch").addEventListener("input", event => {
      hukeState.preferred.search = event.target.value || "";
      hukeState.preferred.selectedCode = "";
      renderPreferredShares();
    });
    $("preferredShowMissing").addEventListener("change", event => {
      hukeState.preferred.showMissing = !!event.target.checked;
      hukeState.preferred.selectedCode = "";
      renderPreferredShares();
    });
    $("preferredRefresh").addEventListener("click", () => loadHukeTerminal());
    $("preferredRows").addEventListener("click", event => {
      const row = event.target.closest("[data-preferred-code]");
      if (!row) return;
      hukeState.preferred.selectedCode = row.dataset.preferredCode || "";
      $("query").value = hukeState.preferred.selectedCode;
      setTerminalSearchValue(hukeState.preferred.selectedCode);
      renderPreferredShares();
    });
    $("preferredDetail").addEventListener("click", event => {
      const button = event.target.closest("[data-preferred-analyze]");
      if (!button) return;
      const code = button.dataset.preferredAnalyze || "";
      if (!code) return;
      $("query").value = code;
      setTerminalSearchValue(code);
      hukeSetTab("home");
      analyze();
    });
    document.querySelectorAll("[data-flow-side]").forEach(button => {
      button.addEventListener("click", () => {
        hukeState.flow.side = button.dataset.flowSide || "buy";
        hukeState.flowSide = hukeState.flow.side;
        renderFlowRows();
      });
    });
    // 테마 드롭다운: 옵션이 동적 생성이라 메뉴에 이벤트 위임.
    (function () {
      const menu = document.querySelector('[data-flow-dropdown="theme"] .flow-dropdown-menu');
      if (!menu) return;
      menu.addEventListener("click", event => {
        const btn = event.target.closest("[data-flow-theme]");
        if (!btn) return;
        hukeState.flow.theme = btn.dataset.flowTheme || "";  // "" = 전체
        // 테마 선택 = 그 테마 전 종목 순위 나열이 목적 → 매수/매도를 "전체"로 풀어준다(수동 재선택 가능).
        if (hukeState.flow.theme) hukeState.flow.side = "all";
        renderFlowRows();
      });
    })();
    document.querySelectorAll("[data-flow-investor]").forEach(button => {
      button.addEventListener("click", () => {
        hukeState.flow.investor = button.dataset.flowInvestor || "foreign";
        renderFlowRows();
      });
    });
    document.querySelectorAll("[data-flow-basis]").forEach(button => {
      button.addEventListener("click", () => {
        hukeState.flow.basis = button.dataset.flowBasis || "quantity";
        renderFlowRows();
        refreshFlowDetailIfOpen();  // 표시기준 바뀌면 열려있는 상세 패널도 금액/수량으로 갱신
      });
    });
    document.querySelectorAll("[data-flow-period]").forEach(button => {
      button.addEventListener("click", () => {
        hukeState.flow.period = button.dataset.flowPeriod || "20d";
        hukeState.flowPeriodTouched = true;
        renderFlowRows();
      });
    });
    document.querySelectorAll("[data-flow-sort]").forEach(button => {
      button.addEventListener("click", () => {
        hukeState.flow.sort = button.dataset.flowSort || "streak";
        renderFlowRows();
      });
    });
    document.querySelectorAll("[data-flow-products-toggle]").forEach(button => {
      button.addEventListener("click", () => {
        hukeState.flow.includeProducts = !hukeState.flow.includeProducts;
        updateFlowControls();
        loadHukeTerminal();  // etf 파라미터 반영해 재조회(캐시된 종목은 applyFlowPeriodOverlay가 재적용)
      });
    });
    function setupFlowDropdowns() {
      const dropdowns = Array.from(document.querySelectorAll(".flow-dropdown"));
      if (!dropdowns.length) return;
      const closeAll = except => dropdowns.forEach(dropdown => {
        if (dropdown === except) return;
        dropdown.classList.remove("is-open");
        dropdown.querySelector(".flow-dropdown-trigger")?.setAttribute("aria-expanded", "false");
      });
      dropdowns.forEach(dropdown => {
        const trigger = dropdown.querySelector(".flow-dropdown-trigger");
        const menu = dropdown.querySelector(".flow-dropdown-menu");
        trigger?.addEventListener("click", event => {
          event.stopPropagation();
          const willOpen = !dropdown.classList.contains("is-open");
          closeAll(dropdown);
          dropdown.classList.toggle("is-open", willOpen);
          trigger.setAttribute("aria-expanded", String(willOpen));
        });
        // 옵션 선택 시 기존 핸들러(값 적용)는 그대로 동작하고, 메뉴만 닫는다.
        menu?.addEventListener("click", event => {
          if (event.target.closest(".huke-filter")) {
            dropdown.classList.remove("is-open");
            trigger?.setAttribute("aria-expanded", "false");
          }
        });
      });
      document.addEventListener("click", event => {
        if (!event.target.closest(".flow-dropdown")) closeAll(null);
      });
      document.addEventListener("keydown", event => {
        if (event.key === "Escape") closeAll(null);
      });
      updateFlowDropdownLabels();
    }
    setupFlowDropdowns();
    $("flowSearch").addEventListener("input", event => {
      hukeState.flow.search = event.target.value || "";
      renderFlowRows();
    });
    $("flowRankRows").addEventListener("click", event => {
      const row = event.target.closest("[data-stock-code]");
      if (!row) return;
      const code = row.dataset.stockCode || "";
      const name = row.dataset.stockName || "";
      if (code) {
        $("query").value = code;
        setTerminalSearchValue(code);
        loadFlowDetail(code, name);  // 오른쪽 패널에 최근 2주 일별 수급 표시
        hukeState.flow.chartCode = hukeState.flow.chartCode === code ? "" : code;  // 같은 행 재클릭 = 차트 접기
        insertFlowChartRow();  // 클릭한 행 바로 아래 일봉 차트
      } else if (name) {
        setTerminalSearchValue(name);
      }
    });
    document.querySelectorAll("[data-industry-market]").forEach(button => {
      button.addEventListener("click", () => {
        hukeState.industryFlow.market = button.dataset.industryMarket || "kospi";
        loadIndustryFlow({forceFresh: true});
      });
    });
    document.querySelectorAll("[data-industry-unit]").forEach(button => {
      button.addEventListener("click", () => {
        hukeState.industryFlow.unit = button.dataset.industryUnit || "amount";
        loadIndustryFlow({forceFresh: true});
      });
    });
    document.querySelectorAll("[data-industry-exchange]").forEach(button => {
      button.addEventListener("click", () => {
        hukeState.industryFlow.exchange = button.dataset.industryExchange || "unified";
        loadIndustryFlow({forceFresh: true});
      });
    });
    document.querySelectorAll("[data-industry-period]").forEach(button => {
      button.addEventListener("click", () => {
        hukeState.industryFlow.period = button.dataset.industryPeriod || "1d";
        if (hukeState.industryFlow.period === "custom") {
          hukeState.industryFlow.start = industryFlowDateFromInput($("industryFlowStart").value);
          hukeState.industryFlow.end = industryFlowDateFromInput($("industryFlowEnd").value);
        }
        loadIndustryFlow({forceFresh: true});
      });
    });
    $("industryFlowSearch").addEventListener("input", event => {
      hukeState.industryFlow.search = event.target.value || "";
      renderIndustryFlow();
    });
    $("industryFlowStart").addEventListener("change", event => {
      hukeState.industryFlow.start = industryFlowDateFromInput(event.target.value);
      hukeState.industryFlow.period = "custom";
      updateIndustryFlowControls();
    });
    $("industryFlowEnd").addEventListener("change", event => {
      hukeState.industryFlow.end = industryFlowDateFromInput(event.target.value);
      hukeState.industryFlow.period = "custom";
      updateIndustryFlowControls();
    });
    $("industryFlowRefresh").addEventListener("click", () => loadIndustryFlow({forceFresh: true}));
    document.querySelectorAll("[data-theme-sort]").forEach(button => {
      button.addEventListener("click", () => {
        setThemeSort(button.dataset.themeSort || "hot");
      });
    });
    document.querySelectorAll("[data-theme-view]").forEach(button => {
      button.addEventListener("click", () => setThemeDisplay("view", button.dataset.themeView || "map"));
    });
    document.querySelectorAll("[data-theme-group]").forEach(button => {
      button.addEventListener("click", () => setThemeDisplay("group", button.dataset.themeGroup || "sector"));
    });
    document.querySelectorAll("[data-theme-size]").forEach(button => {
      button.addEventListener("click", () => setThemeDisplay("size", button.dataset.themeSize || "amount"));
    });
    document.querySelectorAll("[data-theme-color]").forEach(button => {
      button.addEventListener("click", () => setThemeDisplay("color", button.dataset.themeColor || "pct"));
    });
    const themeControlOrderKey = "krStockAgent.themeControlOrder";
    function readThemeControlOrder() {
      try {
        const parsed = JSON.parse(localStorage.getItem(themeControlOrderKey) || "[]");
        return Array.isArray(parsed) ? parsed.filter(Boolean).map(String) : [];
      } catch (_) {
        return [];
      }
    }
    function writeThemeControlOrder(order) {
      try { localStorage.setItem(themeControlOrderKey, JSON.stringify(order)); } catch (_) {}
    }
    function saveThemeControlOrderFromPanel() {
      const panel = $("themeControlPanel");
      if (!panel) return;
      const order = Array.from(panel.querySelectorAll(".theme-control-group"))
        .map(group => group.dataset.controlKey || "")
        .filter(Boolean);
      if (order.length) writeThemeControlOrder(order);
    }
    function applyThemeControlOrder() {
      const panel = $("themeControlPanel");
      if (!panel) return;
      const order = readThemeControlOrder();
      if (!order.length) return;
      const groups = new Map(Array.from(panel.querySelectorAll(".theme-control-group")).map(group => [group.dataset.controlKey, group]));
      order.forEach(key => {
        const group = groups.get(key);
        if (group) panel.appendChild(group);
      });
    }
    const themeControlButtonOrderKey = "krStockAgent.themeControlButtonOrder";
    function controlButtonValue(button) {
      const group = button.closest(".theme-control-group");
      const key = group ? (group.dataset.controlKey || "") : "";
      if (!key) return "";
      const attr = "theme" + key.charAt(0).toUpperCase() + key.slice(1); // view -> themeView
      return button.dataset[attr] || "";
    }
    function readThemeControlButtonOrder() {
      try {
        const parsed = JSON.parse(localStorage.getItem(themeControlButtonOrderKey) || "{}");
        return parsed && typeof parsed === "object" ? parsed : {};
      } catch (_) { return {}; }
    }
    function saveThemeControlButtonOrder() {
      const panel = $("themeControlPanel");
      if (!panel) return;
      const order = {};
      panel.querySelectorAll(".theme-control-group").forEach(group => {
        const key = group.dataset.controlKey || "";
        if (!key) return;
        order[key] = Array.from(group.querySelectorAll(".theme-control-buttons .huke-filter"))
          .map(button => controlButtonValue(button))
          .filter(Boolean);
      });
      try { localStorage.setItem(themeControlButtonOrderKey, JSON.stringify(order)); } catch (_) {}
    }
    function applyThemeControlButtonOrder() {
      const panel = $("themeControlPanel");
      if (!panel) return;
      const saved = readThemeControlButtonOrder();
      panel.querySelectorAll(".theme-control-group").forEach(group => {
        const key = group.dataset.controlKey || "";
        const order = key ? saved[key] : null;
        const container = group.querySelector(".theme-control-buttons");
        if (!container || !Array.isArray(order) || !order.length) return;
        const byValue = new Map(Array.from(container.querySelectorAll(".huke-filter")).map(button => [controlButtonValue(button), button]));
        order.forEach(value => { const button = byValue.get(value); if (button) container.appendChild(button); });
      });
    }
    function setupThemeControlDrag() {
      const panel = $("themeControlPanel");
      if (!panel) return;
      // 옵션 버튼을 드래그 가능하게 (개별 박스 위치 자유 변경).
      panel.querySelectorAll(".theme-control-buttons .huke-filter").forEach(button => button.setAttribute("draggable", "true"));
      let dragGroup = null;
      let dragButton = null;
      let dragButtonContainer = null;
      const clearDragState = () => {
        if (dragGroup) dragGroup.classList.remove("is-control-dragging");
        if (dragButton) dragButton.classList.remove("is-control-dragging");
        panel.querySelectorAll(".is-control-dragover").forEach(el => el.classList.remove("is-control-dragover"));
        dragGroup = null; dragButton = null; dragButtonContainer = null;
      };
      const saveAll = () => { saveThemeControlOrderFromPanel(); saveThemeControlButtonOrder(); };
      panel.addEventListener("dragstart", event => {
        // 1) 옵션 버튼에서 시작 → 그룹 안에서 버튼 순서 변경
        const button = event.target.closest && event.target.closest(".theme-control-buttons .huke-filter");
        if (button) {
          dragButton = button;
          dragButtonContainer = button.closest(".theme-control-buttons");
          button.classList.add("is-control-dragging");
          if (event.dataTransfer) {
            event.dataTransfer.effectAllowed = "move";
            try { event.dataTransfer.setData("text/plain", controlButtonValue(button)); } catch (_) {}
          }
          return;
        }
        // 2) 라벨/핸들에서 시작 → 그룹 자체 순서 변경 (버튼 영역에서 시작한 그룹 드래그는 무시)
        const group = event.target.closest && event.target.closest(".theme-control-group");
        if (!group || (event.target.closest && event.target.closest(".theme-control-buttons"))) {
          event.preventDefault();
          return;
        }
        dragGroup = group;
        group.classList.add("is-control-dragging");
        if (event.dataTransfer) {
          event.dataTransfer.effectAllowed = "move";
          try { event.dataTransfer.setData("text/plain", group.dataset.controlKey || ""); } catch (_) {}
        }
      });
      panel.addEventListener("dragover", event => {
        if (dragButton && dragButtonContainer) {
          event.preventDefault();
          if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
          const target = event.target.closest && event.target.closest(".theme-control-buttons .huke-filter");
          // 같은 그룹 안에서만 재배치한다.
          if (!target || target === dragButton || target.closest(".theme-control-buttons") !== dragButtonContainer) return;
          const rect = target.getBoundingClientRect();
          const before = event.clientX < rect.left + rect.width / 2;
          dragButtonContainer.insertBefore(dragButton, before ? target : target.nextSibling);
          return;
        }
        if (!dragGroup) return;
        event.preventDefault();
        if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
        const target = event.target.closest && event.target.closest(".theme-control-group");
        if (!target || target === dragGroup) return;
        const rect = target.getBoundingClientRect();
        const before = event.clientX < rect.left + rect.width / 2;
        panel.querySelectorAll(".theme-control-group.is-control-dragover").forEach(group => group.classList.remove("is-control-dragover"));
        target.classList.add("is-control-dragover");
        panel.insertBefore(dragGroup, before ? target : target.nextSibling);
      });
      panel.addEventListener("drop", event => {
        if (!dragGroup && !dragButton) return;
        event.preventDefault();
        saveAll();
      });
      panel.addEventListener("dragend", () => {
        saveAll();
        clearDragState();
      });
    }
    // 테마 컨트롤은 드롭다운으로 전환됨 — 드래그 재배치(applyThemeControlOrder/setupThemeControlDrag) 비활성.
    $("themeRefreshButton").addEventListener("click", async () => {
      await reloadThemeMapWithQuotes({forceFresh: true});
    });
    function selectHukeTheme(themeName) {
      if (!themeName) return;
      hukeState.selectedTheme = themeName;
      renderThemeMap(hukeState.payload?.theme_map || {});
    }
    $("themeSectorGrid").addEventListener("pointerdown", event => {
      if (event.button !== 0) return;
      const card = event.target.closest(".theme-sector[data-theme-name]");
      if (!card) return;
      themePointerDrag = {
        source: card,
        pointerId: event.pointerId,
        startX: event.clientX,
        startY: event.clientY,
        active: false
      };
      try { card.setPointerCapture(event.pointerId); } catch (_) {}
    });
    $("themeSectorGrid").addEventListener("pointermove", event => {
      if (!themePointerDrag || event.pointerId !== themePointerDrag.pointerId) return;
      const dx = event.clientX - themePointerDrag.startX;
      const dy = event.clientY - themePointerDrag.startY;
      if (!themePointerDrag.active) {
        if (Math.hypot(dx, dy) < 8) return;
        themePointerDrag.active = true;
        themeDragSource = themePointerDrag.source;
        themeDragMoved = false;
        themeDragSource.classList.add("is-theme-dragging", "is-theme-pointer-dragging");
      }
      event.preventDefault();
      const target = findThemePointerTarget(event.clientX, event.clientY, themeDragSource);
      if (!target || target.parentElement !== $("themeSectorGrid")) return;
      const next = shouldInsertThemeBefore(event, target) ? target : target.nextSibling;
      if (next === themeDragSource || next === themeDragSource.nextSibling) return;
      $("themeSectorGrid").insertBefore(themeDragSource, next);
      themeDragMoved = true;
    });
    window.addEventListener("pointerup", event => {
      if (!themePointerDrag || event.pointerId !== themePointerDrag.pointerId) return;
      finishThemePointerDrag(event);
    });
    window.addEventListener("pointercancel", event => {
      if (!themePointerDrag || event.pointerId !== themePointerDrag.pointerId) return;
      finishThemePointerDrag(event, true);
    });
    $("themeSectorGrid").addEventListener("dragstart", event => {
      const card = event.target.closest(".theme-sector[data-theme-name]");
      if (!card) return;
      themeDragSource = card;
      themeDragMoved = false;
      card.classList.add("is-theme-dragging");
      if (event.dataTransfer) {
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", card.dataset.themeName || "");
      }
    });
    $("themeSectorGrid").addEventListener("dragover", event => {
      if (!themeDragSource) return;
      const target = event.target.closest(".theme-sector[data-theme-name]");
      if (!target || target === themeDragSource || target.parentElement !== $("themeSectorGrid")) return;
      event.preventDefault();
      themeDragMoved = true;
      if (shouldInsertThemeBefore(event, target)) $("themeSectorGrid").insertBefore(themeDragSource, target);
      else $("themeSectorGrid").insertBefore(themeDragSource, target.nextSibling);
    });
    $("themeSectorGrid").addEventListener("drop", event => {
      if (themeDragSource) event.preventDefault();
    });
    $("themeSectorGrid").addEventListener("dragend", () => {
      if (themeDragSource) themeDragSource.classList.remove("is-theme-dragging");
      if (themeDragMoved) {
        themeDragSuppressClickUntil = Date.now() + 260;
        saveThemeOrderFromGrid();
      }
      themeDragSource = null;
      themeDragMoved = false;
    });
    $("themeSectorGrid").addEventListener("click", event => {
      if (Date.now() < themeDragSuppressClickUntil) return;
      const button = event.target.closest("[data-theme-name]");
      if (!button) return;
      selectHukeTheme(button.dataset.themeName || "");
    });
    $("themeList").addEventListener("click", event => {
      const row = event.target.closest(".theme-list-row[data-theme-name]");
      if (!row) return;
      const name = row.dataset.themeName || "";
      if (!name) return;
      if (!(hukeState.themeListExpanded instanceof Set)) hukeState.themeListExpanded = new Set();
      if (hukeState.themeListExpanded.has(name)) {
        hukeState.themeListExpanded.delete(name);
      } else {
        hukeState.themeListExpanded.add(name);
        refreshThemeQuoteBatch([name], {forceFresh: false}); // 펼칠 때 시세 미확보면 채운다
      }
      selectHukeTheme(name);
    });
    $("themeStockMap").addEventListener("click", event => {
      if (event.target.closest("#themeChartMaMenuButton")) {
        event.preventDefault();
        event.stopPropagation();
        setThemeChartMaMenuOpen($("themeChartMaOptions")?.classList.contains("hidden"));
        return;
      }
      if (event.target.closest("#themeChartIndMenuButton")) {
        event.preventDefault();
        event.stopPropagation();
        setThemeChartIndMenuOpen($("themeChartIndOptions")?.classList.contains("hidden"));
        return;
      }
      if (event.target.closest("#themeChartVisibleMenuButton")) {
        event.preventDefault();
        event.stopPropagation();
        setThemeChartVisibleMenuOpen($("themeChartVisibleOptions")?.classList.contains("hidden"));
        return;
      }
      const visibleButton = event.target.closest("[data-theme-visible-count]");
      if (visibleButton) {
        event.preventDefault();
        event.stopPropagation();
        selectThemeChartVisible(visibleButton.dataset.themeVisibleCount);
        return;
      }
      if (event.target.closest("#themeChartReset")) {
        event.preventDefault();
        event.stopPropagation();
        resetThemeChartSettings();
        return;
      }
      const button = event.target.closest("[data-stock-code]");
      if (!button) return;
      const code = button.dataset.stockCode || "";
      const name = button.dataset.stockName || "";
      if (code) {
        $("query").value = code;
        setTerminalSearchValue(code);
        showThemeStockChart(button);
      } else if (name) {
        setTerminalSearchValue(name);
      }
    });
    $("themeStockMap").addEventListener("change", event => {
      const target = event.target;
      if (!target || !target.id) return;
      if (target.id === "themeChartPeriodSelect") {
        selectThemeChartPeriod(target.value);
        return;
      }
      if (target.id === "themeChartScopeSelect") {
        selectThemeChartScope(target.value);
        return;
      }
      if (target.id === "themeChartVisible") {
        selectThemeChartVisible(target.value);
        return;
      }
      if (target.id === "themeChartVolume" || target.id === "themeChartCrosshair" || target.id === "themeChartLogScale" || /^themeChartMA\d+$/.test(target.id) || /^themeChartInd(Bollinger|Rsi|Macd|Stoch)$/.test(target.id) || /^themeChartIndColor(Bollinger|Rsi|Macd|Stoch)$/.test(target.id)) {
        readThemeChartSettings();
        hideThemeChartTooltip();
        renderThemeStockInlineChart();
        scheduleSaveUiState();
        return;
      }
      const colorMatch = target.id.match(/^themeChartMAColor(\d+)$/);
      if (colorMatch) applyMaColor(Number(colorMatch[1]), target.value);
    });
    $("themeStockMap").addEventListener("input", event => {
      const target = event.target;
      const colorMatch = target?.id?.match(/^themeChartMAColor(\d+)$/);
      if (colorMatch) applyMaColor(Number(colorMatch[1]), target.value);
    });
    $("themeStockMap").addEventListener("pointerdown", event => {
      if (event.target?.id === "themeStockInlineVolumeResize") beginThemeChartVolumeResize(event);
    });
    $("themeStockMap").addEventListener("mousemove", event => {
      if (event.target?.id === "themeStockInlineChart") updateThemeChartCrosshair(event);
    });
    $("themeStockMap").addEventListener("mouseout", event => {
      if (event.target?.id === "themeStockInlineChart" && !event.relatedTarget?.closest("#themeStockInlineChartPanel")) leaveThemeStockInlineChart();
    });
    $("themeStockMap").addEventListener("wheel", event => {
      if (event.target?.id === "themeStockInlineChart") zoomThemeChartWheel(event);
    }, {passive: false});
    window.addEventListener("pointermove", updateThemeChartVolumeResize);
    window.addEventListener("pointerup", endThemeChartVolumeResize);
    window.addEventListener("pointercancel", endThemeChartVolumeResize);
    const terminalSearchInput = $("terminalSearch");
    if (terminalSearchInput) {
      terminalSearchInput.addEventListener("keydown", event => {
        if (event.key !== "Enter") return;
        const text = terminalSearchInput.value || "";
        $("query").value = text;
        loadHukeTerminal();
        if (hukeState.tab === "report") analyze();
      });
      terminalSearchInput.addEventListener("input", () => {
        clearTimeout(window.hukeSearchTimer);
        window.hukeSearchTimer = setTimeout(loadHukeTerminal, 220);
      });
    }
    document.querySelectorAll("[data-discovery-filter]").forEach(button => {
      button.addEventListener("click", () => {
        const key = button.dataset.discoveryFilter;
        const value = button.dataset.discoveryValue;
        if (!key) return;
        hukeState.discovery[key] = value || "";
        hukeState.discovery.selectedCode = "";
        renderDiscovery();
      });
    });
    $("discoverySearch").addEventListener("input", event => {
      hukeState.discovery.search = event.target.value || "";
      hukeState.discovery.selectedCode = "";
      renderDiscovery();
    });
    $("discoveryRun").addEventListener("click", () => {
      loadHukeTerminal({forceFresh: true});
    });
    $("discoveryCopyToHome").addEventListener("click", () => {
      const rows = discoveryFilteredRows();
      const row = rows.find(item => item.code === hukeState.discovery.selectedCode) || rows[0];
      if (!row?.code) return;
      $("query").value = row.code;
      setTerminalSearchValue(row.code);
    });
    $("discoveryAnalyze").addEventListener("click", () => {
      const rows = discoveryFilteredRows();
      const row = rows.find(item => item.code === hukeState.discovery.selectedCode) || rows[0];
      if (!row?.code) return;
      $("query").value = row.code;
      setTerminalSearchValue(row.code);
      hukeSetTab("home");
      analyze();
    });
    $("discoveryList").addEventListener("click", event => {
      const button = event.target.closest("[data-candidate-index]");
      if (!button) return;
      hukeState.activeCandidate = Number(button.dataset.candidateIndex) || 0;
      const row = discoveryFilteredRows()[hukeState.activeCandidate];
      hukeState.discovery.selectedCode = button.dataset.candidateCode || row?.code || "";
      if (row && row.code) $("query").value = row.code;
      renderDiscovery();
    });
    document.querySelectorAll("[data-chart-filter]").forEach(button => {
      button.addEventListener("click", () => {
        const key = button.dataset.chartFilter;
        const value = button.dataset.chartValue;
        if (!key) return;
        hukeState.chartAnalysis[key] = value || "";
        if (key !== "range") hukeState.chartAnalysis.selectedCode = "";
        renderConditionBuilder(hukeState.payload?.chart_conditions || {});
      });
    });
    document.querySelectorAll("[data-chart-operator]").forEach(button => {
      button.addEventListener("click", () => {
        hukeState.chartAnalysis.operator = button.dataset.chartOperator || "and";
        hukeState.chartAnalysis.selectedCode = "";
        renderConditionBuilder(hukeState.payload?.chart_conditions || {});
      });
    });
    $("chartConditionResults").addEventListener("click", event => {
      const button = event.target.closest("[data-chart-candidate-code]");
      if (!button) return;
      hukeState.chartAnalysis.selectedCode = button.dataset.chartCandidateCode || "";
      const row = activeChartConditionRow();
      if (row?.code) $("query").value = row.code;
      renderConditionBuilder(hukeState.payload?.chart_conditions || {});
    });
    $("chartCopyToSearch").addEventListener("click", () => {
      const row = activeChartConditionRow();
      if (!row?.code) return;
      $("query").value = row.code;
      setTerminalSearchValue(row.code);
    });
    $("chartAnalyzeHome").addEventListener("click", () => {
      const row = activeChartConditionRow();
      if (!row?.code) return;
      $("query").value = row.code;
      setTerminalSearchValue(row.code);
      hukeSetTab("home");
      analyze();
    });
    $("chartMarketCompare").addEventListener("click", () => {
      hukeState.chartAnalysis.selectedCode = activeChartConditionRow().code || "";
      renderConditionBuilder(hukeState.payload?.chart_conditions || {});
    });
    $("conditionBuilder").addEventListener("click", event => {
      const button = event.target.closest("[data-condition-item]");
      if (!button) return;
      const item = button.dataset.conditionItem;
      if (hukeState.selectedConditions.has(item)) hukeState.selectedConditions.delete(item);
      else hukeState.selectedConditions.add(item);
      hukeState.chartAnalysis.selectedCode = "";
      renderConditionBuilder(hukeState.payload?.chart_conditions || {});
    });
    loadHukeTerminal();
    loadMarketIndexCharts();
    startMarketIndexAutoRefresh();
    loadMarketIndexCharts({forceFresh: true, quiet: true});
    runBtn.addEventListener("click", analyze);
    $("query").addEventListener("keydown", event => {
      if (event.key === "Enter") analyze();
    });
  </script>
  <script src="/assets/trading-journal.js"></script>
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

    def _read_json_object(self) -> dict[str, JournalValue]:
        length = int(self.headers.get("Content-Length") or 0)
        decoded = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        if not isinstance(decoded, dict):
            raise ValueError("JSON object가 필요합니다.")
        return decoded

    def _send_journal_error(
        self,
        error: JournalValidationError | JournalEntryNotFound | JournalStorageError,
    ) -> None:
        match error:
            case JournalValidationError():
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "invalid journal entry", "fields": error.fields},
                )
            case JournalEntryNotFound():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "journal entry not found"})
            case JournalStorageError():
                self.log_message("trading journal storage failed: %s", type(error).__name__)
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "journal storage unavailable", "message": "매매일지 저장소를 처리하지 못했습니다."},
                )
            case _:
                assert_never(error)

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        parsed = urlparse(self.path)
        path = parsed.path
        if path in {"/", "/index.html"}:
            self._send(HTTPStatus.OK, "text/html; charset=utf-8", HTML.encode("utf-8"))
            return
        if path == "/assets/trading-journal.css":
            self._send(HTTPStatus.OK, "text/css; charset=utf-8", TRADING_JOURNAL_CSS)
            return
        if path == "/assets/trading-journal.js":
            self._send(HTTPStatus.OK, "text/javascript; charset=utf-8", TRADING_JOURNAL_JS)
            return
        if path == "/api/health":
            self._send_json(HTTPStatus.OK, {"ok": True, "service": "kr-stock-agent-ui"})
            return
        if path == "/api/trading-journal":
            params = parse_qs(parsed.query)
            month = str((params.get("month") or [""])[0]).strip()
            date = str((params.get("date") or [""])[0]).strip()
            try:
                self._send_json(HTTPStatus.OK, _JOURNAL_STORE.query(month=month, date=date))
            except (JournalValidationError, JournalStorageError) as error:
                self._send_journal_error(error)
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
        if path in {"/api/huke-terminal", "/api/terminal-feature"}:
            params = parse_qs(parsed.query)
            query = str((params.get("query") or [""])[0]).strip()
            use_live = _bool((params.get("live") or ["0"])[0])
            force_refresh = _bool((params.get("refresh") or ["0"])[0])
            include_products = _bool((params.get("etf") or params.get("include_products") or ["0"])[0])
            self._send_json(HTTPStatus.OK, build_huke_terminal_payload(query=query, use_live=use_live, force_refresh=force_refresh, include_products=include_products))
            return
        if path == "/api/theme-quotes":
            params = parse_qs(parsed.query)
            theme = _query_text_param(parsed.query, "theme")
            force_refresh = _bool((params.get("refresh") or params.get("fresh") or ["0"])[0])
            try:
                self._send_json(HTTPStatus.OK, build_theme_quote_payload(theme, force_refresh=force_refresh))
            except UnknownThemeError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, _unknown_theme_payload(exc))
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - 외부 API/환경 의존
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})
            return
        if path == "/api/theme-quotes/batch":
            params = parse_qs(parsed.query)
            themes: list[str] = []
            for raw in _query_text_params(parsed.query, "themes") + _query_text_params(parsed.query, "theme"):
                themes.extend(str(raw or "").split(","))
            force_refresh = _bool((params.get("refresh") or params.get("fresh") or ["0"])[0])
            try:
                self._send_json(HTTPStatus.OK, build_theme_quote_batch_payload(themes, force_refresh=force_refresh))
            except UnknownThemeError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, _unknown_theme_payload(exc))
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - 외부 API/환경 의존
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})
            return
        if path == "/api/theme-supply":
            params = parse_qs(parsed.query)
            theme = _query_text_param(parsed.query, "theme")
            force_refresh = _bool((params.get("refresh") or params.get("fresh") or ["0"])[0])
            limit = (params.get("limit") or [""])[0]
            try:
                self._send_json(HTTPStatus.OK, build_theme_supply_payload(theme, limit=limit or _THEME_SUPPLY_DEFAULT_LIMIT, force_refresh=force_refresh))
            except UnknownThemeError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, _unknown_theme_payload(exc))
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - 외부 API/환경 의존
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})
            return
        if path == "/api/flow-periods":
            params = parse_qs(parsed.query)
            codes: list[str] = []
            for raw in (params.get("codes") or []) + (params.get("code") or []):
                codes.extend(str(raw or "").split(","))
            force_refresh = _bool((params.get("refresh") or params.get("fresh") or ["0"])[0])
            with_program = _bool((params.get("program") or ["0"])[0])
            basis = str((params.get("basis") or ["amount"])[0]).strip().lower()
            limit = (params.get("limit") or [""])[0]
            try:
                self._send_json(HTTPStatus.OK, build_flow_periods_payload(codes, limit=limit or _FLOW_PERIOD_DEFAULT_LIMIT, force_refresh=force_refresh, with_program=with_program, basis=basis))
            except Exception as exc:  # pragma: no cover - 외부 API/환경 의존
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})
            return
        if path == "/api/flow-daily":
            params = parse_qs(parsed.query)
            code = str((params.get("code") or params.get("symbol") or [""])[0]).strip()
            basis = str((params.get("basis") or ["amount"])[0]).strip().lower()
            days = (params.get("days") or ["10"])[0]
            try:
                self._send_json(HTTPStatus.OK, build_flow_daily_payload(code, days=days, basis=basis))
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - 외부 API/환경 의존
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})
            return
        if path == "/api/industry-flow":
            params = parse_qs(parsed.query)
            market = str((params.get("market") or ["kospi"])[0]).strip()
            unit = str((params.get("unit") or ["amount"])[0]).strip()
            exchange = str((params.get("exchange") or ["unified"])[0]).strip()
            period = str((params.get("period") or ["1d"])[0]).strip()
            start_date = str((params.get("start") or params.get("start_date") or [""])[0]).strip()
            end_date = str((params.get("end") or params.get("end_date") or [""])[0]).strip()
            force_refresh = _bool((params.get("refresh") or params.get("fresh") or ["0"])[0])
            try:
                self._send_json(
                    HTTPStatus.OK,
                    build_industry_flow_payload(
                        market=market,
                        unit=unit,
                        exchange=exchange,
                        period=period,
                        start_date=start_date,
                        end_date=end_date,
                        force_refresh=force_refresh,
                    ),
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - 실제 API/환경 의존
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})
            return
        if path == "/api/market-chart/tick":
            try:
                self._send_json(HTTPStatus.OK, build_market_index_tick_payload_cached())
            except Exception as exc:  # pragma: no cover - 외부 API/환경 의존
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})
            return
        if path == "/api/market-turnover":
            self._send_json(HTTPStatus.OK, build_market_turnover_payload())
            return
        if path == "/api/market-symbol/resolve":
            params = parse_qs(parsed.query)
            query = str((params.get("q") or params.get("query") or [""])[0]).strip()
            try:
                self._send_json(HTTPStatus.OK, resolve_market_symbol_via_llm(query))
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - 외부 LLM/네트워크 의존
                self.log_message("market symbol resolve failed: %s", type(exc).__name__)
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, _public_external_error("시장 심볼 해석"))
            return
        if path == "/api/market-chart/custom":
            params = parse_qs(parsed.query)
            symbols_raw: list[str] = []
            for raw in (params.get("symbols") or []) + (params.get("symbol") or []):
                symbols_raw.extend(str(raw or "").split(","))
            range_value = str((params.get("range") or ["6mo"])[0]).strip()
            interval = str((params.get("interval") or ["1d"])[0]).strip()
            try:
                self._send_json(HTTPStatus.OK, build_market_index_custom_payload(symbols_raw, range_=range_value, interval=interval))
            except Exception as exc:  # pragma: no cover - 외부 API/환경 의존
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})
            return
        if path == "/api/market-chart":
            params = parse_qs(parsed.query)
            range_value = str((params.get("range") or ["6mo"])[0]).strip()
            interval = str((params.get("interval") or ["1d"])[0]).strip()
            fresh = _bool(str((params.get("fresh") or params.get("nocache") or ["false"])[0]), default=False)
            try:
                if fresh:
                    chart_range = _normalize_market_index_range(range_value)
                    chart_interval = _normalize_market_index_interval(interval)
                    payload = build_market_index_chart_payload(range_=chart_range, interval=chart_interval)
                    with _MARKET_INDEX_CACHE_LOCK:
                        _store_market_index_cache(_market_index_cache_key(chart_range, chart_interval), payload)
                    payload = _clone_market_index_payload(payload)
                    payload["cache"] = {"hit": False, "forced": True, "ttl_seconds": MARKET_INDEX_CACHE_TTL_SECONDS}
                    self._send_json(HTTPStatus.OK, payload)
                else:
                    self._send_json(HTTPStatus.OK, build_market_index_chart_payload_cached(range_=range_value, interval=interval))
            except Exception as exc:  # pragma: no cover - 외부 API/환경 의존
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})
            return
        if path in {"/api/chart", "/api/chart/tick"}:
            params = parse_qs(parsed.query)
            symbol = str((params.get("symbol") or [""])[0]).strip()
            minute_scope = str((params.get("minute_scope") or params.get("chart_minute_scope") or ["5"])[0]).strip()
            daily_scope = str((params.get("daily_scope") or params.get("chart_daily_scope") or ["1"])[0]).strip()
            chart_venue = str((params.get("chart_venue") or params.get("venue") or ["SOR"])[0]).strip()
            period = str((params.get("period") or ["minute"])[0]).strip()
            visible_count = str((params.get("visible_count") or params.get("chart_visible_count") or [""])[0]).strip()
            try:
                payload = build_chart_live_payload(symbol, minute_scope=minute_scope, daily_scope=daily_scope, chart_venue=chart_venue, include_chart=(path == "/api/chart"), period=period, chart_visible_count=visible_count)
                self._send_json(HTTPStatus.OK, payload)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - 실제 API/환경 의존
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        parsed = urlparse(self.path)
        if parsed.path == "/api/trading-journal":
            try:
                self._send_json(HTTPStatus.CREATED, _JOURNAL_STORE.create(self._read_json_object()))
            except (JournalValidationError, JournalStorageError) as error:
                self._send_journal_error(error)
            except ValueError as error:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return
        if parsed.path not in {"/api/analyze", "/api/analyze/cancel"}:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        try:
            body = self._read_json_object()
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

    def do_PUT(self) -> None:  # noqa: N802 - http.server API
        parsed = urlparse(self.path)
        prefix = "/api/trading-journal/"
        if not parsed.path.startswith(prefix) or not parsed.path.removeprefix(prefix):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        entry_id = parsed.path.removeprefix(prefix)
        try:
            self._send_json(HTTPStatus.OK, _JOURNAL_STORE.update(entry_id, self._read_json_object()))
        except (JournalValidationError, JournalEntryNotFound, JournalStorageError) as error:
            self._send_journal_error(error)
        except ValueError as error:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})

    def do_DELETE(self) -> None:  # noqa: N802 - http.server API
        parsed = urlparse(self.path)
        prefix = "/api/trading-journal/"
        if not parsed.path.startswith(prefix) or not parsed.path.removeprefix(prefix):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        entry_id = parsed.path.removeprefix(prefix)
        try:
            deleted = _JOURNAL_STORE.delete(entry_id)
            self._send_json(HTTPStatus.OK, {"deleted": True, "entry": deleted})
        except (JournalEntryNotFound, JournalStorageError) as error:
            self._send_journal_error(error)

    def log_message(self, fmt: str, *args: Any) -> None:
        message = f"[ui] {self.address_string()} - {fmt % args}"
        print(message.encode("unicode_escape").decode("ascii"))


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
