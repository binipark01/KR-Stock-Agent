from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from .schemas import EvidenceBundle
from .context_derivers import ensure_derived_contexts
from .utils import contains_any, find_first_number, flatten_text, to_number


KST = timezone(timedelta(hours=9))


def _now_kst_iso() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def _today_kst() -> str:
    return datetime.now(KST).strftime("%Y%m%d")


def _parse_kst_datetime(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=KST)
    return parsed.astimezone(KST)


def _parse_yyyymmdd(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if len(text) != 8 or not text.isdigit():
        return None
    try:
        return datetime.strptime(text, "%Y%m%d").replace(tzinfo=KST)
    except ValueError:
        return None


def _previous_business_day(value: datetime) -> datetime:
    current = value - timedelta(days=1)
    while current.weekday() >= 5:
        current -= timedelta(days=1)
    return current


def _session_status_and_expected_date(evidence: EvidenceBundle) -> tuple[str, str]:
    collected_dt = _parse_kst_datetime(evidence.collected_at)
    requested_dt = _parse_yyyymmdd(evidence.as_of_date)
    if collected_dt is not None:
        base_dt = collected_dt
    elif requested_dt is not None and requested_dt.strftime("%Y%m%d") == _today_kst():
        base_dt = datetime.now(KST)
    elif requested_dt is not None:
        if requested_dt.weekday() >= 5:
            return "non_trading_day", _previous_business_day(requested_dt).strftime("%Y%m%d")
        return "regular_or_after_session", requested_dt.strftime("%Y%m%d")
    else:
        base_dt = datetime.now(KST)
    clock = base_dt.time()
    if base_dt.weekday() >= 5:
        return "non_trading_day", _previous_business_day(base_dt).strftime("%Y%m%d")
    if clock.hour < 9:
        return "pre_open", _previous_business_day(base_dt).strftime("%Y%m%d")
    return "regular_or_after_session", base_dt.strftime("%Y%m%d")


def _flow_data_dates(symbol_flow: Mapping[str, Any]) -> list[str]:
    dates: list[str] = []
    flow_freshness = symbol_flow.get("flow_freshness") if isinstance(symbol_flow.get("flow_freshness"), Mapping) else {}
    for meta in flow_freshness.values():
        if isinstance(meta, Mapping):
            date = str(meta.get("data_date") or "")
            if len(date) == 8 and date.isdigit():
                dates.append(date)
    data_dates = symbol_flow.get("data_dates") if isinstance(symbol_flow.get("data_dates"), Mapping) else {}
    for value in data_dates.values():
        date = str(value or "")
        if len(date) == 8 and date.isdigit():
            dates.append(date)
    return sorted(set(dates))


def _latest_completed_reference_date(evidence: EvidenceBundle, expected_date: str) -> str:
    symbol_flow = evidence.symbol_flow if isinstance(evidence.symbol_flow, Mapping) else {}
    dates = _flow_data_dates(symbol_flow)
    technical = evidence.technical if isinstance(evidence.technical, Mapping) else {}
    chart = technical.get("chart") if isinstance(technical.get("chart"), Mapping) else {}
    for period_key in ("daily", "minute"):
        summary = ((chart.get("periods") or {}).get(period_key) or {}).get("summary") if isinstance(chart.get("periods"), Mapping) else {}
        latest_time = str((summary or {}).get("latest_time") or "")
        if len(latest_time) >= 8 and latest_time[:8].isdigit():
            dates.append(latest_time[:8])
    usable = sorted(set(date for date in dates if len(date) == 8 and date.isdigit()))
    return usable[-1] if usable else expected_date


def _market_context_has_data(context: Mapping[str, Any]) -> bool:
    if not context:
        return False
    if context.get("fallback"):
        return True
    indices = context.get("indices") if isinstance(context.get("indices"), Mapping) else {}
    for row in indices.values():
        if isinstance(row, Mapping) and any(row.get(key) not in (None, "", [], {}) for key in ("current", "change_pct", "change")):
            return True
    sections = context.get("sections") if isinstance(context.get("sections"), Mapping) else {}
    for section in sections.values():
        if isinstance(section, Mapping) and section.get("rows"):
            return True
    return False


def _after_hours_context_has_data(context: Mapping[str, Any]) -> bool:
    if not context:
        return False
    status = str(context.get("status") or "").strip()
    if status in {"latest_completed_regular_session_reference", "latest_completed_after_hours_reference"}:
        return True
    return any(
        context.get(key) not in (None, "", [], {})
        for key in ("after_hours_price", "after_hours_change_pct", "after_hours_volume", "change_pct", "volume")
    )


def _latest_completed_market_context(evidence: EvidenceBundle, *, session_status: str, expected_date: str, data_date: str) -> dict[str, Any]:
    technical = evidence.technical if isinstance(evidence.technical, Mapping) else {}
    symbol_flow = evidence.symbol_flow if isinstance(evidence.symbol_flow, Mapping) else {}
    return {
        "mode": "krx_market_context",
        "status": "latest_completed_fallback",
        "fallback": True,
        "fallback_reason": "pre_open_or_closed_market_context_unavailable",
        "session_status": session_status,
        "requested_date": symbol_flow.get("requested_date") or evidence.as_of_date,
        "expected_data_date": expected_date,
        "data_date": data_date,
        "source": "derived:latest_completed_market_context",
        "market_regime": "unknown",
        "indices": {},
        "sections": {},
        "latest_completed_reference": {
            "date": data_date,
            "price": technical.get("current_price") or technical.get("minute_close"),
            "change_pct": technical.get("change_pct"),
            "minute_latest_label": technical.get("minute_latest_label"),
            "daily_breakout": technical.get("daily_breakout"),
            "daily_previous_high": technical.get("daily_previous_high"),
        },
        "notes": [
            "장 시작 전 또는 휴장 상태라 당일 시장/업종 TR이 비어 있으면 최신 완료 거래일 수급·차트 기준으로 해석한다.",
            "이 fallback은 전일 지수 값을 임의 생성하지 않고, 비어 있는 시장 맥락을 장전 정상 상황으로 표시한다.",
        ],
        "collected_at": evidence.collected_at,
    }


def _latest_completed_after_hours_context(evidence: EvidenceBundle, *, session_status: str, expected_date: str, data_date: str) -> dict[str, Any]:
    technical = evidence.technical if isinstance(evidence.technical, Mapping) else {}
    symbol_flow = evidence.symbol_flow if isinstance(evidence.symbol_flow, Mapping) else {}
    return {
        "status": "latest_completed_regular_session_reference",
        "source": "derived:latest_completed_after_hours_context",
        "fallback": True,
        "fallback_reason": "pre_open_after_hours_unavailable",
        "session_status": session_status,
        "requested_date": symbol_flow.get("requested_date") or evidence.as_of_date,
        "expected_data_date": expected_date,
        "data_date": data_date,
        "latest_completed_close": technical.get("current_price") or technical.get("minute_close"),
        "regular_session_change_pct": technical.get("change_pct"),
        "notes": [
            "장 시작 전 시간외/당일 힌트가 없으면 빈 리스크로 보지 않고 최신 완료 거래일 종가·수급·차트 기준으로 관찰한다.",
            "실제 시간외 단일가 등락률은 수집되지 않았으므로 별도 after_hours_change_pct로 간주하지 않는다.",
        ],
        "collected_at": evidence.collected_at,
    }


def _apply_latest_completed_fallbacks(evidence: EvidenceBundle) -> list[str]:
    session_status, expected_date = _session_status_and_expected_date(evidence)
    if session_status not in {"pre_open", "non_trading_day"}:
        return []
    data_date = _latest_completed_reference_date(evidence, expected_date)
    added: list[str] = []
    market_context = evidence.market_context if isinstance(evidence.market_context, Mapping) else {}
    if not _market_context_has_data(market_context):
        evidence.market_context = _latest_completed_market_context(
            evidence,
            session_status=session_status,
            expected_date=expected_date,
            data_date=data_date,
        )
        evidence.warnings.append(f"장 시작 전/휴장 시장 맥락 fallback: 최신 완료 거래일 {data_date} 기준으로 시장/수급/차트 agent 입력을 보강")
        added.append("derived:latest_completed_market_context")
    after_hours_context = evidence.after_hours_context if isinstance(evidence.after_hours_context, Mapping) else {}
    if not _after_hours_context_has_data(after_hours_context):
        evidence.after_hours_context = _latest_completed_after_hours_context(
            evidence,
            session_status=session_status,
            expected_date=expected_date,
            data_date=data_date,
        )
        added.append("derived:latest_completed_after_hours_context")
    return added


def evidence_from_json(path: str | Path) -> EvidenceBundle:
    payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return _augment_evidence(EvidenceBundle.from_mapping(payload))


def _first_existing(*values: Any) -> Any:
    for value in values:
        if value not in (None, "", [], {}):
            return value
    return None


def _as_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _news_from_sources(payload: Mapping[str, Any], runtime_context: Mapping[str, Any]) -> list[dict[str, Any]]:
    report = _as_mapping(_first_existing(payload.get("krx_symbol_supply_news_report"), runtime_context.get("krx_symbol_supply_news_report")))
    news = _first_existing(
        payload.get("news"),
        payload.get("news_items"),
        payload.get("naver_stock_news"),
        runtime_context.get("news"),
        runtime_context.get("news_items"),
        runtime_context.get("naver_stock_news"),
        report.get("news_items"),
    )
    if isinstance(news, dict):
        news = news.get("items") or news.get("news_items") or []
    return [dict(item) for item in (news or []) if isinstance(item, dict)]


def _abs_number(value: Any) -> float | None:
    number = to_number(value)
    return abs(number) if number is not None else None


def _quote_best(kiwoom_quote: Mapping[str, Any]) -> dict[str, Any]:
    best = kiwoom_quote.get("best") if isinstance(kiwoom_quote.get("best"), Mapping) else {}
    if best:
        return dict(best)
    quotes = kiwoom_quote.get("quotes")
    if isinstance(quotes, list):
        for item in quotes:
            if isinstance(item, Mapping) and item.get("current_price") not in (None, ""):
                return dict(item)
    return {}


def _first_stock(flow_snapshot: Mapping[str, Any]) -> dict[str, Any]:
    for stock in flow_snapshot.get("stocks") or []:
        if isinstance(stock, Mapping):
            return dict(stock)
    return {}


def _round_figure(price: float | None) -> dict[str, Any]:
    if not price or price <= 0:
        return {}
    if price >= 100_000:
        unit = 10_000
    elif price >= 10_000:
        unit = 1_000
    elif price >= 1_000:
        unit = 100
    else:
        unit = 10
    nearest = round(price / unit) * unit
    if nearest <= 0:
        return {}
    return {
        "round_figure_unit": unit,
        "nearest_round_figure": int(nearest),
        "round_figure_distance_pct": round(abs(price - nearest) / price * 100, 3),
    }


def _derive_technical(
    *,
    symbol_flow: Mapping[str, Any],
    flow_snapshot: Mapping[str, Any],
    kiwoom_quote: Mapping[str, Any],
) -> dict[str, Any]:
    """Kiwoom SOR/수급 TR에 이미 있는 가격 필드를 기술 원자료로 승격한다.

    이동평균/VWAP처럼 별도 차트 TR이 필요한 값은 만들지 않고 known_gaps로 남긴다.
    """

    best = _quote_best(kiwoom_quote)
    stock = _first_stock(flow_snapshot)
    basic = stock.get("basic") if isinstance(stock.get("basic"), Mapping) else {}
    raw_evidence = symbol_flow.get("raw_evidence") if isinstance(symbol_flow.get("raw_evidence"), Mapping) else {}
    ka10066 = raw_evidence.get("ka10066_qty_row") if isinstance(raw_evidence.get("ka10066_qty_row"), Mapping) else {}
    ka90008 = raw_evidence.get("ka90008_row") if isinstance(raw_evidence.get("ka90008_row"), Mapping) else {}

    price = _abs_number(best.get("current_price"))
    source = "kiwoom_sor_quote" if price is not None else ""
    if price is None:
        price = _abs_number(ka10066.get("cur_prc") or ka90008.get("cur_prc") or basic.get("current_price") or stock.get("current_price"))
        source = "kiwoom_reference_tr" if price is not None else ""

    open_price = _abs_number(_first_existing(best.get("open_price"), basic.get("open_price"), ka10066.get("open_pric")))
    high_price = _abs_number(_first_existing(best.get("high_price"), basic.get("high_price"), ka10066.get("high_pric")))
    low_price = _abs_number(_first_existing(best.get("low_price"), basic.get("low_price"), ka10066.get("low_pric")))
    base_price = _abs_number(_first_existing(best.get("base_price"), basic.get("base_price"), ka10066.get("base_pric")))
    change_pct = to_number(_first_existing(best.get("change_pct"), best.get("flu_rt"), basic.get("change_pct"), basic.get("pct_change"), ka10066.get("flu_rt")))
    volume = find_first_number({"best": best, "basic": basic, "stock": stock, "symbol_flow": symbol_flow}, ["volume", "trde_qty", "accumulatedTradingVolume", "거래량"])
    trading_value = find_first_number({"best": best, "basic": basic, "stock": stock, "symbol_flow": symbol_flow}, ["trading_value", "accumulated_trading_value", "accumulatedTradingValue", "거래대금"])
    if trading_value is None and price and volume:
        trading_value = price * volume

    technical: dict[str, Any] = {}
    for key, value in {
        "source": source,
        "price_basis": "SOR" if best else "Kiwoom reference TR",
        "current_price": price,
        "change_pct": change_pct,
        "open_price": open_price,
        "high_price": high_price,
        "low_price": low_price,
        "base_price": base_price,
        "volume": volume,
        "trading_value": trading_value,
        "collected_at": best.get("collected_at") or kiwoom_quote.get("collected_at") or symbol_flow.get("collected_at") or flow_snapshot.get("collected_at"),
    }.items():
        if value not in (None, "", [], {}):
            technical[key] = value

    if high_price and low_price and high_price > low_price:
        if price is not None:
            technical["day_range_position_pct"] = round((price - low_price) / (high_price - low_price) * 100, 2)
        reference = base_price or low_price
        if reference:
            technical["intraday_range_pct"] = round((high_price - low_price) / reference * 100, 2)
    technical.update(_round_figure(price))
    if technical:
        technical["known_gaps"] = [
            "이동평균·VWAP은 현재 live 기본 경로에서 별도 차트 TR을 수집하지 않아 미확정",
            "전고점/신고가 판정은 SOR 당일 고저가와 별도 기준봉 자료를 구분해 해석",
        ]
    return technical


def _theme_memberships(symbol: str, name: str | None = None) -> list[dict[str, Any]]:
    root = Path(__file__).resolve().parents[1]
    path = root / "config" / "krx_theme_universe.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    normalized = str(symbol or "").strip()
    stock_name = str(name or "").strip()
    matches: list[dict[str, Any]] = []
    for theme in data.get("themes") or []:
        if not isinstance(theme, Mapping):
            continue
        for member in theme.get("members") or []:
            if not isinstance(member, Mapping):
                continue
            code = str(member.get("code") or "").strip()
            member_name = str(member.get("name") or "").strip()
            if code == normalized or (stock_name and member_name == stock_name):
                matches.append(
                    {
                        "id": theme.get("id"),
                        "name": theme.get("name"),
                        "parent_theme": theme.get("parent_theme"),
                        "member_count": len(theme.get("members") or []),
                    }
                )
                break
    return matches


def _derive_related_stock_context(symbol: str, name: str | None = None, theme_context: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """기본 테마 유니버스에서 같은 테마/섹터 관련주 후보를 만든다."""

    root = Path(__file__).resolve().parents[1]
    path = root / "config" / "krx_theme_universe.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {
            "status": "unavailable",
            "source": "config/krx_theme_universe.json",
            "items": [],
            "notes": ["테마 유니버스 파일을 읽지 못해 관련주 후보를 만들지 못함"],
        }
    normalized = str(symbol or "").split(".")[0].strip()
    stock_name = str(name or "").strip()
    theme_hints = set()
    if isinstance(theme_context, Mapping):
        if theme_context.get("theme_name"):
            theme_hints.add(str(theme_context.get("theme_name")))
        for item in theme_context.get("themes") or []:
            if isinstance(item, Mapping) and item.get("name"):
                theme_hints.add(str(item.get("name")))
    matched_themes: list[dict[str, Any]] = []
    related_by_code: dict[str, dict[str, Any]] = {}
    for theme in data.get("themes") or []:
        if not isinstance(theme, Mapping):
            continue
        members = [member for member in theme.get("members") or [] if isinstance(member, Mapping)]
        theme_name = str(theme.get("name") or "")
        has_target = any(
            str(member.get("code") or "").strip() == normalized
            or (stock_name and str(member.get("name") or "").strip() == stock_name)
            for member in members
        )
        if not has_target and theme_hints and theme_name not in theme_hints:
            continue
        if not has_target:
            continue
        theme_info = {
            "id": theme.get("id"),
            "name": theme.get("name"),
            "parent_theme": theme.get("parent_theme"),
            "member_count": len(members),
        }
        matched_themes.append(theme_info)
        for member in members:
            code = str(member.get("code") or "").strip()
            member_name = str(member.get("name") or "").strip()
            if not code or code == normalized or (stock_name and member_name == stock_name):
                continue
            item = related_by_code.setdefault(
                code,
                {
                    "code": code,
                    "symbol": code,
                    "name": member_name or code,
                    "relationship": "same_theme",
                    "themes": [],
                    "parent_themes": [],
                    "relation_score": 0,
                    "why_related": [],
                    "info_gaps": ["현재 관련주 후보는 테마 유니버스 기반이며 개별 실시간 수급/공시는 별도 분석 필요"],
                },
            )
            item["themes"].append(theme.get("name"))
            if theme.get("parent_theme"):
                item["parent_themes"].append(theme.get("parent_theme"))
            item["relation_score"] = len(set(item["themes"])) * 10
            item["why_related"] = [f"{', '.join(dict.fromkeys(str(v) for v in item['themes'] if v))} 테마를 공유"]
    items = sorted(related_by_code.values(), key=lambda row: (-int(row.get("relation_score") or 0), row.get("name") or ""))[:12]
    for item in items:
        item["themes"] = list(dict.fromkeys(str(v) for v in item.get("themes") or [] if v))
        item["parent_themes"] = list(dict.fromkeys(str(v) for v in item.get("parent_themes") or [] if v))
        item["relation_strength"] = "high" if item.get("relation_score", 0) >= 20 else "medium"
    return {
        "status": "ok" if items else "no_related_stock_mapping",
        "source": "config/krx_theme_universe.json",
        "base_symbol": normalized,
        "base_name": stock_name,
        "matched_themes": matched_themes,
        "items": items,
        "notes": [
            "관련주는 같은 테마 유니버스에 포함된 후보이며 매수 우선순위가 아님",
            *([] if items else ["현재 테마 유니버스에서 같은 테마 관련주를 찾지 못함"]),
        ],
    }


def _derive_theme_context(symbol: str, name: str | None, news_items: list[dict[str, Any]]) -> dict[str, Any]:
    memberships = _theme_memberships(symbol, name)
    issue_keywords = contains_any(flatten_text({"news": news_items}), ["방산", "반도체", "AI", "전력", "조선", "로봇", "수주", "수출", "실적", "계약"])
    primary = memberships[0] if memberships else {}
    return {
        "scope": "single_symbol_context",
        "theme_name": primary.get("name") or (issue_keywords[0] if issue_keywords else None),
        "themes": memberships,
        "news_theme_keywords": issue_keywords,
        "leader_status": "theme_leader_scan_not_run" if memberships or issue_keywords else "no_theme_mapping_or_keyword",
        "notes": [
            "테마 멤버십/뉴스 키워드 기반 보조 맥락이며, 테마 내 대장주 순위는 별도 테마 스캔 필요",
            *([] if memberships or issue_keywords else ["현재 기본 테마 유니버스와 뉴스 키워드에서는 직접 테마를 찾지 못함"]),
        ],
    }


def _derive_rankings_context(
    *,
    symbol: str,
    name: str | None,
    flow_snapshot: Mapping[str, Any],
    symbol_flow: Mapping[str, Any],
    technical: Mapping[str, Any],
) -> dict[str, Any]:
    if not any([flow_snapshot, symbol_flow, technical]):
        return {}
    return {
        "scope": "single_symbol_context",
        "symbol": symbol,
        "name": name,
        "ranking_scan_status": "not_collected_default",
        "metrics": {
            k: v
            for k, v in {
                "trading_value": technical.get("trading_value"),
                "volume": technical.get("volume"),
                "change_pct": technical.get("change_pct"),
                "program_net_buy_qty": symbol_flow.get("program_net_buy_qty"),
                "foreign_net_buy_qty": symbol_flow.get("foreign_net_buy_qty"),
                "institution_net_buy_qty": symbol_flow.get("institution_net_buy_qty"),
            }.items()
            if v not in (None, "", [], {})
        },
        "notes": ["랭킹 전체 스캔은 속도 때문에 기본 개별 분석에서 생략하고, 개별 종목 지표만 제공"],
    }


def _condition_stock(
    *,
    symbol: str,
    name: str | None,
    symbol_flow: Mapping[str, Any],
    technical: Mapping[str, Any],
    theme_context: Mapping[str, Any],
) -> dict[str, Any]:
    theme_strength = 2 if theme_context.get("theme_name") else 0
    return {
        "code": symbol,
        "symbol": symbol,
        "name": name or symbol,
        "current_price": technical.get("current_price"),
        "change_pct": technical.get("change_pct"),
        "volume": technical.get("volume"),
        "trading_value": technical.get("trading_value"),
        "close_position_pct": technical.get("day_range_position_pct"),
        "theme_strength_score": theme_strength,
        "theme_name": theme_context.get("theme_name"),
        "program_net_buy": symbol_flow.get("program_net_buy_qty"),
        "foreign_net_buy": symbol_flow.get("foreign_net_buy_qty"),
        "institution_net_buy": symbol_flow.get("institution_net_buy_qty"),
        "individual_net_buy": symbol_flow.get("individual_net_buy_qty"),
        "news_momentum": 1 if theme_context.get("news_theme_keywords") else 0,
        "is_management_stock": False,
        "is_investment_warning": False,
        "price_up_flow_divergence": bool(
            (to_number(technical.get("change_pct")) or 0) > 0
            and (to_number(symbol_flow.get("program_net_buy_qty")) or 0) < 0
            and (to_number(symbol_flow.get("foreign_net_buy_qty")) or 0) < 0
            and (to_number(symbol_flow.get("institution_net_buy_qty")) or 0) < 0
        ),
    }


def _derive_condition_result(
    *,
    symbol: str,
    name: str | None,
    symbol_flow: Mapping[str, Any],
    technical: Mapping[str, Any],
    theme_context: Mapping[str, Any],
    collected_at: str | None,
) -> dict[str, Any]:
    if not any([symbol_flow, technical, theme_context]):
        return {
            "scope": "single_symbol_derived",
            "status": "insufficient_inputs",
            "symbol": symbol,
            "name": name,
            "notes": ["수급·기술·테마 입력이 없어 조건식 평가를 실행하지 못함"],
        }
    stock = _condition_stock(symbol=symbol, name=name, symbol_flow=symbol_flow, technical=technical, theme_context=theme_context)
    try:
        from src.kr.condition.engine import run_krx_condition_scan
    except Exception:
        try:
            from kr.condition.engine import run_krx_condition_scan
        except Exception:
            return {"scope": "single_symbol_derived", "stock": stock, "status": "condition_engine_unavailable"}
    report = run_krx_condition_scan([stock], collected_at=collected_at)
    report["scope"] = "single_symbol_derived"
    report["stock"] = stock
    return report


def _sanitize_source_trace(source_trace: list[Any]) -> list[str]:
    sanitized: list[str] = []
    blocked = {"naver:realtime_quote", "naver:stock_integration", "naver:quote"}
    for item in source_trace:
        text = str(item or "").strip()
        if not text or text in blocked:
            continue
        sanitized.append(text)
    return list(dict.fromkeys(sanitized))


def _augment_evidence(evidence: EvidenceBundle) -> EvidenceBundle:
    """LLM 입력 직전 빈 원자료 섹션을 안전한 보조 context로 채운다."""

    evidence.source_trace = _sanitize_source_trace(list(evidence.source_trace))
    if not evidence.collected_at:
        evidence.collected_at = _first_existing(
            evidence.kiwoom_quote.get("collected_at") if isinstance(evidence.kiwoom_quote, Mapping) else None,
            evidence.symbol_flow.get("collected_at") if isinstance(evidence.symbol_flow, Mapping) else None,
            evidence.flow_snapshot.get("collected_at") if isinstance(evidence.flow_snapshot, Mapping) else None,
            evidence.market_context.get("collected_at") if isinstance(evidence.market_context, Mapping) else None,
            evidence.global_macro_context.get("collected_at") if isinstance(evidence.global_macro_context, Mapping) else None,
            _now_kst_iso(),
        )
    if not evidence.as_of_date:
        evidence.as_of_date = _first_existing(
            evidence.symbol_flow.get("requested_date") if isinstance(evidence.symbol_flow, Mapping) else None,
            _today_kst(),
        )
    derived_trace: list[str] = []
    if not evidence.technical:
        evidence.technical = _derive_technical(
            symbol_flow=evidence.symbol_flow if isinstance(evidence.symbol_flow, Mapping) else {},
            flow_snapshot=evidence.flow_snapshot if isinstance(evidence.flow_snapshot, Mapping) else {},
            kiwoom_quote=evidence.kiwoom_quote if isinstance(evidence.kiwoom_quote, Mapping) else {},
        )
        if evidence.technical:
            derived_trace.append("derived:technical")
    if not evidence.theme_context:
        evidence.theme_context = _derive_theme_context(evidence.symbol, evidence.name, evidence.news)
        if evidence.theme_context:
            derived_trace.append("derived:theme_context")
    if not evidence.related_stock_context:
        evidence.related_stock_context = _derive_related_stock_context(evidence.symbol, evidence.name, evidence.theme_context)
        if evidence.related_stock_context:
            derived_trace.append("derived:related_stock_context")
    if not evidence.condition_result:
        evidence.condition_result = _derive_condition_result(
            symbol=evidence.symbol,
            name=evidence.name,
            symbol_flow=evidence.symbol_flow if isinstance(evidence.symbol_flow, Mapping) else {},
            technical=evidence.technical if isinstance(evidence.technical, Mapping) else {},
            theme_context=evidence.theme_context if isinstance(evidence.theme_context, Mapping) else {},
            collected_at=evidence.collected_at,
        )
        if evidence.condition_result:
            derived_trace.append("derived:condition_result")
    if not evidence.rankings:
        evidence.rankings = _derive_rankings_context(
            symbol=evidence.symbol,
            name=evidence.name,
            flow_snapshot=evidence.flow_snapshot if isinstance(evidence.flow_snapshot, Mapping) else {},
            symbol_flow=evidence.symbol_flow if isinstance(evidence.symbol_flow, Mapping) else {},
            technical=evidence.technical if isinstance(evidence.technical, Mapping) else {},
        )
        if evidence.rankings:
            derived_trace.append("derived:rankings_context")
    derived_trace.extend(_apply_latest_completed_fallbacks(evidence))
    evidence, context_trace = ensure_derived_contexts(evidence)
    evidence.source_trace = _sanitize_source_trace([*evidence.source_trace, *derived_trace, *context_trace])
    evidence.warnings = list(dict.fromkeys(str(item) for item in evidence.warnings))
    return evidence


def build_evidence_from_sources(
    payload: Mapping[str, Any],
    runtime_context: Mapping[str, Any] | None = None,
    *,
    symbols: list[str] | None = None,
) -> EvidenceBundle | None:
    """payload/runtime_context의 기존 KRX 자료를 EvidenceBundle로 변환한다.

    실시간 API를 호출하지 않는 순수 변환 경로라서 mode 테스트와 캐시 재사용에 적합하다.
    """

    runtime_context = runtime_context or {}
    explicit = _first_existing(payload.get("evidence"), payload.get("evidence_bundle"), runtime_context.get("evidence"), runtime_context.get("evidence_bundle"))
    if isinstance(explicit, Mapping):
        return _augment_evidence(EvidenceBundle.from_mapping(explicit))

    report = _as_mapping(_first_existing(payload.get("krx_symbol_supply_news_report"), runtime_context.get("krx_symbol_supply_news_report")))
    symbol_flow = _as_mapping(
        _first_existing(
            payload.get("krx_symbol_flow_snapshot_v2"),
            runtime_context.get("krx_symbol_flow_snapshot_v2"),
            report.get("flow_snapshot"),
            payload.get("symbol_flow"),
            runtime_context.get("symbol_flow"),
        )
    )
    flow_snapshot = _as_mapping(_first_existing(payload.get("krx_flow_snapshot"), runtime_context.get("krx_flow_snapshot"), payload.get("flow_snapshot"), runtime_context.get("flow_snapshot")))
    theme_context = _as_mapping(_first_existing(payload.get("theme_context"), runtime_context.get("theme_context"), payload.get("krx_theme_leader_scan"), runtime_context.get("krx_theme_leader_scan")))
    condition_result = _as_mapping(_first_existing(payload.get("condition_result"), runtime_context.get("condition_result"), payload.get("krx_condition_scan_report"), runtime_context.get("krx_condition_scan_report")))
    rankings = _as_mapping(_first_existing(payload.get("rankings"), runtime_context.get("rankings"), payload.get("krx_flow_rank_scan"), runtime_context.get("krx_flow_rank_scan")))
    market_context = _as_mapping(_first_existing(payload.get("market_context"), runtime_context.get("market_context"), payload.get("krx_market_context"), runtime_context.get("krx_market_context")))
    global_macro_context = _as_mapping(
        _first_existing(
            payload.get("global_macro_context"),
            runtime_context.get("global_macro_context"),
            payload.get("macro_context"),
            runtime_context.get("macro_context"),
            payload.get("overseas_market_context"),
            runtime_context.get("overseas_market_context"),
            payload.get("krx_global_macro_context"),
            runtime_context.get("krx_global_macro_context"),
        )
    )
    disclosure_context = _as_mapping(_first_existing(payload.get("disclosure_context"), runtime_context.get("disclosure_context"), payload.get("dart_context"), runtime_context.get("dart_context"), payload.get("krx_disclosure_context"), runtime_context.get("krx_disclosure_context")))
    liquidity_context = _as_mapping(_first_existing(payload.get("liquidity_context"), runtime_context.get("liquidity_context"), payload.get("execution_liquidity_context"), runtime_context.get("execution_liquidity_context")))
    catalyst_context = _as_mapping(_first_existing(payload.get("catalyst_context"), runtime_context.get("catalyst_context"), payload.get("news_catalyst_context"), runtime_context.get("news_catalyst_context")))
    fundamental_context = _as_mapping(_first_existing(payload.get("fundamental_context"), runtime_context.get("fundamental_context"), payload.get("financial_context"), runtime_context.get("financial_context"), payload.get("finance_context"), runtime_context.get("finance_context")))
    overhang_context = _as_mapping(_first_existing(payload.get("overhang_context"), runtime_context.get("overhang_context"), payload.get("supply_overhang_context"), runtime_context.get("supply_overhang_context")))
    relative_strength_context = _as_mapping(_first_existing(payload.get("relative_strength_context"), runtime_context.get("relative_strength_context"), payload.get("relative_context"), runtime_context.get("relative_context")))
    after_hours_context = _as_mapping(_first_existing(payload.get("after_hours_context"), runtime_context.get("after_hours_context"), payload.get("session_after_hours_context"), runtime_context.get("session_after_hours_context")))
    memory_context = _as_mapping(_first_existing(payload.get("memory_context"), runtime_context.get("memory_context"), payload.get("history_context"), runtime_context.get("history_context")))
    related_stock_context = _as_mapping(_first_existing(payload.get("related_stock_context"), runtime_context.get("related_stock_context"), payload.get("peer_context"), runtime_context.get("peer_context"), payload.get("related_stocks_context"), runtime_context.get("related_stocks_context")))
    technical = _as_mapping(_first_existing(payload.get("technical"), runtime_context.get("technical")))
    integration = _as_mapping(_first_existing(payload.get("integration"), runtime_context.get("integration")))
    kiwoom_quote = _as_mapping(
        _first_existing(
            payload.get("kiwoom_quote"),
            runtime_context.get("kiwoom_quote"),
            payload.get("kiwoom_venue_quote"),
            runtime_context.get("kiwoom_venue_quote"),
        )
    )
    quote: dict[str, Any] = {}
    news = _news_from_sources(payload, runtime_context)

    has_source_data = any([report, symbol_flow, flow_snapshot, theme_context, condition_result, rankings, market_context, global_macro_context, disclosure_context, liquidity_context, catalyst_context, fundamental_context, overhang_context, relative_strength_context, after_hours_context, memory_context, related_stock_context, technical, news, kiwoom_quote])
    symbol = _first_existing(
        payload.get("symbol"),
        report.get("symbol"),
        symbol_flow.get("symbol"),
        (symbols or [None])[0],
    )
    if not symbol and not has_source_data:
        return None
    if not symbol:
        return None
    if not has_source_data:
        return None

    name = _first_existing(payload.get("name"), report.get("name"), symbol_flow.get("name"))
    collected_at = _first_existing(
        payload.get("collected_at"),
        runtime_context.get("collected_at"),
        report.get("collected_at"),
        kiwoom_quote.get("collected_at"),
        symbol_flow.get("collected_at"),
        flow_snapshot.get("collected_at"),
        market_context.get("collected_at"),
        global_macro_context.get("collected_at"),
        disclosure_context.get("collected_at"),
        liquidity_context.get("collected_at"),
        catalyst_context.get("collected_at"),
        fundamental_context.get("collected_at"),
        overhang_context.get("collected_at"),
        relative_strength_context.get("collected_at"),
        after_hours_context.get("collected_at"),
        _now_kst_iso(),
    )
    as_of_date = _first_existing(payload.get("as_of_date"), runtime_context.get("as_of_date"), symbol_flow.get("requested_date"), _today_kst())

    derived_technical = False
    derived_theme_context = False
    derived_condition_result = False
    derived_rankings = False
    derived_related_stock_context = False
    if not technical:
        technical = _derive_technical(symbol_flow=symbol_flow, flow_snapshot=flow_snapshot, kiwoom_quote=kiwoom_quote)
        derived_technical = bool(technical)
    if not theme_context:
        theme_context = _derive_theme_context(str(symbol), str(name) if name else None, news)
        derived_theme_context = bool(theme_context)
    if not related_stock_context:
        related_stock_context = _derive_related_stock_context(str(symbol), str(name) if name else None, theme_context)
        derived_related_stock_context = bool(related_stock_context)
    if not condition_result:
        condition_result = _derive_condition_result(
            symbol=str(symbol),
            name=str(name) if name else None,
            symbol_flow=symbol_flow,
            technical=technical,
            theme_context=theme_context,
            collected_at=collected_at,
        )
        derived_condition_result = bool(condition_result)
    if not rankings:
        rankings = _derive_rankings_context(
            symbol=str(symbol),
            name=str(name) if name else None,
            flow_snapshot=flow_snapshot,
            symbol_flow=symbol_flow,
            technical=technical,
        )
        derived_rankings = bool(rankings)

    warnings = []
    for source in [payload, runtime_context, report, symbol_flow, flow_snapshot, market_context, global_macro_context, disclosure_context, liquidity_context, catalyst_context, fundamental_context, overhang_context, relative_strength_context, after_hours_context, memory_context, related_stock_context]:
        value = source.get("warnings") if isinstance(source, Mapping) else None
        if isinstance(value, list):
            warnings.extend(str(item) for item in value)

    source_trace = list(dict.fromkeys([
        *(payload.get("source_trace") or []),
        *(runtime_context.get("source_trace") or []),
        *("krx_symbol_supply_news_report" for _ in [0] if report),
        *("krx_symbol_flow_snapshot_v2" for _ in [0] if symbol_flow),
        *("krx_flow_snapshot" for _ in [0] if flow_snapshot),
        *("derived:theme_context" for _ in [0] if derived_theme_context),
        *("derived:related_stock_context" for _ in [0] if derived_related_stock_context),
        *("krx_theme_leader_scan" for _ in [0] if theme_context and not derived_theme_context),
        *("derived:condition_result" for _ in [0] if derived_condition_result),
        *("krx_condition_scan_report" for _ in [0] if condition_result and not derived_condition_result),
        *("derived:rankings_context" for _ in [0] if derived_rankings),
        *("krx_flow_rank_scan" for _ in [0] if rankings and not derived_rankings),
        *("kiwoom:market_context" for _ in [0] if market_context),
        *("global:macro_context" for _ in [0] if global_macro_context),
        *("disclosure:context" for _ in [0] if disclosure_context),
        *("liquidity:context" for _ in [0] if liquidity_context),
        *("catalyst:context" for _ in [0] if catalyst_context),
        *("fundamental:context" for _ in [0] if fundamental_context),
        *("overhang:context" for _ in [0] if overhang_context),
        *("relative_strength:context" for _ in [0] if relative_strength_context),
        *("after_hours:context" for _ in [0] if after_hours_context),
        *("memory:context" for _ in [0] if memory_context),
        *("related_stock:context" for _ in [0] if related_stock_context and not derived_related_stock_context),
        *("derived:technical" for _ in [0] if derived_technical),
        *("naver_stock_news" for _ in [0] if news),
        *("kiwoom_venue_quote" for _ in [0] if kiwoom_quote),
    ]))

    return _augment_evidence(EvidenceBundle(
        symbol=str(symbol),
        name=name,
        as_of_date=as_of_date,
        collected_at=collected_at,
        flow_snapshot=flow_snapshot,
        symbol_flow=symbol_flow,
        rankings=rankings,
        market_context=market_context,
        global_macro_context=global_macro_context,
        disclosure_context=disclosure_context,
        liquidity_context=liquidity_context,
        catalyst_context=catalyst_context,
        fundamental_context=fundamental_context,
        overhang_context=overhang_context,
        relative_strength_context=relative_strength_context,
        after_hours_context=after_hours_context,
        memory_context=memory_context,
        related_stock_context=related_stock_context,
        news=news,
        integration=integration,
        kiwoom_quote=kiwoom_quote,
        quote=quote,
        theme_context=theme_context,
        condition_result=condition_result,
        technical=technical,
        warnings=list(dict.fromkeys(warnings)),
        source_trace=source_trace,
    ))


def build_live_evidence(
    symbol: str,
    *,
    client: Any | None = None,
    include_rankings: bool = False,
    include_market_context: bool = True,
    include_global_macro: bool | None = None,
    include_theme: bool = False,
    include_condition: bool = False,
    max_news: int = 5,
    chart_minute_scope: str = "5",
    chart_venue: str = "SOR",
    chart_visible_count: Any = None,
) -> EvidenceBundle:
    """기존 kr-stock-agent 함수를 선택적으로 호출해 원자료 묶음을 만든다.

    이 함수는 새 폴더 안에만 존재하며 기존 코드를 수정하지 않는다. Kiwoom 호출은
    데이터 조회 클라이언트만 사용하도록 설계했고 주문 관련 함수는 호출하지 않는다.
    """

    warnings: list[str] = []
    source_trace: list[str] = []
    flow_snapshot: dict[str, Any] = {}
    symbol_flow: dict[str, Any] = {}
    rankings: dict[str, Any] = {}
    market_context: dict[str, Any] = {}
    global_macro_context: dict[str, Any] = {}
    disclosure_context: dict[str, Any] = {}
    liquidity_context: dict[str, Any] = {}
    catalyst_context: dict[str, Any] = {}
    fundamental_context: dict[str, Any] = {}
    overhang_context: dict[str, Any] = {}
    relative_strength_context: dict[str, Any] = {}
    after_hours_context: dict[str, Any] = {}
    memory_context: dict[str, Any] = {}
    related_stock_context: dict[str, Any] = {}
    news_items: list[dict[str, Any]] = []
    integration: dict[str, Any] = {}
    kiwoom_quote: dict[str, Any] = {}
    quote: dict[str, Any] = {}
    theme_context: dict[str, Any] = {}
    condition_result: dict[str, Any] = {}
    technical: dict[str, Any] = {}
    chart_bundle: dict[str, Any] = {}

    if client is None:
        try:
            from src.kr.kiwoom.client import build_kiwoom_data_client

            client = build_kiwoom_data_client()
            source_trace.append("kiwoom:data_client")
        except Exception as exc:  # pragma: no cover - 환경 의존 경로
            warnings.append(f"Kiwoom 데이터 클라이언트 생성 실패: {exc}")

    if client is not None:
        try:
            from src.kr.flow.snapshot import build_krx_flow_snapshot

            flow_snapshot = build_krx_flow_snapshot([symbol], client=client)
            source_trace.append("kiwoom:flow_snapshot")
        except Exception as exc:  # pragma: no cover - 외부 API 의존
            warnings.append(f"Kiwoom 수급 스냅샷 실패: {exc}")

        try:
            from src.kr.flow.symbol_flow import build_krx_symbol_flow_snapshot_v2

            symbol_flow = build_krx_symbol_flow_snapshot_v2(client, symbol)
            source_trace.append("kiwoom:symbol_flow_v2")
        except Exception as exc:  # pragma: no cover - 외부 API 의존
            warnings.append(f"Kiwoom 종목 수급 v2 실패: {exc}")

        try:
            from src.kr.kiwoom.quotes import fetch_kiwoom_venue_quote_bundle

            kiwoom_quote = fetch_kiwoom_venue_quote_bundle(symbol, client=client)
            if kiwoom_quote.get("best"):
                source_trace.append("kiwoom:venue_quote")
            for warning in kiwoom_quote.get("warnings") or []:
                warnings.append(str(warning))
        except Exception as exc:  # pragma: no cover - 외부 API 의존
            warnings.append(f"Kiwoom SOR 시세 조회 실패: {exc}")

        try:
            from src.kr.kiwoom.charts import fetch_kiwoom_chart_bundle

            chart_bundle = fetch_kiwoom_chart_bundle(symbol, client=client, minute_scope=chart_minute_scope, chart_venue=chart_venue, max_candles=chart_visible_count)
            if chart_bundle.get("periods"):
                source_trace.append("kiwoom:chart")
            for warning in chart_bundle.get("warnings") or []:
                warnings.append(str(warning))
        except Exception as exc:  # pragma: no cover - 외부 API 의존
            warnings.append(f"Kiwoom 차트 조회 실패: {exc}")

        if include_rankings:
            try:
                from src.kr.flow.rank_scan import build_krx_flow_rank_scan

                rankings = build_krx_flow_rank_scan(client=client)
                source_trace.append("kiwoom:rank_scan")
            except Exception as exc:  # pragma: no cover
                warnings.append(f"Kiwoom 랭킹 스캔 실패: {exc}")

        if include_market_context:
            try:
                from src.kr.market.context import build_krx_market_context

                market_context = build_krx_market_context(client)
                source_trace.append("kiwoom:market_context")
                for warning in market_context.get("warnings") or []:
                    warnings.append(str(warning))
            except Exception as exc:  # pragma: no cover
                warnings.append(f"Kiwoom 시장 컨텍스트 실패: {exc}")

    if include_global_macro is None:
        include_global_macro = _env_bool("KR_TRADING_AGENTS_INCLUDE_GLOBAL_MACRO", default=False)
    if include_global_macro:
        try:
            from src.kr.market.global_context import build_global_macro_context

            global_macro_context = build_global_macro_context()
            if global_macro_context.get("instruments"):
                source_trace.append("global:macro_context")
            for warning in global_macro_context.get("warnings") or []:
                warnings.append(str(warning))
        except Exception as exc:  # pragma: no cover - 외부 네트워크 의존
            warnings.append(f"해외/매크로 컨텍스트 실패: {exc}")

    if max_news > 0:
        try:
            from src.kr.news.symbol_supply_news import fetch_naver_stock_news

            try:
                news_items = fetch_naver_stock_news(symbol, limit=max_news)
                source_trace.append("naver:mobile_stock_news")
            except Exception as exc:  # pragma: no cover - 네트워크 의존
                warnings.append(f"Naver 뉴스 수집 실패: {exc}")
        except Exception as exc:  # pragma: no cover - import/환경 의존
            warnings.append(f"Naver 수집 모듈 로드 실패: {exc}")

    if include_theme:
        try:
            from src.kr.theme.leader_scan import build_krx_theme_leader_report

            theme_context = build_krx_theme_leader_report()
            source_trace.append("theme:leader_scan")
        except Exception as exc:  # pragma: no cover
            warnings.append(f"테마 리더 스캔 실패: {exc}")

    if include_condition:
        condition_result = {
            "note": "조건검색은 후보군 입력이 필요하므로 live evidence 기본 경로에서는 실행하지 않음",
            "passed": None,
        }

    name = None
    try:
        first_stock = (flow_snapshot.get("stocks") or [])[0]
        name = ((first_stock.get("basic") or {}).get("name") or first_stock.get("name")) if isinstance(first_stock, dict) else None
    except Exception:
        name = None
    if _env_bool("KR_TRADING_AGENTS_ENABLE_OPENDART", default=True):
        try:
            from src.kr.disclosure.opendart import build_opendart_context

            dart_context = build_opendart_context(symbol, name=name)
            if dart_context.get("status") != "api_key_missing":
                source_trace.append("opendart:context")
            disclosure_context = dict(dart_context.get("disclosure_context") or {})
            if dart_context.get("fundamental_context"):
                fundamental_context = dict(dart_context.get("fundamental_context") or {})
            if dart_context.get("overhang_context"):
                overhang_context = dict(dart_context.get("overhang_context") or {})
            for warning in dart_context.get("warnings") or []:
                warnings.append(str(warning))
        except Exception as exc:  # pragma: no cover - 외부 API/환경 의존
            warnings.append(f"OpenDART 컨텍스트 실패: {exc}")

    collected_at = _first_existing(
        kiwoom_quote.get("collected_at"),
        symbol_flow.get("collected_at"),
        flow_snapshot.get("collected_at"),
        market_context.get("collected_at"),
        global_macro_context.get("collected_at"),
        disclosure_context.get("collected_at"),
        fundamental_context.get("collected_at"),
        overhang_context.get("collected_at"),
        _now_kst_iso(),
    )
    as_of_date = _first_existing(symbol_flow.get("requested_date"), _today_kst())
    technical = _derive_technical(symbol_flow=symbol_flow, flow_snapshot=flow_snapshot, kiwoom_quote=kiwoom_quote)
    if chart_bundle:
        technical["chart"] = chart_bundle
        daily_summary = ((chart_bundle.get("periods") or {}).get("daily") or {}).get("summary") or {}
        minute_summary = ((chart_bundle.get("periods") or {}).get("minute") or {}).get("summary") or {}
        for key in ("ma5", "ma20", "ma60", "breakout", "previous_high", "period_high", "period_low"):
            if key in daily_summary and daily_summary.get(key) not in (None, ""):
                technical[f"daily_{key}"] = daily_summary.get(key)
        if minute_summary:
            technical["minute_latest_label"] = minute_summary.get("latest_label")
            technical["minute_close"] = minute_summary.get("close")
    if technical:
        source_trace.append("derived:technical")
    if not theme_context:
        theme_context = _derive_theme_context(symbol, name, news_items)
        if theme_context:
            source_trace.append("derived:theme_context")
    related_stock_context = _derive_related_stock_context(symbol, name, theme_context)
    if related_stock_context:
        source_trace.append("derived:related_stock_context")
    if not condition_result:
        condition_result = _derive_condition_result(
            symbol=symbol,
            name=name,
            symbol_flow=symbol_flow,
            technical=technical,
            theme_context=theme_context,
            collected_at=collected_at,
        )
        if condition_result:
            source_trace.append("derived:condition_result")
    if not rankings:
        rankings = _derive_rankings_context(
            symbol=symbol,
            name=name,
            flow_snapshot=flow_snapshot,
            symbol_flow=symbol_flow,
            technical=technical,
        )
        if rankings:
            source_trace.append("derived:rankings_context")
    return _augment_evidence(EvidenceBundle(
        symbol=symbol,
        name=name,
        as_of_date=as_of_date,
        collected_at=collected_at,
        flow_snapshot=flow_snapshot,
        symbol_flow=symbol_flow,
        rankings=rankings,
        market_context=market_context,
        global_macro_context=global_macro_context,
        disclosure_context=disclosure_context,
        liquidity_context=liquidity_context,
        catalyst_context=catalyst_context,
        fundamental_context=fundamental_context,
        overhang_context=overhang_context,
        relative_strength_context=relative_strength_context,
        after_hours_context=after_hours_context,
        memory_context=memory_context,
        related_stock_context=related_stock_context,
        news=news_items,
        integration=integration,
        kiwoom_quote=kiwoom_quote,
        quote=quote,
        theme_context=theme_context,
        condition_result=condition_result,
        technical=technical,
        warnings=warnings,
        source_trace=list(dict.fromkeys(source_trace)),
    ))

