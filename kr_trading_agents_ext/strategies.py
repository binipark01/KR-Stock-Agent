from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .schemas import AnalystReport, EvidenceBundle, StrategySignal
from .utils import (
    clamp,
    confidence_from_counts,
    contains_any,
    find_first_number,
    find_first_text,
    flatten_text,
    push_limited,
    signed_label,
    stance_from_score,
)


POSITIVE_NEWS = ["수주", "공급", "계약", "흑자", "실적", "영업이익", "매출", "증설", "승인", "자사주", "배당", "기술이전", "목표가", "상향"]
NEGATIVE_NEWS = ["유증", "전환사채", "cb", "bw", "감자", "적자", "소송", "조사", "횡령", "거래정지", "관리종목", "리콜", "하향"]
VOLATILITY_NEWS = ["급등", "상한가", "특징주", "테마", "vi", "변동성"]


def _market_data(evidence: EvidenceBundle) -> dict[str, Any]:
    return {
        "flow_snapshot": evidence.flow_snapshot,
        "symbol_flow": evidence.symbol_flow,
        "theme_context": evidence.theme_context,
        "condition_result": evidence.condition_result,
        "technical": evidence.technical,
        "integration": evidence.integration,
        "rankings": evidence.rankings,
        "news": evidence.news,
        "disclosure_context": evidence.disclosure_context,
        "liquidity_context": evidence.liquidity_context,
        "catalyst_context": evidence.catalyst_context,
        "fundamental_context": evidence.fundamental_context,
        "overhang_context": evidence.overhang_context,
        "relative_strength_context": evidence.relative_strength_context,
        "after_hours_context": evidence.after_hours_context,
        "memory_context": evidence.memory_context,
    }


def _price(data: dict[str, Any]) -> float | None:
    return find_first_number(data, ["current_price", "closePrice", "close", "현재가"])


def _volume(data: dict[str, Any]) -> float | None:
    return find_first_number(data, ["volume", "accumulatedTradingVolume", "trde_qty", "거래량"])


def _trading_value(data: dict[str, Any]) -> float | None:
    value = find_first_number(data, ["trading_value", "accumulated_trading_value", "accumulatedTradingValue", "거래대금"])
    price = _price(data)
    volume = _volume(data)
    derived = price * volume if price and volume else None
    if derived and (value is None or value < 1_000_000_000):
        return derived
    return value


def _pct(data: dict[str, Any]) -> float | None:
    return find_first_number(data, ["pct_change", "change_pct", "fluctuationsRatio", "등락률"])


def _execution_strength(data: dict[str, Any]) -> float | None:
    return find_first_number(data, ["execution_strength", "체결강도"])


def _flow_values(data: dict[str, Any]) -> tuple[float | None, float | None, float | None]:
    institution = find_first_number(data, ["institution_net_buy_qty", "organPureBuyQuant", "기관"])
    foreign = find_first_number(data, ["foreign_net_buy_qty", "foreignerPureBuyQuant", "외국인"])
    program = find_first_number(data, ["program_net_buy_amt", "program_net_buy_qty", "program", "프로그램"])
    return institution, foreign, program


def _fundamental_data(evidence: EvidenceBundle) -> dict[str, Any]:
    return {
        "fundamental_context": evidence.fundamental_context,
        "integration": evidence.integration,
        "disclosure_context": evidence.disclosure_context,
        "news": evidence.news,
        "kiwoom_quote": evidence.kiwoom_quote,
    }


def _fundamental_number(evidence: EvidenceBundle, *keys: str) -> float | None:
    return find_first_number(_fundamental_data(evidence), keys)


def _signal(
    name: str,
    category: str,
    score: int,
    triggers: list[str],
    risks: list[str],
    *,
    entry: str,
    exit: str,
    best_for: str,
    refs: list[str],
    base_confidence: float = 0.32,
) -> StrategySignal:
    score = int(clamp(score, -100, 100))
    return StrategySignal(
        name=name,
        category=category,
        stance=stance_from_score(score),
        score=score,
        confidence=confidence_from_counts(len(triggers), len(risks), base=base_confidence),
        triggers=triggers[:8],
        risks=risks[:8],
        entry=entry,
        exit=exit,
        best_for=best_for,
        data_refs=refs,
    )


