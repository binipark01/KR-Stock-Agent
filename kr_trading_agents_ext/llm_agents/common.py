from __future__ import annotations

import json
from typing import Any

from ..llm_client import LLMClient
from .prompt_registry import AGENT_SYSTEM_PROMPTS, COMMON_SYSTEM_RULES, SYSTEM_RULES
from .redaction import has_sensitive_text, sanitize_prompt_payload, sanitize_public_text


def build_prompt(*, agent: str, task: str, payload: dict[str, Any], role_prompt: list[str] | str | None = None) -> str:
    prompt_rules = role_prompt if role_prompt is not None else AGENT_SYSTEM_PROMPTS.get(agent, [])
    if isinstance(prompt_rules, str):
        prompt_rules = [prompt_rules]
    return json.dumps(
        {
            "system_rules": COMMON_SYSTEM_RULES,
            "role_prompt": prompt_rules,
            "agent": agent,
            "task": task,
            "output": "Return only a JSON object that matches the schema. All user-facing string values inside the JSON must be written in Korean.",
            "payload": sanitize_prompt_payload(payload),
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
    role_prompt: list[str] | str | None = None,
    timeout: int | None = None,
) -> dict[str, Any]:
    prompt = build_prompt(agent=agent, task=task, payload=payload, role_prompt=role_prompt)
    return client.invoke_json(agent=agent, prompt=prompt, schema=schema, timeout=timeout)
