"""Per-symbol KRX supply/demand snapshot backed by Kiwoom official REST TRs.

This module deliberately treats ranking TRs as candidate discovery only. For a
specific symbol, it validates dated institution/foreign/program flows through
symbol-level TRs such as ka10009, ka10045 and ka90013.
"""

from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

try:
    from ..kiwoom.collectors import TRCallResult, call_market_tr
    from ..kiwoom.realtime import fetch_program_realtime_event
except ImportError:  # direct script execution via src/main.py
    from kr.kiwoom.collectors import TRCallResult, call_market_tr
    from kr.kiwoom.realtime import fetch_program_realtime_event

KST = timezone(timedelta(hours=9))
MATERIAL_QTY = 10_000
MATERIAL_AMOUNT = 100_000
KA10066_CACHE_TTL_SECONDS = 30
STOCK_LIST_CACHE_TTL_SECONDS = 60 * 60 * 6
_KA10066_PAGE_CACHE: dict[tuple[str, str, str, str, str], tuple[float, TRCallResult]] = {}
_STOCK_LIST_CACHE: dict[tuple[str, str], tuple[float, list[dict[str, str]]]] = {}


def today_kst() -> str:
    return datetime.now(KST).strftime("%Y%m%d")


def _is_after_close_investor_table_time() -> bool:
    """ka10066은 장마감후 투자자별 TR이므로 장중 실시간 수급처럼 쓰지 않는다."""

    return datetime.now(KST).time() >= datetime.strptime("15:40:00", "%H:%M:%S").time()


def _is_before_regular_open_time() -> bool:
    """장 시작 전에는 Kiwoom 당일 수급 row가 아직 전일로 내려올 수 있다."""

    return datetime.now(KST).time() < datetime.strptime("09:00:00", "%H:%M:%S").time()


def _is_weekend_yyyymmdd(value: str) -> bool:
    try:
        return datetime.strptime(value, "%Y%m%d").weekday() >= 5
    except ValueError:
        return False


def _is_prior_date(row_date: str, requested_date: str) -> bool:
    return bool(row_date and requested_date and len(row_date) == 8 and len(requested_date) == 8 and row_date < requested_date)


def _program_ws_timeout_seconds() -> float:
    try:
        return max(float(os.environ.get("KR_STOCK_PROGRAM_WS_TIMEOUT") or "8.0"), 0.1)
    except ValueError:
        return 8.0


def _program_symbol_venue() -> str:
    value = str(os.environ.get("KR_STOCK_PROGRAM_SYMBOL_VENUE") or "ALL").strip().upper()
    if value in {"KRX", "1"}:
        return "KRX"
    if value in {"ALL", "SOR", "통합", "3"}:
        return "ALL"
    return "NXT"


def _program_symbol_code(code: str) -> tuple[str, str]:
    venue = _program_symbol_venue()
    if venue == "NXT":
        return f"{code}_NX", venue
    if venue == "ALL":
        return f"{code}_AL", venue
    return code, venue


def _days_before(yyyymmdd: str, days: int) -> str:
    dt = datetime.strptime(yyyymmdd, "%Y%m%d") - timedelta(days=days)
    return dt.strftime("%Y%m%d")


def _clean_code(value: Any) -> str:
    code = str(value or "").strip().upper()
    if code.startswith("A") and len(code) == 7:
        code = code[1:]
    if code.endswith(".KS") or code.endswith(".KQ"):
        code = code[:6]
    return code.zfill(6) if code.isdigit() and len(code) <= 6 else code


def _to_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    text = str(value).strip().replace(",", "")
    sign = -1 if text.startswith("-") else 1
    text = text.replace("+", "").replace("-", "")
    try:
        return sign * int(float(text))
    except (TypeError, ValueError):
        return None


