from __future__ import annotations

from .formatters import result_to_markdown
from .schemas import AnalysisResult


SYSTEM_PROMPT = """너는 한국장(KRX) 전용 리서치 에이전트다.
주문 실행을 지시하지 말고, 원자료에 없는 사실을 만들지 말고, 수급/뉴스/테마/조건/리스크를 분리해서 판단한다.
최종 답변은 한국어로 작성한다.
"""


def build_llm_prompt(result: AnalysisResult) -> str:
    """규칙 기반 결과를 LLM이 재검토할 때 쓰는 압축 프롬프트."""

    return f"""{SYSTEM_PROMPT}

아래는 규칙 기반 KR TradingAgents 파이프라인 결과다.
이 결과를 검토해서 1) 최종 판단 유지/하향/상향 여부, 2) 우세한 매매기법 3개, 3) 출처 기반 단기매매 기준으로 맞는/부족한 조건, 4) 핵심 근거 3개, 5) 가장 중요한 리스크 3개, 6) 장중 확인 조건을 짧게 작성해라.
근거가 부족하면 관망을 우선한다.

--- 규칙 기반 리포트 ---
{result_to_markdown(result)}
"""
