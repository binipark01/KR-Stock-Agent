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


MANJOO_SOURCE_BASIS = [
    "비법노트 3화: 호가창 두께, 거래대금, 변동성, 테마 적합성, 신규상장 관심",
    "비법노트 4화: 대장주 25~29% 상한가 진입 순간 후속주를 보는 짝꿍매매",
    "도서 목차: 스캘핑, 돌파, 상따, 낙주, 종가베팅, 스윙, 광기/주도테마",
]

THEME_KEYWORDS = ["테마", "정책", "AI", "반도체", "2차전지", "로봇", "원전", "전력", "중국", "방산", "조선"]
ISSUE_KEYWORDS = ["특징주", "급등", "상한가", "수주", "공급", "계약", "승인", "실적", "흑자", "목표가", "상향", "정책"]
BAD_NEWS_KEYWORDS = ["유증", "전환사채", "CB", "BW", "감자", "거래정지", "관리종목", "횡령", "적자", "소송", "조사"]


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
    }


def _price(data: dict[str, Any]) -> float | None:
    return find_first_number(data, ["current_price", "closePrice", "close", "현재가", "종가"])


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


def _rank(data: dict[str, Any]) -> float | None:
    current_rank = find_first_number(data, ["theme_rank", "candidate_rank", "follower_rank", "종목순위", "테마순위"])
    if current_rank is not None:
        return current_rank
    return find_first_number(data, ["leader_rank", "rank", "순위", "등수"])


def _theme_name(evidence: EvidenceBundle) -> str | None:
    theme = evidence.theme_context if isinstance(evidence.theme_context, dict) else {}
    for key in ["theme_name", "theme", "테마", "name"]:
        value = theme.get(key)
        if value not in (None, "", [], {}) and not isinstance(value, (dict, list, tuple)):
            return str(value)
    return None


def _leader_pct(evidence: EvidenceBundle) -> float | None:
    theme = evidence.theme_context if isinstance(evidence.theme_context, dict) else {}
    return find_first_number(
        theme,
        [
            "leader_pct_change",
            "leader_change_pct",
            "leader_fluctuationsRatio",
            "theme_leader_pct",
            "top_change_pct",
            "대장주등락률",
            "대장등락률",
            "대장상승률",
        ],
    )


def _is_truthy_text(value: Any) -> bool:
    if value in (None, "", [], {}):
        return False
    return str(value).strip().lower() not in {"false", "0", "none", "no", "n", "아니오"}


def _leader_locked(evidence: EvidenceBundle) -> bool:
    theme = evidence.theme_context if isinstance(evidence.theme_context, dict) else {}
    data = {"theme_context": theme, "technical": evidence.technical}
    text = find_first_text(
        data,
        [
            "leader_upper_limit",
            "leader_limit_locked",
            "leader_locked",
            "upper_limit_locked",
            "upper_limit",
            "상한가",
            "상한가잔량",
        ],
    )
    if _is_truthy_text(text):
        return True
    leader_pct = _leader_pct(evidence)
    return bool(leader_pct is not None and leader_pct >= 29)


def _market_turnover(data: dict[str, Any]) -> float | None:
    raw = find_first_number(
        data,
        [
            "kosdaq_trading_value",
            "kosdaq_market_trading_value",
            "market_trading_value",
            "market_turnover",
            "total_trading_value",
            "시장거래대금",
            "코스닥거래대금",
        ],
    )
    if raw is None:
        return None
    # 일부 수집기는 "12.3"처럼 조 단위 숫자를 줄 수 있어 원 단위로 보정한다.
    if 0 < raw < 1_000:
        return raw * 1_000_000_000_000
    return raw


def _news_has_issue(evidence: EvidenceBundle) -> list[str]:
    return contains_any(flatten_text({"news": evidence.news, "integration": evidence.integration}), ISSUE_KEYWORDS)


def _flow_positive_count(data: dict[str, Any]) -> int:
    values = [
        find_first_number(data, ["institution_net_buy_qty", "organPureBuyQuant", "기관"]),
        find_first_number(data, ["foreign_net_buy_qty", "foreignerPureBuyQuant", "외국인"]),
        find_first_number(data, ["program_net_buy_amt", "program_net_buy_qty", "program", "프로그램"]),
    ]
    return sum(1 for value in values if value and value > 0)


