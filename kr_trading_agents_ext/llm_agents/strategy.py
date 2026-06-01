from __future__ import annotations
from typing import Any
from ..llm_client import LLMClient
from ..llm_schemas import STRATEGY_ANALYST_SCHEMA
from .common import invoke_agent


def _strategy_library(feature_hints: dict[str, Any]) -> list[dict[str, Any]]:
    """룰 판단값이 아니라 LLM이 참고할 매매기법 이름/필요 원자료 맵만 남긴다."""

    raw_candidates: list[Any] = []
    if isinstance(feature_hints, dict):
        raw_candidates.extend(feature_hints.get("strategy_checklists") or [])
        raw_candidates.extend(feature_hints.get("short_term_checklists") or [])

    library: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_candidates:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        library.append(
            {
                "name": name,
                "category": item.get("category"),
                "entry_template": item.get("entry_template"),
                "exit_template": item.get("exit_template"),
                "data_refs": list(item.get("data_refs") or []),
            }
        )
    return library[:20]


def run_strategy_analyst(client: LLMClient, normalized: dict[str, Any], feature_hints: dict[str, Any]) -> dict[str, Any]:
    return invoke_agent(
        client,
        agent="strategy_analyst",
        task=(
            "매매 기법별로 이 종목이 좋은지/관망인지/나쁜지 판단한다. "
            "strategy_library는 사용할 수 있는 기법명과 확인할 원자료 경로를 정리한 목록일 뿐이며, "
            "점수/트리거/룰 결론 없이 LLM이 원자료와 source_refs로 직접 판정한다. "
            "strategy_name에는 기법명만 쓰고 근거·조건 문장을 섞지 않는다. "
            "전고점 돌파, 신고가/라운드피겨, 수급추종, 테마주도, 눌림목, 종가베팅, VI/상따, 낙폭과대 등을 source_refs 기반으로 평가한다."
        ),
        payload={"evidence": normalized, "feature_hints": {"strategy_library": _strategy_library(feature_hints)}},
        schema=STRATEGY_ANALYST_SCHEMA,
        timeout=240,
    )
