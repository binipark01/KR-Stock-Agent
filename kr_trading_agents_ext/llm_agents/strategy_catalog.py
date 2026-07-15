from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

ChecklistAxis = Literal["sentiment", "catalyst", "flow", "chart", "execution"]


@dataclass(frozen=True, slots=True)
class ChecklistItem:
    axis: ChecklistAxis
    item: str
    data_refs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StrategySpecialistFamily:
    family: str
    keywords: tuple[str, ...]
    session_window: str


@dataclass(frozen=True, slots=True)
class StrategyTechnique:
    name: str
    family: str
    category: str
    entry_template: str
    exit_template: str
    data_refs: tuple[str, ...]
    document_focus: tuple[str, ...]
    checklist: tuple[ChecklistItem, ...]
    hard_blockers: tuple[str, ...]
    source_doc: str


SPECIALIST_FAMILIES: Final[tuple[StrategySpecialistFamily, ...]] = (
    StrategySpecialistFamily(
        family="breakout",
        keywords=("돌파", "전고", "신고", "라운드", "breakout", "high"),
        session_window="regular_session",
    ),
    StrategySpecialistFamily(
        family="flow",
        keywords=("수급", "프로그램", "기관", "외국인", "ETF", "ETN", "우선주", "스팩", "SPAC", "preferred", "flow", "supply"),
        session_window="regular_session",
    ),
    StrategySpecialistFamily(
        family="theme_pair",
        keywords=("짝꿍", "테마", "대장", "후속", "주도", "theme", "leader", "follower"),
        session_window="regular_session",
    ),
    StrategySpecialistFamily(
        family="auction_after_hours",
        keywords=("동시호가", "시간외", "종가", "시가", "장전", "오전장", "auction", "after"),
        session_window="pre_open_or_after_close",
    ),
    StrategySpecialistFamily(
        family="event_timing",
        keywords=("특수", "이벤트", "신규상장", "실적", "배당락", "만기", "리밸런싱", "해지", "event", "ipo"),
        session_window="event_window",
    ),
    StrategySpecialistFamily(
        family="rebound",
        keywords=("낙주", "낙폭", "투매", "반등", "falling", "oversold", "rebound"),
        session_window="regular_session",
    ),
)

