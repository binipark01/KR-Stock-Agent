from __future__ import annotations

from dataclasses import asdict, is_dataclass
from datetime import datetime, time, timedelta
from typing import Any

from .analysts import analyze_condition, analyze_flow, analyze_news, analyze_technical, analyze_theme
from .context_derivers import report_to_hint
from .manjoo_strategies import analyze_manjoo_strategy, evaluate_manjoo_strategies
from .schemas import AnalysisConfig, EvidenceBundle, to_plain
from .strategies import analyze_strategy, evaluate_strategies
from .utils import find_first_number, to_number


def _compact(value: Any, *, depth: int = 0, max_list: int = 8) -> Any:
    if is_dataclass(value):
        value = asdict(value)
    if isinstance(value, dict):
        if depth >= 4:
            return {str(k): _compact(v, depth=depth + 1, max_list=max_list) for k, v in list(value.items())[:12] if v not in (None, "", [], {})}
        return {str(k): _compact(v, depth=depth + 1, max_list=max_list) for k, v in value.items() if v not in (None, "", [], {})}
    if isinstance(value, list):
        return [_compact(item, depth=depth + 1, max_list=max_list) for item in value[:max_list]]
    return value


def _add_fact(facts: list[dict[str, Any]], fact_id: str, label: str, value: Any, *, source: str, freshness: str | None = None) -> None:
    if value in (None, "", [], {}):
        return
    facts.append({"id": fact_id, "label": label, "value": value, "source": source, "freshness": freshness or "unknown"})


def _amount_to_won(value: Any, unit: Any, *, raw_evidence: dict[str, Any] | None = None) -> float | None:
    number = to_number(value)
    if number is None:
        return None
    unit_text = str(unit or "").strip().lower()
    if "million" in unit_text or "백만" in unit_text:
        return number * 1_000_000
    if "thousand" in unit_text or "천" in unit_text:
        return number * 1_000
    if unit_text in {"krw", "won", "원"}:
        return number
    # Kiwoom ka10059/ka90013 계열은 보통 백만원 단위다. 단위가 누락된 옛 payload는
    # 아주 큰 값이면 이미 원 단위로 보고, 작은 값이면 백만원 단위 가능성을 열어둔다.
    raw_keys = set((raw_evidence or {}).keys())
    if raw_keys.intersection({"ka10059_amt_row", "ka10066_amt_row", "ka90008_row", "ka90013_row"}) and abs(number) < 10_000_000:
        return number * 1_000_000
    if not unit_text and abs(number) < 10_000_000:
        return number * 1_000_000
    return number


def _flow_direction(value: float | None) -> str:
    if value is None:
        return "unknown"
    if value > 0:
        return "buy"
    if value < 0:
        return "sell"
    return "flat"


