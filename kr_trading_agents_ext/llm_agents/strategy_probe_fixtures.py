from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final


@dataclass(frozen=True, slots=True)
class ProbeCase:
    case_id: str
    normalized: dict[str, Any]
    feature_hints: dict[str, Any]


@dataclass(frozen=True, slots=True)
class OutputProfile:
    strategy_name: str
    summary: str
    good: str
    bad: str
    entry: str
    stop: str
    checks: tuple[str, str, str]
    refs: tuple[str, str]


AGENT_STRATEGY_NAMES: Final = {
    "strategy_closing_bet_analyst": "종가베팅 매매",
    "strategy_early_theme_analyst": "시세 초입 매매",
    "strategy_flow_analyst": "수급 매매",
    "strategy_breakout_analyst": "돌파 매매",
    "strategy_pair_trade_analyst": "짝꿍 매매",
    "strategy_closing_auction_analyst": "동시호가 매매",
    "strategy_event_timing_analyst": "특수 이벤트 및 상황별 매매",
    "strategy_opening_bet_analyst": "시가 베팅 및 오전장 매매",
    "strategy_rebound_hedge_analyst": "투매 잡기 및 해지 테마 매매",
}

OUTPUT_PROFILES: Final = {
    "strategy_closing_bet_analyst": OutputProfile(
        "종가베팅 매매",
        "장 막판 수급과 고가권 종가 유지 여부를 중심으로 종가베팅 적합성을 점검했습니다.",
        "15시 이후 거래대금과 외국인/기관 순매수가 유지되어 다음 날 장초반 연속성 관찰 가치가 있습니다.",
        "시간외 반응과 다음 날 갭 실패가 확인되지 않아 추격 매수보다 장초반 확인이 필요합니다.",
        "14:50 이후 고가권 종가 유지와 시간외 강보합, 거래대금 재유입이 동시에 확인될 때만 관찰",
        "다음 날 시초가 갭 상승 후 1차 슈팅 실패 또는 장 막판 수급 이탈",
        ("15시 이후 수급 유지", "시간외 단일가 반응", "다음 날 갭 후 거래대금"),
        ("raw_sections.technical", "raw_sections.after_hours_context"),
    ),
    "strategy_early_theme_analyst": OutputProfile(
        "시세 초입 매매",
        "새 재료와 거래대금 확산, 대장주/후속주 구분을 중심으로 시세 초입 여부를 봤습니다.",
        "신규 재료가 테마 대장주와 후속주 거래대금으로 동시에 번져 초입 관찰 근거가 있습니다.",
        "이미 상단 추격 구간이면 후속주 회전만 남을 수 있어 대장주 유지 확인이 필요합니다.",
        "대장주 거래대금 1위권 유지와 후속주 첫 거래대금 확산이 같이 나올 때만 관찰",
        "대장주 전고점 이탈, 후속주 거래대금 급감, 재료 반복 노출",
        ("대장주 강도", "후속주 거래대금 확산", "신규 재료 반복 여부"),
        ("raw_sections.theme_context", "raw_sections.news"),
    ),
    "strategy_flow_analyst": OutputProfile(
        "수급 매매",
        "외국인, 기관, 프로그램 수급과 ETF/ETN 상품성 수급 왜곡 여부를 함께 점검했습니다.",
        "외국인/기관/프로그램 매수가 가격 상승 구간에서 같이 붙고 ETF/ETN이면 LP/NAV 괴리도 안정적이라 수급 추종 관찰 근거가 있습니다.",
        "개인 추격이 커지거나 프로그램 매수가 꺾이고 ETF/ETN의 NAV/IOPV 괴리나 LP 호가 공백이 커지면 수급 매매 근거가 약해집니다.",
        "외국인과 기관 순매수 유지, 프로그램 매수 전환, 거래대금 증가와 ETF/ETN NAV 괴리 안정이 같이 확인될 때 관찰",
        "핵심 주체 순매도 전환, 가격 상승 대비 거래대금 둔화, ETF/ETN LP 호가 공백 또는 NAV/IOPV 괴리 확대",
        ("외국인 순매수", "기관 순매수", "ETF/ETN NAV 괴리"),
        ("raw_sections.symbol_flow", "raw_sections.flow_inputs"),
    ),
    "strategy_breakout_analyst": OutputProfile(
        "돌파 매매",
        "전고점 돌파, 거래대금 동반, 돌파 가격 유지 여부를 중심으로 봤습니다.",
        "전고점 위에서 거래대금이 붙고 돌파 가격을 다시 지지해 돌파 매매 관찰 근거가 있습니다.",
        "거래대금 없는 라운드피겨 돌파나 돌파 가격 재이탈은 휩소 가능성이 큽니다.",
        "전고점 위 안착, 돌파봉 거래대금 증가, 눌림 후 재돌파가 확인될 때만 관찰",
        "돌파 가격 재이탈, 거래대금 급감, 재료 훼손",
        ("전고점 유지", "돌파봉 거래대금", "눌림 후 재돌파"),
        ("raw_sections.technical", "market.trading_value"),
    ),
    "strategy_pair_trade_analyst": OutputProfile(
        "짝꿍 매매",
        "대장주 강도와 후속주 상대 저평가, 테마 내 순환 속도를 함께 봤습니다.",
        "대장주가 VI/상한가권 강도를 유지하고 후속주 거래대금이 첫 확산돼 짝꿍 매매 근거가 있습니다.",
        "대장주가 풀리거나 후속주 호가가 얇으면 짝꿍 매매는 바로 실패할 수 있습니다.",
        "대장주 상한가권 유지와 후속주 첫 거래대금 증가가 동시에 확인될 때만 관찰",
        "대장주 이탈, 상한가 풀림, 후속주 반응 실패",
        ("대장주 가격 유지", "후속주 상대 할인", "테마 내 거래대금 순위"),
        ("raw_sections.theme_context", "raw_sections.rankings"),
    ),
    "strategy_closing_auction_analyst": OutputProfile(
        "동시호가 매매",
        "15:20~15:30 가격 왜곡과 악재 부재, 다음 날 정상화 가능성을 점검했습니다.",
        "동시호가 구간의 비정상 하락이 공시 악재보다 수급 왜곡에 가까워 단기 정상화 관찰 근거가 있습니다.",
        "왜곡 원인이 악재로 확인되거나 유동성이 얇으면 동시호가 매매 근거가 사라집니다.",
        "15:20 이후 과도한 가격 왜곡과 공시 악재 부재, 다음 날 장초반 호가 회복이 확인될 때 관찰",
        "다음 날 장초반 정상화 실패 또는 왜곡 원인의 악재 확인",
        ("15:20 가격 왜곡", "공시 악재 부재", "장초반 정상화"),
        ("raw_sections.after_hours_context", "raw_sections.disclosure_context"),
    ),
    "strategy_event_timing_analyst": OutputProfile(
        "특수 이벤트 및 상황별 매매",
        "일정성 이벤트의 원인, 종료 시점, 기대감 소진 위험을 중심으로 봤습니다.",
        "리밸런싱/일정성 이벤트가 명확하고 거래대금이 이벤트 구간에 집중돼 이벤트 매매 관찰 근거가 있습니다.",
        "재료가 이미 노출됐거나 종료 시점이 가까우면 기대감 소진 리스크가 큽니다.",
        "이벤트 원인과 일정, 수급 왜곡 지속, 종료 전 거래대금 유지가 확인될 때만 관찰",
        "이벤트 노출 완료, 일정 실패, 수급 왜곡 해소",
        ("이벤트 일정", "수급 왜곡", "재료 노출 여부"),
        ("raw_sections.news", "raw_sections.disclosure_context"),
    ),
    "strategy_opening_bet_analyst": OutputProfile(
        "시가 베팅 및 오전장 매매",
        "장전 이슈, 예상체결, 갭 과열 여부와 오전장 거래대금을 같이 봤습니다.",
        "장전 재료와 예상체결 강도가 있고 갭이 과열되지 않아 오전장 관찰 근거가 있습니다.",
        "시초가 직후 밀림이나 거래대금 부재가 나오면 시가 베팅 근거는 빠르게 약해집니다.",
        "장전 재료 확인, 예상체결 강도, 시초가 후 10분 거래대금 유지가 동시에 나올 때 관찰",
        "시초가 직후 음봉 전환, 갭 과열, 오전장 거래대금 부재",
        ("예상체결 강도", "장전 재료", "오전장 거래대금"),
        ("raw_sections.news", "raw_sections.technical"),
    ),
    "strategy_rebound_hedge_analyst": OutputProfile(
        "투매 잡기 및 해지 테마 매매",
        "과도한 투매, 악재 부재, 반등 거래대금과 하락장 해지 테마 집중을 봤습니다.",
        "첫 투매 이후 악재가 확인되지 않고 저점 부근 거래대금이 늘어 반등 관찰 근거가 있습니다.",
        "악재성 하락이거나 2차 투매가 이어지면 투매 잡기 근거는 약합니다.",
        "첫 투매 후 악재 부재, 지지선 회복, 반등 거래대금 유입이 동시에 확인될 때 관찰",
        "저점 재이탈, 악재성 뉴스 확인, 반등 거래대금 실패",
        ("첫 투매 여부", "악재 부재", "반등 거래대금"),
        ("raw_sections.technical", "raw_sections.market_context"),
    ),
}


