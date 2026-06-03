from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

try:
    from .client import KiwoomRestClient, build_kiwoom_data_client
    from .collectors import TRCallResult, call_market_tr
    from .realtime import build_venue_item
except ImportError:  # direct script execution
    from kr.kiwoom.client import KiwoomRestClient, build_kiwoom_data_client
    from kr.kiwoom.collectors import TRCallResult, call_market_tr
    from kr.kiwoom.realtime import build_venue_item


KST = timezone(timedelta(hours=9))
MAX_CHART_CANDLES = 1200
MAX_CHART_RAW_ROWS = 6000
MAX_CHART_PAGES = 20


CHART_PERIODS: dict[str, dict[str, Any]] = {
    "minute": {"api_id": "ka10080", "label": "5분봉", "limit": 900},
    "daily": {"api_id": "ka10081", "label": "일봉", "limit": 600},
    "weekly": {"api_id": "ka10082", "label": "주봉", "limit": 300},
    "monthly": {"api_id": "ka10083", "label": "월봉", "limit": 240},
    "yearly": {"api_id": "ka10094", "label": "년봉", "limit": 60},
}

ALLOWED_MINUTE_SCOPES = {"1", "3", "5", "10", "15", "30", "45", "60"}
ALLOWED_DAILY_SCOPES = {"1", "3", "5", "10"}
ALLOWED_CHART_VENUES = {"SOR", "NXT", "KRX"}
MA_WINDOWS = (3, 5, 10, 20, 50, 60, 120, 200, 244)


def normalize_chart_candle_limit(value: Any, *, default: int | None = None) -> int | None:
    if value in (None, ""):
        return default
    text = str(value).strip().lower()
    if text == "all":
        return MAX_CHART_CANDLES
    try:
        number = int(float(text))
    except (TypeError, ValueError):
        return default
    if number <= 0:
        return default
    return min(number, MAX_CHART_CANDLES)


def _now_kst_iso() -> str:
    return datetime.now(KST).replace(microsecond=0).isoformat()


def _today_kst() -> str:
    return datetime.now(KST).strftime("%Y%m%d")


def normalize_minute_scope(value: Any, *, default: str = "5") -> str:
    """Kiwoom ka10080 tic_scope 값을 UI/요청 입력에서 안전하게 정규화한다."""

    text = str(value or default).strip()
    return text if text in ALLOWED_MINUTE_SCOPES else default


def normalize_daily_scope(value: Any, *, default: str = "1") -> str:
    """Kiwoom ka10081 일봉 원자료를 N일봉으로 묶기 위한 단위를 정규화한다."""

    text = str(value or default).strip()
    return text if text in ALLOWED_DAILY_SCOPES else default


def normalize_chart_venue(value: Any, *, default: str = "SOR") -> str:
    """차트 조회용 거래소 기준을 정규화한다.

    Kiwoom은 같은 차트 TR에서도 종목코드 접미로 거래소 기준을 받는다.
    - KRX: 005930
    - NXT: 005930_NX
    - SOR: 005930_AL
    """

    text = str(value or default).strip().upper()
    return text if text in ALLOWED_CHART_VENUES else default


def _to_int(value: Any, *, absolute: bool = False) -> int | None:
    if value in (None, ""):
        return None
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    sign = -1 if text.startswith("-") else 1
    text = text.lstrip("+-")
    try:
        number = int(float(text)) * sign
    except ValueError:
        return None
    return abs(number) if absolute else number


def _compact_time(value: Any, period: str) -> str:
    text = str(value or "").strip()
    if period == "minute" and len(text) >= 12:
        return text[:14]
    return text[:8]


def _time_label(value: str, period: str) -> str:
    if period == "minute" and len(value) >= 12:
        return f"{value[4:6]}/{value[6:8]} {value[8:10]}:{value[10:12]}"
    if len(value) >= 8:
        return f"{value[2:4]}/{value[4:6]}/{value[6:8]}"
    return value