CANONICAL_STRATEGY_TECHNIQUES: Final[tuple[StrategyTechnique, ...]] = (
    StrategyTechnique(
        name="종가베팅 매매",
        family="auction_after_hours",
        category="closing_bet",
        entry_template="장 막판 수급, 고가권 종가, 다음 날 재료 지속성을 확인",
        exit_template="다음 날 장초반 갭/슈팅 실패 또는 장 막판 수급 훼손",
        data_refs=("raw_sections.technical", "raw_sections.symbol_flow", "raw_sections.after_hours_context"),
        document_focus=(
            "장 막판까지 테마, 수급, 거래대금이 유지되는지 확인",
            "14:30/15:00 이후 수급 변화와 시간외, NXT, 미국 프리장 힌트를 함께 점검",
            "다음 날 장초반 분할매도와 손절 기준을 미리 둠",
        ),
        checklist=(
            ChecklistItem("sentiment", "시황과 테마가 장 막판까지 유지되는지 확인", ("raw_sections.market_context", "raw_sections.theme_context")),
            ChecklistItem("catalyst", "다음 날까지 이어질 재료 또는 일정이 있는지 확인", ("raw_sections.news", "raw_sections.disclosure_context")),
            ChecklistItem("flow", "종가 고가권 0.8+, 상승률 1~12%, 외국인/기관/프로그램 중 2개 이상 우호인지 확인", ("raw_sections.symbol_flow", "market.trading_value")),
            ChecklistItem("chart", "고가권 종가 또는 종가 회복 품질을 확인", ("raw_sections.technical",)),
            ChecklistItem("execution", "시간외/NXT/프리장 힌트와 다음 날 장초반 분할매도 계획을 확인", ("raw_sections.after_hours_context",)),
        ),
        hard_blockers=(
            "거래대금 없는 종가 급등",
            "대장주 무너짐 또는 테마 약화",
            "시간외 악재 확인",
            "상승률 18% 초과 과열",
        ),
        source_doc="docs/종가베팅_매매.md",
    ),
    StrategyTechnique(
        name="시세 초입 매매",
        family="theme_pair",
        category="early_theme",
        entry_template="새 재료와 테마 확산, 대장주/후속주 구분, 거래대금 집중을 확인",
        exit_template="테마 확산 실패, 대장주 이탈, 거래대금 급감",
        data_refs=("raw_sections.theme_context", "raw_sections.news", "raw_sections.rankings"),
        document_focus=(
            "새 재료, 테마 형성, 거래대금 폭발이 시세 초입의 핵심",
            "대장주를 우선 보고 2/3등주는 수급과 대장주 잠김을 확인",
            "테마 끝물 추격과 이미 과열된 후속주 진입은 제외",
        ),
        checklist=(
            ChecklistItem("sentiment", "테마가 새로 형성되는 초입인지 끝물인지 구분", ("raw_sections.theme_context",)),
            ChecklistItem("catalyst", "새 재료와 정책/뉴스 확산성이 있는지 확인", ("raw_sections.news",)),
            ChecklistItem("flow", "주도 테마 3등 이내, 확산 3종목+, 거래대금 300억+, 상승률 3~20%인지 확인", ("market.trading_value", "raw_sections.rankings")),
            ChecklistItem("chart", "대장주 상한가/VI/전고 돌파와 후속주 반응을 분리", ("raw_sections.technical", "raw_sections.rankings")),
            ChecklistItem("execution", "체결강도 115+와 호가 두께가 큰 자금 진입과 청산을 허용하는지 확인", ("raw_sections.flow_snapshot", "raw_sections.kiwoom_quote")),
        ),
        hard_blockers=(
            "테마 끝물 추격",
            "거래대금 또는 호가 부족",
            "상한가 풀림 또는 대장주 흔들림",
            "단기과열 구간 오버나이트",
        ),
        source_doc="docs/시세_초입_매매.md",
    ),
    StrategyTechnique(
        name="수급 매매",
        family="flow",
        category="flow",
        entry_template="외국인/기관/프로그램 등 메이저 수급과 거래대금 지속을 확인",
        exit_template="핵심 수급 이탈 또는 가격 상승을 수급이 받치지 못함",
        data_refs=(
            "raw_sections.symbol_flow",
            "raw_sections.flow_inputs",
            "raw_sections.product_context",
            "raw_sections.etf_context",
            "raw_sections.market_context",
            "market.trading_value",
        ),
        document_focus=(
            "외국인, 기관, 프로그램 수급만 단독으로 보지 말고 시황, 재료, 거래대금, 차트 위치를 함께 확인",
            "장 초반 수급보다 장중 변화와 장 막판 유지 여부를 중시",
            "손절 후 재진입은 수급 회복이 명확할 때만 허용",
            "ETF/ETN은 LP 호가, NAV/IOPV 괴리, 추적오차, 기초지수/섹터 자금 흐름, 설정/환매 압력을 함께 확인",
            "우선주와 SPAC은 보통주 수급과 별도로 유동성, 괴리율, 합병/상환 이벤트, 이상 체결을 분리해서 판단",
        ),
        checklist=(
            ChecklistItem("sentiment", "시황이 수급 추종을 허용하는지 먼저 확인", ("raw_sections.market_context",)),
            ChecklistItem("catalyst", "수급을 설명할 재료가 있는지 확인", ("raw_sections.news", "raw_sections.disclosure_context")),
            ChecklistItem("flow", "외국인/기관/프로그램 수급과 장중 유지 여부를 확인", ("raw_sections.symbol_flow", "raw_sections.flow_inputs")),
            ChecklistItem("flow", "거래대금 300억+ 기본 필터와 거래대금 1000억+ 강한 집중 구간을 구분", ("market.trading_value",)),
            ChecklistItem("chart", "수급 유입이 가격과 차트 위치를 실제로 받치는지 확인", ("raw_sections.technical",)),
            ChecklistItem("execution", "체결강도 115/130+, 호가 두께, 잔량 균형, VI 가격을 함께 확인", ("raw_sections.market_session_context", "raw_sections.kiwoom_quote")),
        ),
        hard_blockers=(
            "시황 불안 또는 수급 이탈",
            "프로그램 매도 전환",
            "1분봉 즉흥 추격",
            "미수 또는 몰빵 전제",
        ),
        source_doc="docs/수급_매매.md",
    ),
    StrategyTechnique(
        name="돌파 매매",
        family="breakout",
        category="breakout",
        entry_template="전고점/박스/라운드피겨 돌파와 거래대금 동반을 확인",
        exit_template="돌파 가격 재이탈, 거래대금 약화, 재료 훼손",
        data_refs=("raw_sections.technical", "market.trading_value", "raw_sections.news"),
        document_focus=(
            "가격만 보지 말고 시황, 재료, 거래대금, 수급이 함께 붙는지 확인",
            "전고점, 신고가, 라운드 피겨 돌파 후 가격 유지와 매도 물량 흡수를 확인",
            "거래대금 약화, 개인 위주 수급, 재료 없는 돌파는 휩소 리스크",
        ),
        checklist=(
            ChecklistItem("sentiment", "코스피/코스닥 강세, 지수 전고 돌파, 시장 거래대금 증가, 나스닥 선물 안정 확인", ("raw_sections.market_context", "raw_sections.global_macro_context")),
            ChecklistItem("catalyst", "돌파를 정당화할 재료 또는 테마 확산이 있는지 확인", ("raw_sections.news", "raw_sections.theme_context")),
            ChecklistItem("flow", "돌파 시점 거래대금 300억+와 외국인/기관/프로그램 순매수 동반, 프로그램 순매수 음수에서 양수로 전환이면 가점", ("market.trading_value", "raw_sections.symbol_flow", "raw_sections.flow_inputs")),
            ChecklistItem("chart", "전고점/박스 돌파, 라운드피겨 1% 이내, 상승률 2~15% 구간인지 확인", ("raw_sections.technical",)),
            ChecklistItem("execution", "호가 두께, 체결 흡수, -2% 손절 또는 돌파 가격 재이탈 시나리오를 미리 둠", ("raw_sections.kiwoom_quote", "raw_sections.technical")),
        ),
        hard_blockers=(
            "재료 없는 가격 돌파",
            "거래대금 없는 신고가",
            "개인 수급만 붙은 돌파",
            "돌발 악재 확인",
        ),
        source_doc="docs/돌파_매매.md",
    ),
    StrategyTechnique(
        name="짝꿍 매매",
        family="theme_pair",
        category="pair_trade",
        entry_template="대장주 상한가권/VI/전고 돌파와 후속주 상대 저평가를 동시 확인",
        exit_template="대장주 이탈, 상한가 풀림, 후속주 반응 실패",
        data_refs=("raw_sections.theme_context", "raw_sections.rankings", "raw_sections.flow_snapshot"),
        document_focus=(
            "짝꿍 종목 자체보다 대장주 움직임이 우선",
            "대장주 전고점 돌파, VI, 상한가 안착, 거래대금 유입과 후속주 상대 저평가를 함께 확인",
            "대장주 실패, 테마 약화, 호가 얇음, 비용과 회전율 리스크면 즉시 제외",
        ),
        checklist=(
            ChecklistItem("sentiment", "테마 강도와 대장주 지위가 명확한지 확인", ("raw_sections.theme_context",)),
            ChecklistItem("catalyst", "대장주와 후속주가 같은 재료로 묶이는지 확인", ("raw_sections.news",)),
            ChecklistItem("flow", "대장주 거래대금과 후속주 유입 초기 신호를 함께 확인", ("market.trading_value", "raw_sections.rankings")),
            ChecklistItem("chart", "대장주 20%+, 25~29% 상한 진입권, 후속주 5~22% 구간과 대장주 상한가 잠김을 확인", ("raw_sections.technical", "raw_sections.rankings")),
            ChecklistItem("execution", "대장주/후속주 호가를 동시에 보며 비용과 유동성을 확인", ("raw_sections.flow_snapshot",)),
        ),
        hard_blockers=(
            "대장주 약화 또는 상한가 풀림",
            "후속주도 이미 상한가권",
            "호가 얇음과 유동성 부족",
            "알고리즘 흔들림과 비용 과다",
        ),
        source_doc="docs/짝꿍_매매.md",
    ),
    StrategyTechnique(
        name="동시호가 매매",
        family="auction_after_hours",
        category="closing_auction",
        entry_template="15:20~15:30 비정상 가격 왜곡과 펀더멘털/악재 부재를 확인",
        exit_template="다음 날 장초반 정상화 실패 또는 왜곡 원인이 악재로 확인",
        data_refs=("raw_sections.after_hours_context", "raw_sections.market_session_context", "raw_sections.disclosure_context"),
        document_focus=(
            "15:20~15:30 리밸런싱, 패닉셀, 종가베팅 추가매수 같은 비정상 왜곡에서만 검토",
            "우량 대형주, ETF, 유동성 있는 종목 위주로 다음 날 장초반 청산을 전제",
            "비정상 급등 추격이나 매일 반복 사용은 제외",
        ),
        checklist=(
            ChecklistItem("sentiment", "동시호가 왜곡이 시장 이벤트인지 악재인지 구분", ("raw_sections.market_context", "raw_sections.disclosure_context")),
            ChecklistItem("catalyst", "리밸런싱, 옵션 만기, 패닉셀 등 원인을 확인", ("raw_sections.news", "raw_sections.disclosure_context")),
            ChecklistItem("flow", "15:20~15:30 수급 왜곡과 체결 유동성을 확인", ("raw_sections.after_hours_context", "raw_sections.market_session_context")),
            ChecklistItem("chart", "비정상 가격 왜곡이 다음 날 정상화 가능한 위치인지 확인", ("raw_sections.technical",)),
            ChecklistItem("execution", "다음 날 장초반 청산 전제와 계획 없는 진입 여부를 확인", ("raw_sections.after_hours_context",)),
        ),
        hard_blockers=(
            "동시호가 급등 6~9% 추격",
            "매일 반복 사용",
            "악재성 하락",
            "계획 없는 진입",
        ),
        source_doc="docs/동시호가_매매.md",
    ),
    StrategyTechnique(
        name="특수 이벤트 및 상황별 매매",
        family="event_timing",
        category="event_timing",
        entry_template="일정, 제도, 리밸런싱, 단기과열 해제 등 이벤트 조건과 종료 시점을 확인",
        exit_template="이벤트 노출, 기대감 소진, 일정 실패 또는 수급 왜곡 해소",
        data_refs=("raw_sections.news", "raw_sections.disclosure_context", "raw_sections.market_context"),
        document_focus=(
            "배당락, 대주주 회피, 옵션만기, 단기과열, 일정, 실적, 신규상장처럼 이벤트 원인을 먼저 확정",
            "수급 왜곡과 이벤트 종료 시점, 재료 노출 위험을 함께 확인",
            "원인 불명확하거나 재료가 이미 노출된 뒤의 추격은 제외",
        ),
        checklist=(
            ChecklistItem("sentiment", "이벤트가 시장 전체 왜곡인지 종목별 재료인지 구분", ("raw_sections.market_context",)),
            ChecklistItem("catalyst", "배당락, 옵션 만기일, 신규상장, 리밸런싱, 실적 등 일정 원인을 확정", ("raw_sections.news", "raw_sections.disclosure_context")),
            ChecklistItem("flow", "이벤트 수급 왜곡과 해소 시점을 확인", ("raw_sections.symbol_flow", "raw_sections.market_context")),
            ChecklistItem("chart", "이벤트 전후 과열, 갭, VI, 단기과열 해제 위치를 확인", ("raw_sections.technical",)),
            ChecklistItem("execution", "이벤트 종료 후 추격인지, 계획된 시간 창 안인지 확인", ("raw_sections.market_session_context",)),
        ),
        hard_blockers=(
            "일정만 보고 진입",
            "이벤트 이후 추격",
            "악재성 하락을 이벤트 기회로 착각",
            "비정상 동시호가 급등",
        ),
        source_doc="docs/특수_이벤트_상황별_매매.md",
    ),
    StrategyTechnique(
        name="시가 베팅 및 오전장 매매",
        family="auction_after_hours",
        category="opening_bet",
        entry_template="장전 이슈, 예상체결/시초가, 전일 수급, 갭 과열 여부를 확인",
        exit_template="시초가 이후 즉시 밀림, 갭 과열, 장초반 거래대금 부재",
        data_refs=("raw_sections.news", "raw_sections.after_hours_context", "raw_sections.technical"),
        document_focus=(
            "장전 이슈, 리포트, 수주, 전일 수급, 예상체결을 함께 확인",
            "갭 과열은 피하고 장 초반 1~3% 슈팅 대응 여부를 본다",
            "하락갭은 종목 악재가 아니라 전일 수급주일 때만 검토",
        ),
        checklist=(
            ChecklistItem("sentiment", "장전 시장 분위기와 전일 수급주 맥락을 확인", ("raw_sections.market_context", "raw_sections.symbol_flow")),
            ChecklistItem("catalyst", "장전 이슈, 리포트, 수주, 공시가 실제로 있는지 확인", ("raw_sections.news", "raw_sections.disclosure_context")),
            ChecklistItem("flow", "전일 수급과 장초반 거래대금이 이어지는지 확인", ("raw_sections.symbol_flow", "market.trading_value")),
            ChecklistItem("chart", "갭이 과하지 않고 시초가 이후 1~3% 대응 구간인지 확인", ("raw_sections.technical",)),
            ChecklistItem("execution", "수급 확인 없는 추격과 장초반 손절 실패를 차단", ("raw_sections.after_hours_context",)),
        ),
        hard_blockers=(
            "수급 확인 없이 리포트만 보고 진입",
            "악재 갭하락을 기회로 착각",
            "장초반 손절 실패 후 장기보유",
            "후발주 추격",
        ),
        source_doc="docs/시가_베팅_오전장_매매.md",
    ),
    StrategyTechnique(
        name="투매 잡기 및 해지 테마 매매",
        family="rebound",
        category="rebound_hedge",
        entry_template="과도한 투매, 악재 부재, 반등 거래대금 또는 하락장 해지 테마 집중을 확인",
        exit_template="악재성 하락 확인, 저점 갱신, 반등 거래대금 실패",
        data_refs=("raw_sections.technical", "raw_sections.news", "raw_sections.market_context"),
        document_focus=(
            "첫 투매, 악재 부재, 대형 주도주, 지수대표주, 지지선, 반등 거래대금을 확인",
            "해지 테마는 지수 하락과 반대로 돈이 몰리는 테마와 대장주를 우선",
            "악재 불명확, 추세 하락, 2차/3차 투매는 제외",
        ),
        checklist=(
            ChecklistItem("sentiment", "하락장이면 해지 테마 대장주로 돈이 몰리는지 확인", ("raw_sections.market_context", "raw_sections.theme_context")),
            ChecklistItem("catalyst", "종목 자체 악재가 없는 첫 투매인지 확인", ("raw_sections.news", "raw_sections.disclosure_context")),
            ChecklistItem("flow", "분할 진입 구간과 반등 거래대금이 있는지 확인", ("market.trading_value", "raw_sections.symbol_flow")),
            ChecklistItem("chart", "지지선, 낙폭, 저점 갱신 여부와 -3% 손절 기준을 확인", ("raw_sections.technical",)),
            ChecklistItem("execution", "2차/3차 투매와 손절 없는 물타기를 차단", ("raw_sections.technical",)),
        ),
        hard_blockers=(
            "악재 진행 중",
            "악재 확인 없이 투매만 보고 진입",
            "손절 기준 없음",
            "2차/3차 투매",
        ),
        source_doc="docs/투매_잡기_해지_테마_매매.md",
    ),
)