def _round_figure_distance_pct(price: float | None) -> float | None:
    if not price or price <= 0:
        return None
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
        return None
    return abs(price - nearest) / price * 100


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
    base_confidence: float = 0.34,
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


def eval_manjoo_liquidity_filter(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    tv = _trading_value(data)
    pct = _pct(data)
    strength = _execution_strength(data)
    bid = find_first_number(data, ["bid_volume", "매수잔량"])
    ask = find_first_number(data, ["ask_volume", "매도잔량"])
    theme = _theme_name(evidence)
    score = 0
    triggers: list[str] = []
    risks: list[str] = []

    if tv and tv >= 100_000_000_000:
        score += 22
        triggers.append(f"거래대금 대형({signed_label(tv, '원')})")
    elif tv and tv >= 30_000_000_000:
        score += 15
        triggers.append(f"거래대금 충분({signed_label(tv, '원')})")
    else:
        risks.append("종목선정의 핵심인 거래대금 확인이 약함")

    if pct is not None:
        if 2 <= abs(pct) <= 15:
            score += 12
            triggers.append(f"관심이 붙을 만한 변동성({pct:.2f}%)")
        elif abs(pct) > 15:
            score += 6
            risks.append(f"광기/과열권 가능성({pct:.2f}%)")
    if strength and strength >= 115:
        score += 8
        triggers.append(f"체결강도 양호({strength:.1f})")
    if bid and ask:
        depth_value = (bid + ask) * (_price(data) or 0)
        if depth_value >= 100_000_000:
            score += 14
            triggers.append("호가창 두께 확인")
        else:
            risks.append("호가창이 얇아 시장가 충격 가능")
    elif tv and tv >= 100_000_000_000:
        score += 5
        triggers.append("호가 원자료는 없지만 대형 거래대금이 유동성 대용 근거")
    else:
        risks.append("호가창 두께 원자료 없음")
    if theme:
        score += 5
        triggers.append(f"테마 단서({theme})")
    return _signal(
        "종목선정 필터",
        "short_term_selection",
        score,
        triggers,
        risks,
        entry="거래대금·변동성·호가 두께가 동시에 확인될 때만 후보 편입",
        exit="호가가 얇거나 거래대금이 급감하면 매매 대상에서 제외",
        best_for="단기 트레이딩 후보 1차 필터",
        refs=["flow_snapshot", "technical", "orderbook", "theme_context"],
    )


def eval_short_term_market_regime(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    turnover = _market_turnover(data)
    tv = _trading_value(data)
    pct = _pct(data)
    score = 0
    triggers: list[str] = []
    risks: list[str] = []

    if turnover is not None:
        if turnover >= 12_000_000_000_000:
            score += 24
            triggers.append(f"코스닥/시장 거래대금 활발({turnover / 1_000_000_000_000:.1f}조원)")
        elif turnover >= 10_000_000_000_000:
            score += 16
            triggers.append(f"시장 거래대금 기준선 이상({turnover / 1_000_000_000_000:.1f}조원)")
        elif turnover <= 5_000_000_000_000:
            score -= 18
            risks.append(f"시장 거래대금 침체권({turnover / 1_000_000_000_000:.1f}조원)")
        elif turnover < 8_000_000_000_000:
            score -= 8
            risks.append(f"시장 거래대금 둔화({turnover / 1_000_000_000_000:.1f}조원)")
    else:
        risks.append("시장 전체 거래대금 원자료 없음")

    if tv and tv >= 1_000_000_000_000:
        score += 10
        triggers.append("개별 종목 조 단위 거래대금")
    elif tv and tv >= 100_000_000_000:
        score += 5
        triggers.append("개별 종목 1000억 이상 거래대금")
    if pct is not None and abs(pct) >= 10:
        score += 5
        triggers.append(f"시장 관심 후보 변동성({pct:.2f}%)")
    return _signal(
        "시장상태/비중조절",
        "short_term_market_regime",
        score,
        triggers,
        risks,
        entry="코스닥/시장 거래대금이 10조 이상이면 매매 횟수·비중 확대 후보",
        exit="시장 거래대금 5~8조 둔화권이면 비중·매매 횟수 축소",
        best_for="장세에 따라 공격/방어 강도를 조절할 때",
        refs=["rankings.market_turnover", "flow_snapshot"],
        base_confidence=0.33,
    )


def eval_short_term_morning_watchlist(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    text = flatten_text({"news": evidence.news, "integration": evidence.integration, "condition": evidence.condition_result})
    issues = _news_has_issue(evidence)
    ah_pct = find_first_number(data, ["after_hours_change_pct", "시간외등락률", "after_hours_pct"])
    ah_volume = find_first_number(data, ["after_hours_volume", "시간외거래량"])
    premarket = find_first_text(data, ["premarket_checked", "feature_stock_checked", "특징주체크", "장전뉴스체크"])
    ma5_signal = find_first_number(data, ["ma5_reclaim", "5일선회복", "five_day_reclaim"])
    score = 0
    triggers: list[str] = []
    risks: list[str] = []

    if issues:
        score += 12
        triggers.append(f"장전/최근 이슈 키워드({', '.join(issues[:3])})")
    elif evidence.news:
        score += 5
        triggers.append(f"최근 뉴스 {len(evidence.news)}건 확인")
    else:
        risks.append("장전 뉴스/특징주 원자료 없음")

    if ah_pct is not None:
        if ah_pct >= 5:
            score += 12
            triggers.append(f"시간외 강세({ah_pct:.2f}%)")
        elif ah_pct <= -3:
            score -= 10
            risks.append(f"전일 시간외 약세({ah_pct:.2f}%)")
    if ah_volume and ah_volume >= 100_000:
        score += 5
        triggers.append("시간외 거래량 동반")
    if _is_truthy_text(premarket):
        score += 8
        triggers.append("장전 뉴스/특징주 체크 완료")
    if ma5_signal and ma5_signal > 0:
        score += 7
        triggers.append("5일선 회복/테마 생성 단서")
    return _signal(
        "장전 뉴스/관심종목",
        "short_term_morning",
        score,
        triggers,
        risks,
        entry="08시 전후 뉴스·특징주·시간외 강세를 관심종목에 올린 뒤 장초반 확인",
        exit="장전 이슈가 장초반 거래대금으로 이어지지 않거나 시간외 강세 반납",
        best_for="장초반 관심종목 압축과 재진입 후보 추적",
        refs=["news", "after_hours", "condition_result"],
        base_confidence=0.34,
    )


def eval_short_term_theme_leader_daytrade(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    tv = _trading_value(data)
    pct = _pct(data)
    rank = _rank(data)
    breadth = find_first_number(data, ["breadth", "상승종목", "participation"])
    theme = _theme_name(evidence)
    text = flatten_text({"news": evidence.news, "theme": evidence.theme_context})
    score = 0
    triggers: list[str] = []
    risks: list[str] = []

    if theme:
        score += 8
        triggers.append(f"테마 확인({theme})")
    elif contains_any(text, THEME_KEYWORDS):
        score += 5
        triggers.append("뉴스/맥락에서 테마성 키워드 확인")
    else:
        risks.append("주도테마 원자료 없음")
    if rank is not None:
        if rank <= 3:
            score += 16
            triggers.append(f"테마 상위권({rank:.0f}등)")
        elif rank > 5:
            score -= 8
            risks.append(f"테마 후순위({rank:.0f}등)")
    if breadth and breadth >= 3:
        score += 9
        triggers.append(f"테마 확산({breadth:.0f}개)")
    if tv and tv >= 30_000_000_000:
        score += 8
        triggers.append("거래대금으로 관심 확인")
    if pct is not None:
        if 3 <= pct <= 20:
            score += 10
            triggers.append(f"당일 주도주권 등락률({pct:.2f}%)")
        elif pct > 25:
            risks.append("상한가권은 짧은 단타/상따 리스크 관리 필요")
    return _signal(
        "주도테마/당일 주도주",
        "short_term_theme",
        score,
        triggers,
        risks,
        entry="테마 안에서 거래대금·등락률 상위권 대장/부대장만 관찰",
        exit="테마 확산 약화 또는 대장주 교체 시 제외",
        best_for="하루~이틀 단기 주도주 추적",
        refs=["theme_context", "news", "flow_snapshot"],
    )


def eval_short_term_pair_trade(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    tv = _trading_value(data)
    pct = _pct(data)
    rank = _rank(data)
    leader_pct = _leader_pct(evidence)
    locked = _leader_locked(evidence)
    theme = _theme_name(evidence)
    score = 0
    triggers: list[str] = []
    risks: list[str] = []

    if theme:
        score += 6
        triggers.append(f"같은 테마 단서({theme})")
    if rank is not None:
        if 2 <= rank <= 3:
            score += 20
            triggers.append(f"후속주 후보({rank:.0f}등)")
        elif rank == 1:
            risks.append("현재 종목은 후속주보다 대장주 후보")
        elif rank > 3:
            score -= 8
            risks.append(f"후속주로 보기엔 순위가 낮음({rank:.0f}등)")
    else:
        risks.append("대장/부대장 순위 원자료 필요")

    if leader_pct is not None:
        if leader_pct >= 25:
            score += 25
            triggers.append(f"대장주 25~29% 상한가 진입권({leader_pct:.2f}%)")
        elif leader_pct >= 20:
            score += 15
            triggers.append(f"대장주 20% 이상 강세({leader_pct:.2f}%)")
        else:
            score -= 12
            risks.append(f"대장주 20% 이상 조건 미충족({leader_pct:.2f}%)")
    else:
        risks.append("대장주 등락률 원자료 필요")
    if locked:
        score += 10
        triggers.append("대장주 상한가 안착/잠김 단서")
    if pct is not None:
        if 5 <= pct <= 22:
            score += 12
            triggers.append(f"후속주 추종 여지({pct:.2f}%)")
        elif pct > 25:
            score -= 8
            risks.append("후속주도 이미 상한가권이라 추격 위험")
    if tv and tv >= 20_000_000_000:
        score += 6
        triggers.append("후속주 거래대금 최소 충족")
    return _signal(
        "짝꿍매매",
        "short_term_pair",
        score,
        triggers,
        risks,
        entry="대장주가 25~29%에서 강하게 상한가로 갈 때 2~3등 후속주만 관찰",
        exit="대장주 상한가 풀림·후속주 평단 훼손 시 즉시, 상승 지속 시 1~5분 내 분할",
        best_for="테마 내 대장주/후속주 동시 추적 가능할 때",
        refs=["theme_context.leader_pct_change", "theme_context.theme_rank", "flow_snapshot"],
        base_confidence=0.36,
    )


def eval_short_term_limit_up_follow(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    pct = _pct(data)
    tv = _trading_value(data)
    upper = find_first_text(data, ["upper_limit", "상한가"])
    after_hours = find_first_number(data, ["after_hours_change_pct", "시간외등락률", "after_hours_pct"])
    text = flatten_text({"news": evidence.news, "integration": evidence.integration})
    issue = contains_any(text, ISSUE_KEYWORDS)
    score = 0
    triggers: list[str] = []
    risks: list[str] = []

    if upper and _is_truthy_text(upper):
        score += 16
        triggers.append("상한가/상한가 잠김 단서")
    if pct is not None:
        if pct >= 25:
            score += 20
            triggers.append(f"상한가 진입권({pct:.2f}%)")
        elif pct >= 15:
            score += 8
            triggers.append(f"강한 상승률({pct:.2f}%)")
    if after_hours is not None and after_hours >= 5:
        score += 9
        triggers.append(f"전일 시간외 강세({after_hours:.2f}%)")
    if tv and tv >= 50_000_000_000:
        score += 7
        triggers.append("상한가급 거래대금")
    if issue:
        score += 6
        triggers.append(f"이슈 키워드({', '.join(issue[:3])})")
    if pct is not None and pct >= 20:
        risks.append("상한가가 풀리면 급락 가능")
    if not triggers:
        risks.append("상따/상한가 추적 조건 아님")
    return _signal(
        "상따/시간외 갭",
        "short_term_limit_up",
        score,
        triggers,
        risks,
        entry="재료 첫날 대장주가 상한가에 안착하거나 전일 시간외 강세 후 시초가 지지",
        exit="상한가 이탈 후 재안착 실패 또는 시간외 강세 반납",
        best_for="재료 첫날 대장주, 다음 날 갭 기대 구간",
        refs=["technical", "after_hours", "news"],
    )


def eval_manjoo_fast_order_vi(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    strength = _execution_strength(data)
    volume = _volume(data)
    tv = _trading_value(data)
    vi_price = find_first_number(data, ["vi_price", "vi예상가", "vi발동가", "volatility_interruption_price"])
    vi_flag = find_first_text(data, ["vi_triggered", "vi_near", "volatility_interruption", "vi"])
    ask = find_first_number(data, ["ask_volume", "매도잔량"])
    bid = find_first_number(data, ["bid_volume", "매수잔량"])
    realtime_chart = find_first_text(data, ["mini_chart", "realtime_chart", "차트연동", "실시간차트"])
    score = 0
    triggers: list[str] = []
    risks: list[str] = []

    if strength and strength >= 130:
        score += 12
        triggers.append(f"체결강도 빠른매매권({strength:.1f})")
    elif strength and strength >= 115:
        score += 7
        triggers.append(f"체결강도 양호({strength:.1f})")
    elif strength and strength < 90:
        score -= 8
        risks.append(f"체결강도 약함({strength:.1f})")

    if volume and tv:
        score += 6
        triggers.append("거래량·거래대금 동시 확인")
    if vi_price is not None or _is_truthy_text(vi_flag):
        score += 10
        triggers.append("VI 가격/근접 정보 확인")
    if bid and ask:
        ratio = bid / ask if ask else 0
        if 0.7 <= ratio <= 1.8:
            score += 5
            triggers.append("매수/매도 잔량 균형권")
        elif ratio > 2.5 or ratio < 0.4:
            risks.append("호가 불균형이 커서 체결 충격 가능")
    else:
        risks.append("빠른호가 판단용 잔량 원자료 없음")
    if _is_truthy_text(realtime_chart):
        score += 5
        triggers.append("호가창-실시간 차트 동시 확인")
    return _signal(
        "빠른호가/VI 실행환경",
        "short_term_execution",
        score,
        triggers,
        risks,
        entry="체결량·VI 가격·실시간 차트를 호가창에서 동시에 보며 짧게 대응",
        exit="체결강도 약화, VI 해제 후 지지 실패, 호가 불균형 확대",
        best_for="스캘핑·VI 근접·초단기 주문 속도 관리",
        refs=["orderbook", "execution_strength", "technical.vi"],
        base_confidence=0.33,
    )


def eval_short_term_breakout_round_figure(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    price = _price(data)
    pct = _pct(data)
    tv = _trading_value(data)
    breakout = find_first_number(data, ["breakout", "high_breakout", "전고점돌파", "박스돌파"])
    round_dist = _round_figure_distance_pct(price)
    score = 0
    triggers: list[str] = []
    risks: list[str] = []

    if breakout and breakout > 0:
        score += 16
        triggers.append("전고점/박스권 돌파")
    if round_dist is not None and round_dist <= 1.0:
        score += 10
        triggers.append(f"라운드피겨 근접({round_dist:.2f}% 이내)")
    if pct is not None:
        if 2 <= pct <= 15:
            score += 10
            triggers.append(f"돌파 추세권({pct:.2f}%)")
        elif pct > 20:
            score -= 8
            risks.append("돌파 후 과열 추격 위험")
    if tv and tv >= 30_000_000_000:
        score += 9
        triggers.append("돌파 거래대금 동반")
    if not triggers:
        risks.append("돌파/라운드피겨 근거 부족")
    return _signal(
        "돌파/라운드피겨",
        "short_term_breakout",
        score,
        triggers,
        risks,
        entry="전고점·라운드피겨 돌파 후 거래대금 유지 확인",
        exit="돌파 가격 재이탈 또는 거래대금 급감",
        best_for="확실한 자리만 노리는 돌파 매매",
        refs=["technical", "flow_snapshot"],
    )


def eval_manjoo_falling_knife(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    pct = _pct(data)
    rsi = find_first_number(data, ["rsi", "RSI"])
    ma20_gap = find_first_number(data, ["ma20_gap", "20일선이격"])
    text = flatten_text({"news": evidence.news, "integration": evidence.integration})
    bad = contains_any(text, BAD_NEWS_KEYWORDS)
    score = 0
    triggers: list[str] = []
    risks: list[str] = []

    if pct is not None and pct <= -5:
        score += 12
        triggers.append(f"당일 낙폭 확대({pct:.2f}%)")
    if rsi is not None and rsi <= 35:
        score += 12
        triggers.append(f"RSI 과매도({rsi:.1f})")
    if ma20_gap is not None and ma20_gap <= -10:
        score += 8
        triggers.append(f"20일선 하방 이격({ma20_gap:.2f}%)")
    if bad:
        score -= 20
        risks.append(f"악재성 낙폭({', '.join(bad[:3])})")
    if not triggers:
        risks.append("낙주 매매 조건 아님")
    return _signal(
        "낙주/낙폭과대",
        "short_term_reversal",
        score,
        triggers,
        risks,
        entry="과매도 후 첫 반등·체결 회복이 보일 때만 극단기",
        exit="저점 재이탈 또는 -1~-2% 손실 확대 전 빠른 손절",
        best_for="악재 훼손이 아닌 수급성 급락 반등",
        refs=["technical", "news"],
    )


def eval_short_term_closing_bet(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    pct = _pct(data)
    close_near_high = find_first_number(data, ["close_near_high", "종가고가", "close_position"])
    positive_flows = _flow_positive_count(data)
    score = 0
    triggers: list[str] = []
    risks: list[str] = []

    if close_near_high is not None and close_near_high >= 0.8:
        score += 18
        triggers.append("종가 고가권 유지")
    if pct is not None:
        if 1 <= pct <= 12:
            score += 8
            triggers.append(f"무리 없는 양봉권({pct:.2f}%)")
        elif pct > 18:
            score -= 8
            risks.append("종가베팅 과열권")
    if positive_flows >= 2:
        score += 10
        triggers.append("외국인/기관/프로그램 중 2개 이상 우호")
    if not triggers:
        risks.append("종가베팅 판단용 종가 위치/수급 근거 부족")
    return _signal(
        "종가베팅",
        "short_term_closing",
        score,
        triggers,
        risks,
        entry="14:30 이후 고가권 유지와 수급 우위를 함께 확인",
        exit="시간외 약세 또는 다음날 시초가·전일 종가 이탈",
        best_for="직장인도 확인 가능한 장마감 전 단기 시나리오",
        refs=["technical", "symbol_flow"],
    )


def eval_manjoo_new_listing(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    listing_days = find_first_number(data, ["listing_days", "상장일수"])
    tv = _trading_value(data)
    pct = _pct(data)
    text = flatten_text({"news": evidence.news, "integration": evidence.integration, "theme": evidence.theme_context})
    mentions_ipo = contains_any(text, ["신규상장", "신규 상장", "상장일", "공모주", "IPO"])
    score = 0
    triggers: list[str] = []
    risks: list[str] = []

    if listing_days is not None and listing_days <= 5:
        score += 18
        triggers.append(f"신규상장 초기({listing_days:.0f}일차)")
    elif mentions_ipo:
        score += 7
        triggers.append("신규상장/공모주 키워드")
    else:
        risks.append("신규상장 관심 조건 아님")
    if tv and tv >= 50_000_000_000:
        score += 9
        triggers.append("상장주급 거래대금")
    if pct is not None and abs(pct) >= 10:
        score += 5
        risks.append(f"신규상장형 급변동 가능({pct:.2f}%)")
    return _signal(
        "신규상장 관심",
        "short_term_ipo",
        score,
        triggers,
        risks,
        entry="상장 당일~초기 가격 발견 후 시초가/VWAP 지지 확인",
        exit="시초가·VWAP 이탈 또는 거래대금 급감",
        best_for="상장일 변동성 매매 후보 감시",
        refs=["technical", "news", "listing"],
    )


def eval_manjoo_madness_filter(evidence: EvidenceBundle) -> StrategySignal:
    data = _market_data(evidence)
    pct = _pct(data)
    tv = _trading_value(data)
    text = flatten_text({"news": evidence.news, "theme": evidence.theme_context, "technical": evidence.technical})
    volatility = contains_any(text, ["급등", "상한가", "VI", "광기", "특징주", "과열"])
    score = 0
    triggers: list[str] = []
    risks: list[str] = []

    if pct is not None and pct >= 20:
        score += 12
        triggers.append(f"광기 후보 상승률({pct:.2f}%)")
        risks.append("길게 보유하지 않는 단타 전용 구간")
    if tv and tv >= 100_000_000_000:
        score += 7
        triggers.append("대형 거래대금으로 관심 집중")
    if volatility:
        score += 6
        triggers.append(f"변동성 키워드({', '.join(volatility[:3])})")
        risks.append("뉴스 선반영/급락 반전 가능")
    if not triggers:
        risks.append("광기 필터 해당 없음")
    return _signal(
        "광기 필터",
        "short_term_risk_filter",
        score,
        triggers,
        risks,
        entry="관심이 과도하게 몰린 구간은 1시간 이내 단타만 가정",
        exit="오버나이트 금지, 거래대금 둔화나 대장주 이탈 즉시 정리",
        best_for="과열 구간에서 보유시간을 강제로 줄이는 리스크 필터",
        refs=["news", "technical", "flow_snapshot"],
    )


MANJOO_STRATEGY_EVALUATORS: list[Callable[[EvidenceBundle], StrategySignal]] = [
    eval_manjoo_liquidity_filter,
    eval_short_term_market_regime,
    eval_short_term_morning_watchlist,
    eval_short_term_theme_leader_daytrade,
    eval_short_term_pair_trade,
    eval_short_term_limit_up_follow,
    eval_manjoo_fast_order_vi,
    eval_short_term_breakout_round_figure,
    eval_manjoo_falling_knife,
    eval_short_term_closing_bet,
    eval_manjoo_new_listing,
    eval_manjoo_madness_filter,
]


def evaluate_manjoo_strategies(evidence: EvidenceBundle) -> list[StrategySignal]:
    signals = [evaluator(evidence) for evaluator in MANJOO_STRATEGY_EVALUATORS]
    return sorted(signals, key=lambda item: (item.score, item.confidence), reverse=True)


def analyze_manjoo_strategy(evidence: EvidenceBundle, signals: list[StrategySignal] | None = None) -> AnalystReport:
    signals = signals or evaluate_manjoo_strategies(evidence)
    positive = [signal for signal in signals if signal.score > 12]
    negative = [signal for signal in signals if signal.score < -8]
    top = positive[:5]
    denominator = max(1, sum(signal.confidence for signal in signals[:6]))
    score = int(clamp(sum(signal.score * signal.confidence for signal in signals[:6]) / denominator, -100, 100))

    evidence_lines: list[str] = []
    risk_lines: list[str] = []
    for signal in top:
        push_limited(evidence_lines, f"{signal.name}: {', '.join(signal.triggers[:3])}", limit=8)

    pair = next((signal for signal in signals if signal.name == "짝꿍매매"), None)
    if pair and pair.score <= 12:
        push_limited(risk_lines, "짝꿍매매는 대장주 등락률·후속주 순위가 함께 있어야 확정 가능", limit=8)

    for signal in [*negative, *signals[:5]]:
        for risk in signal.risks[:2]:
            if "해당 없음" in risk or "조건 아님" in risk:
                continue
            push_limited(risk_lines, f"{signal.name}: {risk}", limit=8)

    if not evidence_lines:
        push_limited(risk_lines, "단타 조건이 뚜렷하게 맞는 구간은 아님", limit=8)

    summary = "우세 전략: " + ", ".join(signal.name for signal in top[:3]) if top else "단기 매매법은 관망/자료보강 우위"
    return AnalystReport(
        agent="short_term_rule_analyst",
        stance=stance_from_score(score),
        score=score,
        confidence=confidence_from_counts(len(evidence_lines), len(risk_lines), base=0.36),
        summary=summary,
        evidence=evidence_lines,
        risks=risk_lines,
        data_refs=list(dict.fromkeys(ref for signal in signals[:8] for ref in signal.data_refs)),
    )