def _normalize_candle(row: Mapping[str, Any], *, period: str) -> dict[str, Any] | None:
    time_value = _compact_time(row.get("cntr_tm") or row.get("dt"), period)
    open_price = _to_int(row.get("open_pric"), absolute=True)
    high_price = _to_int(row.get("high_pric"), absolute=True)
    low_price = _to_int(row.get("low_pric"), absolute=True)
    close_price = _to_int(row.get("cur_prc"), absolute=True)
    volume = _to_int(row.get("trde_qty"), absolute=True)
    if not time_value or None in (open_price, high_price, low_price, close_price):
        return None
    return {
        "time": time_value,
        "label": _time_label(time_value, period),
        "open": open_price,
        "high": high_price,
        "low": low_price,
        "close": close_price,
        "volume": volume or 0,
        "trading_value": _to_int(row.get("trde_prica"), absolute=True),
        "change": _to_int(row.get("pred_pre")),
        "raw": row,
    }


def _median_positive(values: Iterable[int | float]) -> float:
    positives = sorted(float(value) for value in values if float(value) > 0)
    if not positives:
        return 0.0
    mid = len(positives) // 2
    if len(positives) % 2:
        return positives[mid]
    return (positives[mid - 1] + positives[mid]) / 2


def _repair_bad_wicks(candles: list[dict[str, Any]], *, period: str = "") -> None:
    """명백한 단일 고가/저가 이상치를 표시용 캔들에서 보정한다.

    SOR/NXT 차트는 간혹 최신 분봉/일봉 고가·저가에 당일 전체 범위처럼 보이는 값이 섞여
    화면에 과도한 꼬리침을 만든다. 몸통·인접 종가와 동떨어진 꼬리만 표시값에서 보정하고,
    원자료는 raw.wick_repaired에 남긴다.
    """

    median_range = _median_positive(
        (int(candle.get("high") or 0) - int(candle.get("low") or 0))
        for candle in candles
        if candle.get("high") not in (None, "") and candle.get("low") not in (None, "")
    )
    for idx, candle in enumerate(candles):
        try:
            open_price = int(candle["open"])
            high_price = int(candle["high"])
            low_price = int(candle["low"])
            close_price = int(candle["close"])
        except (KeyError, TypeError, ValueError):
            continue
        upper_body = max(open_price, close_price)
        lower_body = min(open_price, close_price)
        nearby_closes = [open_price, close_price]
        if idx > 0 and candles[idx - 1].get("close") not in (None, ""):
            nearby_closes.append(int(candles[idx - 1]["close"]))
        if idx + 1 < len(candles) and candles[idx + 1].get("close") not in (None, ""):
            nearby_closes.append(int(candles[idx + 1]["close"]))
        nearby_high = max(nearby_closes)
        nearby_low = min(nearby_closes)
        upper_anchor = max(upper_body, nearby_high)
        lower_anchor = min(lower_body, nearby_low)
        if period == "minute":
            upper_limit = upper_anchor + max(upper_anchor * 0.035, median_range * 8, 1)
            lower_limit = lower_anchor - max(lower_anchor * 0.035, median_range * 8, 1)
        else:
            upper_limit = upper_anchor * 1.15
            lower_limit = lower_anchor * 0.85
        repaired: dict[str, Any] = {}
        if high_price > upper_limit:
            repaired["high"] = high_price
            candle["high"] = upper_anchor
        if low_price < lower_limit:
            repaired["low"] = low_price
            candle["low"] = lower_anchor
        if int(candle.get("high") or 0) < upper_body:
            repaired.setdefault("high", high_price)
            candle["high"] = upper_body
        if int(candle.get("low") or 0) > lower_body:
            repaired.setdefault("low", low_price)
            candle["low"] = lower_body
        if repaired:
            raw = candle.get("raw") if isinstance(candle.get("raw"), dict) else {}
            candle["raw"] = {**raw, "wick_repaired": repaired}


def _moving_average(values: list[int | float], window: int) -> list[float | None]:
    result: list[float | None] = []
    running = 0.0
    for idx, value in enumerate(values):
        running += float(value)
        if idx >= window:
            running -= float(values[idx - window])
        if idx + 1 >= window:
            result.append(round(running / window, 2))
        else:
            result.append(None)
    return result


