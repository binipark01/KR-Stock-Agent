from __future__ import annotations

import json
from typing import Any

from ..llm_client import LLMClient

SYSTEM_RULES = [
    "너는 한국장(KRX) 전용 TradingAgents LLM agent다.",
    "원자료에 없는 사실을 만들지 않는다.",
    "핵심 근거와 리스크는 반드시 source_refs를 붙인다.",
    "데이터가 부족하면 not_enough_data 또는 watch를 우선한다.",
    "주문 실행 지시를 하지 않는다. 조건부 관찰/접근 가능성만 말한다.",
    "가격 판단은 Kiwoom SOR 시세를 단일 기준으로 우선 사용한다.",
    "한국어로 짧고 구체적으로 작성한다.",
]


def build_prompt(*, agent: str, task: str, payload: dict[str, Any]) -> str:
    return json.dumps(
        {
            "system_rules": SYSTEM_RULES,
            "agent": agent,
            "task": task,
            "output": "JSON schema에 맞는 JSON object만 출력",
            "payload": payload,
        },
        ensure_ascii=False,
        indent=2,
    )


def invoke_agent(
    client: LLMClient,
    *,
    agent: str,
    task: str,
    payload: dict[str, Any],
    schema: dict[str, Any],
    timeout: int | None = None,
) -> dict[str, Any]:
    prompt = build_prompt(agent=agent, task=task, payload=payload)
    return client.invoke_json(agent=agent, prompt=prompt, schema=schema, timeout=timeout)
