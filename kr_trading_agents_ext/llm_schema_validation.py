from __future__ import annotations

import json
import re
from typing import Any, Mapping

from .llm_schema_defs import (
    ANALYST_SCHEMA,
    DEBATE_SCHEMA,
    MARKET_ANALYST_SCHEMA,
    PORTFOLIO_SCHEMA,
    RELATED_STOCK_SCHEMA,
    RESEARCH_SCHEMA,
    RISK_REVIEW_SCHEMA,
    SCAN_SCHEMA,
    STRATEGY_ANALYST_SCHEMA,
    STRATEGY_SPECIALIST_SCHEMA,
    TRADER_SCHEMA,
)


class LLMOutputError(ValueError):
    """LLM 구조화 응답이 계약을 만족하지 않을 때 발생한다."""


def extract_json_object(text: str) -> dict[str, Any] | None:
    """stdout 안에서 첫 JSON object를 찾아 반환한다."""

    text = (text or "").strip()
    if not text:
        return None
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        pass
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    return value
            except json.JSONDecodeError:
                continue
    match = re.search(r"\{.*\}", text, flags=re.S)
    if match:
        try:
            value = json.loads(match.group(0))
            return value if isinstance(value, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def schema_for_agent(kind: str) -> dict[str, Any]:
    return {
        "analyst": ANALYST_SCHEMA,
        "market_analyst": MARKET_ANALYST_SCHEMA,
        "news_sentiment_analyst": ANALYST_SCHEMA,
        "theme_peer_analyst": RELATED_STOCK_SCHEMA,
        "strategy_analyst": STRATEGY_ANALYST_SCHEMA,
        "strategy_closing_bet_analyst": STRATEGY_SPECIALIST_SCHEMA,
        "strategy_early_theme_analyst": STRATEGY_SPECIALIST_SCHEMA,
        "strategy_breakout_analyst": STRATEGY_SPECIALIST_SCHEMA,
        "strategy_flow_analyst": STRATEGY_SPECIALIST_SCHEMA,
        "strategy_pair_trade_analyst": STRATEGY_SPECIALIST_SCHEMA,
        "strategy_closing_auction_analyst": STRATEGY_SPECIALIST_SCHEMA,
        "strategy_opening_bet_analyst": STRATEGY_SPECIALIST_SCHEMA,
        "strategy_rebound_hedge_analyst": STRATEGY_SPECIALIST_SCHEMA,
        "strategy_event_timing_analyst": STRATEGY_SPECIALIST_SCHEMA,
        "related_stock_analyst": RELATED_STOCK_SCHEMA,
        "debate": DEBATE_SCHEMA,
        "research": RESEARCH_SCHEMA,
        "trader": TRADER_SCHEMA,
        "risk": RISK_REVIEW_SCHEMA,
        "portfolio": PORTFOLIO_SCHEMA,
        "scan": SCAN_SCHEMA,
    }[kind]


def _get_type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def validate_basic_schema(value: Any, schema: Mapping[str, Any], *, path: str = "$", require_refs: bool = True) -> None:
    """외부 의존 없이 필요한 JSON schema 부분만 검증한다."""

    expected = schema.get("type")
    if expected == "object":
        if not isinstance(value, dict):
            raise LLMOutputError(f"{path}: object expected, got {_get_type_name(value)}")
        for key in schema.get("required") or []:
            if key not in value:
                raise LLMOutputError(f"{path}.{key}: required field missing")
        if schema.get("additionalProperties") is False:
            allowed = set((schema.get("properties") or {}).keys())
            extra = set(value.keys()) - allowed
            if extra:
                raise LLMOutputError(f"{path}: unknown fields {sorted(extra)}")
        for key, child_schema in (schema.get("properties") or {}).items():
            if key in value:
                validate_basic_schema(value[key], child_schema, path=f"{path}.{key}", require_refs=require_refs)
    elif expected == "array":
        if not isinstance(value, list):
            raise LLMOutputError(f"{path}: array expected, got {_get_type_name(value)}")
        min_items = schema.get("minItems")
        if min_items is not None and len(value) < int(min_items):
            raise LLMOutputError(f"{path}: expected at least {min_items} items")
        max_items = schema.get("maxItems")
        if max_items is not None and len(value) > int(max_items):
            raise LLMOutputError(f"{path}: expected at most {max_items} items")
        item_schema = schema.get("items")
        if item_schema:
            for idx, item in enumerate(value):
                validate_basic_schema(item, item_schema, path=f"{path}[{idx}]", require_refs=require_refs)
    elif expected == "string":
        if not isinstance(value, str):
            raise LLMOutputError(f"{path}: string expected, got {_get_type_name(value)}")
        enum = schema.get("enum")
        if enum and value not in enum:
            raise LLMOutputError(f"{path}: invalid enum {value!r}")
    elif expected == "number":
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise LLMOutputError(f"{path}: number expected, got {_get_type_name(value)}")
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        if minimum is not None and value < minimum:
            raise LLMOutputError(f"{path}: below minimum {minimum}")
        if maximum is not None and value > maximum:
            raise LLMOutputError(f"{path}: above maximum {maximum}")
    elif expected == "boolean":
        if not isinstance(value, bool):
            raise LLMOutputError(f"{path}: boolean expected, got {_get_type_name(value)}")

    if require_refs and isinstance(value, dict) and "claim" in value:
        refs = value.get("source_refs") or []
        unknown = bool(value.get("unknown"))
        if not refs and not unknown:
            raise LLMOutputError(f"{path}.source_refs: claim requires source_refs or unknown=true")


def validate_llm_payload(value: dict[str, Any], schema: Mapping[str, Any], *, label: str) -> dict[str, Any]:
    validate_basic_schema(value, schema, path=label)
    return value


def claim_text(item: Any) -> str:
    if isinstance(item, dict):
        claim = str(item.get("claim") or "").strip()
        refs = [str(ref) for ref in item.get("source_refs") or [] if str(ref).strip()]
        if refs:
            return f"{claim} [{', '.join(refs[:3])}]"
        return claim
    return str(item)


def verdict_to_korean(value: str | None) -> str:
    return {
        "good": "좋음",
        "watch": "관망",
        "bad": "나쁨",
        "not_enough_data": "자료부족",
    }.get(str(value or ""), "자료부족")
