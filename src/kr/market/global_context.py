"""해외/매크로 시장 컨텍스트 수집기.

국장 단일 종목 판단에서 필요한 미국 지수, 반도체, 환율, 금리, 유가, 변동성
proxy를 하나의 compact context로 묶는다. 기본 fetcher는 Yahoo chart endpoint를
best-effort로 사용하지만, 테스트/운영에서는 fetcher를 주입해서 다른 데이터 소스로
바꿀 수 있게 했다.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
from urllib.parse import quote
from urllib.request import Request, urlopen


USER_AGENT = "Mozilla/5.0 (kr-stock-agent)"

TOSS_WTS_BASE_URL = "https://wts-info-api.tossinvest.com"
TOSS_WTS_PRODUCT_CODES: dict[str, str] = {
    "SPY": "US19930122001",
    "SOXX": "US20010713001",
}
_PRODUCT_CODE_TO_SYMBOL = {code: symbol for symbol, code in TOSS_WTS_PRODUCT_CODES.items()}

GLOBAL_MACRO_INSTRUMENTS: dict[str, dict[str, str]] = {
    "nasdaq_futures": {"symbol": "NQ=F", "label": "Nasdaq 100 futures", "group": "us_equity"},
    "nasdaq": {"symbol": "^IXIC", "label": "Nasdaq Composite", "group": "us_equity"},
    "sp500": {"symbol": "SPY", "label": "S&P 500 ETF proxy", "group": "us_equity"},
    "dow": {"symbol": "^DJI", "label": "Dow Jones", "group": "us_equity"},
    "sox": {"symbol": "SOXX", "label": "Semiconductor ETF proxy", "group": "semiconductor"},
    "usdkrw": {"symbol": "KRW=X", "label": "USD/KRW", "group": "fx"},
    "us10y": {"symbol": "^TNX", "label": "US 10Y yield proxy", "group": "rates"},
    "wti": {"symbol": "CL=F", "label": "WTI crude oil", "group": "commodity"},
    "vix": {"symbol": "^VIX", "label": "VIX", "group": "volatility"},
}

QuoteFetcher = Callable[[str], Mapping[str, Any] | None]


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().replace(microsecond=0).isoformat()


def _to_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("%", "")
    if text.startswith("+"):
        text = text[1:]
    try:
        return float(text)
    except ValueError:
        return None


def _change_pct(price: float | None, previous_close: float | None) -> float | None:
    if price is None or previous_close in (None, 0):
        return None
    return (price - previous_close) / previous_close * 100.0


def _intraday_pct(points: list[tuple[Any, Any]], minutes: int) -> float | None:
    if len(points) <= minutes:
        return None
    latest = _to_float(points[-1][1])
    baseline = _to_float(points[-1 - minutes][1])
    if latest is None or baseline in (None, 0):
        return None
    return round(((latest - float(baseline)) / float(baseline)) * 100, 2)


def _timestamp_in_period(timestamp: Any, period: Any) -> bool:
    if not isinstance(period, Mapping):
        return False
    ts = _to_float(timestamp)
    start = _to_float(period.get("start"))
    end = _to_float(period.get("end"))
    if ts is None or start is None or end is None:
        return False
    return float(start) <= float(ts) < float(end)


def _is_yahoo_regular_session_quote(meta: Mapping[str, Any], last_ts: Any) -> bool:
    periods = meta.get("currentTradingPeriod") if isinstance(meta.get("currentTradingPeriod"), Mapping) else {}
    if _timestamp_in_period(last_ts, periods.get("regular")):
        return True
    return str(meta.get("marketState") or "").upper() == "REGULAR"


def _yahoo_session_label(meta: Mapping[str, Any], last_ts: Any) -> str:
    periods = meta.get("currentTradingPeriod") if isinstance(meta.get("currentTradingPeriod"), Mapping) else {}
    if _timestamp_in_period(last_ts, periods.get("pre")):
        return "pre_market"
    if _timestamp_in_period(last_ts, periods.get("regular")):
        return "regular"
    if _timestamp_in_period(last_ts, periods.get("post")):
        return "after_market"
    market_state = str(meta.get("marketState") or "").upper()
    if "PRE" in market_state:
        return "pre_market"
    if market_state == "REGULAR":
        return "regular"
    if "POST" in market_state or "AFTER" in market_state:
        return "after_market"
    if "CLOSED" in market_state or "CLOSE" in market_state:
        return "closed_or_day_market_unknown"
    return market_state.lower() or "unknown"


def _is_yahoo_stale_regular_close(meta: Mapping[str, Any], last_ts: Any, price: Any) -> bool:
    if _is_yahoo_regular_session_quote(meta, last_ts):
        return False
    session = _yahoo_session_label(meta, last_ts)
    if session not in {"pre_market", "after_market", "closed_or_day_market_unknown", "unknown"}:
        return False
    price_float = _to_float(price)
    regular_price = _to_float(meta.get("regularMarketPrice"))
    regular_time = _to_float(meta.get("regularMarketTime"))
    last_time = _to_float(last_ts)
    if price_float is not None and regular_price is not None and abs(price_float - regular_price) < 0.0001:
        return True
    if regular_time is not None and last_time is not None and int(regular_time) == int(last_time):
        return True
    return False


def _select_yahoo_previous_close(meta: Mapping[str, Any], last_ts: Any) -> Any:
    regular_previous = meta.get("previousClose") or meta.get("chartPreviousClose") or meta.get("regularMarketPreviousClose")
    regular_price = meta.get("regularMarketPrice")
    if _is_yahoo_regular_session_quote(meta, last_ts):
        return regular_previous if _to_float(regular_previous) is not None else regular_price
    return regular_price if _to_float(regular_price) is not None else regular_previous


def _iso_from_timestamp(timestamp: Any) -> str | None:
    numeric = _to_float(timestamp)
    if numeric is None:
        return None
    return datetime.fromtimestamp(int(numeric), timezone.utc).isoformat()


def fetch_yahoo_macro_quote(symbol: str, *, timeout: int = 8, range_: str = "2d", interval: str = "1m") -> dict[str, Any] | None:
    """Yahoo chart API에서 최근 가격을 가져온다.

    외부 API이므로 실패하면 None을 반환한다. 이 함수는 주문/계좌 API를 전혀 호출하지
    않는 read-only 보조 수집기다.
    """

    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}?range={range_}&interval={interval}&includePrePost=true"
    req = Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urlopen(req, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:
        return None
    result = ((payload.get("chart") or {}).get("result") or [None])[0]
    if not isinstance(result, Mapping):
        return None
    meta = result.get("meta") if isinstance(result.get("meta"), Mapping) else {}
    quote_data = (((result.get("indicators") or {}).get("quote") or [{}])[0])
    timestamps = result.get("timestamp") if isinstance(result.get("timestamp"), list) else []
    closes = quote_data.get("close") if isinstance(quote_data.get("close"), list) else []
    volumes = quote_data.get("volume") if isinstance(quote_data.get("volume"), list) else []
    points = [(ts, close) for ts, close in zip(timestamps, closes) if _to_float(close) is not None]
    if not points:
        price = _to_float(meta.get("regularMarketPrice"))
        previous_close = _to_float(meta.get("previousClose") or meta.get("chartPreviousClose"))
        last_ts = meta.get("regularMarketTime")
    else:
        last_ts, last_price = points[-1]
        price = _to_float(last_price)
        previous_close = _to_float(_select_yahoo_previous_close(meta, last_ts))
    volume_points = [_to_float(item) or 0.0 for item in volumes]
    total_volume = sum(volume_points) if volume_points else None
    return {
        "symbol": symbol,
        "price": price,
        "previous_close": previous_close,
        "change": None if price is None or previous_close is None else price - previous_close,
        "change_pct": _change_pct(price, previous_close),
        "pct_change_1m": _intraday_pct(points, 1),
        "pct_change_5m": _intraday_pct(points, 5),
        "pct_change_15m": _intraday_pct(points, 15),
        "volume": meta.get("regularMarketVolume") or (int(total_volume) if total_volume is not None else None),
        "currency": meta.get("currency"),
        "exchange": meta.get("exchangeName") or meta.get("exchange"),
        "timestamp": _iso_from_timestamp(last_ts),
        "regular_market_price": _to_float(meta.get("regularMarketPrice")),
        "chart_previous_close": _to_float(meta.get("chartPreviousClose")),
        "regular_market_time": _iso_from_timestamp(meta.get("regularMarketTime")),
        "market_state": meta.get("marketState"),
        "session_label": _yahoo_session_label(meta, last_ts),
        "price_source": "yahoo_chart_quote",
        "pct_change_basis": "regular_previous_close" if _is_yahoo_regular_session_quote(meta, last_ts) else "last_regular_price",
        "is_stale_regular_close": _is_yahoo_stale_regular_close(meta, last_ts, price),
        "source": "yahoo_chart_quote",
    }


def _toss_session_label(raw: Any) -> str:
    text = str(raw or "").strip()
    upper = text.upper()
    if not upper:
        return "unknown"
    if "DAY" in upper or "주간" in text or "데이" in text:
        return "toss_day_market"
    if "PRE" in upper or "BEFORE" in upper or "프리" in text:
        return "pre_market"
    if "AFTER" in upper or "POST" in upper or "애프터" in text:
        return "after_market"
    if "REGULAR" in upper or "NORMAL" in upper or "정규" in text:
        return "regular"
    if "CLOSE" in upper or "폐장" in text:
        return "closed_or_day_market_unknown"
    return text


def _extract_toss_price_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, Mapping):
        return []
    for key in ("result", "data", "prices", "stockPrices", "stock_prices"):
        value = payload.get(key)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, dict)]
    for key in ("result", "data"):
        value = payload.get(key)
        if isinstance(value, Mapping):
            return _extract_toss_price_rows(value)
    return []


def _toss_row_symbol(row: Mapping[str, Any]) -> str | None:
    code = str(row.get("productCode") or row.get("product_code") or row.get("code") or "").strip().upper()
    if code and code in _PRODUCT_CODE_TO_SYMBOL:
        return _PRODUCT_CODE_TO_SYMBOL[code]
    symbol = str(row.get("symbol") or row.get("ticker") or row.get("tickerSymbol") or "").strip().upper()
    return symbol or None


def _quote_from_toss_wts_row(symbol: str, row: Mapping[str, Any]) -> dict[str, Any] | None:
    price = _to_float(row.get("close"))
    base = _to_float(row.get("base"))
    if price is None:
        return None
    return {
        "symbol": symbol,
        "price": round(price, 4),
        "previous_close": round(float(base), 4) if base is not None else None,
        "change": round(price - float(base), 4) if base is not None else None,
        "change_pct": round(((price - float(base)) / float(base)) * 100, 4) if base not in (None, 0) else None,
        "volume": int(_to_float(row.get("volume")) or 0),
        "currency": "USD",
        "exchange": row.get("exchange") or row.get("market") or "Toss WTS",
        "session": row.get("session"),
        "session_label": _toss_session_label(row.get("session")),
        "price_source": "toss_wts_stock_prices",
        "pct_change_basis": "toss_base",
        "is_stale_regular_close": False,
        "source": "toss_wts_stock_prices",
    }


def fetch_toss_wts_quote_packs(symbols: list[str] | tuple[str, ...] | set[str]) -> dict[str, dict[str, Any]]:
    selected_codes: list[str] = []
    code_to_symbol: dict[str, str] = {}
    for raw_symbol in symbols:
        symbol = str(raw_symbol).upper()
        code = TOSS_WTS_PRODUCT_CODES.get(symbol)
        if not code:
            continue
        selected_codes.append(code)
        code_to_symbol[code] = symbol
    if not selected_codes:
        return {}
    query = "&".join([f"productCodes={quote(','.join(selected_codes), safe=',')}"])
    url = f"{TOSS_WTS_BASE_URL}/api/v1/product/stock-prices?{query}"
    collected_at = _now_iso()
    try:
        with urlopen(Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}), timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
        rows = _extract_toss_price_rows(payload)
    except Exception as exc:
        return {
            symbol: {
                "available": False,
                "source": "toss_wts_stock_prices_error",
                "symbol": symbol,
                "collected_at": collected_at,
                "warning": str(exc),
            }
            for symbol in code_to_symbol.values()
        }
    packs: dict[str, dict[str, Any]] = {}
    requested_symbols = {str(item).upper() for item in symbols}
    for row in rows:
        symbol = _toss_row_symbol(row)
        if not symbol or symbol not in requested_symbols:
            continue
        quote_data = _quote_from_toss_wts_row(symbol, row)
        if quote_data is None:
            continue
        packs[symbol] = {
            "available": True,
            "source": "toss_wts_stock_prices",
            "symbol": symbol,
            "collected_at": collected_at,
            "quote": quote_data,
            "warnings": [],
        }
    return packs


def _normalize_quote(key: str, spec: Mapping[str, str], quote_data: Mapping[str, Any]) -> dict[str, Any]:
    price = _to_float(
        quote_data.get("price")
        or quote_data.get("regularMarketPrice")
        or quote_data.get("current")
        or quote_data.get("value")
    )
    previous_close = _to_float(
        quote_data.get("previous_close")
        or quote_data.get("regularMarketPreviousClose")
        or quote_data.get("previousClose")
        or quote_data.get("prev_close")
    )
    change = _to_float(quote_data.get("change") or quote_data.get("regularMarketChange"))
    change_pct = _to_float(
        quote_data.get("change_pct")
        or quote_data.get("pct_change")
        or quote_data.get("regularMarketChangePercent")
    )
    if change_pct is None:
        change_pct = _change_pct(price, previous_close)
    if change is None and price is not None and previous_close is not None:
        change = price - previous_close
    return {
        "key": key,
        "symbol": str(quote_data.get("symbol") or spec.get("symbol") or key),
        "label": str(quote_data.get("label") or spec.get("label") or key),
        "group": str(quote_data.get("group") or spec.get("group") or "macro"),
        "price": price,
        "previous_close": previous_close,
        "change": change,
        "change_pct": None if change_pct is None else round(float(change_pct), 4),
        "currency": quote_data.get("currency"),
        "exchange": quote_data.get("exchange"),
        "timestamp": quote_data.get("timestamp") or quote_data.get("regularMarketTime"),
        "session_label": quote_data.get("session_label"),
        "market_state": quote_data.get("market_state") or quote_data.get("marketState"),
        "pct_change_1m": quote_data.get("pct_change_1m"),
        "pct_change_5m": quote_data.get("pct_change_5m"),
        "pct_change_15m": quote_data.get("pct_change_15m"),
        "regular_market_price": quote_data.get("regular_market_price"),
        "chart_previous_close": quote_data.get("chart_previous_close"),
        "regular_market_time": quote_data.get("regular_market_time"),
        "price_source": quote_data.get("price_source"),
        "pct_change_basis": quote_data.get("pct_change_basis"),
        "is_stale_regular_close": quote_data.get("is_stale_regular_close"),
        "source": quote_data.get("source") or "injected",
    }


def _group_summaries(items: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[float]] = {}
    counts: dict[str, int] = {}
    for item in items.values():
        group = str(item.get("group") or "macro")
        counts[group] = counts.get(group, 0) + 1
        pct = item.get("change_pct")
        if isinstance(pct, (int, float)):
            groups.setdefault(group, []).append(float(pct))
    return {
        group: {
            "instrument_count": counts.get(group, 0),
            "with_change_pct": len(values),
            "average_change_pct": round(sum(values) / len(values), 4) if values else None,
        }
        for group, values in groups.items()
    } | {group: {"instrument_count": count, "with_change_pct": 0, "average_change_pct": None} for group, count in counts.items() if group not in groups}


def _macro_regime(items: Mapping[str, Mapping[str, Any]]) -> tuple[str, list[str]]:
    def pct(key: str) -> float | None:
        value = (items.get(key) or {}).get("change_pct")
        return float(value) if isinstance(value, (int, float)) else None

    equity_values = [pct(key) for key in ("nasdaq", "sp500", "dow") if pct(key) is not None]
    equity_avg = sum(equity_values) / len(equity_values) if equity_values else None
    sox = pct("sox")
    usdkrw = pct("usdkrw")
    vix = pct("vix")
    off: list[str] = []
    on: list[str] = []

    if equity_avg is not None:
        if equity_avg <= -0.5:
            off.append("미국 주요지수 평균 약세")
        elif equity_avg >= 0.3:
            on.append("미국 주요지수 평균 강세")
    if sox is not None:
        if sox <= -1.0:
            off.append("반도체 proxy 약세")
        elif sox >= 1.0:
            on.append("반도체 proxy 강세")
    if usdkrw is not None:
        if usdkrw >= 0.5:
            off.append("원/달러 상승")
        elif usdkrw <= -0.3:
            on.append("원/달러 하락")
    if vix is not None:
        if vix >= 5.0:
            off.append("VIX 급등")
        elif vix <= -3.0:
            on.append("VIX 하락")

    if not off and not on:
        return "unknown", ["해외/매크로 변화율 데이터 부족"]
    if off:
        return ("risk_off" if len(off) >= 2 or not on else "mixed"), off + on
    if on:
        return "risk_on", on
    return "mixed", off + on


def _apply_toss_wts_overrides(items: dict[str, dict[str, Any]], warnings: list[str]) -> None:
    symbols = [str(item.get("symbol") or "").upper() for item in items.values()]
    symbols = [symbol for symbol in symbols if symbol in TOSS_WTS_PRODUCT_CODES]
    if not symbols:
        return
    packs = fetch_toss_wts_quote_packs(symbols)
    for item in items.values():
        symbol = str(item.get("symbol") or "").upper()
        pack = packs.get(symbol)
        if not isinstance(pack, dict):
            continue
        if not pack.get("available") or not isinstance(pack.get("quote"), Mapping):
            if pack.get("warning"):
                warnings.append(f"Toss WTS {symbol} 수집 실패: {pack.get('warning')}")
            continue
        technical_fields = {
            key: item.get(key)
            for key in (
                "pct_change_1m",
                "pct_change_5m",
                "pct_change_15m",
                "regular_market_price",
                "chart_previous_close",
                "regular_market_time",
            )
            if item.get(key) not in (None, "", [], {})
        }
        yahoo_source = item.get("source")
        yahoo_timestamp = item.get("timestamp")
        item.update(_normalize_quote(str(item.get("key") or symbol), {"symbol": symbol, "label": str(item.get("label") or symbol), "group": str(item.get("group") or "macro")}, pack["quote"]))
        item.update(technical_fields)
        item["source"] = "toss_wts_stock_prices"
        item["technical_source"] = yahoo_source
        item["technical_timestamp"] = yahoo_timestamp


def build_global_macro_context(
    fetcher: QuoteFetcher | None = None,
    *,
    instruments: Mapping[str, Mapping[str, str]] | None = None,
    collected_at: str | None = None,
    include_toss_wts: bool | None = None,
) -> dict[str, Any]:
    """국장 판단에 필요한 해외/매크로 proxy를 compact context로 만든다."""

    default_fetcher = fetcher is None
    fetcher = fetcher or fetch_yahoo_macro_quote
    specs = instruments or GLOBAL_MACRO_INSTRUMENTS
    items: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    collected_at = collected_at or _now_iso()

    for key, spec in specs.items():
        symbol = str(spec.get("symbol") or key)
        try:
            raw = fetcher(symbol)
        except Exception as exc:  # pragma: no cover - 주입 fetcher 방어
            raw = None
            warnings.append(f"{key}({symbol}) 수집 실패: {type(exc).__name__}: {exc}")
        if not raw:
            warnings.append(f"{key}({symbol}) 데이터 없음")
            continue
        items[key] = _normalize_quote(key, spec, raw)

    if include_toss_wts is None:
        include_toss_wts = default_fetcher and os.getenv("KR_TRADING_AGENTS_ENABLE_TOSS_WTS", "1").strip().lower() not in {"0", "false", "no", "off"}
    if include_toss_wts:
        _apply_toss_wts_overrides(items, warnings)

    regime, regime_reasons = _macro_regime(items)
    return {
        "mode": "global_macro_context",
        "source": "macro_quote_fetcher",
        "collected_at": collected_at,
        "instruments": items,
        "groups": _group_summaries(items),
        "macro_regime": regime,
        "macro_regime_reasons": regime_reasons,
        "warnings": warnings,
    }


__all__ = [
    "GLOBAL_MACRO_INSTRUMENTS",
    "build_global_macro_context",
    "fetch_toss_wts_quote_packs",
    "fetch_yahoo_macro_quote",
]
