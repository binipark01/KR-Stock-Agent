from __future__ import annotations

from typing import Any

from ..schemas import AnalystReport, EvidenceBundle
from ..utils import confidence_from_counts, find_first_number, find_first_text, push_limited, signed_label, stance_from_score


def _combined_flow(evidence: EvidenceBundle) -> dict[str, Any]:
    return {
        "symbol_flow": evidence.symbol_flow,
        "flow_snapshot": evidence.flow_snapshot,
    }


def analyze_flow(evidence: EvidenceBundle) -> AnalystReport:
    data = _combined_flow(evidence)
    score = 0
    facts: list[str] = []
    risks: list[str] = []
    refs: list[str] = []

    institution = find_first_number(data, ["institution_net_buy_qty", "institution", "기관", "inst"])
    foreign = find_first_number(data, ["foreign_net_buy_qty", "foreign", "외국인"])
    program_qty = find_first_number(data, ["program_net_buy_qty", "program", "프로그램"])
    program_amt = find_first_number(data, ["program_net_buy_amt", "program_net_buy_amount", "프로그램순매수금액"])
    execution_strength = find_first_number(data, ["execution_strength", "체결강도"])
    trading_value = find_first_number(data, ["trading_value", "accumulated_trading_value", "거래대금"])
    current_price = find_first_number(data, ["current_price", "close", "현재가"])
    volume = find_first_number(data, ["volume", "accumulatedTradingVolume", "거래량"])
    derived_trading_value = current_price * volume if current_price and volume else None
    if derived_trading_value and (trading_value is None or trading_value < 1_000_000_000):
        trading_value = derived_trading_value
    supply_signal = find_first_text(data, ["supply_signal", "signal", "수급"])

    if institution is not None:
        refs.append("institution_flow")
        if institution > 0:
            score += 18
            push_limited(facts, f"기관 순매수 우위({signed_label(institution, '주')})")
        elif institution < 0:
            score -= 18
            push_limited(risks, f"기관 순매도 우위({signed_label(institution, '주')})")

    if foreign is not None:
        refs.append("foreign_flow")
        if foreign > 0:
            score += 14
            push_limited(facts, f"외국인 순매수 우위({signed_label(foreign, '주')})")
        elif foreign < 0:
            score -= 14
            push_limited(risks, f"외국인 순매도 우위({signed_label(foreign, '주')})")

    program_basis = program_amt if program_amt is not None else program_qty
    if program_basis is not None:
        refs.append("program_flow")
        if program_basis > 0:
            score += 16
            push_limited(facts, f"프로그램 순매수 감지({signed_label(program_basis)})")
        elif program_basis < 0:
            score -= 16
            push_limited(risks, f"프로그램 순매도 감지({signed_label(program_basis)})")

    if execution_strength is not None:
        refs.append("execution_strength")
        if execution_strength >= 120:
            score += 12
            push_limited(facts, f"체결강도 강함({execution_strength:.1f})")
        elif execution_strength <= 80:
            score -= 12
            push_limited(risks, f"체결강도 약함({execution_strength:.1f})")
        else:
            push_limited(facts, f"체결강도 중립권({execution_strength:.1f})")

    if trading_value is not None:
        refs.append("trading_value")
        if trading_value >= 30_000_000_000:
            score += 8
            push_limited(facts, f"거래대금 충분({signed_label(trading_value, '원')})")
        elif trading_value < 5_000_000_000:
            score -= 8
            push_limited(risks, f"거래대금 부족 가능성({signed_label(trading_value, '원')})")

    if supply_signal:
        refs.append("supply_signal")
        if any(word in supply_signal for word in ["순매수", "유입", "positive"]):
            score += 10
            push_limited(facts, f"수급 신호: {supply_signal}")
        if any(word in supply_signal for word in ["매도", "이탈", "negative"]):
            score -= 14
            push_limited(risks, f"수급 신호: {supply_signal}")

    for warning in evidence.warnings:
        if "기준일" in warning or "stale" in warning.lower() or "실패" in warning:
            score -= 5
            push_limited(risks, warning)

    if not facts and not risks:
        risks.append("수급 원자료가 부족해 판단 신뢰도가 낮음")

    score = int(max(-100, min(100, score)))
    summary = "수급은 매수 우위" if score > 15 else "수급은 매도/경계 우위" if score < -15 else "수급은 중립"
    return AnalystReport(
        agent="flow_analyst",
        stance=stance_from_score(score),
        score=score,
        confidence=confidence_from_counts(len(facts), len(risks), base=0.38),
        summary=summary,
        evidence=facts,
        risks=risks,
        data_refs=refs or ["flow_snapshot", "symbol_flow"],
    )
