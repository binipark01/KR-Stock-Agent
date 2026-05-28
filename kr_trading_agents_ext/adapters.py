from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from .schemas import EvidenceBundle
from .utils import contains_any, find_first_number, flatten_text, to_number


KST = timezone(timedelta(hours=9))


def _now_kst_iso() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def _today_kst() -> str:
    return datetime.now(KST).strftime("%Y%m%d")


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
    evidence.source_trace = _sanitize_source_trace([*evidence.source_trace, *derived_trace])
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

    has_source_data = any([report, symbol_flow, flow_snapshot, theme_context, condition_result, rankings, technical, news, kiwoom_quote])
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
        _now_kst_iso(),
    )
    as_of_date = _first_existing(payload.get("as_of_date"), runtime_context.get("as_of_date"), symbol_flow.get("requested_date"), _today_kst())

    derived_technical = False
    derived_theme_context = False
    derived_condition_result = False
    derived_rankings = False
    if not technical:
        technical = _derive_technical(symbol_flow=symbol_flow, flow_snapshot=flow_snapshot, kiwoom_quote=kiwoom_quote)
        derived_technical = bool(technical)
    if not theme_context:
        theme_context = _derive_theme_context(str(symbol), str(name) if name else None, news)
        derived_theme_context = bool(theme_context)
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
    for source in [payload, runtime_context, report, symbol_flow, flow_snapshot]:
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
        *("krx_theme_leader_scan" for _ in [0] if theme_context and not derived_theme_context),
        *("derived:condition_result" for _ in [0] if derived_condition_result),
        *("krx_condition_scan_report" for _ in [0] if condition_result and not derived_condition_result),
        *("derived:rankings_context" for _ in [0] if derived_rankings),
        *("krx_flow_rank_scan" for _ in [0] if rankings and not derived_rankings),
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
    include_theme: bool = False,
    include_condition: bool = False,
    max_news: int = 5,
    chart_minute_scope: str = "5",
    chart_venue: str = "SOR",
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

            chart_bundle = fetch_kiwoom_chart_bundle(symbol, client=client, minute_scope=chart_minute_scope, chart_venue=chart_venue)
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
    collected_at = _first_existing(kiwoom_quote.get("collected_at"), symbol_flow.get("collected_at"), flow_snapshot.get("collected_at"), _now_kst_iso())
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