def _parse_yyyymmdd(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if len(text) != 8 or not text.isdigit():
        return None
    try:
        return datetime.strptime(text, "%Y%m%d")
    except ValueError:
        return None


def _parse_collected_at(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _previous_business_day(value: datetime) -> datetime:
    current = value - timedelta(days=1)
    while current.weekday() >= 5:
        current -= timedelta(days=1)
    return current


def _flow_data_dates(symbol_flow: dict[str, Any]) -> list[str]:
    dates: list[str] = []
    flow_freshness = symbol_flow.get("flow_freshness") if isinstance(symbol_flow.get("flow_freshness"), dict) else {}
    for meta in flow_freshness.values():
        if isinstance(meta, dict):
            date = str(meta.get("data_date") or "")
            if len(date) == 8 and date.isdigit():
                dates.append(date)
    data_dates = symbol_flow.get("data_dates") if isinstance(symbol_flow.get("data_dates"), dict) else {}
    for value in data_dates.values():
        date = str(value or "")
        if len(date) == 8 and date.isdigit():
            dates.append(date)
    return sorted(set(dates))


def derive_market_session_context(evidence: EvidenceBundle) -> dict[str, Any]:
    symbol_flow = evidence.symbol_flow if isinstance(evidence.symbol_flow, dict) else {}
    requested_date = str(symbol_flow.get("requested_date") or evidence.as_of_date or "")
    collected_at = evidence.collected_at
    collected_dt = _parse_collected_at(collected_at)
    requested_dt = _parse_yyyymmdd(requested_date)
    base_dt = collected_dt or requested_dt
    if base_dt is None:
        return {
            "status": "unknown",
            "requested_date": requested_date,
            "collected_at": collected_at,
            "flow_data_date_status": "unknown",
            "acceptable_latest_completed_flow": False,
        }

    clock = base_dt.time()
    if base_dt.weekday() >= 5:
        session_status = "non_trading_day"
        expected_dt = _previous_business_day(base_dt)
    elif clock < time(9, 0):
        session_status = "pre_open"
        expected_dt = _previous_business_day(base_dt)
    elif clock < time(15, 30):
        session_status = "regular_session"
        expected_dt = base_dt
    elif clock < time(18, 0):
        session_status = "after_close"
        expected_dt = base_dt
    else:
        session_status = "post_close"
        expected_dt = base_dt

    expected_date = expected_dt.strftime("%Y%m%d")
    collected_date = base_dt.strftime("%Y%m%d")
    flow_dates = _flow_data_dates(symbol_flow)
    latest_flow_data_date = flow_dates[-1] if flow_dates else ""
    if latest_flow_data_date == expected_date:
        flow_status = "current_session_or_latest_completed_ok" if session_status == "regular_session" else "latest_completed_trading_day_ok"
    elif latest_flow_data_date == requested_date:
        flow_status = "requested_date_match"
    elif latest_flow_data_date:
        latest_dt = _parse_yyyymmdd(latest_flow_data_date)
        expected_parsed = _parse_yyyymmdd(expected_date)
        if latest_dt and expected_parsed and latest_dt < expected_parsed:
            flow_status = "stale_for_session"
        else:
            flow_status = "date_mismatch_review"
    else:
        flow_status = "not_collected"

    acceptable = flow_status in {
        "latest_completed_trading_day_ok",
        "current_session_or_latest_completed_ok",
        "requested_date_match",
    }
    if acceptable and session_status != "regular_session":
        interpretation = "장전/장마감/휴장 상태에서는 최신 완료 거래일 수급이면 요청일과 달라도 정상 기준일로 해석한다."
    elif session_status == "regular_session":
        interpretation = "정규장 중에는 당일/장중 수급 최신성 확인이 필요하다."
    else:
        interpretation = "수급 기준일을 세션 상태와 함께 재확인해야 한다."

    return {
        "status": session_status,
        "requested_date": requested_date,
        "collected_date": collected_date,
        "collected_at": collected_at,
        "expected_flow_data_date": expected_date,
        "latest_flow_data_date": latest_flow_data_date,
        "flow_data_dates": flow_dates,
        "flow_data_date_status": flow_status,
        "acceptable_latest_completed_flow": acceptable,
        "interpretation": interpretation,
    }


def _flow_data_notes(
    symbol_flow: dict[str, Any],
    actor_rows: list[dict[str, Any]],
    session_context: dict[str, Any] | None = None,
) -> list[str]:
    notes: list[str] = []
    session_context = session_context or {}
    acceptable_completed = bool(session_context.get("acceptable_latest_completed_flow"))
    expected_date = str(session_context.get("expected_flow_data_date") or "")
    for raw in symbol_flow.get("warnings") or []:
        if raw:
            notes.append(str(raw))
    if symbol_flow.get("previous_session_fallback"):
        notes.append("previous_session_fallback=true")
    if symbol_flow.get("is_today_confirmed") is False:
        notes.append("is_today_confirmed=false")
    for row in actor_rows:
        freshness = row.get("freshness") if isinstance(row.get("freshness"), dict) else {}
        basis = str(freshness.get("basis") or "")
        note = str(freshness.get("note") or "")
        data_date = str(freshness.get("data_date") or "")
        requested_date = str(symbol_flow.get("requested_date") or "")
        if basis or note:
            notes.append(f"{row['actor_label']} basis={basis or note}")
        if requested_date and data_date and requested_date != data_date:
            if not (acceptable_completed and (not expected_date or data_date == expected_date)):
                notes.append(f"{row['actor_label']} data_date={data_date}, requested_date={requested_date}")
    return list(dict.fromkeys(notes))[:8]


def derive_flow_inputs(evidence: EvidenceBundle, session_context: dict[str, Any] | None = None) -> dict[str, Any]:
    """수급 에이전트에 넘길 원자료를 actor별 표준 필드로 정리한다."""

    symbol_flow = evidence.symbol_flow if isinstance(evidence.symbol_flow, dict) else {}
    session_context = session_context or derive_market_session_context(evidence)
    raw_evidence = symbol_flow.get("raw_evidence") if isinstance(symbol_flow.get("raw_evidence"), dict) else {}
    flow_freshness = symbol_flow.get("flow_freshness") if isinstance(symbol_flow.get("flow_freshness"), dict) else {}
    market_data = {
        "flow_snapshot": evidence.flow_snapshot,
        "symbol_flow": evidence.symbol_flow,
        "technical": evidence.technical,
        "rankings": evidence.rankings,
    }
    trading_value = find_first_number(market_data, ["trading_value", "accumulated_trading_value", "accumulatedTradingValue", "거래대금"])
    pct_change = find_first_number(market_data, ["pct_change", "change_pct", "fluctuationsRatio"])
    volume = find_first_number(market_data, ["volume", "trde_qty", "거래량"])

    actor_defs = [
        ("program", "프로그램", "program_net_buy_qty", "program_net_buy_amt", "program_net_buy_amt_unit", "flow.program"),
        ("foreign", "외국인", "foreign_net_buy_qty", "foreign_net_buy_amt", "foreign_net_buy_amt_unit", "flow.foreign"),
        ("institution", "기관", "institution_net_buy_qty", "institution_net_buy_amt", "institution_net_buy_amt_unit", "flow.institution"),
        ("individual", "개인", "individual_net_buy_qty", "individual_net_buy_amt", "individual_net_buy_amt_unit", "flow.individual"),
    ]
    actor_rows: list[dict[str, Any]] = []
    for actor, label, qty_key, amount_key, unit_key, ref_prefix in actor_defs:
        qty = to_number(symbol_flow.get(qty_key))
        amount_won = _amount_to_won(symbol_flow.get(amount_key), symbol_flow.get(unit_key), raw_evidence=raw_evidence)
        amount_million = round(amount_won / 1_000_000, 2) if amount_won is not None else None
        trading_value_share_pct = None
        if amount_won is not None and trading_value and trading_value > 0:
            trading_value_share_pct = round(abs(amount_won) / trading_value * 100, 2)
        basis_value = amount_won if amount_won is not None else qty
        freshness = flow_freshness.get(actor) if isinstance(flow_freshness.get(actor), dict) else {}
        refs = [f"{ref_prefix}.amount" if amount_won is not None else f"{ref_prefix}.qty"]
        if trading_value is not None:
            refs.append("market.trading_value")
        if pct_change is not None:
            refs.append("technical.pct_change")
        row = {
            "actor": actor,
            "actor_label": label,
            "net_buy_side": _flow_direction(basis_value),
            "net_buy_qty": qty,
            "net_buy_amount_raw": to_number(symbol_flow.get(amount_key)),
            "amount_million_krw": amount_million,
            "amount_won": amount_won,
            "amount_unit": symbol_flow.get(unit_key) or "",
            "trading_value_share_pct": trading_value_share_pct,
            "freshness": freshness,
            "source_refs": refs,
        }
        actor_rows.append(row)

    return {
        "status": "ok" if symbol_flow else "not_collected",
        "actors": actor_rows,
        "market_fields": {
            "trading_value": trading_value,
            "volume": volume,
            "pct_change": pct_change,
        },
        "session_context": session_context,
        "data_notes": _flow_data_notes(symbol_flow, actor_rows, session_context),
        "raw_keys_present": sorted(key for key, value in symbol_flow.items() if value not in (None, "", [], {}))[:30],
        "source_refs": ["raw_sections.symbol_flow", "raw_sections.flow_snapshot", "market.trading_value", "market.volume", "technical.pct_change"],
    }


def normalize_evidence(evidence: EvidenceBundle, config: AnalysisConfig | None = None, user_request: str | None = None) -> dict[str, Any]:
    """LLM이 볼 compact evidence와 source_refs 가능한 fact index를 만든다."""

    config = config or AnalysisConfig()
    facts: list[dict[str, Any]] = []
    kiwoom_best = evidence.kiwoom_quote.get("best") if isinstance(evidence.kiwoom_quote.get("best"), dict) else {}
    _add_fact(facts, "identity.symbol", "종목코드", evidence.symbol, source="request")
    _add_fact(facts, "identity.name", "종목명", evidence.name, source="request")
    _add_fact(facts, "data.as_of_date", "기준일", evidence.as_of_date, source="adapter", freshness=evidence.collected_at)
    _add_fact(facts, "data.collected_at", "수집시각", evidence.collected_at, source="adapter", freshness=evidence.collected_at)
    _add_fact(facts, "quote.kiwoom.sor_price", "Kiwoom SOR 현재가", kiwoom_best.get("current_price"), source="kiwoom:sor_quote", freshness=kiwoom_best.get("collected_at"))
    _add_fact(facts, "quote.kiwoom.sor_change_pct", "Kiwoom SOR 등락률", kiwoom_best.get("change_pct"), source="kiwoom:sor_quote", freshness=kiwoom_best.get("collected_at"))

    sf = evidence.symbol_flow if isinstance(evidence.symbol_flow, dict) else {}
    sf_freshness = sf.get("collected_at") or evidence.collected_at
    flow_freshness = sf.get("flow_freshness") if isinstance(sf.get("flow_freshness"), dict) else {}
    market_session_context = derive_market_session_context(evidence)

    def _flow_time(key: str) -> str | None:
        meta = flow_freshness.get(key) if isinstance(flow_freshness.get(key), dict) else {}
        return meta.get("time") or meta.get("collected_at") or meta.get("data_date") or sf_freshness

    _add_fact(facts, "flow.program.qty", "프로그램 순매수 수량", sf.get("program_net_buy_qty"), source="kiwoom:symbol_flow", freshness=_flow_time("program"))
    _add_fact(facts, "flow.program.amount", "프로그램 순매수 금액", sf.get("program_net_buy_amt"), source="kiwoom:symbol_flow", freshness=_flow_time("program"))
    _add_fact(facts, "flow.foreign.qty", "외국인 순매수 수량", sf.get("foreign_net_buy_qty"), source="kiwoom:symbol_flow", freshness=_flow_time("foreign"))
    _add_fact(facts, "flow.foreign.amount", "외국인 순매수 금액", sf.get("foreign_net_buy_amt"), source="kiwoom:symbol_flow", freshness=_flow_time("foreign"))
    _add_fact(facts, "flow.institution.qty", "기관 순매수 수량", sf.get("institution_net_buy_qty"), source="kiwoom:symbol_flow", freshness=_flow_time("institution"))
    _add_fact(facts, "flow.institution.amount", "기관 순매수 금액", sf.get("institution_net_buy_amt"), source="kiwoom:symbol_flow", freshness=_flow_time("institution"))
    _add_fact(facts, "flow.individual.qty", "개인 순매수 수량", sf.get("individual_net_buy_qty"), source="kiwoom:symbol_flow", freshness=_flow_time("individual"))
    _add_fact(facts, "flow.individual.amount", "개인 순매수 금액", sf.get("individual_net_buy_amt"), source="kiwoom:symbol_flow", freshness=_flow_time("individual"))
    _add_fact(facts, "data.market_session_status", "시장 세션 상태", market_session_context.get("status"), source="derived:market_session", freshness=evidence.collected_at)
    _add_fact(facts, "data.expected_flow_data_date", "기대 수급 기준일", market_session_context.get("expected_flow_data_date"), source="derived:market_session", freshness=evidence.collected_at)
    _add_fact(facts, "data.latest_flow_data_date", "최신 수급 기준일", market_session_context.get("latest_flow_data_date"), source="derived:market_session", freshness=evidence.collected_at)
    _add_fact(facts, "data.flow_data_date_status", "수급 기준일 판정", market_session_context.get("flow_data_date_status"), source="derived:market_session", freshness=evidence.collected_at)

    market_data = {
        "flow_snapshot": evidence.flow_snapshot,
        "symbol_flow": evidence.symbol_flow,
        "technical": evidence.technical,
        "rankings": evidence.rankings,
    }
    _add_fact(facts, "market.trading_value", "거래대금", find_first_number(market_data, ["trading_value", "accumulated_trading_value", "accumulatedTradingValue", "거래대금"]), source="kiwoom", freshness=evidence.collected_at)
    _add_fact(facts, "market.volume", "거래량", find_first_number(market_data, ["volume", "trde_qty", "거래량"]), source="kiwoom", freshness=evidence.collected_at)
    _add_fact(facts, "technical.pct_change", "등락률", find_first_number(market_data, ["pct_change", "change_pct", "fluctuationsRatio"]), source="technical/kiwoom", freshness=evidence.collected_at)
    _add_fact(facts, "technical.day_range_position_pct", "당일 가격 위치", find_first_number(market_data, ["day_range_position_pct", "close_position_pct"]), source="technical/kiwoom", freshness=evidence.collected_at)
    _add_fact(facts, "technical.round_figure_distance_pct", "라운드피겨 거리", find_first_number(market_data, ["round_figure_distance_pct"]), source="technical/kiwoom", freshness=evidence.collected_at)
    _add_fact(facts, "technical.ma20_gap", "20일선 이격", find_first_number(market_data, ["ma20_gap", "20일선이격"]), source="technical", freshness=evidence.collected_at)
    _add_fact(facts, "technical.breakout", "돌파 신호", find_first_number(market_data, ["breakout", "high_breakout", "전고점돌파"]), source="technical", freshness=evidence.collected_at)
    flow_inputs = derive_flow_inputs(evidence, session_context=market_session_context)
    _add_fact(facts, "flow.inputs.actor_count", "수급 정리 대상 수", len(flow_inputs.get("actors") or []), source="derived:flow_inputs", freshness=evidence.collected_at)
    _add_fact(facts, "flow.inputs.data_notes", "수급 원자료 메모", flow_inputs.get("data_notes"), source="derived:flow_inputs", freshness=evidence.collected_at)

    mc = evidence.market_context if isinstance(evidence.market_context, dict) else {}
    indices = mc.get("indices") if isinstance(mc.get("indices"), dict) else {}
    kospi = indices.get("kospi") if isinstance(indices.get("kospi"), dict) else {}
    kosdaq = indices.get("kosdaq") if isinstance(indices.get("kosdaq"), dict) else {}
    _add_fact(facts, "market_context.regime", "시장 regime", mc.get("market_regime"), source="kiwoom:market_context", freshness=mc.get("collected_at"))
    _add_fact(facts, "market_context.kospi.current", "코스피 지수", kospi.get("current"), source="kiwoom:sector_index", freshness=mc.get("collected_at"))
    _add_fact(facts, "market_context.kospi.change_pct", "코스피 등락률", kospi.get("change_pct"), source="kiwoom:sector_index", freshness=mc.get("collected_at"))
    _add_fact(facts, "market_context.kosdaq.current", "코스닥 지수", kosdaq.get("current"), source="kiwoom:sector_index", freshness=mc.get("collected_at"))
    _add_fact(facts, "market_context.kosdaq.change_pct", "코스닥 등락률", kosdaq.get("change_pct"), source="kiwoom:sector_index", freshness=mc.get("collected_at"))

    gmc = evidence.global_macro_context if isinstance(evidence.global_macro_context, dict) else {}
    macro_items = gmc.get("instruments") if isinstance(gmc.get("instruments"), dict) else {}

    def _macro_item(*keys: str) -> dict[str, Any]:
        for key in keys:
            value = macro_items.get(key)
            if isinstance(value, dict):
                return value
        return {}

    nasdaq = _macro_item("nasdaq", "qqq")
    nasdaq_futures = _macro_item("nasdaq_futures", "nq")
    sp500 = _macro_item("sp500", "spy")
    dow = _macro_item("dow", "dia")
    sox = _macro_item("sox", "soxx", "semiconductor")
    usdkrw = _macro_item("usdkrw", "usd_krw", "krw")
    us10y = _macro_item("us10y", "tnx", "us_10y")
    wti = _macro_item("wti", "oil")
    vix = _macro_item("vix")
    _add_fact(facts, "global_macro.regime", "해외/매크로 regime", gmc.get("macro_regime"), source="global:macro_context", freshness=gmc.get("collected_at"))
    _add_fact(facts, "global_macro.nasdaq_futures.change_pct", "나스닥 선물 등락률", nasdaq_futures.get("change_pct"), source=str(nasdaq_futures.get("source") or "global:macro_context"), freshness=gmc.get("collected_at"))
    _add_fact(facts, "global_macro.nasdaq.change_pct", "나스닥 등락률", nasdaq.get("change_pct"), source=str(nasdaq.get("source") or "global:macro_context"), freshness=gmc.get("collected_at"))
    _add_fact(facts, "global_macro.sp500.change_pct", "S&P500 등락률", sp500.get("change_pct"), source=str(sp500.get("source") or "global:macro_context"), freshness=gmc.get("collected_at"))
    _add_fact(facts, "global_macro.dow.change_pct", "다우 등락률", dow.get("change_pct"), source=str(dow.get("source") or "global:macro_context"), freshness=gmc.get("collected_at"))
    _add_fact(facts, "global_macro.sox.change_pct", "미국 반도체 proxy 등락률", sox.get("change_pct"), source=str(sox.get("source") or "global:macro_context"), freshness=gmc.get("collected_at"))
    _add_fact(facts, "global_macro.usdkrw.price", "원/달러", usdkrw.get("price"), source=str(usdkrw.get("source") or "global:macro_context"), freshness=gmc.get("collected_at"))
    _add_fact(facts, "global_macro.usdkrw.change_pct", "원/달러 등락률", usdkrw.get("change_pct"), source=str(usdkrw.get("source") or "global:macro_context"), freshness=gmc.get("collected_at"))
    _add_fact(facts, "global_macro.us10y.price", "미국 10년물 금리 proxy", us10y.get("price"), source=str(us10y.get("source") or "global:macro_context"), freshness=gmc.get("collected_at"))
    _add_fact(facts, "global_macro.us10y.change", "미국 10년물 변화", us10y.get("change"), source=str(us10y.get("source") or "global:macro_context"), freshness=gmc.get("collected_at"))
    _add_fact(facts, "global_macro.wti.change_pct", "WTI 등락률", wti.get("change_pct"), source=str(wti.get("source") or "global:macro_context"), freshness=gmc.get("collected_at"))
    _add_fact(facts, "global_macro.vix.change_pct", "VIX 등락률", vix.get("change_pct"), source=str(vix.get("source") or "global:macro_context"), freshness=gmc.get("collected_at"))


    dc = evidence.disclosure_context if isinstance(evidence.disclosure_context, dict) else {}
    _add_fact(facts, "disclosure.status", "공시 수집 상태", dc.get("status"), source=str(dc.get("source") or "disclosure_context"), freshness=dc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "disclosure.blocker_count", "공시 고위험 건수", dc.get("blocker_count"), source=str(dc.get("source") or "disclosure_context"), freshness=dc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "disclosure.risk_flags", "공시 위험 플래그", dc.get("risk_flags"), source=str(dc.get("source") or "disclosure_context"), freshness=dc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "disclosure.latest_titles", "최근 공시/공시성 제목", dc.get("latest_titles"), source=str(dc.get("source") or "disclosure_context"), freshness=dc.get("collected_at") or evidence.collected_at)

    lc = evidence.liquidity_context if isinstance(evidence.liquidity_context, dict) else {}
    _add_fact(facts, "liquidity.trading_value", "거래대금", lc.get("trading_value"), source=str(lc.get("source") or "liquidity_context"), freshness=lc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "liquidity.spread_pct", "호가 스프레드", lc.get("spread_pct"), source=str(lc.get("source") or "liquidity_context"), freshness=lc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "liquidity.bid_ask_ratio", "매수/매도 잔량 비율", lc.get("bid_ask_ratio"), source=str(lc.get("source") or "liquidity_context"), freshness=lc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "liquidity.executable_hint", "체결 가능성 힌트", lc.get("executable_hint"), source=str(lc.get("source") or "liquidity_context"), freshness=lc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "liquidity.flags", "유동성 플래그", lc.get("flags"), source=str(lc.get("source") or "liquidity_context"), freshness=lc.get("collected_at") or evidence.collected_at)

    cc = evidence.catalyst_context if isinstance(evidence.catalyst_context, dict) else {}
    _add_fact(facts, "catalyst.sentiment_hint", "재료 방향 힌트", cc.get("sentiment_hint"), source=str(cc.get("source") or "catalyst_context"), freshness=cc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "catalyst.positive_keywords", "긍정 재료 키워드", cc.get("positive_keywords"), source=str(cc.get("source") or "catalyst_context"), freshness=cc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "catalyst.negative_keywords", "부정 재료 키워드", cc.get("negative_keywords"), source=str(cc.get("source") or "catalyst_context"), freshness=cc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "catalyst.latest_titles", "재료 관련 제목", cc.get("latest_titles"), source=str(cc.get("source") or "catalyst_context"), freshness=cc.get("collected_at") or evidence.collected_at)

    fc = evidence.fundamental_context if isinstance(evidence.fundamental_context, dict) else {}
    fmetrics = fc.get("metrics") if isinstance(fc.get("metrics"), dict) else {}
    _add_fact(facts, "fundamental.status", "실적/재무 수집 상태", fc.get("status"), source=str(fc.get("source") or "fundamental_context"), freshness=fc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "fundamental.revenue", "매출액", fmetrics.get("revenue"), source=str(fc.get("source") or "fundamental_context"), freshness=fc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "fundamental.operating_profit", "영업이익", fmetrics.get("operating_profit"), source=str(fc.get("source") or "fundamental_context"), freshness=fc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "fundamental.net_income", "순이익", fmetrics.get("net_income"), source=str(fc.get("source") or "fundamental_context"), freshness=fc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "fundamental.debt_ratio_pct", "부채비율", fmetrics.get("debt_ratio_pct") or fc.get("debt_ratio_pct"), source=str(fc.get("source") or "fundamental_context"), freshness=fc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "fundamental.per", "PER", fmetrics.get("per"), source=str(fc.get("source") or "fundamental_context"), freshness=fc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "fundamental.pbr", "PBR", fmetrics.get("pbr"), source=str(fc.get("source") or "fundamental_context"), freshness=fc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "fundamental.research_count", "리서치/컨센서스 건수", fc.get("research_count") or fmetrics.get("research_report_count"), source=str(fc.get("source") or "fundamental_context"), freshness=fc.get("collected_at") or evidence.collected_at)

    oc = evidence.overhang_context if isinstance(evidence.overhang_context, dict) else {}
    _add_fact(facts, "overhang.status", "오버행 상태", oc.get("status"), source=str(oc.get("source") or "overhang_context"), freshness=oc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "overhang.flags", "오버행 플래그", oc.get("flags"), source=str(oc.get("source") or "overhang_context"), freshness=oc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "overhang.events", "오버행 이벤트", oc.get("events"), source=str(oc.get("source") or "overhang_context"), freshness=oc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "overhang.severity", "오버행 강도", oc.get("severity"), source=str(oc.get("source") or "overhang_context"), freshness=oc.get("collected_at") or evidence.collected_at)

    rc = evidence.relative_strength_context if isinstance(evidence.relative_strength_context, dict) else {}
    _add_fact(facts, "relative_strength.symbol_change_pct", "종목 등락률", rc.get("symbol_change_pct"), source=str(rc.get("source") or "relative_strength_context"), freshness=rc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "relative_strength.market_gap_pctp", "시장 대비 초과수익률", rc.get("market_gap_pctp"), source=str(rc.get("source") or "relative_strength_context"), freshness=rc.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "relative_strength.flags", "상대강도 플래그", rc.get("flags"), source=str(rc.get("source") or "relative_strength_context"), freshness=rc.get("collected_at") or evidence.collected_at)

    ah = evidence.after_hours_context if isinstance(evidence.after_hours_context, dict) else {}
    _add_fact(facts, "after_hours.status", "시간외 수집 상태", ah.get("status"), source=str(ah.get("source") or "after_hours_context"), freshness=ah.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "after_hours.change_pct", "시간외 등락률", ah.get("after_hours_change_pct") or ah.get("change_pct"), source=str(ah.get("source") or "after_hours_context"), freshness=ah.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "after_hours.volume", "시간외 거래량", ah.get("after_hours_volume") or ah.get("volume"), source=str(ah.get("source") or "after_hours_context"), freshness=ah.get("collected_at") or evidence.collected_at)

    mem = evidence.memory_context if isinstance(evidence.memory_context, dict) else {}
    previous = mem.get("previous") if isinstance(mem.get("previous"), dict) else {}
    _add_fact(facts, "memory.status", "이전 리포트 상태", mem.get("status"), source=str(mem.get("source") or "memory_context"), freshness=mem.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "memory.previous_action", "이전 최종 행동", previous.get("final_action"), source=str(mem.get("source") or "memory_context"), freshness=mem.get("collected_at") or evidence.collected_at)
    _add_fact(facts, "memory.previous_rating", "이전 최종 등급", previous.get("final_rating"), source=str(mem.get("source") or "memory_context"), freshness=mem.get("collected_at") or evidence.collected_at)

    rsc = evidence.related_stock_context if isinstance(evidence.related_stock_context, dict) else {}
    related_items = rsc.get("items") if isinstance(rsc.get("items"), list) else []
    _add_fact(facts, "related_stock.status", "관련주 후보 상태", rsc.get("status"), source=str(rsc.get("source") or "related_stock_context"), freshness=evidence.collected_at)
    _add_fact(facts, "related_stock.count", "관련주 후보 수", len(related_items) if related_items else None, source=str(rsc.get("source") or "related_stock_context"), freshness=evidence.collected_at)
    _add_fact(facts, "related_stock.top_candidates", "상위 관련주 후보", [f"{item.get('name')}({item.get('code') or item.get('symbol')})" for item in related_items[:6] if isinstance(item, dict)], source=str(rsc.get("source") or "related_stock_context"), freshness=evidence.collected_at)

    for idx, item in enumerate(evidence.news[: config.max_news], 1):
        if isinstance(item, dict):
            title = item.get("title") or item.get("name")
            _add_fact(facts, f"news.{idx}.title", f"뉴스 {idx}", title, source=str(item.get("source") or "news"), freshness=str(item.get("datetime") or item.get("date") or ""))

    missing = []
    if not evidence.news:
        missing.append("news")
    if not evidence.symbol_flow:
        missing.append("symbol_flow")
    if not evidence.kiwoom_quote:
        missing.append("kiwoom_quote")
    if not evidence.technical:
        missing.append("technical")
    if not evidence.market_context:
        missing.append("market_context")
    if not evidence.global_macro_context:
        missing.append("global_macro_context")

    if not evidence.disclosure_context:
        missing.append("disclosure_context")
    if not evidence.liquidity_context:
        missing.append("liquidity_context")
    if not evidence.catalyst_context:
        missing.append("catalyst_context")
    if not evidence.fundamental_context:
        missing.append("fundamental_context")
    if not evidence.overhang_context:
        missing.append("overhang_context")
    if not evidence.relative_strength_context:
        missing.append("relative_strength_context")
    if not evidence.after_hours_context:
        missing.append("after_hours_context")
    if not evidence.memory_context:
        missing.append("memory_context")
    if not evidence.related_stock_context:
        missing.append("related_stock_context")

    return {
        "symbol": evidence.symbol,
        "name": evidence.name,
        "horizon": config.horizon,
        "risk_profile": config.risk_profile,
        "user_request": user_request or "",
        "as_of_date": evidence.as_of_date,
        "collected_at": evidence.collected_at,
        "price_policy": {
            "primary_price": "quote.kiwoom.sor_price",
            "primary_basis": "Kiwoom SOR",
            "rule": "현재가/등락률 판단은 Kiwoom SOR를 우선하고, ka10066/ka90008 가격은 수급 TR 참조값으로만 사용한다.",
        },
        "facts": facts,
        "raw_sections": {
            "flow_snapshot": _compact(evidence.flow_snapshot),
            "symbol_flow": _compact(evidence.symbol_flow),
            "market_session_context": _compact(market_session_context, max_list=8),
            "flow_inputs": _compact(flow_inputs, max_list=8),
            "kiwoom_quote": _compact(evidence.kiwoom_quote),
            "quote": {},
            "news": _compact(evidence.news, max_list=config.max_news),
            "theme_context": _compact(evidence.theme_context),
            "condition_result": _compact(evidence.condition_result),
            "technical": _compact(evidence.technical),
            "integration": _compact(evidence.integration, max_list=5),
            "rankings": _compact(evidence.rankings, max_list=5),
            "market_context": _compact(evidence.market_context, max_list=5),
            "global_macro_context": _compact(evidence.global_macro_context, max_list=5),
            "disclosure_context": _compact(evidence.disclosure_context, max_list=8),
            "liquidity_context": _compact(evidence.liquidity_context, max_list=8),
            "catalyst_context": _compact(evidence.catalyst_context, max_list=8),
            "fundamental_context": _compact(evidence.fundamental_context, max_list=8),
            "overhang_context": _compact(evidence.overhang_context, max_list=8),
            "relative_strength_context": _compact(evidence.relative_strength_context, max_list=8),
            "after_hours_context": _compact(evidence.after_hours_context, max_list=8),
            "memory_context": _compact(evidence.memory_context, max_list=8),
            "related_stock_context": _compact(evidence.related_stock_context, max_list=12),
        },
        "missing": missing,
        "warnings": list(evidence.warnings),
        "source_trace": list(evidence.source_trace),
    }


def build_feature_hints(evidence: EvidenceBundle) -> dict[str, Any]:
    """기존 rule 분석 결과를 LLM이 참고할 체크리스트/관찰값으로 제공한다."""

    strategy_signals = evaluate_strategies(evidence)
    short_term_signals = evaluate_manjoo_strategies(evidence)

    def convert(signal: Any) -> dict[str, Any]:
        return {
            "name": signal.name,
            "category": signal.category,
            "legacy_check_score": signal.score,
            "legacy_confidence": signal.confidence,
            "observed_good": list(signal.triggers),
            "observed_bad_or_missing": list(signal.risks),
            "entry_template": signal.entry,
            "exit_template": signal.exit,
            "data_refs": list(signal.data_refs),
        }

    strategy_checklists = [convert(item) for item in strategy_signals]
    short_term_checklists = [convert(item) for item in short_term_signals]
    all_checklists = [*strategy_checklists, *short_term_checklists]

    rule_reports: list[dict[str, Any]] = []
    rule_errors: list[dict[str, str]] = []
    factories = [
        ("flow_rule_report", lambda: analyze_flow(evidence)),
        ("news_rule_report", lambda: analyze_news(evidence)),
        ("theme_rule_report", lambda: analyze_theme(evidence)),
        ("condition_rule_report", lambda: analyze_condition(evidence)),
        ("technical_rule_report", lambda: analyze_technical(evidence)),
        ("strategy_rule_report", lambda: analyze_strategy(evidence, strategy_signals)),
        ("short_term_rule_report", lambda: analyze_manjoo_strategy(evidence, short_term_signals)),
    ]
    for label, factory in factories:
        try:
            hint = report_to_hint(factory())
            hint["label"] = label
            rule_reports.append(hint)
        except Exception as exc:  # rule은 LLM 보조값이라 실패해도 전체 판단을 막지 않는다.
            rule_errors.append({"label": label, "error": f"{type(exc).__name__}: {exc}"})

    def by_category(*keywords: str) -> list[dict[str, Any]]:
        selected: list[dict[str, Any]] = []
        lowered_keywords = [keyword.lower() for keyword in keywords]
        for item in all_checklists:
            text = " ".join(str(item.get(key) or "") for key in ["name", "category", "entry_template", "exit_template"]).lower()
            text += " " + " ".join(str(v) for v in item.get("observed_good") or []).lower()
            text += " " + " ".join(str(v) for v in item.get("observed_bad_or_missing") or []).lower()
            if any(keyword in text for keyword in lowered_keywords):
                selected.append(item)
        return selected[:8]

    flow_inputs = derive_flow_inputs(evidence)

    return {
        "note": "rule 결과는 LLM 판단 보조 체크리스트다. 최종 근거/리스크는 LLM이 source_refs 기반으로 다시 작성해야 한다.",
        "rule_reports": rule_reports,
        "rule_errors": rule_errors,
        "strategy_checklists": strategy_checklists,
        "short_term_checklists": short_term_checklists,
        "flow_inputs": flow_inputs,
        "domain_checklists": {
            "flow": by_category("수급", "flow", "외국인", "기관", "프로그램"),
            "technical": by_category("전고", "신고", "라운드", "돌파", "눌림", "차트", "technical"),
            "theme": by_category("테마", "대장", "주도", "theme", "sector"),
            "disclosure": by_category("공시", "dart", "유증", "cb", "bw", "감사", "거래정지", "상폐", "소송"),
            "catalyst": by_category("뉴스", "공시", "재료", "수주", "실적", "catalyst"),
            "fundamental": by_category("실적", "컨센서스", "per", "pbr", "fundamental"),
            "liquidity": by_category("거래대금", "호가", "체결", "유동성", "liquidity"),
            "after_hours": by_category("시간외", "종가", "시초", "after"),
            "overhang": by_category("유증", "cb", "bw", "보호예수", "신주", "오버행"),
            "relative_strength": by_category("상대", "강도", "시장 대비", "relative", "섹터", "테마"),
            "data_quality": by_category("데이터", "수집", "누락", "품질", "stale", "missing"),
            "memory": by_category("이전", "반복", "기록", "memory", "history"),
            "related_stock": by_category("관련", "동종", "테마", "섹터", "peer", "related"),
            "medium_long": by_category("가치", "배당", "장기", "품질", "업황", "사이클", "중기"),
        },
        "domain_contexts": {
            "flow_inputs": _compact(flow_inputs, max_list=8),
            "disclosure": _compact(evidence.disclosure_context, max_list=8),
            "liquidity": _compact(evidence.liquidity_context, max_list=8),
            "catalyst": _compact(evidence.catalyst_context, max_list=8),
            "fundamental": _compact(evidence.fundamental_context, max_list=8),
            "overhang": _compact(evidence.overhang_context, max_list=8),
            "relative_strength": _compact(evidence.relative_strength_context, max_list=8),
            "after_hours": _compact(evidence.after_hours_context, max_list=8),
            "memory": _compact(evidence.memory_context, max_list=8),
            "related_stock": _compact(evidence.related_stock_context, max_list=12),
        },
    }


def evidence_to_plain(evidence: EvidenceBundle) -> dict[str, Any]:
    return to_plain(evidence)
