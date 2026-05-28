from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any, Iterable

try:
    from ..flow.common import normalize_krx_code
except ImportError:  # direct script execution
    from kr.flow.common import normalize_krx_code


MOCK_WEBSOCKET_URL = "wss://mockapi.kiwoom.com:10000/api/dostk/websocket"
PROD_WEBSOCKET_URL = "wss://api.kiwoom.com:10000/api/dostk/websocket"
VENUE_SUFFIXES = {"KRX": "", "NXT": "_NX", "SOR": "_AL"}
SUFFIX_VENUES = {"_NX": "NXT", "_AL": "SOR"}


def get_websocket_url(env: str = "mock") -> str:
    normalized = str(env or "mock").strip().lower()
    if normalized in {"prod", "production", "real", "live"}:
        return PROD_WEBSOCKET_URL
    return MOCK_WEBSOCKET_URL


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def split_realtime_item(item: Any) -> tuple[str, str, str]:
    """거래소 접미가 붙은 실시간 item을 base code/venue/raw item으로 나눈다.

    Kiwoom WebSocket은 KRX `005930`, NXT `005930_NX`, SOR `005930_AL`
    형식을 모두 받을 수 있으므로 UI 쪽에서 venue를 잃지 않게 보존한다.
    """

    raw = str(item or "").strip()
    code = normalize_krx_code(raw)
    upper = code.upper()
    for suffix, venue in SUFFIX_VENUES.items():
        if upper.endswith(suffix):
            return upper[: -len(suffix)], venue, upper
    return code, "KRX", code


def build_venue_item(symbol: Any, venue: str = "KRX") -> str:
    base, _, _ = split_realtime_item(symbol)
    normalized_venue = str(venue or "KRX").strip().upper()
    if normalized_venue not in VENUE_SUFFIXES:
        raise ValueError(f"unsupported Kiwoom venue: {venue}")
    return f"{base}{VENUE_SUFFIXES[normalized_venue]}" if base else ""


def _codes(symbols: Iterable[Any], *, venue: str | None = None) -> list[str]:
    if venue is not None:
        return [code for code in dict.fromkeys(build_venue_item(symbol, venue) for symbol in symbols or []) if code]
    return [raw for _, _, raw in dict.fromkeys(split_realtime_item(symbol) for symbol in symbols or []) if raw]


def build_register_message(
    symbols: Iterable[Any],
    types: Iterable[str] = ("0B", "0D", "0w"),
    group_no: str = "1",
    refresh: str = "1",
    venue: str | None = None,
) -> dict[str, Any]:
    return {
        "trnm": "REG",
        "grp_no": str(group_no),
        "refresh": str(refresh),
        "data": [{"item": _codes(symbols, venue=venue), "type": [str(t) for t in types]}],
    }


def build_venue_register_message(
    symbols: Iterable[Any],
    venues: Iterable[str] = ("SOR", "NXT", "KRX"),
    types: Iterable[str] = ("0B", "0D"),
    group_no: str = "1",
    refresh: str = "1",
) -> dict[str, Any]:
    items: list[str] = []
    for venue in venues:
        items.extend(_codes(symbols, venue=str(venue)))
    return {
        "trnm": "REG",
        "grp_no": str(group_no),
        "refresh": str(refresh),
        "data": [{"item": list(dict.fromkeys(items)), "type": [str(t) for t in types]}],
    }


def build_remove_message(
    symbols: Iterable[Any],
    types: Iterable[str] = ("0B", "0D", "0w"),
    group_no: str = "1",
    venue: str | None = None,
) -> dict[str, Any]:
    return {
        "trnm": "REMOVE",
        "grp_no": str(group_no),
        "data": [{"item": _codes(symbols, venue=venue), "type": [str(t) for t in types]}],
    }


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
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    sign = -1 if text.startswith("-") else 1
    text = text.lstrip("+-")
    try:
        number = float(text) * sign
    except ValueError:
        return None
    return abs(number) if absolute else number


def _event_base(item: dict[str, Any], source_type: str, collected_at: str) -> dict[str, Any]:
    code, venue, raw_item = split_realtime_item(item.get("item") or item.get("code") or item.get("stk_cd"))
    return {
        "code": code,
        "item": raw_item,
        "venue": venue,
        "source": "kiwoom_websocket",
        "source_type": source_type,
        "collected_at": collected_at,
    }


def _normalize_tick(item: dict[str, Any], values: dict[str, Any], collected_at: str) -> dict[str, Any]:
    event = _event_base(item, "0B", collected_at)
    event.update(
        {
            "event": "stock_tick",
            "time": values.get("20"),
            "current_price": _to_int(values.get("10"), absolute=True),
            "change_value": _to_int(values.get("11")),
            "change_pct": _to_float(values.get("12")),
            "accumulated_volume": _to_int(values.get("13"), absolute=True),
            "accumulated_trading_value": _to_int(values.get("14"), absolute=True),
            "execution_strength": _to_float(values.get("228"), absolute=True),
            "instant_trading_value": _to_int(values.get("1313"), absolute=True),
            "net_buy_execution_quantity": _to_int(values.get("1314")),
        }
    )
    return event