def eval_supply_following(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    inst, foreign, program = _flow_values(data)
    tv = _trading_value(data)
    score = 0
    triggers: list[str] = []
    risks: list[str] = []
    if inst and inst > 0:
        score += 18; triggers.append(f"기관 순매수({signed_label(inst, '주')})")
    elif inst and inst < 0:
        score -= 18; risks.append(f"기관 순매도({signed_label(inst, '주')})")
    if foreign and foreign > 0:
        score += 18; triggers.append(f"외국인 순매수({signed_label(foreign, '주')})")
    elif foreign and foreign < 0:
        score -= 18; risks.append(f"외국인 순매도({signed_label(foreign, '주')})")
    if program and program > 0:
        score += 14; triggers.append(f"프로그램 순매수({signed_label(program)})")
    elif program and program < 0:
        score -= 14; risks.append(f"프로그램 순매도({signed_label(program)})")
    if tv and tv >= 30_000_000_000:
        score += 8; triggers.append(f"거래대금 동반({signed_label(tv, '원')})")
    if not triggers and not risks:
        risks.append("수급 원자료 부족")
    return _signal("수급 추종", "flow", score, triggers, risks, entry="외국인/기관/프로그램 중 2개 이상 순매수 유지 시 분할 접근", exit="핵심 수급 2개 이상 순매도 전환 시 축소", best_for="대형주/지수 반등장/기관 수급 장세", refs=["symbol_flow", "flow_snapshot"])


def eval_theme_leader(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    score = 0
    triggers: list[str] = []
    risks: list[str] = []
    theme = find_first_text(data, ["theme_name", "theme", "테마", "name"])
    rank = find_first_number(data, ["leader_rank", "rank", "순위"])
    leader_score = find_first_number(data, ["leader_score", "대장", "score"])
    breadth = find_first_number(data, ["breadth", "상승종목", "participation"])
    if theme:
        triggers.append(f"테마 확인({theme})")
    if rank is not None:
        if rank <= 3:
            score += 24; triggers.append(f"테마 상위 대장 후보(rank {rank:.0f})")
        elif rank > 10:
            score -= 10; risks.append(f"테마 내 후순위(rank {rank:.0f})")
    if leader_score is not None:
        if leader_score >= 12:
            score += 18; triggers.append(f"대장주 점수 양호({leader_score:.1f})")
        elif leader_score <= 0:
            score -= 12; risks.append(f"대장주 점수 약함({leader_score:.1f})")
    if breadth is not None:
        if breadth >= 4:
            score += 10; triggers.append(f"테마 확산({breadth:.0f}개 이상)")
        elif breadth <= 1:
            score -= 8; risks.append("테마 확산 부족")
    if not evidence.theme_context:
        risks.append("테마 원자료 부족")
    return _signal("테마/대장주", "theme", score, triggers, risks, entry="테마 대장주가 거래대금 1위권으로 재돌파할 때", exit="대장주 교체 또는 테마 내 상승 종목 급감", best_for="개별주/코스닥/정책·뉴스 장세", refs=["theme_context"])


def eval_trade_value_breakout(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    pct = _pct(data)
    tv = _trading_value(data)
    high_breakout = find_first_number(data, ["breakout", "high_breakout", "전고점돌파"])
    score = 0; triggers: list[str] = []; risks: list[str] = []
    if tv and tv >= 100_000_000_000:
        score += 24; triggers.append(f"대형 거래대금({signed_label(tv, '원')})")
    elif tv and tv >= 30_000_000_000:
        score += 14; triggers.append(f"거래대금 충분({signed_label(tv, '원')})")
    else:
        risks.append("거래대금 돌파 근거 부족")
    if pct is not None:
        if 2 <= pct <= 15:
            score += 16; triggers.append(f"가격 돌파권({pct:.2f}%)")
        elif pct > 20:
            score -= 10; risks.append(f"과열권 추격 위험({pct:.2f}%)")
        elif pct < 0:
            score -= 8; risks.append(f"가격 약세({pct:.2f}%)")
    if high_breakout and high_breakout > 0:
        score += 14; triggers.append("전고점/박스권 돌파 신호")
    return _signal("거래대금 돌파", "momentum", score, triggers, risks, entry="전고점 돌파 후 거래대금 유지 확인", exit="돌파 가격 재이탈 또는 거래대금 급감", best_for="박스권 돌파/뉴스+수급 동반 종목", refs=["flow_snapshot", "technical"])


def eval_pullback(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    ma20_gap = find_first_number(data, ["ma20_gap", "ma_20_gap", "20일선이격"])
    pct = _pct(data)
    inst, foreign, program = _flow_values(data)
    score = 0; triggers: list[str] = []; risks: list[str] = []
    if ma20_gap is not None:
        if -5 <= ma20_gap <= 5:
            score += 18; triggers.append(f"20일선 근처 눌림({ma20_gap:.2f}%)")
        elif ma20_gap > 18:
            score -= 12; risks.append(f"이격 과열({ma20_gap:.2f}%)")
        elif ma20_gap < -12:
            score -= 8; risks.append(f"추세 훼손 가능({ma20_gap:.2f}%)")
    if pct is not None and -3 <= pct <= 3:
        score += 8; triggers.append(f"과격하지 않은 조정/횡보({pct:.2f}%)")
    if any(v and v > 0 for v in [inst, foreign, program]):
        score += 10; triggers.append("눌림 중 핵심 수급 유지")
    if not triggers:
        risks.append("눌림목 판단용 이동평균/수급 근거 부족")
    return _signal("눌림목", "swing", score, triggers, risks, entry="5/10/20일선 지지 후 거래량 재증가", exit="기준 이동평균 또는 전일 저점 이탈", best_for="상승 추세 1~3일 조정 종목", refs=["technical", "symbol_flow"])


def eval_opening_breakout(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    pct = _pct(data); strength = _execution_strength(data); tv = _trading_value(data)
    opening_range_breakout = find_first_number(data, ["opening_range_breakout", "시가돌파", "opening_breakout"])
    score = 0; triggers: list[str] = []; risks: list[str] = []
    if opening_range_breakout and opening_range_breakout > 0:
        score += 24; triggers.append("장초반 시가/고점 돌파")
    if pct is not None and 1 <= pct <= 8:
        score += 10; triggers.append(f"장초반 추세권 상승({pct:.2f}%)")
    if strength and strength >= 115:
        score += 10; triggers.append(f"체결강도 양호({strength:.1f})")
    if tv and tv < 10_000_000_000:
        score -= 8; risks.append("장초반 거래대금 부족")
    if pct is not None and pct > 15:
        risks.append("장초반 추격 과열 위험"); score -= 8
    return _signal("장초반 시가 돌파", "intraday", score, triggers, risks, entry="09:00~09:30 시가 지지 후 고점 돌파", exit="시가 재이탈 또는 체결강도 100 하회", best_for="전일 시간외/장전 뉴스 강세 종목", refs=["technical", "flow_snapshot"])


def eval_closing_bet(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    pct = _pct(data); inst, foreign, program = _flow_values(data)
    close_near_high = find_first_number(data, ["close_near_high", "종가고가", "close_position"])
    score = 0; triggers: list[str] = []; risks: list[str] = []
    if close_near_high is not None and close_near_high >= 0.8:
        score += 22; triggers.append("종가 고가권 마감")
    if pct is not None and 1 <= pct <= 12:
        score += 8; triggers.append(f"당일 양봉권({pct:.2f}%)")
    if sum(1 for v in [inst, foreign, program] if v and v > 0) >= 2:
        score += 14; triggers.append("막판까지 수급 우위 가정")
    if pct is not None and pct > 18:
        score -= 10; risks.append("종가베팅 과열권")
    if not triggers:
        risks.append("종가 위치/막판 수급 근거 부족")
    return _signal("종가베팅", "overnight", score, triggers, risks, entry="14:30 이후 고가권 유지 + 수급 유지", exit="시간외 약세 또는 다음날 시초가 이탈", best_for="강한 테마 첫날/종가까지 거래대금 유지", refs=["technical", "symbol_flow"])


def eval_after_hours(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    ah_pct = find_first_number(data, ["after_hours_change_pct", "시간외등락률", "after_hours_pct"])
    ah_volume = find_first_number(data, ["after_hours_volume", "시간외거래량"])
    score = 0; triggers: list[str] = []; risks: list[str] = []
    if ah_pct is not None:
        if 1 <= ah_pct <= 7:
            score += 18; triggers.append(f"시간외 강세({ah_pct:.2f}%)")
        elif ah_pct > 8:
            score += 10; risks.append(f"시간외 과열({ah_pct:.2f}%)")
        elif ah_pct < -2:
            score -= 16; risks.append(f"시간외 약세({ah_pct:.2f}%)")
    if ah_volume and ah_volume > 100_000:
        score += 8; triggers.append(f"시간외 거래량 확인({signed_label(ah_volume, '주')})")
    if ah_pct is None:
        risks.append("시간외 원자료 없음")
    return _signal("시간외 단일가", "after_hours", score, triggers, risks, entry="시간외 상승률+거래량 동반 후 다음날 시초가 확인", exit="시간외 상승분 반납 또는 다음날 갭하락", best_for="장후 뉴스/공시 발생 종목", refs=["technical", "after_hours"])


def eval_vi(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    pct = _pct(data); strength = _execution_strength(data); tv = _trading_value(data)
    technical = evidence.technical if isinstance(evidence.technical, dict) else {}
    vi_flag = (
        technical.get("vi_triggered")
        or technical.get("vi_near")
        or technical.get("volatility_interruption")
        or technical.get("vi")
    )
    score = 0; triggers: list[str] = []; risks: list[str] = []
    if vi_flag and str(vi_flag).lower() not in {"false", "0", "none"}:
        score += 18; triggers.append(f"VI 신호({vi_flag})")
    if pct is not None and abs(pct) >= 8:
        score += 10; triggers.append(f"VI 근접 변동성({pct:.2f}%)")
    if strength and strength >= 130:
        score += 10; triggers.append(f"강한 체결강도({strength:.1f})")
    if tv and tv >= 30_000_000_000:
        score += 6; triggers.append("거래대금 동반")
    if pct is not None and pct > 20:
        risks.append("VI 후 급락/상한가 풀림 위험")
    if not triggers:
        risks.append("VI 매매 조건 미충족")
    return _signal("VI 변동성", "intraday_high_risk", score, triggers, risks, entry="VI 후 단일가 예상체결가와 잔량 확인 후 극소액", exit="VI 해제 후 첫 지지 가격 이탈", best_for="강한 뉴스+대장주+거래대금 동반", refs=["technical", "flow_snapshot"])


def eval_limit_up(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    pct = _pct(data); tv = _trading_value(data)
    upper = find_first_text(data, ["upper_limit", "상한가"])
    score = 0; triggers: list[str] = []; risks: list[str] = []
    if upper and str(upper).lower() not in {"false", "0", "none"}:
        score += 25; triggers.append("상한가/상한가 근접 신호")
    if pct is not None and pct >= 25:
        score += 22; triggers.append(f"상한가 근접 상승률({pct:.2f}%)")
    elif pct is not None and pct >= 15:
        score += 8; triggers.append(f"강한 상승률({pct:.2f}%)")
    if tv and tv >= 50_000_000_000:
        score += 8; triggers.append("상한가급 거래대금 동반")
    if pct is not None and pct >= 20:
        risks.append("풀리면 급락 가능, 후발주 추격 금지")
    if not triggers:
        risks.append("상한가 매매 조건 아님")
    return _signal("상한가 따라잡기", "high_risk_momentum", score, triggers, risks, entry="대장주가 상한가 안착 후 잔량/거래대금 확인", exit="상한가 이탈 후 재안착 실패", best_for="재료 첫날 대장주 한정", refs=["technical", "flow_snapshot"])


def eval_oversold_rebound(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    rsi = find_first_number(data, ["rsi", "RSI"]); ma20_gap = find_first_number(data, ["ma20_gap", "20일선이격"]); pct = _pct(data)
    score = 0; triggers: list[str] = []; risks: list[str] = []
    if rsi is not None and rsi <= 35:
        score += 18; triggers.append(f"RSI 과매도({rsi:.1f})")
    if ma20_gap is not None and ma20_gap <= -12:
        score += 12; triggers.append(f"20일선 하방 이격({ma20_gap:.2f}%)")
    if pct is not None and pct <= -5:
        score += 8; triggers.append(f"당일 낙폭 확대({pct:.2f}%)")
    if contains_any(flatten_text(evidence.news), NEGATIVE_NEWS):
        score -= 18; risks.append("악재성 뉴스 동반 낙폭은 반등보다 추가하락 위험")
    if not triggers:
        risks.append("낙폭과대 근거 부족")
    return _signal("낙폭과대 반등", "reversal", score, triggers, risks, entry="과매도 후 첫 양봉/거래량 감소 확인", exit="저점 재이탈 또는 악재 지속", best_for="실적 훼손 없는 대형주 급락 후 반등", refs=["technical", "news"])


def eval_news_disclosure(evidence: EvidenceBundle) -> StrategySignal:
    text = flatten_text({"news": evidence.news, "integration": evidence.integration})
    pos = contains_any(text, POSITIVE_NEWS); neg = contains_any(text, NEGATIVE_NEWS); vol = contains_any(text, VOLATILITY_NEWS)
    score = min(40, len(pos) * 8) - min(50, len(neg) * 14) - min(12, len(vol) * 3)
    triggers = [f"긍정 재료 키워드: {', '.join(pos[:5])}"] if pos else []
    risks = []
    if neg:
        risks.append(f"악재/희석 키워드: {', '.join(neg[:5])}")
    if vol:
        risks.append(f"변동성 키워드: {', '.join(vol[:5])}")
    if not text.strip():
        risks.append("뉴스/공시 원자료 없음")
    return _signal("뉴스/공시 모멘텀", "catalyst", score, triggers, risks, entry="뉴스 원문/공시 확인 후 첫 눌림 또는 돌파", exit="공시 내용이 기대 이하이거나 선반영 확인", best_for="수주/실적/정책/승인 등 명확한 재료", refs=["news", "integration"])


def eval_earnings_consensus(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    recomm = find_first_number(data, ["recommMean", "투자의견", "rating"])
    target = find_first_number(data, ["priceTargetMean", "target", "목표가"])
    price = _price(data)
    researches = evidence.integration.get("researches") if isinstance(evidence.integration, dict) else None
    score = 0; triggers: list[str] = []; risks: list[str] = []
    if recomm is not None:
        if recomm >= 4:
            score += 14; triggers.append(f"컨센서스 투자의견 우호({recomm:.2f})")
        elif recomm < 3:
            score -= 12; risks.append(f"컨센서스 약함({recomm:.2f})")
    if target and price:
        upside = (target - price) / price * 100
        if upside >= 20:
            score += 16; triggers.append(f"목표가 괴리율 우호({upside:.1f}%)")
        elif upside < 0:
            score -= 12; risks.append(f"목표가 대비 고평가({upside:.1f}%)")
    if isinstance(researches, list) and researches:
        score += 6; triggers.append(f"최근 리포트 {len(researches)}건 확인")
    if not triggers and not risks:
        risks.append("실적/컨센서스 원자료 부족")
    return _signal("실적/컨센서스", "fundamental", score, triggers, risks, entry="실적 상향+수급 동반 시 스윙", exit="컨센서스 하향 또는 실적 쇼크", best_for="반도체/자동차/조선/금융 등 실적주", refs=["integration.consensusInfo", "researches"])


def eval_sector_rotation(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    industry_text = flatten_text(find_first_text(data, ["industryCompareInfo"]) or evidence.integration.get("industryCompareInfo") if isinstance(evidence.integration, dict) else "")
    breadth = find_first_number(data, ["breadth", "상승종목"])
    score = 0; triggers: list[str] = []; risks: list[str] = []
    if isinstance(evidence.integration, dict) and evidence.integration.get("industryCompareInfo"):
        peers = evidence.integration.get("industryCompareInfo") or []
        up_count = 0
        for row in peers if isinstance(peers, list) else []:
            pct = find_first_number(row, ["fluctuationsRatio", "change_pct"])
            if pct is not None and pct > 0:
                up_count += 1
        if up_count >= 3:
            score += 18; triggers.append(f"동종 업종 동반 상승({up_count}개)")
        elif peers:
            risks.append("동종 업종 확산 제한")
    if breadth is not None and breadth >= 4:
        score += 10; triggers.append(f"섹터 breadth 양호({breadth:.0f})")
    if not triggers:
        risks.append("섹터 로테이션 근거 부족")
    return _signal("ETF/섹터 로테이션", "sector", score, triggers, risks, entry="업종 내 대형주/ETF 동반 강세 확인", exit="업종 상대강도 약화", best_for="개별 악재를 줄이고 섹터 흐름을 탈 때", refs=["integration.industryCompareInfo", "theme_context"])


def eval_orderbook_scalping(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    ask = find_first_number(data, ["ask_volume", "매도잔량"]); bid = find_first_number(data, ["bid_volume", "매수잔량"]); strength = _execution_strength(data)
    score = 0; triggers: list[str] = []; risks: list[str] = []
    if bid and ask and ask > 0:
        ratio = bid / ask
        if ratio >= 1.5:
            score += 12; triggers.append(f"매수잔량 우위({ratio:.2f}배)")
        elif ratio <= 0.7:
            score -= 12; risks.append(f"매도잔량 우위({ratio:.2f}배)")
    else:
        risks.append("호가 잔량 원자료 부족")
    if strength and strength >= 120:
        score += 10; triggers.append(f"체결강도 스캘핑 우호({strength:.1f})")
    elif strength and strength < 90:
        score -= 8; risks.append(f"체결강도 약함({strength:.1f})")
    return _signal("호가/스캘핑", "microstructure", score, triggers, risks, entry="체결강도+호가 불균형 확인 후 극단기", exit="호가 우위 소멸 즉시", best_for="초단기 숙련자/고유동성 종목", refs=["orderbook", "execution_strength"])


def eval_ipo_new_listing(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    listing_days = find_first_number(data, ["listing_days", "상장일수"])
    float_ratio = find_first_number(data, ["float_ratio", "유통비율"])
    pct = _pct(data); tv = _trading_value(data)
    score = 0; triggers: list[str] = []; risks: list[str] = []
    if listing_days is not None and listing_days <= 5:
        score += 16; triggers.append(f"신규상장 초기({listing_days:.0f}일차)")
        risks.append("신규상장 변동성 극단적")
    else:
        risks.append("신규상장주 조건 아님")
    if float_ratio is not None and float_ratio <= 30:
        score += 8; triggers.append(f"유통비율 낮음({float_ratio:.1f}%)")
    if pct is not None and abs(pct) >= 20:
        risks.append(f"상장 초기 급변동({pct:.2f}%)")
    if tv and tv >= 100_000_000_000:
        score += 8; triggers.append("상장주급 거래대금 동반")
    return _signal("신규상장/공모주", "ipo", score, triggers, risks, entry="상장 초반 가격 발견 후 VWAP/시초가 지지 확인", exit="시초가/VWAP 이탈 또는 거래대금 급감", best_for="상장일~5거래일 변동성 매매", refs=["technical", "listing"])


def eval_value_dividend(evidence: EvidenceBundle) -> StrategySignal:
    per = _fundamental_number(evidence, "per", "PER")
    pbr = _fundamental_number(evidence, "pbr", "PBR")
    dividend_yield = _fundamental_number(evidence, "dividend_yield", "dividendYield", "배당수익률", "시가배당률")
    roe = _fundamental_number(evidence, "roe", "ROE")
    debt = _fundamental_number(evidence, "debt_ratio_pct", "debtRatio", "부채비율")
    net_income = _fundamental_number(evidence, "net_income", "순이익")
    score = 0
    triggers: list[str] = []
    risks: list[str] = []
    if per is not None:
        if 0 < per <= 12:
            score += 14; triggers.append(f"PER 저평가권({per:.2f})")
        elif per > 30:
            score -= 8; risks.append(f"PER 부담({per:.2f})")
    if pbr is not None:
        if 0 < pbr <= 1.2:
            score += 14; triggers.append(f"PBR 부담 낮음({pbr:.2f})")
        elif pbr > 4:
            score -= 8; risks.append(f"PBR 고평가 부담({pbr:.2f})")
    if dividend_yield is not None:
        if dividend_yield >= 3:
            score += 12; triggers.append(f"배당수익률 매력({dividend_yield:.2f}%)")
        elif dividend_yield <= 0:
            risks.append("배당 매력 확인 부족")
    if roe is not None and roe >= 8:
        score += 8; triggers.append(f"ROE 양호({roe:.2f}%)")
    if debt is not None and debt >= 200:
        score -= 14; risks.append(f"부채비율 부담({debt:.1f}%)")
    if net_income is not None and net_income < 0:
        score -= 16; risks.append("순손실 구간이라 가치/배당 논리 약화")
    if not triggers:
        risks.append("가치/배당 판단용 재무·밸류 원자료 부족")
    return _signal(
        "가치/배당",
        "value_dividend",
        score,
        triggers,
        risks,
        entry="밸류 부담이 낮고 배당/ROE가 확인될 때 중기 이상 관점으로 분할 검토",
        exit="실적 훼손, 배당 축소, 저평가 근거 소멸",
        best_for="중기·장기 현금흐름/배당형 종목",
        refs=["fundamental_context", "integration.consensusInfo", "disclosure_context"],
        base_confidence=0.34,
    )


def eval_long_term_quality(evidence: EvidenceBundle) -> StrategySignal:
    revenue = _fundamental_number(evidence, "revenue", "매출")
    op = _fundamental_number(evidence, "operating_profit", "영업이익")
    net_income = _fundamental_number(evidence, "net_income", "순이익")
    margin = _fundamental_number(evidence, "operating_margin", "op_margin", "영업이익률")
    roe = _fundamental_number(evidence, "roe", "ROE")
    debt = _fundamental_number(evidence, "debt_ratio_pct", "부채비율")
    research_count = _fundamental_number(evidence, "research_count", "research_report_count", "리서치")
    score = 0
    triggers: list[str] = []
    risks: list[str] = []
    if revenue is not None and revenue > 0:
        score += 6; triggers.append("매출 기반 확인")
    if op is not None:
        if op > 0:
            score += 12; triggers.append("영업이익 흑자")
        else:
            score -= 12; risks.append("영업손실 구간")
    if net_income is not None:
        if net_income > 0:
            score += 10; triggers.append("순이익 흑자")
        else:
            score -= 10; risks.append("순손실 구간")
    if margin is not None and margin >= 8:
        score += 8; triggers.append(f"영업이익률 양호({margin:.1f}%)")
    if roe is not None and roe >= 10:
        score += 10; triggers.append(f"ROE 두 자릿수({roe:.1f}%)")
    if debt is not None:
        if debt <= 120:
            score += 7; triggers.append(f"부채비율 안정권({debt:.1f}%)")
        elif debt >= 220:
            score -= 10; risks.append(f"부채비율 부담({debt:.1f}%)")
    if research_count and research_count >= 2:
        score += 5; triggers.append(f"리서치 커버리지 {research_count:.0f}건")
    if not triggers:
        risks.append("장기 품질 판단용 실적/재무 원자료 부족")
    return _signal(
        "장기 품질",
        "long_term_quality",
        score,
        triggers,
        risks,
        entry="이익 체력과 재무 안정성이 확인되고 가격 과열이 완화될 때 장기 관찰",
        exit="이익 훼손, 재무 악화, 장기 thesis 훼손",
        best_for="중장기 보유 후보와 실적 체력이 중요한 대형/우량주",
        refs=["fundamental_context", "integration", "disclosure_context"],
        base_confidence=0.33,
    )


def eval_cyclical_recovery(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    text = flatten_text(data)
    recovery_keywords = contains_any(
        text,
        ["업황", "턴어라운드", "회복", "수주", "수출", "운임", "반도체", "조선", "철강", "화학", "정유", "자동차", "방산", "전력"],
    )
    op = _fundamental_number(evidence, "operating_profit", "영업이익")
    op_growth = _fundamental_number(evidence, "operating_profit_growth", "영업이익증가율", "op_growth")
    sector_breadth = find_first_number(data, ["breadth", "상승종목", "sector_breadth"])
    rel_gap = find_first_number(data, ["market_gap_pctp", "시장대비", "relative_gap"])
    score = 0
    triggers: list[str] = []
    risks: list[str] = []
    if recovery_keywords:
        score += min(24, len(recovery_keywords) * 6)
        triggers.append(f"업황/사이클 키워드({', '.join(recovery_keywords[:4])})")
    if op is not None and op > 0:
        score += 8; triggers.append("영업이익 흑자 기반")
    if op_growth is not None:
        if op_growth >= 10:
            score += 12; triggers.append(f"영업이익 개선률 우호({op_growth:.1f}%)")
        elif op_growth < 0:
            score -= 10; risks.append(f"영업이익 감소({op_growth:.1f}%)")
    if sector_breadth is not None and sector_breadth >= 3:
        score += 8; triggers.append(f"섹터 동반 확산({sector_breadth:.0f}개)")
    if rel_gap is not None:
        if rel_gap >= 1.5:
            score += 8; triggers.append(f"시장 대비 강함(+{rel_gap:.2f}%p)")
        elif rel_gap <= -2:
            score -= 8; risks.append(f"시장 대비 약함({rel_gap:.2f}%p)")
    if not triggers:
        risks.append("업황 회복 판단용 키워드/실적/상대강도 근거 부족")
    return _signal(
        "업황/사이클 회복",
        "cyclical_recovery",
        score,
        triggers,
        risks,
        entry="업황 회복 뉴스와 실적/섹터 상대강도가 함께 확인될 때 중기 관찰",
        exit="업황 지표 둔화, 실적 개선 실패, 섹터 상대강도 훼손",
        best_for="반도체·조선·철강·화학·정유·자동차 등 사이클 민감 업종",
        refs=["news", "fundamental_context", "theme_context", "relative_strength_context"],
        base_confidence=0.34,
    )


STRATEGY_EVALUATORS: list[Callable[[EvidenceBundle], StrategySignal]] = [
    eval_supply_following,
    eval_theme_leader,
    eval_trade_value_breakout,
    eval_pullback,
    eval_opening_breakout,
    eval_closing_bet,
    eval_after_hours,
    eval_vi,
    eval_limit_up,
    eval_oversold_rebound,
    eval_news_disclosure,
    eval_earnings_consensus,
    eval_sector_rotation,
    eval_orderbook_scalping,
    eval_ipo_new_listing,
    eval_value_dividend,
    eval_long_term_quality,
    eval_cyclical_recovery,
]


def evaluate_strategies(evidence: EvidenceBundle) -> list[StrategySignal]:
    signals = [evaluator(evidence) for evaluator in STRATEGY_EVALUATORS]
    return sorted(signals, key=lambda item: (item.score, item.confidence), reverse=True)


def analyze_strategy(evidence: EvidenceBundle, signals: list[StrategySignal] | None = None) -> AnalystReport:
    signals = signals or evaluate_strategies(evidence)
    positive = [signal for signal in signals if signal.score > 10]
    negative = [signal for signal in signals if signal.score < -10]
    top = positive[:5]
    score = int(clamp(sum(signal.score * signal.confidence for signal in signals[:7]) / max(1, sum(signal.confidence for signal in signals[:7])), -100, 100))
    evidence_lines: list[str] = []
    risk_lines: list[str] = []
    for signal in top:
        push_limited(evidence_lines, f"{signal.name}: {', '.join(signal.triggers[:3])}", limit=8)
    for signal in (negative + signals[:7]):
        for risk in signal.risks[:2]:
            push_limited(risk_lines, f"{signal.name}: {risk}", limit=8)
    if not evidence_lines:
        risk_lines.append("뚜렷하게 우세한 매매기법 매칭이 없음")
    summary = "우세 전략: " + ", ".join(signal.name for signal in top[:3]) if top else "매매기법 매칭은 관망 우위"
    return AnalystReport(
        agent="strategy_analyst",
        stance=stance_from_score(score),
        score=score,
        confidence=confidence_from_counts(len(evidence_lines), len(risk_lines), base=0.34),
        summary=summary,
        evidence=evidence_lines,
        risks=risk_lines,
        data_refs=list(dict.fromkeys(ref for signal in signals[:8] for ref in signal.data_refs)),
    )