def probe_cases(scenario: str) -> list[ProbeCase]:
    return [
        ProbeCase("breakout_flow_pair", _normalized_for(scenario, "breakout_flow_pair"), _feature_hints_for(scenario, "돌파 매매")),
        ProbeCase("auction_open_close", _normalized_for(scenario, "auction_open_close"), _feature_hints_for(scenario, "종가베팅 매매")),
        ProbeCase("event_rebound_theme", _normalized_for(scenario, "event_rebound_theme"), _feature_hints_for(scenario, "특수 이벤트 및 상황별 매매")),
    ]


def output_for_agent(agent: str, scenario: str) -> dict[str, Any]:
    profile = OUTPUT_PROFILES[agent]
    verdict = "not_enough_data" if scenario == "edge" else "watch"
    confidence = 0.22 if verdict == "not_enough_data" else 0.66
    good = _edge_good(profile) if verdict == "not_enough_data" else profile.good
    bad = _edge_bad(profile) if verdict == "not_enough_data" else profile.bad
    return {
        "report": {
            "agent": agent,
            "stance": "unknown" if verdict == "not_enough_data" else "neutral",
            "confidence": confidence,
            "summary": profile.summary,
            "key_evidence": [_claim(good, profile.refs[0])],
            "risks": [_risk(bad, profile.refs[1])],
            "unknowns": [f"{profile.strategy_name} 필수 원자료 확인"] if verdict == "not_enough_data" else [],
        },
        "strategy_assessments": [
            {
                "strategy_name": profile.strategy_name,
                "verdict": verdict,
                "confidence": confidence,
                "why_good": [_claim(good, profile.refs[0])],
                "why_bad_or_missing": [_risk(bad, profile.refs[1])],
                "entry_condition": _edge_entry(profile) if verdict == "not_enough_data" else profile.entry,
                "stop_condition": _edge_stop(profile) if verdict == "not_enough_data" else profile.stop,
                "must_check_next": list(profile.checks),
            }
        ],
    }


