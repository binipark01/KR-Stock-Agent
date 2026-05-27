from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

try:
    from .api_catalog import get_tr
    from .client import KiwoomRestClient, build_kiwoom_data_client
    from .realtime import build_venue_item, split_realtime_item
except ImportError:  # direct script execution
    from kr.kiwoom.api_catalog import get_tr
    from kr.kiwoom.client import KiwoomRestClient, build_kiwoom_data_client
    from kr.kiwoom.realtime import build_venue_item, split_realtime_item


DEFAULT_VENUES = ("SOR",)


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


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


def _to_float(value: Any, *, absolute: bool = False) -> float | None:
    if value in (None, ""):
        return None
    text = str(value).strip().replace(",", "").replace("%", "")
    if not text:
        return None
    sign = -1 if text.startswith("-") else 1
    text = text.lstrip("+-")
    try:
        number = float(text) * sign
    except ValueError:
        return None
    return abs(number) if absolute else number


def _is_success(data: dict[str, Any]) -> bool:
    code = str(data.get("return_code") if data.get("return_code") is not None else "0")
    return code in {"0", ""}


def _orderbook_summary(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "time": data.get("bid_req_base_tm"),
        "best_ask": _to_int(data.get("sel_fpr_bid"), absolute=True),
        "best_bid": _to_int(data.get("buy_fpr_bid"), absolute=True),
        "best_ask_volume": _to_int(data.get("sel_fpr_req"), absolute=True),
        "best_bid_volume": _to_int(data.get("buy_fpr_req"), absolute=True),
        "raw": data,
    }


def _quote_from_basic(
    *,
    symbol: Any,
    venue: str,
    item_code: str,
    basic: dict[str, Any],
    orderbook: dict[str, Any] | None,
    collected_at: str,
) -> dict[str, Any]:
    base_code, resolved_venue, raw_item = split_realtime_item(item_code)
    return {
        "source": "kiwoom_rest",
        "source_type": "ka10001",
        "symbol": base_code,
        "item": raw_item,
        "venue": resolved_venue or venue,
        "name": basic.get("stk_nm"),
        "current_price": _to_int(basic.get("cur_prc"), absolute=True),
        "change_value": _to_int(basic.get("pred_pre")),
        "change_pct": _to_float(basic.get("flu_rt")),
        "base_price": _to_int(basic.get("base_pric"), absolute=True),
        "open_price": _to_int(basic.get("open_pric"), absolute=True),
        "high_price": _to_int(basic.get("high_pric"), absolute=True),
        "low_price": _to_int(basic.get("low_pric"), absolute=True),
        "input_symbol": str(symbol),
        "collected_at": collected_at,
        "orderbook": orderbook or {},
        "raw_basic": basic,
    }


def fetch_kiwoom_venue_quote_bundle(
    symbol: str,
    *,
    client: KiwoomRestClient | None = None,
    venues: Iterable[str] = DEFAULT_VENUES,
    include_orderbook: bool = True,
) -> dict[str, Any]:
    """Kiwoom 국내주식 시세를 SOR 기준 코드로 조회한다.

    SOR는 Kiwoom의 거래소별 종목코드 접미 `_AL`를 붙여서 조회한다.
    주문 API는 호출하지 않고 `ka10001`/`ka10004` 조회만 사용한다.
    """

    client = client or build_kiwoom_data_client()
    collected_at = _now_iso()
    basic_tr = get_tr("ka10001")
    orderbook_tr = get_tr("ka10004")
    quotes: list[dict[str, Any]] = []
    warnings: list[str] = []

    for venue in venues:
        venue_name = str(venue or "KRX").strip().upper()
        item_code = build_venue_item(symbol, venue_name)
        if not item_code:
            warnings.append(f"{venue_name} 거래소별 종목코드 생성 실패")
            continue

        try:
            basic = client.post_tr("ka10001", basic_tr.endpoint, {"stk_cd": item_code}).data
        except Exception as exc:  # pragma: no cover - 외부 API 의존
            warnings.append(f"Kiwoom {venue_name} ka10001 실패: {exc}")
            continue
        if not _is_success(basic):
            warnings.append(f"Kiwoom {venue_name} ka10001 응답 오류: {basic.get('return_msg') or basic.get('return_code')}")
            continue

        orderbook = {}
        if include_orderbook:
            try:
                orderbook_data = client.post_tr("ka10004", orderbook_tr.endpoint, {"stk_cd": item_code}).data
                if _is_success(orderbook_data):
                    orderbook = _orderbook_summary(orderbook_data)
                else:
                    warnings.append(f"Kiwoom {venue_name} ka10004 응답 오류: {orderbook_data.get('return_msg') or orderbook_data.get('return_code')}")
            except Exception as exc:  # pragma: no cover - 외부 API 의존
                warnings.append(f"Kiwoom {venue_name} ka10004 실패: {exc}")

        quote = _quote_from_basic(
            symbol=symbol,
            venue=venue_name,
            item_code=item_code,
            basic=basic,
            orderbook=orderbook,
            collected_at=collected_at,
        )
        if quote.get("current_price") is not None:
            quotes.append(quote)
        else:
            warnings.append(f"Kiwoom {venue_name} 현재가 없음")

    best = quotes[0] if quotes else {}
    return {
        "source": "kiwoom_venue_quote",
        "preferred_venues": [str(venue).strip().upper() for venue in venues],
        "symbol": split_realtime_item(symbol)[0],
        "best": best,
        "quotes": quotes,
        "warnings": warnings,
        "collected_at": collected_at,
    }


__all__ = ["DEFAULT_VENUES", "fetch_kiwoom_venue_quote_bundle"]
