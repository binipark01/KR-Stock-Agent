from __future__ import annotations

from ..schemas import AnalystReport, EvidenceBundle
from ..utils import confidence_from_counts, push_limited, stance_from_score


POSITIVE_KEYWORDS = ["수주", "공급", "계약", "흑자", "실적", "영업이익", "매출", "증설", "승인", "자사주", "배당", "기술이전"]
NEGATIVE_KEYWORDS = ["유증", "전환사채", "CB", "BW", "감자", "적자", "소송", "조사", "횡령", "거래정지", "관리종목", "하한가", "리콜"]
VOLATILITY_KEYWORDS = ["급등", "상한가", "특징주", "테마", "루머", "소문", "VI"]


def _title(item: dict) -> str:
    return str(item.get("title") or item.get("headline") or item.get("name") or "").strip()


def analyze_news(evidence: EvidenceBundle) -> AnalystReport:
    score = 0
    facts: list[str] = []
    risks: list[str] = []
    refs: list[str] = []

    for idx, item in enumerate(evidence.news[:8], start=1):
        title = _title(item)
        if not title:
            continue
        refs.append(f"news:{idx}")
        pos_hits = [word for word in POSITIVE_KEYWORDS if word.lower() in title.lower()]
        neg_hits = [word for word in NEGATIVE_KEYWORDS if word.lower() in title.lower()]
        vol_hits = [word for word in VOLATILITY_KEYWORDS if word.lower() in title.lower()]
        if pos_hits:
            score += 8 + min(len(pos_hits), 2) * 2
            push_limited(facts, f"긍정 뉴스 키워드({', '.join(pos_hits)}): {title}", limit=6)
        if neg_hits:
            score -= 14 + min(len(neg_hits), 2) * 3
            push_limited(risks, f"부정 뉴스 키워드({', '.join(neg_hits)}): {title}", limit=6)
        if vol_hits:
            score -= 3
            push_limited(risks, f"단기 변동성 키워드({', '.join(vol_hits)}): {title}", limit=6)

    if not evidence.news:
        risks.append("최근 뉴스 원자료가 없어 재료 지속성을 확인하지 못함")
    elif not facts and not risks:
        facts.append("최근 뉴스에는 강한 호재/악재 키워드가 뚜렷하지 않음")

    score = int(max(-100, min(100, score)))
    summary = "뉴스 모멘텀은 우호적" if score > 10 else "뉴스 리스크 확인 필요" if score < -10 else "뉴스 영향은 중립"
    return AnalystReport(
        agent="news_analyst",
        stance=stance_from_score(score),
        score=score,
        confidence=confidence_from_counts(len(facts), len(risks), base=0.30),
        summary=summary,
        evidence=facts,
        risks=risks,
        data_refs=refs or ["naver_news"],
    )
