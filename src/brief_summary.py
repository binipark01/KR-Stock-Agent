from __future__ import annotations

import re
from typing import Any, TypedDict


class BriefSummaryRow(TypedDict):
    label: str
    items: list[str]
    tone: str


_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")
_SOURCE_BASIS_RE = re.compile(r"(?:Kiwoom\s*)?SOR\s*기준\s*")
_MAX_ROW_ITEMS = 3
_MAX_BRIEF_ITEMS = 3


def build_brief_summary(
    *,
    stock_header: dict[str, Any],
    decision_summary: Any,
    fallback_summary: Any,
    evidence_lines: list[Any],
    risk_lines: list[Any],
    next_steps: list[Any],
    supply_summary: list[dict[str, Any]] | None = None,
    chart_payload: dict[str, Any] | None = None,
    rule_rows: list[dict[str, Any]] | None = None,
    pending: bool = False,
) -> list[BriefSummaryRow]:
    items: list[str] = []
    if pending:
        basis = _basis_item(stock_header, pending=True)
        if basis:
            items.append(basis)
    else:
        items.extend(
            item
            for item in (
                _price_context_item(stock_header, chart_payload or {}),
                _supply_context_item(supply_summary or []),
                _action_context_item(rule_rows or [], risk_lines, next_steps),
            )
            if item
        )
    if len(items) < _MAX_BRIEF_ITEMS:
        decision_items = _summary_items(decision_summary) or _summary_items(fallback_summary)
        items.extend(_non_redundant_items(decision_items, existing=items))
    if not items:
        basis = _basis_item(stock_header, pending=False)
        if basis:
            items.append(basis)
        items.extend(_compact_items(evidence_lines + risk_lines + next_steps, limit=_MAX_BRIEF_ITEMS))
    compact = _compact_items(items, limit=_MAX_BRIEF_ITEMS)
    return [_row("", compact, "summary")] if compact else []


def _row(label: str, items: list[str], tone: str) -> BriefSummaryRow:
    return {"label": label, "items": items, "tone": tone}


def _basis_item(stock_header: dict[str, Any], *, pending: bool) -> str:
    if pending:
        return "원자료 확인 중입니다."
    name = _clean(stock_header.get("name")) or _clean(stock_header.get("symbol"))
    price = _clean(stock_header.get("price_display")) or "주가 확인 필요"
    change = _clean(stock_header.get("change_display"))
    if not name:
        return price
    subject = f"{name}{_topic_marker(name)}"
    if change and change != "등락률 확인 필요":
        return f"{subject} {price}, {change}입니다."
    return f"{subject} {price}입니다."


def _summary_items(value: Any) -> list[str]:
    text = _clean(value)
    if not text:
        return []
    parts = [part.strip() for part in _SENTENCE_RE.split(text) if part.strip()]
    return _compact_items(parts or [text], limit=_MAX_BRIEF_ITEMS)


def _price_context_item(stock_header: dict[str, Any], chart_payload: dict[str, Any]) -> str:
    pct = _number(stock_header.get("change_pct"))
    if pct is None:
        return ""
    trend = _chart_trend_phrase(chart_payload)
    if pct <= -5:
        band = "급락권"
        action = "반등 확인 전까지 추격 매수보다 리스크 축소가 우선입니다"
    elif pct <= -2:
        band = "약세권"
        action = "저가 매수보다 지지 확인이 먼저입니다"
    elif pct < -0.3:
        band = "약보합권"
        action = "방향 전환 신호를 더 확인해야 합니다"
    elif pct >= 5:
        band = "급등권"
        action = "추격보다 눌림과 거래 지속성을 확인해야 합니다"
    elif pct >= 2:
        band = "강세권"
        action = "흐름은 살아 있지만 진입은 분할 기준이 필요합니다"
    elif pct > 0.3:
        band = "강보합권"
        action = "상승 시도는 있으나 후속 거래가 필요합니다"
    else:
        band = "중립권"
        action = "가격만으로는 방향 판단이 부족합니다"
    if trend:
        return f"가격은 {band}이고 {trend}라 {action}."
    return f"가격은 {band}이라 {action}."


def _supply_context_item(supply_summary: list[dict[str, Any]]) -> str:
    buyers = _supply_labels(supply_summary, tone="good")
    sellers = _supply_labels(supply_summary, tone="bad")
    if buyers and sellers:
        # 단순히 "방향성이 갈린다"가 아니라 금액(없으면 수량)으로 어느 쪽이 우위인지 판정한다.
        buy_amt = _supply_side_amount(supply_summary, tone="good")
        sell_amt = _supply_side_amount(supply_summary, tone="bad")
        if buy_amt > 0 or sell_amt > 0:
            if buy_amt >= sell_amt * 1.3:
                return f"수급은 {_join_labels(buyers)} 순매수 우위로 단기 방어 근거가 있습니다."
            if sell_amt >= buy_amt * 1.3:
                return f"수급은 {_join_labels(sellers)} 순매도 우위라 반등 신뢰도가 낮습니다."
            return f"수급은 {_join_labels(buyers)} 매수와 {_join_labels(sellers)} 매도가 팽팽합니다."
        return f"수급은 {_join_labels(buyers)} 순매수와 {_join_labels(sellers)} 순매도가 맞물립니다."
    if buyers:
        return f"수급은 {_join_labels(buyers)} 순매수가 우세해 단기 방어 근거가 있습니다."
    if sellers:
        return f"수급은 {_join_labels(sellers)} 순매도 우위라 반등 신뢰도가 낮습니다."
    return ""