def _normalize_orderbook(item: dict[str, Any], values: dict[str, Any], collected_at: str) -> dict[str, Any]:
    event = _event_base(item, "0D", collected_at)
    event.update(
        {
            "event": "orderbook",
            "time": values.get("21"),
            "best_ask": _to_int(values.get("41"), absolute=True),
            "best_bid": _to_int(values.get("51"), absolute=True),
            "best_ask_volume": _to_int(values.get("61"), absolute=True),
            "best_bid_volume": _to_int(values.get("71"), absolute=True),
            "total_ask_volume": _to_int(values.get("121"), absolute=True),
            "total_bid_volume": _to_int(values.get("125"), absolute=True),
            "net_bid_volume": _to_int(values.get("128")),
            "bid_volume_ratio": _to_float(values.get("129"), absolute=True),
        }
    )
    return event


def _normalize_program(item: dict[str, Any], values: dict[str, Any], collected_at: str) -> dict[str, Any]:
    event = _event_base(item, "0w", collected_at)
    event.update(
        {
            "event": "program_trading",
            "time": values.get("20"),
            "current_price": _to_int(values.get("10"), absolute=True),
            "change_pct": _to_float(values.get("12")),
            "program_sell_quantity": _to_int(values.get("202"), absolute=True),
            "program_sell_amount": _to_int(values.get("204"), absolute=True),
            "program_buy_quantity": _to_int(values.get("206"), absolute=True),
            "program_buy_amount": _to_int(values.get("208"), absolute=True),
            "program_net_buy_quantity": _to_int(values.get("210")),
            "program_net_buy_amount": _to_int(values.get("212")),
        }
    )
    return event


def normalize_realtime_message(message: dict[str, Any], collected_at: str | None = None) -> list[dict[str, Any]]:
    collected_at = collected_at or _now_iso()
    raw_items = message.get("data") if isinstance(message, dict) else []
    if isinstance(raw_items, dict):
        raw_items = [raw_items]
    events: list[dict[str, Any]] = []
    for item in raw_items or []:
        if not isinstance(item, dict):
            continue
        source_type = str(item.get("type") or item.get("tr_cd") or item.get("source_type") or "")
        values = item.get("values") or item.get("value") or item.get("data") or {}
        if not isinstance(values, dict):
            continue
        if source_type == "0B":
            events.append(_normalize_tick(item, values, collected_at))
        elif source_type == "0D":
            events.append(_normalize_orderbook(item, values, collected_at))
        elif source_type == "0w":
            events.append(_normalize_program(item, values, collected_at))
        else:
            unknown = _event_base(item, source_type, collected_at)
            unknown.update({"event": "unknown", "values": values})
            events.append(unknown)
    return events


async def fetch_program_realtime_event_async(
    client: Any,
    symbol: Any,
    *,
    timeout_seconds: float = 3.0,
    group_no: str = "91",
    venue: str = "KRX",
) -> dict[str, Any]:
    """WebSocket 0w 종목프로그램매매 event를 1건 수신한다."""

    import websockets

    code, _, _ = split_realtime_item(symbol)
    if not code:
        return {}
    timeout_seconds = max(float(timeout_seconds or 0), 0.1)
    token = client.get_token()
    url = getattr(getattr(client, "config", None), "websocket_url", None)
    if not url:
        env = getattr(getattr(client, "config", None), "normalized_env", "mock")
        url = get_websocket_url(env)

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    async with websockets.connect(url, ping_interval=None, close_timeout=1) as websocket:
        await websocket.send(json.dumps({"trnm": "LOGIN", "token": token}, ensure_ascii=False))
        registered = False
        while loop.time() < deadline:
            remaining = max(deadline - loop.time(), 0.1)
            try:
                raw = await asyncio.wait_for(websocket.recv(), timeout=remaining)
            except asyncio.TimeoutError:
                break
            try:
                message = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                continue

            trnm = str(message.get("trnm") or "")
            if trnm == "PING":
                await websocket.send(raw if isinstance(raw, str) else json.dumps(message, ensure_ascii=False))
                continue
            if trnm == "LOGIN":
                if int(message.get("return_code") or 0) != 0:
                    raise RuntimeError(message.get("return_msg") or "Kiwoom WebSocket LOGIN failed")
                await websocket.send(
                    json.dumps(
                        build_register_message([code], types=["0w"], group_no=group_no, refresh="1", venue=venue),
                        ensure_ascii=False,
                    )
                )
                registered = True
                continue
            if trnm == "REG" and not registered:
                continue

            for event in normalize_realtime_message(message):
                if event.get("event") == "program_trading" and event.get("code") == code:
                    event["realtime"] = True
                    event["basis"] = "WebSocket 0w"
                    return event
    return {}


def fetch_program_realtime_event(
    client: Any,
    symbol: Any,
    *,
    timeout_seconds: float = 3.0,
    group_no: str = "91",
    venue: str = "KRX",
) -> dict[str, Any]:
    """동기 코드에서 WebSocket 0w 프로그램 수급 1건을 가져온다."""

    return asyncio.run(
        fetch_program_realtime_event_async(
            client,
            symbol,
            timeout_seconds=timeout_seconds,
            group_no=group_no,
            venue=venue,
        )
    )