def _attach_indicators(candles: list[dict[str, Any]]) -> None:
    closes = [float(candle["close"]) for candle in candles]
    moving_averages = {window: _moving_average(closes, window) for window in MA_WINDOWS}
    for idx, candle in enumerate(candles):
        for window, values in moving_averages.items():
            candle[f"ma{window}"] = values[idx]


def _aggregate_candles(candles: list[dict[str, Any]], group_size: int) -> list[dict[str, Any]]:
    """오래된 순서의 캔들을 N개씩 묶되 최신 캔들은 최신 N개가 한 묶음이 되게 정렬한다."""

    if group_size <= 1 or not candles:
        return candles
    grouped: list[dict[str, Any]] = []
    remainder = len(candles) % group_size
    idx = 0
    if remainder:
        first_group = candles[:remainder]
        grouped.append(_aggregate_group(first_group, group_size))
        idx = remainder
    while idx < len(candles):
        grouped.append(_aggregate_group(candles[idx : idx + group_size], group_size))
        idx += group_size
    return grouped


def _aggregate_group(group: list[dict[str, Any]], group_size: int) -> dict[str, Any]:
    first = group[0]
    last = group[-1]
    trading_values = [int(item["trading_value"]) for item in group if item.get("trading_value") not in (None, "")]
    first_label = str(first.get("label") or first.get("time") or "")
    last_label = str(last.get("label") or last.get("time") or "")
    return {
        "time": last.get("time"),
        "label": last_label if first_label == last_label else f"{first_label}~{last_label}",
        "open": first.get("open"),
        "high": max(int(item["high"]) for item in group),
        "low": min(int(item["low"]) for item in group),
        "close": last.get("close"),
        "volume": sum(int(item.get("volume") or 0) for item in group),
        "trading_value": sum(trading_values) if trading_values else None,
        "change": last.get("change"),
        "aggregate_size": group_size,
        "source_count": len(group),
        "source_times": [item.get("time") for item in group],
        "raw": {"aggregated": True, "source_rows": [item.get("raw", item) for item in group]},
    }


def _summary(candles: list[dict[str, Any]], *, period: str) -> dict[str, Any]:
    if not candles:
        return {}
    latest = candles[-1]
    prior = candles[:-1]
    previous_high = max((int(candle["high"]) for candle in prior), default=None)
    period_high = max(int(candle["high"]) for candle in candles)
    period_low = min(int(candle["low"]) for candle in candles)
    close = int(latest["close"])
    breakout = previous_high is not None and close > previous_high
    day_range_position = None
    if latest["high"] != latest["low"]:
        day_range_position = round((close - int(latest["low"])) / (int(latest["high"]) - int(latest["low"])) * 100, 2)
    summary = {
        "period": period,
        "latest_time": latest.get("time"),
        "latest_label": latest.get("label"),
        "close": close,
        "open": latest.get("open"),
        "high": latest.get("high"),
        "low": latest.get("low"),
        "volume": latest.get("volume"),
        "period_high": period_high,
        "period_low": period_low,
        "previous_high": previous_high,
        "breakout": breakout,
        "day_range_position_pct": day_range_position,
        "candle_count": len(candles),
    }
    for window in MA_WINDOWS:
        summary[f"ma{window}"] = latest.get(f"ma{window}")
    return summary