def _first_text(row: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = row.get(key)
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _first_row(result: TRCallResult) -> Mapping[str, Any]:
    return result.rows[0] if result.rows and isinstance(result.rows[0], Mapping) else {}


def _row_code(value: Any) -> str:
    code = str(value or "").strip().upper()
    if code.startswith("A") and len(code) >= 7:
        code = code[1:]
    if "_" in code:
        code = code.split("_", 1)[0]
    if code.endswith(".KS") or code.endswith(".KQ"):
        code = code[:6]
    return code


def _find_symbol_row(rows: list[Any], code: str) -> Mapping[str, Any]:
    target = _row_code(code)
    for row in rows:
        if isinstance(row, Mapping) and _row_code(row.get("stk_cd")) == target:
            return row
    return {}


def _latest_dated_row(rows: list[Any], requested_date: str) -> tuple[Mapping[str, Any], str, bool]:
    dict_rows = [row for row in rows if isinstance(row, Mapping)]
    for row in dict_rows:
        dt = str(row.get("dt") or row.get("date") or "")
        if dt == requested_date:
            return row, dt, True
    if dict_rows:
        row = dict_rows[0]
        dt = str(row.get("dt") or row.get("date") or "")
        return row, dt, False
    return {}, "", False


def _market_kind(result: TRCallResult) -> dict[str, Any]:
    return {
        "api_id": result.api_id,
        "status": result.status,
        "return_code": result.return_code,
        "return_msg": result.return_msg,
        "row_count": result.row_count,
        "collected_at": result.collected_at,
    }


def _stock_list_cache_key(client: Any) -> tuple[str, str]:
    config = getattr(client, "config", None)
    return (str(getattr(config, "normalized_env", "unknown")), str(getattr(config, "rest_base_url", "")))


def _fetch_stock_list_rows(client: Any) -> list[dict[str, str]]:
    key = _stock_list_cache_key(client)
    now = time.monotonic()
    cached = _STOCK_LIST_CACHE.get(key)
    if cached and now - cached[0] <= STOCK_LIST_CACHE_TTL_SECONDS:
        return list(cached[1])

    rows: list[dict[str, str]] = []
    for market in ("0", "10"):
        result = call_market_tr(client, "ka10099", {"mrkt_tp": market})
        for row in result.rows:
            if not isinstance(row, Mapping):
                continue
            code = _clean_code(_first_text(row, "code", "stk_cd", "stk_code", "symbol", "종목코드"))
            name = _first_text(row, "name", "stk_nm", "stk_name", "종목명", "kor_name")
            if code and name:
                rows.append({"code": code, "name": name, "market": market})
    _STOCK_LIST_CACHE[key] = (now, rows)
    return list(rows)


def _common_stock_name_for_preferred(name: str) -> str:
    text = str(name or "").strip()
    return re.sub(r"(?:\d*우B?|우)$", "", text).strip()


def _resolve_common_stock_for_preferred(client: Any, code: str) -> dict[str, str]:
    clean_code = _clean_code(code)
    if not clean_code:
        return {}
    try:
        rows = _fetch_stock_list_rows(client)
    except Exception:
        return {}
    current = next((row for row in rows if row.get("code") == clean_code), {})
    name = str(current.get("name") or "").strip()
    common_name = _common_stock_name_for_preferred(name)
    if not name or not common_name or common_name == name:
        return {}
    for row in rows:
        if row.get("name") == common_name and row.get("code") != clean_code:
            return {"code": str(row.get("code") or ""), "name": common_name, "preferred_name": name}
    return {}


def _program_values(row: Mapping[str, Any]) -> list[int]:
    values: list[int] = []
    for key in ("prm_sell_qty", "prm_buy_qty", "prm_netprps_qty", "prm_sell_amt", "prm_buy_amt", "prm_netprps_amt"):
        value = _to_int(row.get(key))
        if value is not None:
            values.append(value)
    return values


def _program_row_has_program_values(row: Mapping[str, Any]) -> bool:
    return any(value != 0 for value in _program_values(row))


def _program_row_is_zero_or_empty(row: Mapping[str, Any]) -> bool:
    values = _program_values(row)
    return not values or all(value == 0 for value in values)


def _first_page_collected_at(call_meta: Mapping[str, Any]) -> str:
    pages = call_meta.get("pages")
    if isinstance(pages, list):
        for page in pages:
            if isinstance(page, Mapping) and page.get("collected_at"):
                return str(page.get("collected_at"))
    return str(call_meta.get("collected_at") or "")


def _flow_meta(
    *,
    source: str,
    basis: str,
    collected_at: str = "",
    data_date: str = "",
    time_value: str = "",
    realtime: bool = False,
    note: str = "",
) -> dict[str, Any]:
    return {
        "source": source,
        "basis": basis,
        "collected_at": collected_at,
        "data_date": data_date,
        "time": time_value,
        "realtime": realtime,
        "note": note,
    }


def _material(value: int | None, amount: int | None = None) -> bool:
    qty_ok = value is not None and abs(value) >= MATERIAL_QTY
    amt_ok = amount is not None and abs(amount) >= MATERIAL_AMOUNT
    return qty_ok or amt_ok


def _call_ka10066_page(client: Any, *, amt_qty_tp: str, cont_yn: str, next_key: str) -> TRCallResult:
    config = getattr(client, "config", None)
    env = str(getattr(config, "normalized_env", "unknown"))
    base_url = str(getattr(config, "rest_base_url", ""))
    key = (env, base_url, amt_qty_tp, cont_yn, next_key)
    now = time.monotonic()
    cached = _KA10066_PAGE_CACHE.get(key)
    if cached and now - cached[0] <= KA10066_CACHE_TTL_SECONDS:
        return cached[1]

    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            result = call_market_tr(
                client,
                "ka10066",
                {"mrkt_tp": "000", "amt_qty_tp": amt_qty_tp, "trde_tp": "0", "stex_tp": "1"},
                cont_yn=cont_yn,
                next_key=next_key,
            )
            _KA10066_PAGE_CACHE[key] = (time.monotonic(), result)
            return result
        except Exception as exc:  # pragma: no cover - live API/rate-limit dependent
            last_exc = exc
            if "429" not in str(exc):
                raise
            if attempt == 2:
                break
            time.sleep(0.7 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def _current_session_investor_row(
    client: Any,
    code: str,
    *,
    amt_qty_tp: str,
    max_pages: int = 20,
) -> tuple[Mapping[str, Any], dict[str, Any]]:
    """Find one symbol in ka10066 latest investor rows.

    Kiwoom ka10045 currently confirms institution quantity well, but its
    for_daly_nettrde_qty can be 0 even when the after-close investor table has
    non-zero foreign flow. ka10066 exposes both 기관계(orgn) and 외국인
    (frgnr_invsr) per symbol. It is still a REST snapshot row, not a streaming
    WebSocket feed.
    """

    pages: list[dict[str, Any]] = []
    cont_yn = "N"
    next_key = ""
    rows_seen = 0
    found: Mapping[str, Any] = {}

    for _ in range(max_pages):
        result = _call_ka10066_page(client, amt_qty_tp=amt_qty_tp, cont_yn=cont_yn, next_key=next_key)
        rows_seen += result.row_count
        page_meta = _market_kind(result)
        page_meta["rows_seen"] = rows_seen
        page_meta["cont_yn"] = result.cont_yn
        page_meta["next_key"] = bool(result.next_key)
        pages.append(page_meta)

        found = _find_symbol_row(result.rows, code)
        if found:
            break
        if result.cont_yn != "Y" or not result.next_key:
            break
        cont_yn = "Y"
        next_key = result.next_key

    return found, {"api_id": "ka10066", "amt_qty_tp": amt_qty_tp, "pages": pages, "rows_seen": rows_seen, "found": bool(found)}


def _call_ka10059(client: Any, code: str, requested_date: str, *, amt_qty_tp: str) -> TRCallResult:
    return call_market_tr(
        client,
        "ka10059",
        {"dt": requested_date, "stk_cd": code, "amt_qty_tp": amt_qty_tp, "trde_tp": "0", "unit_tp": "1"},
    )


def _classify(snapshot: dict[str, Any]) -> str:
    if not snapshot.get("is_today_confirmed"):
        return "기준일미확인"
    inst = snapshot.get("institution_net_buy_qty")
    foreign = snapshot.get("foreign_net_buy_qty")
    program = snapshot.get("program_net_buy_qty")
    if inst is not None and inst < 0 and _material(inst):
        return "기관매도"
    if program is not None and program < 0 and _material(program):
        return "프로그램매도"
    if inst is not None and inst > 0 and foreign is not None and foreign > 0 and (program is None or program >= 0):
        return "동반순매수"
    if inst is not None and inst > 0 and _material(inst):
        return "기관순매수"
    return "관찰"


def build_krx_symbol_flow_snapshot_v2(client: Any, symbol: str, *, as_of_date: str | None = None, lookback_days: int = 21) -> dict[str, Any]:
    requested_date = as_of_date or today_kst()
    current_kst_date = today_kst()
    is_non_trading_requested_date = _is_weekend_yyyymmdd(requested_date)
    is_before_open = _is_before_regular_open_time()
    allow_previous_session_fallback = requested_date == current_kst_date and (is_before_open or is_non_trading_requested_date)
    previous_session_fallback_reason = "휴장일" if is_non_trading_requested_date else "장 시작 전"
    previous_session_fallback = False
    code = _clean_code(symbol)
    warnings: list[str] = []
    calls: dict[str, dict[str, Any]] = {}
    data_dates: dict[str, str] = {}

    institution_scalar = call_market_tr(client, "ka10009", {"stk_cd": code})
    calls["institution_scalar"] = _market_kind(institution_scalar)
    scalar_date = str(institution_scalar.data.get("date") or "")
    if scalar_date:
        data_dates["ka10009"] = scalar_date

    institution_trend = call_market_tr(
        client,
        "ka10045",
        {
            "stk_cd": code,
            "strt_dt": _days_before(requested_date, lookback_days),
            "end_dt": requested_date,
            "orgn_prsm_unp_tp": "1",
            "for_prsm_unp_tp": "1",
        },
    )
    calls["institution_trend"] = _market_kind(institution_trend)
    trend_row, trend_date, trend_is_requested = _latest_dated_row(institution_trend.rows, requested_date)
    if trend_date:
        data_dates["ka10045"] = trend_date

    program_realtime_event: Mapping[str, Any] = {}
    program_symbol_cd, program_venue = _program_symbol_code(code)
    program_source_kind = "ka90013"
    program_reference: dict[str, str] = {}

    if requested_date == today_kst() and str(os.environ.get("KR_STOCK_PROGRAM_USE_WEBSOCKET_0W") or "").strip().lower() in {"1", "true", "yes", "on"}:
        try:
            program_realtime_event = fetch_program_realtime_event(
                client,
                program_symbol_cd,
                timeout_seconds=_program_ws_timeout_seconds(),
                venue=program_venue if program_venue != "ALL" else "SOR",
            )
        except Exception as exc:  # pragma: no cover - WebSocket/장중 환경 의존
            warnings.append(f"프로그램 WebSocket 0w 실시간 수신 실패: {type(exc).__name__}: {exc}")

    if program_realtime_event:
        program_source_kind = "websocket_0w"
        program_row_date = requested_date
        calls["program_realtime"] = {
            "api_id": "websocket_0w",
            "source": program_realtime_event.get("source"),
            "source_type": program_realtime_event.get("source_type"),
            "stk_cd": program_symbol_cd,
            "venue": program_venue,
            "collected_at": program_realtime_event.get("collected_at"),
        }
        program_row = {
            "tm": program_realtime_event.get("time"),
            "cur_prc": program_realtime_event.get("current_price"),
            "flu_rt": program_realtime_event.get("change_pct"),
            "prm_sell_amt": program_realtime_event.get("program_sell_amount"),
            "prm_buy_amt": program_realtime_event.get("program_buy_amount"),
            "prm_netprps_amt": program_realtime_event.get("program_net_buy_amount"),
            "prm_sell_qty": program_realtime_event.get("program_sell_quantity"),
            "prm_buy_qty": program_realtime_event.get("program_buy_quantity"),
            "prm_netprps_qty": program_realtime_event.get("program_net_buy_quantity"),
            "stex_tp": program_realtime_event.get("venue") or program_venue,
            "stk_cd": program_symbol_cd,
            "source": "websocket_0w",
        }
    else:
        program_trend = call_market_tr(client, "ka90013", {"amt_qty_tp": "2", "stk_cd": program_symbol_cd, "date": requested_date})
        calls["program_trend"] = {**_market_kind(program_trend), "stk_cd": program_symbol_cd, "venue": program_venue}
        program_row, program_row_date, program_is_requested = _latest_dated_row(program_trend.rows, requested_date)
        if program_row_date:
            data_dates[f"{program_source_kind}_{program_venue.lower()}_date"] = str(program_row_date)
        if program_row and not program_is_requested:
            if allow_previous_session_fallback and _is_prior_date(program_row_date, requested_date):
                previous_session_fallback = True
                warnings.append(f"{previous_session_fallback_reason}이라 requested_date={requested_date} 대신 ka90013 최신 완료 거래일 row={program_row_date}를 사용")
            else:
                warnings.append(f"ka90013 프로그램 row가 requested_date={requested_date}와 다름: {program_row_date}")
        if _program_row_is_zero_or_empty(program_row):
            common_stock = _resolve_common_stock_for_preferred(client, code)
            common_code = common_stock.get("code")
            if common_code:
                common_program_symbol_cd, common_program_venue = _program_symbol_code(common_code)
                try:
                    common_program_trend = call_market_tr(
                        client,
                        "ka90013",
                        {"amt_qty_tp": "2", "stk_cd": common_program_symbol_cd, "date": requested_date},
                    )
                    common_program_row, common_program_row_date, common_program_is_requested = _latest_dated_row(common_program_trend.rows, requested_date)
                    calls["program_trend_common_stock"] = {
                        **_market_kind(common_program_trend),
                        "stk_cd": common_program_symbol_cd,
                        "venue": common_program_venue,
                        "preferred_code": code,
                        "preferred_name": common_stock.get("preferred_name") or "",
                    }
                    if _program_row_has_program_values(common_program_row):
                        program_row = common_program_row
                        program_row_date = common_program_row_date
                        program_is_requested = common_program_is_requested
                        program_symbol_cd = common_program_symbol_cd
                        program_venue = common_program_venue
                        program_reference = {
                            "reason": "preferred_common_stock_program_fallback",
                            "preferred_code": code,
                            "preferred_name": common_stock.get("preferred_name") or "",
                            "common_code": common_code,
                            "common_name": common_stock.get("name") or "",
                        }
                        if common_program_row_date:
                            data_dates[f"{program_source_kind}_{program_venue.lower()}_common_date"] = str(common_program_row_date)
                except Exception as exc:  # pragma: no cover - live API/rate-limit dependent
                    calls["program_trend_common_stock"] = {
                        "api_id": "ka90013",
                        "status": "error",
                        "error": f"{type(exc).__name__}: {exc}",
                        "stk_cd": common_program_symbol_cd,
                        "venue": common_program_venue,
                        "preferred_code": code,
                    }
    program_time_value = program_row.get("tm") or program_row.get("base_pric_tm")
    if program_time_value:
        data_dates[f"{program_source_kind}_{program_venue.lower()}_time"] = str(program_time_value)

    foreign_trend = call_market_tr(client, "ka10008", {"stk_cd": code})
    calls["foreign_trend"] = _market_kind(foreign_trend)
    foreign_row, foreign_date, _foreign_is_requested = _latest_dated_row(foreign_trend.rows, requested_date)
    if foreign_date:
        data_dates["ka10008"] = foreign_date

    ka10059_qty_row: Mapping[str, Any] = {}
    ka10059_amt_row: Mapping[str, Any] = {}
    ka10059_qty_date = ""
    ka10059_amt_date = ""
    ka10059_qty_is_requested = False
    ka10059_amt_is_requested = False

    try:
        investor_qty = _call_ka10059(client, code, requested_date, amt_qty_tp="2")
        calls["investor_by_stock_quantity"] = _market_kind(investor_qty)
        ka10059_qty_row, ka10059_qty_date, ka10059_qty_is_requested = _latest_dated_row(investor_qty.rows, requested_date)
        if ka10059_qty_date:
            data_dates["ka10059"] = ka10059_qty_date
    except Exception as exc:  # pragma: no cover - live API/rate-limit dependent
        warnings.append(f"ka10059 투자자 수량 조회 실패: {type(exc).__name__}: {exc}")

    try:
        investor_amt = _call_ka10059(client, code, requested_date, amt_qty_tp="1")
        calls["investor_by_stock_amount"] = _market_kind(investor_amt)
        ka10059_amt_row, ka10059_amt_date, ka10059_amt_is_requested = _latest_dated_row(investor_amt.rows, requested_date)
        if ka10059_amt_date:
            data_dates["ka10059_amount"] = ka10059_amt_date
    except Exception as exc:  # pragma: no cover - live API/rate-limit dependent
        warnings.append(f"ka10059 투자자 금액 조회 실패: {type(exc).__name__}: {exc}")

    ka10059_qty_latest_session = False
    ka10059_amt_latest_session = False
    if ka10059_qty_row and not ka10059_qty_is_requested:
        if allow_previous_session_fallback and _is_prior_date(ka10059_qty_date, requested_date):
            previous_session_fallback = True
            ka10059_qty_latest_session = True
            warnings.append(f"{previous_session_fallback_reason}이라 requested_date={requested_date} 대신 ka10059 수량 최신 완료 거래일 row={ka10059_qty_date}를 사용")
        else:
            warnings.append(f"ka10059 수량 row가 requested_date={requested_date}와 다름: {ka10059_qty_date}")
            ka10059_qty_row = {}
    if ka10059_amt_row and not ka10059_amt_is_requested:
        if allow_previous_session_fallback and _is_prior_date(ka10059_amt_date, requested_date):
            previous_session_fallback = True
            ka10059_amt_latest_session = True
            warnings.append(f"{previous_session_fallback_reason}이라 requested_date={requested_date} 대신 ka10059 금액 최신 완료 거래일 row={ka10059_amt_date}를 사용")
        else:
            warnings.append(f"ka10059 금액 row가 requested_date={requested_date}와 다름: {ka10059_amt_date}")
            ka10059_amt_row = {}

    current_investor_qty_row: Mapping[str, Any] = {}
    current_investor_amt_row: Mapping[str, Any] = {}
    after_close_investor_table = requested_date == current_kst_date and not is_non_trading_requested_date and _is_after_close_investor_table_time()
    if not ka10059_qty_row and after_close_investor_table:
        try:
            current_investor_qty_row, qty_call = _current_session_investor_row(client, code, amt_qty_tp="2")
            calls["current_investor_quantity"] = qty_call
            if current_investor_qty_row:
                data_dates["ka10066"] = "after-close"
        except Exception as exc:  # pragma: no cover - live API/rate-limit dependent
            warnings.append(f"ka10066 장마감후 투자자 수량 조회 실패: {type(exc).__name__}: {exc}")
        try:
            current_investor_amt_row, amt_call = _current_session_investor_row(client, code, amt_qty_tp="1")
            calls["current_investor_amount"] = amt_call
        except Exception as exc:  # pragma: no cover - live API/rate-limit dependent
            warnings.append(f"ka10066 장마감후 투자자 금액 조회 실패: {type(exc).__name__}: {exc}")
    elif requested_date == current_kst_date and not ka10059_qty_row:
        warnings.append("ka10059 당일 투자자 row가 없어 장중 개별 외국인/기관/개인 수급을 표시하지 않음")

    institution_qty = _to_int(ka10059_qty_row.get("orgn")) if ka10059_qty_row else _to_int(trend_row.get("orgn_daly_nettrde_qty"))
    foreign_qty = _to_int(ka10059_qty_row.get("frgnr_invsr")) if ka10059_qty_row else _to_int(trend_row.get("for_daly_nettrde_qty"))
    current_individual_qty = _to_int(ka10059_qty_row.get("ind_invsr")) if ka10059_qty_row else _to_int(current_investor_qty_row.get("ind_invsr"))

    current_institution_qty = _to_int(current_investor_qty_row.get("orgn"))
    current_foreign_qty = _to_int(current_investor_qty_row.get("frgnr_invsr"))
    if not ka10059_qty_row and current_institution_qty is not None:
        institution_qty = current_institution_qty
    if not ka10059_qty_row and current_foreign_qty is not None:
        if foreign_qty == 0 and current_foreign_qty != 0:
            warnings.append(
                f"ka10045 외국인 일별순매매수량이 0으로 내려왔지만 ka10066 장마감후 투자자 row 외국인={current_foreign_qty}주라 ka10066 값을 사용"
            )
        foreign_qty = current_foreign_qty

    intraday_investor_unavailable = requested_date == current_kst_date and not is_non_trading_requested_date and not ka10059_qty_row and not current_investor_qty_row
    if institution_qty is None and not intraday_investor_unavailable:
        institution_qty = _to_int(institution_scalar.data.get("orgn_daly_nettrde"))
    if foreign_qty is None and not intraday_investor_unavailable:
        foreign_qty = _to_int(institution_scalar.data.get("frgnr_daly_nettrde"))

    institution_amt = _to_int(ka10059_amt_row.get("orgn")) if ka10059_amt_row else _to_int(current_investor_amt_row.get("orgn"))
    foreign_amt = _to_int(ka10059_amt_row.get("frgnr_invsr")) if ka10059_amt_row else _to_int(current_investor_amt_row.get("frgnr_invsr"))
    individual_amt = _to_int(ka10059_amt_row.get("ind_invsr")) if ka10059_amt_row else _to_int(current_investor_amt_row.get("ind_invsr"))

    if intraday_investor_unavailable:
        institution_qty = None
        foreign_qty = None
        institution_amt = None
        foreign_amt = None
        current_individual_qty = None
        individual_amt = None

    scalar_today = scalar_date == requested_date if scalar_date else False
    is_today_confirmed = (
        ka10059_qty_is_requested
        or trend_is_requested
        or scalar_today
        or bool(current_investor_qty_row)
        or ka10059_qty_latest_session
        or ka10059_amt_latest_session
    )
    if not is_today_confirmed:
        seen = ", ".join(f"{k}={v}" for k, v in data_dates.items()) or "none"
        warnings.append(f"requested_date={requested_date} 당일 기관/외인 데이터 미확정. data_dates: {seen}")
    if institution_qty is not None and abs(institution_qty) < MATERIAL_QTY:
        warnings.append(f"기관 순매매 {institution_qty}주는 materiality threshold {MATERIAL_QTY}주 미만이라 수급 신호 근거로 사용하지 않음")

    investor_qty_collected_at = str(calls.get("investor_by_stock_quantity", {}).get("collected_at") or _first_page_collected_at(calls.get("current_investor_quantity") or {}))
    investor_amt_collected_at = str(calls.get("investor_by_stock_amount", {}).get("collected_at") or _first_page_collected_at(calls.get("current_investor_amount") or {}))
    investor_collected_at = investor_qty_collected_at or investor_amt_collected_at or calls.get("institution_trend", {}).get("collected_at", "")
    program_collected_at = str(
        calls.get("program_realtime", {}).get("collected_at")
        or calls.get("program_trend_common_stock", {}).get("collected_at")
        or calls.get("program_trend", {}).get("collected_at")
        or ""
    )

    investor_data_date = str(data_dates.get("ka10059") or data_dates.get("ka10066") or data_dates.get("ka10045") or data_dates.get("ka10009") or "")
    if ka10059_qty_row:
        investor_source = "ka10059"
        if ka10059_qty_latest_session or ka10059_amt_latest_session:
            investor_basis = f"종목별투자자기관별 최신 완료 거래일 row({investor_data_date})"
            investor_note = f"{previous_session_fallback_reason} 최신 완료 거래일 {investor_data_date} ka10059 기준 개별 외국인/기관/개인 수급"
        else:
            investor_basis = "종목별투자자기관별 당일 row"
            investor_note = "ka10059 date 기준 개별 외국인/기관/개인 수급"
    elif current_investor_qty_row:
        investor_source = "ka10066"
        investor_basis = "REST 장마감후 투자자 row"
        investor_note = "ka10066 장마감후 투자자 row 기준이며 장중 실시간 스트리밍 수급은 아님"
    elif intraday_investor_unavailable:
        investor_source = ""
        investor_basis = "장중 개별 투자자 수급 미표시"
        investor_note = "ka10059 당일 투자자 row가 없어 장중 개별 외국인/기관/개인 수급을 표시하지 않음"
    else:
        investor_source = "ka10045" if trend_row else "ka10009"
        investor_basis = "일별 수급 row"
        investor_note = "외국인/기관/개인은 Kiwoom REST 조회 기준이며 WebSocket 실시간 스트리밍 수급은 아님"

    if program_realtime_event:
        program_data_date = requested_date
        program_source = "websocket_0w"
        program_basis = f"종목시간별프로그램매매 WebSocket 0w {program_venue} event"
        program_realtime = True
        program_note = f"프로그램은 {program_symbol_cd} WebSocket 0w 실시간 수신 event 기준"
    else:
        program_data_date = str(program_row_date or requested_date)
        program_source = "ka90013"
        program_basis = f"종목일별프로그램매매추이 REST {program_venue} row({program_data_date})"
        program_realtime = False
        if program_reference:
            program_basis = (
                f"우선주 프로그램 미집계로 보통주 {program_reference.get('common_code')} "
                f"종목일별프로그램매매추이 REST {program_venue} row({program_data_date})"
            )
            program_note = (
                f"{program_reference.get('preferred_code')} {program_reference.get('preferred_name')} 프로그램 row가 0이라 "
                f"{program_reference.get('common_code')} {program_reference.get('common_name')} ka90013 row를 사용"
            )
        elif program_data_date != requested_date and allow_previous_session_fallback:
            program_note = f"{previous_session_fallback_reason} 최신 완료 거래일 {program_data_date} {program_symbol_cd} ka90013 일별 REST row 기준"
        else:
            program_note = f"프로그램은 {program_symbol_cd} ka90013 일별 REST row 기준"
    flow_freshness = {
        "program": _flow_meta(
            source=program_source,
            basis=program_basis,
            collected_at=program_collected_at,
            data_date=program_data_date,
            time_value=str(program_time_value or program_row.get("tm") or ""),
            realtime=program_realtime,
            note=program_note,
        ),
        "foreign": _flow_meta(
            source=investor_source,
            basis=investor_basis,
            collected_at=investor_collected_at,
            data_date=investor_data_date,
            realtime=False,
            note=investor_note,
        ),
        "institution": _flow_meta(
            source=investor_source,
            basis=investor_basis,
            collected_at=investor_collected_at,
            data_date=investor_data_date,
            realtime=False,
            note=investor_note,
        ),
        "individual": _flow_meta(
            source=investor_source if ka10059_qty_row or current_investor_qty_row else "",
            basis=investor_basis,
            collected_at=investor_collected_at,
            data_date=investor_data_date if ka10059_qty_row or current_investor_qty_row else "",
            realtime=False,
            note=investor_note,
        ),
    }

    snapshot: dict[str, Any] = {
        "source": getattr(institution_scalar, "source", "kiwoom"),
        "env": getattr(institution_scalar, "env", "unknown"),
        "base_url": getattr(institution_scalar, "base_url", ""),
        "collected_at": getattr(institution_scalar, "collected_at", ""),
        "symbol": code,
        "requested_date": requested_date,
        "data_dates": data_dates,
        "flow_freshness": flow_freshness,
        "realtime_level": "websocket_0w" if program_realtime_event else "ka90013_symbol_daily_trend",
        "is_today_confirmed": is_today_confirmed,
        "previous_session_fallback": previous_session_fallback,
        "program_reference": program_reference,
        "institution_net_buy_qty": institution_qty,
        "institution_net_buy_amt": institution_amt,
        "institution_net_buy_amt_unit": "million_krw" if institution_amt is not None else "",
        "foreign_net_buy_qty": foreign_qty,
        "foreign_net_buy_amt": foreign_amt,
        "foreign_net_buy_amt_unit": "million_krw" if foreign_amt is not None else "",
        "individual_net_buy_qty": current_individual_qty,
        "individual_net_buy_amt": individual_amt,
        "individual_net_buy_amt_unit": "million_krw" if individual_amt is not None else "",
        "program_net_buy_qty": _to_int(program_row.get("prm_netprps_qty")),
        "program_net_buy_amt": _to_int(program_row.get("prm_netprps_amt")),
        "program_net_buy_amt_unit": "million_krw",
        "program_time": str(program_row.get("tm") or ""),
        "foreign_position_change_qty": _to_int(foreign_row.get("chg_qty")),
        "warnings": warnings,
        "calls": calls,
        "raw_evidence": {
            "ka10009": institution_scalar.data,
            "ka10045_row": dict(trend_row),
            "ka10059_qty_row": dict(ka10059_qty_row),
            "ka10059_amt_row": dict(ka10059_amt_row),
            "ka90013_row": dict(program_row),
            "websocket_0w_program": dict(program_realtime_event),
            "ka10008_row": dict(foreign_row),
            "ka10066_qty_row": dict(current_investor_qty_row),
            "ka10066_amt_row": dict(current_investor_amt_row),
        },
    }
    snapshot["supply_signal"] = _classify(snapshot)
    return snapshot


def format_krx_symbol_flow_snapshot_v2(snapshot: Mapping[str, Any]) -> list[str]:
    lines = [
        f"Kiwoom symbol flow v2: {snapshot.get('symbol')} / source={snapshot.get('source')} / env={snapshot.get('env')} / base={snapshot.get('base_url')}",
        f"requested_date={snapshot.get('requested_date')} / collected_at={snapshot.get('collected_at')} / signal={snapshot.get('supply_signal')}",
    ]
    if snapshot.get("env") == "mock":
        lines.append("env=mock은 Kiwoom 모의투자 도메인 실호출 결과임. 오늘/prod 수급처럼 단정 금지.")
    lines.append(f"기관 순매수: {snapshot.get('institution_net_buy_qty')}주 / {snapshot.get('institution_net_buy_amt')} 금액단위")
    lines.append(f"외국인 순매수: {snapshot.get('foreign_net_buy_qty')}주 / {snapshot.get('foreign_net_buy_amt')} 금액단위")
    lines.append(f"개인 순매수: {snapshot.get('individual_net_buy_qty')}주 / {snapshot.get('individual_net_buy_amt')} 금액단위")
    lines.append(f"프로그램 순매수: {snapshot.get('program_net_buy_qty')}주 / {snapshot.get('program_net_buy_amt')} 금액단위 / time={snapshot.get('program_time')}")
    lines.append(f"data_dates: {snapshot.get('data_dates')}")
    if snapshot.get("warnings"):
        lines.append("warnings:")
        lines.extend(f"- {warning}" for warning in snapshot.get("warnings", []))
    return lines


__all__ = ["build_krx_symbol_flow_snapshot_v2", "format_krx_symbol_flow_snapshot_v2", "today_kst"]
