from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from .schemas import EvidenceBundle


def evidence_from_json(path: str | Path) -> EvidenceBundle:
    payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return EvidenceBundle.from_mapping(payload)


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
        return EvidenceBundle.from_mapping(explicit)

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
        *("krx_theme_leader_scan" for _ in [0] if theme_context),
        *("krx_condition_scan_report" for _ in [0] if condition_result),
        *("krx_flow_rank_scan" for _ in [0] if rankings),
        *("naver_stock_news" for _ in [0] if news),
        *("kiwoom_venue_quote" for _ in [0] if kiwoom_quote),
    ]))

    return EvidenceBundle(
        symbol=str(symbol),
        name=_first_existing(payload.get("name"), report.get("name"), symbol_flow.get("name")),
        as_of_date=_first_existing(payload.get("as_of_date"), runtime_context.get("as_of_date"), symbol_flow.get("requested_date")),
        collected_at=_first_existing(payload.get("collected_at"), runtime_context.get("collected_at"), report.get("collected_at"), symbol_flow.get("collected_at"), flow_snapshot.get("collected_at")),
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
    )


def build_live_evidence(
    symbol: str,
    *,
    client: Any | None = None,
    include_rankings: bool = False,
    include_theme: bool = False,
    include_condition: bool = False,
    max_news: int = 5,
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

        if include_rankings:
            try:
                from src.kr.flow.rank_scan import build_krx_flow_rank_scan

                rankings = build_krx_flow_rank_scan(client=client)
                source_trace.append("kiwoom:rank_scan")
            except Exception as exc:  # pragma: no cover
                warnings.append(f"Kiwoom 랭킹 스캔 실패: {exc}")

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
    return EvidenceBundle(
        symbol=symbol,
        name=name,
        flow_snapshot=flow_snapshot,
        symbol_flow=symbol_flow,
        rankings=rankings,
        news=news_items,
        integration=integration,
        kiwoom_quote=kiwoom_quote,
        quote=quote,
        theme_context=theme_context,
        condition_result=condition_result,
        warnings=warnings,
        source_trace=source_trace,
    )