def _fetch_chart_rows(
    client: KiwoomRestClient,
    api_id: str,
    body: dict[str, Any],
    *,
    raw_limit: int,
) -> tuple[list[Any], TRCallResult]:
    rows: list[Any] = []
    cont_yn = "N"
    next_key = ""
    last_result: TRCallResult | None = None
    page_limit = max(1, min(MAX_CHART_PAGES, (raw_limit // 240) + 3))
    for _ in range(page_limit):
        result = call_market_tr(client, api_id, body, cont_yn=cont_yn, next_key=next_key)
        last_result = result
        rows.extend(result.rows)
        if len(rows) >= raw_limit:
            break
        if result.cont_yn != "Y" or not result.next_key:
            break
        cont_yn = "Y"
        next_key = result.next_key
    if last_result is None:
        raise RuntimeError("차트 조회 결과가 없습니다.")
    trimmed_rows = rows[:raw_limit]
    last_result.rows = trimmed_rows
    last_result.row_count = len(trimmed_rows)
    return trimmed_rows, last_result


def fetch_kiwoom_chart_bundle(
    symbol: str,
    *,
    client: KiwoomRestClient | None = None,
    periods: Iterable[str] = ("minute", "daily", "weekly", "monthly", "yearly"),
    minute_scope: str = "5",
    daily_scope: str = "1",
    chart_venue: str = "SOR",
    base_dt: str | None = None,
    max_candles: Any = None,
) -> dict[str, Any]:
    """Kiwoom chart TR 원자료를 UI용 캔들 묶음으로 변환한다."""

    client = client or build_kiwoom_data_client()
    minute_scope = normalize_minute_scope(minute_scope)
    daily_scope = normalize_daily_scope(daily_scope)
    chart_venue = normalize_chart_venue(chart_venue)
    query_symbol = build_venue_item(symbol, chart_venue)
    base_dt = base_dt or _today_kst()
    collected_at = _now_kst_iso()
    requested_candles = normalize_chart_candle_limit(max_candles)
    warnings: list[str] = []
    result_periods: dict[str, Any] = {}

    for period in periods:
        spec = CHART_PERIODS.get(str(period))
        if not spec:
            continue
        api_id = str(spec["api_id"])
        if period == "minute":
            body = {"stk_cd": query_symbol, "tic_scope": str(minute_scope), "upd_stkpc_tp": "1"}
        else:
            body = {"stk_cd": query_symbol, "base_dt": base_dt, "upd_stkpc_tp": "1"}
        try:
            default_raw_limit = int(spec.get("limit") or 120)
            group_size = int(daily_scope) if period == "daily" else 1
            requested_raw_limit = (requested_candles or 0) * max(1, group_size)
            raw_limit = min(MAX_CHART_RAW_ROWS, max(default_raw_limit, requested_raw_limit))
            raw_rows, tr_result = _fetch_chart_rows(client, api_id, body, raw_limit=raw_limit)
        except Exception as exc:  # pragma: no cover - live API/rate-limit dependent
            warnings.append(f"{api_id} 차트 조회 실패: {type(exc).__name__}: {exc}")
            continue

        candles = [
            candle
            for row in raw_rows
            if isinstance(row, Mapping)
            for candle in [_normalize_candle(row, period=period)]
            if candle is not None
        ]
        candles.sort(key=lambda item: str(item.get("time") or ""))
        _repair_bad_wicks(candles, period=period)
        if period == "daily":
            candles = _aggregate_candles(candles, int(daily_scope))
        _attach_indicators(candles)
        result_periods[period] = {
            "api_id": api_id,
            "label": f"{minute_scope}분봉" if period == "minute" else (f"{daily_scope}일봉" if period == "daily" else spec["label"]),
            "scope": minute_scope if period == "minute" else (daily_scope if period == "daily" else None),
            "status": tr_result.status,
            "row_count": tr_result.row_count,
            "collected_at": tr_result.collected_at,
            "candles": candles,
            "summary": _summary(candles, period=period),
        }

    return {
        "source": "kiwoom_chart",
        "symbol": symbol,
        "query_symbol": query_symbol,
        "chart_venue": chart_venue,
        "base_dt": base_dt,
        "minute_scope": minute_scope,
        "daily_scope": daily_scope,
        "default_period": "daily" if "daily" in result_periods else next(iter(result_periods), ""),
        "periods": result_periods,
        "warnings": warnings,
        "collected_at": collected_at,
    }


__all__ = [
    "ALLOWED_CHART_VENUES",
    "ALLOWED_DAILY_SCOPES",
    "ALLOWED_MINUTE_SCOPES",
    "CHART_PERIODS",
    "MA_WINDOWS",
    "fetch_kiwoom_chart_bundle",
    "normalize_chart_candle_limit",
    "normalize_chart_venue",
    "normalize_daily_scope",
    "normalize_minute_scope",
]