def _normalized_for(scenario: str, case_id: str) -> dict[str, Any]:
    if scenario == "edge":
        return {"facts": [], "raw_sections": {"probe_case": {"case_id": case_id}}}
    return {
        "facts": [],
        "raw_sections": {
            "probe_case": {"case_id": case_id},
            "technical": {"current_price": 1000, "prior_high": 980, "trading_value": 50_000_000_000},
            "symbol_flow": {"foreign": "buy", "institution": "buy", "program": "buy"},
            "flow_inputs": {"foreign_amount": 1_200_000_000, "institution_amount": 900_000_000},
            "theme_context": {"leader": "대장주", "leader_state": "upper_limit_area"},
            "rankings": {"trading_value_rank": 3, "theme_rank": 1},
            "after_hours_context": {"status": "collected", "closing_auction_move": "distorted"},
            "disclosure_context": {"material_bad_news": False},
            "market_context": {"index_state": "weak", "hedge_theme_flow": "concentrated"},
            "news": {"titles": ["신규 재료", "이벤트 일정 확인"]},
        },
    }


def _feature_hints_for(scenario: str, name: str) -> dict[str, Any]:
    item = {"name": name, "category": "probe", "entry_template": "원자료 확인", "exit_template": "조건 훼손", "data_refs": ["raw_sections"]}
    if scenario != "mixed":
        return {"strategy_checklists": [item], "short_term_checklists": []}
    poisoned = {**item, "legacy_check_score": 100, "observed_good": ["복합 세팅"], "observed_bad_or_missing": ["조합 렌즈"]}
    return {
        "strategy_checklists": [poisoned, {"name": "포지션 관리 및 금지 매매", "category": "risk_guard"}],
        "short_term_checklists": [{"name": "strategy_risk_guard_analyst", "category": "risk_guard"}],
        "rule_reports": [{"summary": "legacy conclusion"}],
    }


def _edge_good(profile: OutputProfile) -> str:
    return f"{profile.strategy_name} 판단에 필요한 {profile.refs[0]} 원자료가 없어 장점 판정을 보류합니다."


def _edge_bad(profile: OutputProfile) -> str:
    return f"{profile.strategy_name} 판단용 {profile.refs[1]} 원자료가 비어 있어 관망이 우선입니다."


def _edge_entry(profile: OutputProfile) -> str:
    return f"{profile.strategy_name} 필수 원자료와 {profile.checks[0]} 확인 전에는 신규 관찰 보류"


def _edge_stop(profile: OutputProfile) -> str:
    return f"{profile.strategy_name} 근거 원자료가 확보되지 않으면 판단하지 않음"


def _claim(text: str, ref: str) -> dict[str, Any]:
    return {"claim": text, "source_refs": [ref], "strength": "medium"}


def _risk(text: str, ref: str) -> dict[str, Any]:
    return {"claim": text, "source_refs": [ref], "severity": "medium", "unknown": False}
