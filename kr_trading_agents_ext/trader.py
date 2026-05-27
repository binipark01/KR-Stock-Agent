from __future__ import annotations

from .schemas import AnalysisConfig, ResearchDecision, RiskReview, TradePlan


def build_trade_plan(decision: ResearchDecision, risk: RiskReview, config: AnalysisConfig) -> TradePlan:
    if risk.blockers or decision.rating == "회피":
        action = "avoid"
        entry = "진입 보류: 차단 리스크 해소 전까지 매매하지 않음"
        size = "0%"
    elif decision.rating == "매수" and decision.confidence >= config.min_confidence_for_buy and risk.risk_level != "high":
        action = "buy_watch"
        entry = "장중 거래대금 유지 + 프로그램/기관 수급 플러스 유지 시 분할 접근"
        size = "기본 비중의 30~50%"
    elif decision.rating == "비중확대" and risk.risk_level != "high":
        action = "watch_to_buy"
        entry = "전일 고점 또는 당일 기준가 재돌파 후 수급 유지 확인 시 소액 접근"
        size = "기본 비중의 20~30%"
    else:
        action = "watch"
        entry = "추격 매수 보류, 수급/뉴스/거래대금 재확인 후 판단"
        size = "0~20% 관찰 비중"

    if risk.risk_level == "high":
        stop = "고위험 판정: 신규 진입 금지 또는 즉시 축소 기준 적용"
    else:
        stop = "당일 기준가/전일 저점 이탈 또는 프로그램 순매도 전환 시 손절/축소"

    return TradePlan(
        action=action,
        entry_zone=entry,
        stop_loss=stop,
        target="단기 3~7% 또는 직전 매물대까지, 장중 수급 약화 시 목표보다 리스크 우선",
        time_horizon=config.horizon,
        position_size=size,
        invalidation="핵심 수급 근거가 반전되거나 뉴스/공시에서 악재가 확인되면 시나리오 무효",
        rationale=[decision.thesis, f"리서치 점수 {decision.score}, 신뢰도 {decision.confidence:.2f}, 리스크 {risk.risk_level}"],
    )
