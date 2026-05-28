from __future__ import annotations

from .schemas import AnalysisResult, StrategySignal, to_plain


def _bullets(items: list[str], empty: str = "없음") -> str:
    if not items:
        return f"- {empty}"
    return "\n".join(f"- {item}" for item in items)


def _cell(value: str) -> str:
    return value.replace("|", "/").replace("\n", " ").strip()


def signal_verdict(signal: StrategySignal) -> str:
    if signal.score >= 35:
        return "좋음"
    if signal.score >= 12:
        return "일부 좋음"
    if signal.score <= -35:
        return "나쁨"
    if signal.score <= -12:
        return "주의"
    if signal.triggers:
        return "중립"
    return "자료부족"


def signal_reason_text(items: list[str], *, empty: str) -> str:
    return _cell(", ".join(items[:4]) if items else empty)


def _strategy_group_label(name: str) -> str:
    text = str(name or "")
    if any(keyword in text for keyword in ["전고점", "신고가", "라운드", "돌파"]):
        return "가격 돌파"
    if "종목선정" in text or "필터" in text:
        return "기본 필터"
    if "시장상태" in text or "비중" in text:
        return "시장 환경"
    if "장전" in text or "뉴스" in text or "관심종목" in text:
        return "뉴스"
    if "수급" in text:
        return "수급"
    if "테마" in text or "주도" in text or "짝꿍" in text:
        return "테마"
    if "눌림" in text:
        return "눌림"
    if "종가" in text or "시간외" in text:
        return "종가/시간외"
    if "VI" in text or "상따" in text or "상한가" in text or "광기" in text:
        return "급등/VI"
    if "호가" in text or "체결" in text:
        return "호가/체결"
    if "낙폭" in text or "낙주" in text or "반등" in text:
        return "반등"
    if "신규상장" in text or "공모주" in text:
        return "신규상장"
    return "기타"


def result_to_markdown(result: AnalysisResult) -> str:
    evidence = result.evidence
    title_name = f" {evidence.name}" if evidence.name else ""
    lines: list[str] = []
    lines.append(f"# KR TradingAgents 분석 리포트: {evidence.symbol}{title_name}")
    if evidence.as_of_date or evidence.collected_at:
        lines.append("")
        lines.append(f"- 기준일: {evidence.as_of_date or '확인불가'}")
        lines.append(f"- 수집시각: {evidence.collected_at or '확인불가'}")
    if evidence.source_trace:
        lines.append(f"- 출처: {', '.join(evidence.source_trace)}")
    if evidence.warnings:
        lines.append("")
        lines.append("## 수집 경고")
        lines.append(_bullets(evidence.warnings))

    decision = result.portfolio_decision
    lines.append("")
    lines.append("## 최종 판단")
    lines.append(f"- 최종 등급: **{decision.final_rating}**")
    lines.append(f"- 실행 상태: **{decision.final_action}**")
    lines.append(f"- 요약: {decision.summary}")

    lines.append("")
    lines.append("## 에이전트별 판단")
    lines.append("| Agent | Stance | Score | Confidence | Summary |")
    lines.append("| --- | --- | ---: | ---: | --- |")
    for report in result.analyst_reports:
        lines.append(f"| {report.agent} | {report.stance} | {report.score} | {report.confidence:.2f} | {report.summary} |")

    lines.append("")
    lines.append("## 핵심 근거")
    lines.append(_bullets(decision.evidence))
    lines.append("")
    lines.append("## 핵심 리스크")
    lines.append(_bullets(decision.risks))

    if result.strategy_signals:
        lines.append("")
        lines.append("## 매매기법 매칭")
        lines.append("| 기법 | 구분 | 점수 | 신뢰도 | 진입 기준 | 무효/청산 |")
        lines.append("| --- | --- | ---: | ---: | --- | --- |")
        for signal in result.strategy_signals[:8]:
            lines.append(
                f"| {signal.name} | {signal.category} | {signal.score} | {signal.confidence:.2f} | {signal.entry} | {signal.exit} |"
            )

    if result.manjoo_strategy_signals:
        lines.append("")
        lines.append("## 매매 기법")
        lines.append("- 공개 자료로 확인된 단기 트레이딩 원칙을 규칙화한 참고 신호이며, 주문 실행 신호가 아니다.")
        lines.append("| 유형 | 기법 | 판정 | 점수 | 현재 맞는 근거 | 부족/리스크 | 확인할 진입 기준 | 무효/청산 기준 |")
        lines.append("| --- | --- | --- | ---: | --- | --- | --- | --- |")
        for signal in result.manjoo_strategy_signals:
            lines.append(
                f"| {_strategy_group_label(signal.name)} | {_cell(signal.name)} | {signal_verdict(signal)} | {signal.score} | "
                f"{signal_reason_text(signal.triggers, empty='확인 부족')} | "
                f"{signal_reason_text(signal.risks, empty='없음')} | "
                f"{_cell(signal.entry)} | {_cell(signal.exit)} |"
            )

    lines.append("")
    lines.append("## Bull / Bear 토론 요약")
    lines.append(f"- Bull: {result.bull_case.thesis}")
    lines.append(f"- Bear: {result.bear_case.thesis}")

    trade = result.trade_plan
    lines.append("")
    lines.append("## 매매 시나리오")
    lines.append(f"- Action: {trade.action}")
    lines.append(f"- Entry: {trade.entry_zone}")
    lines.append(f"- Stop: {trade.stop_loss}")
    lines.append(f"- Target: {trade.target}")
    lines.append(f"- Position: {trade.position_size}")
    lines.append(f"- Invalidation: {trade.invalidation}")

    risk = result.risk_review
    lines.append("")
    lines.append("## 리스크 점검")
    lines.append(f"- Risk level: {risk.risk_level}")
    lines.append(f"- Score adjustment: {risk.score_adjustment}")
    lines.append("- Required checks:")
    lines.append(_bullets(risk.required_checks))

    lines.append("")
    if result.llm_commentary:
        lines.append("## LLM 재검토")
        lines.append(result.llm_commentary.strip())
        lines.append("")

    lines.append("## 주의")
    lines.append("이 모듈은 리포트 생성 전용이며 주문 실행 기능을 포함하지 않는다.")
    return "\n".join(lines).strip() + "\n"


def result_to_dict(result: AnalysisResult) -> dict:
    return to_plain(result)
