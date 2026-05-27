from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModeRule:
    mode: str
    keywords: tuple[str, ...]
    required: tuple[str, ...] = ()


def _has_any(text: str, keywords: tuple[str, ...]) -> bool:
    return any(keyword in text for keyword in keywords)


def _match_rule(text: str, rule: ModeRule) -> bool:
    if not _has_any(text, rule.keywords):
        return False
    return not rule.required or _has_any(text, rule.required)


def _infer_from_rules(text: str, rules: tuple[ModeRule, ...]) -> str | None:
    for rule in rules:
        if _match_rule(text, rule):
            return rule.mode
    return None


KRX_MARKET_TERMS = ("국장", "한국장", "코스피", "코스닥", "krx")
KRX_SYMBOL_TERMS = (
    "삼성",
    "삼성전자",
    "하이닉스",
    "현대차",
    "현대자동차",
    "현대모비스",
    "기아",
    "005930",
    "000660",
    "005380",
    "012330",
    "000270",
)
KRX_FLOW_TERMS = ("수급", "프로그램", "외인", "기관", "순매수", "순매도", "체결강도", "호가")
KRX_WATCH_TERMS = ("5분마다", "몇분마다", "몇 분마다", "실시간", "모니터", "watch", "감시")

KRX_MODE_RULES: tuple[ModeRule, ...] = (
    ModeRule(
        "krx_agent_scan",
        ("트레이딩에이전트 후보", "에이전트 후보", "후보 분석", "전체 스캔", "agent scan", "tradingagents scan"),
        ("국장", "krx", "수급", "랭킹", "후보"),
    ),
    ModeRule(
        "krx_agent_analyze",
        ("트레이딩에이전트", "에이전트 분석", "전체 분석", "싹 다 분석", "종합 분석", "agent analyze", "tradingagents"),
        ("국장", "krx", "종목", "수급", "뉴스", "005930", "000660", "현대차", "삼성"),
    ),
    ModeRule(
        "krx_agent_brief",
        ("에이전트 브리프", "종합 브리프", "한번에 정리", "brief"),
        ("국장", "krx", "종목", "005930", "000660", "현대차", "삼성"),
    ),
    ModeRule(
        "krx_theme_leader_scan",
        ("주도테마", "주도 테마", "테마에 돈", "돈 들어오", "대장주", "테마 대장", "어느 테마", "어떤 테마"),
        KRX_MARKET_TERMS,
    ),
    ModeRule(
        "krx_condition_scan",
        ("검색식", "조건검색", "조건 검색", "condition scan", "조건식"),
        (*KRX_MARKET_TERMS, "만쥬", "종가배팅", "수급", "테마", "대장", "부대장", "continuation", "컨티뉴에이션"),
    ),
    ModeRule(
        "krx_major_flow_watch",
        ("주요종목 수급", "주요 종목 수급", "고정 수급", "고정감시", "고정 감시", "랭킹 누락", "대형주 수급", "주요종목 감시", "주요 종목 감시"),
        ("국장", "한국장", "krx", "수급", "프로그램", "외인", "기관", "순매수", "감시", "모니터"),
    ),
    ModeRule(
        "krx_session_flow_watch",
        ("nxt", "nxt장", "nxt 장", "종가 이후", "장끝나고", "장 끝나고", "시간외", "시간 외", "세션 수급"),
        ("수급", "변화", "감시", "모니터", "프로그램", "외인", "외국인", "기관", "순매수", "순매도"),
    ),
    ModeRule(
        "krx_flow_rank_watch",
        KRX_WATCH_TERMS,
        ("수급 랭킹", "수급 상위", "매매 상위", "순매수 상위", "거래대금 상위", "프로그램 상위", "랭킹"),
    ),
    ModeRule("krx_flow_watch", KRX_WATCH_TERMS, KRX_FLOW_TERMS),
    ModeRule(
        "krx_flow_rank_scan",
        ("수급 상위", "수급 랭킹", "매매 상위", "순매수 상위", "순매도 상위", "거래대금 상위", "프로그램 상위", "프로그램 순매수 상위", "외국인 기관 매매 상위", "외인 기관 매매 상위"),
        (*KRX_MARKET_TERMS, "수급", "프로그램", "외국인", "외인", "기관", "거래대금"),
    ),
    ModeRule("krx_symbol_brief", ("어때", "뉴스", "소식", "이슈", "템플릿"), KRX_SYMBOL_TERMS),
    ModeRule(
        "krx_symbol_flow_v2",
        ("오늘 기관", "기관은", "기관 샀", "기관 팔", "프로그램쪽", "프로그램 쪽", "개별 수급", "종목 수급", "외국인", "외인", "수급"),
        KRX_SYMBOL_TERMS,
    ),
    ModeRule(
        "krx_flow_snapshot",
        ("수급", "프로그램 순매수", "프로그램 순매도", "프로그램 매매", "외인 기관", "외국인 기관", "기관 순매수", "외인 순매수", "외국인 순매수", "순매수 확인"),
        ("국장", "한국장", "삼성", "하이닉스", "005930", "000660", "코스피", "코스닥", "krx"),
    ),
)




def infer_mode(request: str, explicit_mode: str | None = None) -> str:
    if explicit_mode:
        return explicit_mode
    lowered = request.lower()
    return _infer_from_rules(lowered, KRX_MODE_RULES) or "krx_theme_leader_scan"
