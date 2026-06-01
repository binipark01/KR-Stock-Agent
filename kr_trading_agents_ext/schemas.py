from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class AnalysisConfig:
    """한국장 전용 판단 옵션. 기본값은 보수적인 리포트 생성용이다."""

    horizon: str = "swing"
    risk_profile: str = "normal"
    max_news: int = 8
    min_confidence_for_buy: float = 0.55
    allow_order_actions: bool = False


@dataclass
class EvidenceBundle:
    """LLM/에이전트가 해석할 원자료 묶음.

    기존 코드와의 결합도를 낮추기 위해 모든 원자료는 dict/list 형태로 보관한다.
    """

    symbol: str
    name: str | None = None
    as_of_date: str | None = None
    collected_at: str | None = None
    flow_snapshot: dict[str, Any] = field(default_factory=dict)
    symbol_flow: dict[str, Any] = field(default_factory=dict)
    rankings: dict[str, Any] = field(default_factory=dict)
    market_context: dict[str, Any] = field(default_factory=dict)
    global_macro_context: dict[str, Any] = field(default_factory=dict)
    disclosure_context: dict[str, Any] = field(default_factory=dict)
    liquidity_context: dict[str, Any] = field(default_factory=dict)
    catalyst_context: dict[str, Any] = field(default_factory=dict)
    fundamental_context: dict[str, Any] = field(default_factory=dict)
    overhang_context: dict[str, Any] = field(default_factory=dict)
    relative_strength_context: dict[str, Any] = field(default_factory=dict)
    after_hours_context: dict[str, Any] = field(default_factory=dict)
    memory_context: dict[str, Any] = field(default_factory=dict)
    related_stock_context: dict[str, Any] = field(default_factory=dict)
    news: list[dict[str, Any]] = field(default_factory=list)
    integration: dict[str, Any] = field(default_factory=dict)
    kiwoom_quote: dict[str, Any] = field(default_factory=dict)
    quote: dict[str, Any] = field(default_factory=dict)
    theme_context: dict[str, Any] = field(default_factory=dict)
    condition_result: dict[str, Any] = field(default_factory=dict)
    technical: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    source_trace: list[str] = field(default_factory=list)

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> "EvidenceBundle":
        symbol = str(payload.get("symbol") or payload.get("code") or "").strip()
        if not symbol:
            raise ValueError("EvidenceBundle requires symbol/code")

        news_value = payload.get("news") or []
        if isinstance(news_value, Mapping):
            items = news_value.get("items") or news_value.get("news_items") or []
            news_items = [dict(item) for item in items if isinstance(item, Mapping)]
        else:
            news_items = [dict(item) for item in news_value if isinstance(item, Mapping)]

        return cls(
            symbol=symbol,
            name=payload.get("name"),
            as_of_date=payload.get("as_of_date") or payload.get("date"),
            collected_at=payload.get("collected_at"),
            flow_snapshot=dict(payload.get("flow_snapshot") or {}),
            symbol_flow=dict(payload.get("symbol_flow") or payload.get("flow") or {}),
            rankings=dict(payload.get("rankings") or {}),
            market_context=dict(payload.get("market_context") or payload.get("krx_market_context") or {}),
            global_macro_context=dict(
                payload.get("global_macro_context")
                or payload.get("macro_context")
                or payload.get("overseas_market_context")
                or payload.get("krx_global_macro_context")
                or {}
            ),
            disclosure_context=dict(payload.get("disclosure_context") or payload.get("dart_context") or payload.get("krx_disclosure_context") or {}),
            liquidity_context=dict(payload.get("liquidity_context") or payload.get("execution_liquidity_context") or {}),
            catalyst_context=dict(payload.get("catalyst_context") or payload.get("news_catalyst_context") or {}),
            fundamental_context=dict(payload.get("fundamental_context") or payload.get("financial_context") or payload.get("finance_context") or {}),
            overhang_context=dict(payload.get("overhang_context") or payload.get("supply_overhang_context") or {}),
            relative_strength_context=dict(payload.get("relative_strength_context") or payload.get("relative_context") or {}),
            after_hours_context=dict(payload.get("after_hours_context") or payload.get("session_after_hours_context") or {}),
            memory_context=dict(payload.get("memory_context") or payload.get("history_context") or {}),
            related_stock_context=dict(payload.get("related_stock_context") or payload.get("peer_context") or payload.get("related_stocks_context") or {}),
            news=news_items,
            integration=dict(payload.get("integration") or {}),
            kiwoom_quote=dict(payload.get("kiwoom_quote") or payload.get("kiwoom_venue_quote") or {}),
            quote={},
            theme_context=dict(payload.get("theme_context") or payload.get("theme") or {}),
            condition_result=dict(payload.get("condition_result") or payload.get("condition") or {}),
            technical=dict(payload.get("technical") or {}),
            warnings=list(payload.get("warnings") or []),
            source_trace=list(payload.get("source_trace") or []),
        )


@dataclass
class AnalystReport:
    agent: str
    stance: str
    score: int
    confidence: float
    summary: str
    evidence: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    data_refs: list[str] = field(default_factory=list)


@dataclass
class StrategySignal:
    name: str
    category: str
    stance: str
    score: int
    confidence: float
    triggers: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    entry: str = ""
    exit: str = ""
    best_for: str = ""
    data_refs: list[str] = field(default_factory=list)


@dataclass
class DebateReport:
    role: str
    thesis: str
    support: list[str] = field(default_factory=list)
    challenges: list[str] = field(default_factory=list)
    score_delta: int = 0


@dataclass
class ResearchDecision:
    rating: str
    score: int
    confidence: float
    thesis: str
    key_points: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)


@dataclass
class TradePlan:
    action: str
    entry_zone: str
    stop_loss: str
    target: str
    time_horizon: str
    position_size: str
    invalidation: str
    rationale: list[str] = field(default_factory=list)


@dataclass
class RiskReview:
    risk_level: str
    score_adjustment: int
    blockers: list[str] = field(default_factory=list)
    cautions: list[str] = field(default_factory=list)
    required_checks: list[str] = field(default_factory=list)


@dataclass
class PortfolioDecision:
    final_rating: str
    final_action: str
    summary: str
    evidence: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    next_steps: list[str] = field(default_factory=list)


@dataclass
class AnalysisResult:
    evidence: EvidenceBundle
    analyst_reports: list[AnalystReport]
    strategy_signals: list[StrategySignal]
    bull_case: DebateReport
    bear_case: DebateReport
    research_decision: ResearchDecision
    trade_plan: TradePlan
    risk_review: RiskReview
    portfolio_decision: PortfolioDecision
    llm_commentary: str | None = None
    manjoo_strategy_signals: list[StrategySignal] = field(default_factory=list)


def to_plain(value: Any) -> Any:
    """dataclass 결과를 JSON 직렬화 가능한 기본 타입으로 변환한다."""

    if is_dataclass(value):
        return {k: to_plain(v) for k, v in asdict(value).items()}
    if isinstance(value, dict):
        return {str(k): to_plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [to_plain(v) for v in value]
    if isinstance(value, tuple):
        return [to_plain(v) for v in value]
    return value