def _action_context_item(
    rule_rows: list[dict[str, Any]],
    risk_lines: list[Any],
    next_steps: list[Any],
) -> str:
    checks = _compact_items(
        [*next_steps, *_row_items(rule_rows, "must_check_next")],
        limit=1,
    )
    if checks:
        return f"다음 확인은 {checks[0]}이며, 확인 전에는 관망 기준이 맞습니다."
    risks = _compact_items(risk_lines, limit=1)
    if risks:
        return f"핵심 리스크는 {risks[0]}이므로 진입 판단을 보수적으로 둬야 합니다."
    bad_reasons = _compact_items(
        _row_items(rule_rows, "bad_or_missing_reasons"),
        limit=1,
    )
    if bad_reasons:
        return f"조건 미충족 포인트는 {bad_reasons[0]}입니다."
    return ""


def _chart_trend_phrase(chart_payload: dict[str, Any]) -> str:
    raw_periods = chart_payload.get("periods")
    periods = raw_periods if isinstance(raw_periods, dict) else {}
    raw_daily = periods.get("daily")
    daily = raw_daily if isinstance(raw_daily, dict) else {}
    raw_candles = daily.get("candles")
    candles = raw_candles if isinstance(raw_candles, list) else []
    closes = [_number(item.get("close")) for item in candles if isinstance(item, dict)]
    valid_closes = [value for value in closes if value is not None]
    if len(valid_closes) < 5:
        return ""
    latest = valid_closes[-1]
    below: list[str] = []
    above: list[str] = []
    for window in (5, 20, 60):
        if len(valid_closes) < window:
            continue
        avg = sum(valid_closes[-window:]) / window
        if latest < avg:
            below.append(str(window))
        elif latest > avg:
            above.append(str(window))
    if below:
        return f"일봉은 {_join_labels(below)}일선 아래"
    if above:
        return f"일봉은 {_join_labels(above)}일선 위"
    return ""


def _row_items(rows: list[dict[str, Any]], key: str) -> list[Any]:
    result: list[Any] = []
    for row in rows:
        value = row.get(key)
        if isinstance(value, list):
            result.extend(value)
    return result


def _strip_timestamp(label: str) -> str:
    # "프로그램(13:21:56)" → "프로그램" : 요약에 시:분:초는 노이즈라 제거한다.
    return re.sub(r"\s*\([^)]*\)\s*$", "", label).strip()


def _supply_labels(supply_summary: list[dict[str, Any]], *, tone: str) -> list[str]:
    labels: list[str] = []
    for item in supply_summary:
        if item.get("tone") != tone:
            continue
        label = _strip_timestamp(_clean(item.get("label")))
        if label and label not in ("확인 부족", "확인 필요"):
            labels.append(label)
    return labels


def _supply_side_amount(supply_summary: list[dict[str, Any]], *, tone: str) -> float:
    total = 0.0
    for item in supply_summary:
        if item.get("tone") != tone:
            continue
        value = _number(item.get("amount"))
        if value is None:  # 금액 없으면 수량으로 비교(같은 종목이라 단가 동일 → 비율 비교엔 충분)
            value = _number(item.get("qty")) or _number(item.get("raw_qty"))
        if value is not None:
            total += abs(value)
    return total


def _join_labels(labels: list[str]) -> str:
    return "·".join(labels)


def _non_redundant_items(values: list[str], *, existing: list[str]) -> list[str]:
    existing_text = "\n".join(existing)
    result: list[str] = []
    for value in values:
        text = _clean(value)
        if not text or text in existing_text:
            continue
        if _looks_like_price_restating(text):
            continue
        result.append(text)
    return result


def _looks_like_price_restating(text: str) -> bool:
    return bool(re.search(r"\d[\d,]*원.*[+-]?\d+(?:\.\d+)?%", text))


def _number(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip().replace(",", "")
    if not text:
        return None
    match = re.search(r"[-+]?\d+(?:\.\d+)?", text)
    return float(match.group(0)) if match else None


def _compact_items(values: list[Any], *, limit: int = _MAX_ROW_ITEMS) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = _clean(value)
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
        if len(result) >= limit:
            break
    return result


def _clean(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("claim") or value.get("text") or value.get("summary") or ""
    text = str(value or "").strip()
    return _SOURCE_BASIS_RE.sub("", text).strip()


def _topic_marker(value: str) -> str:
    if not value:
        return "은"
    code = ord(value[-1])
    if 0xAC00 <= code <= 0xD7A3 and (code - 0xAC00) % 28 == 0:
        return "는"
    return "은"
