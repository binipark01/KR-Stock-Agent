from __future__ import annotations

import json
import re
from typing import Any, Mapping


class LLMOutputError(ValueError):
    """LLM 구조화 응답이 계약을 만족하지 않을 때 발생한다."""


CLAIM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["claim", "source_refs", "strength"],
    "properties": {
        "claim": {"type": "string"},
        "source_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "strength": {"type": "string"},
    },
}


RISK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["claim", "source_refs", "severity", "unknown"],
    "properties": {
        "claim": {"type": "string"},
        "source_refs": {"type": "array", "items": {"type": "string"}},
        "severity": {"type": "string"},
        "unknown": {"type": "boolean"},
    },
}


ANALYST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["agent", "stance", "confidence", "summary", "key_evidence", "risks", "unknowns"],
    "properties": {
        "agent": {"type": "string"},
        "stance": {"type": "string", "enum": ["bullish", "neutral", "bearish", "unknown"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "summary": {"type": "string"},
        "key_evidence": {"type": "array", "items": CLAIM_SCHEMA},
        "risks": {"type": "array", "items": RISK_SCHEMA},
        "unknowns": {"type": "array", "items": {"type": "string"}},
    },
}

STRATEGY_ASSESSMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "strategy_name",
        "verdict",
        "confidence",
        "why_good",
        "why_bad_or_missing",
        "entry_condition",
        "stop_condition",
        "must_check_next",
    ],
    "properties": {
        "strategy_name": {"type": "string"},
        "verdict": {"type": "string", "enum": ["good", "watch", "bad", "not_enough_data"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "why_good": {"type": "array", "items": CLAIM_SCHEMA},
        "why_bad_or_missing": {"type": "array", "items": RISK_SCHEMA},
        "entry_condition": {"type": "string"},
        "stop_condition": {"type": "string"},
        "must_check_next": {"type": "array", "items": {"type": "string"}},
    },
}

STRATEGY_ANALYST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["report", "strategy_assessments"],
    "properties": {
        "report": ANALYST_SCHEMA,
        "strategy_assessments": {"type": "array", "items": STRATEGY_ASSESSMENT_SCHEMA, "minItems": 1},
    },
}

RELATED_STOCK_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "symbol",
        "name",
        "relationship",
        "relation_strength",
        "summary",
        "why_related",
        "risks",
        "info_gaps",
    ],
    "properties": {
        "symbol": {"type": "string"},
        "name": {"type": "string"},
        "relationship": {"type": "string"},
        "relation_strength": {"type": "string", "enum": ["high", "medium", "low", "unknown"]},
        "summary": {"type": "string"},
        "why_related": {"type": "array", "items": CLAIM_SCHEMA},
        "risks": {"type": "array", "items": RISK_SCHEMA},
        "info_gaps": {"type": "array", "items": {"type": "string"}},
    },
}

RELATED_STOCK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["report", "related_stocks", "caveats"],
    "properties": {
        "report": ANALYST_SCHEMA,
        "related_stocks": {"type": "array", "items": RELATED_STOCK_ITEM_SCHEMA},
        "caveats": {"type": "array", "items": {"type": "string"}},
    },
}

DEBATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["role", "thesis", "support", "challenges", "confidence"],
    "properties": {
        "role": {"type": "string"},
        "thesis": {"type": "string"},
        "support": {"type": "array", "items": CLAIM_SCHEMA},
        "challenges": {"type": "array", "items": RISK_SCHEMA},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
}

RESEARCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["rating", "confidence", "thesis", "key_evidence", "key_risks", "conflicts", "required_checks"],
    "properties": {
        "rating": {"type": "string", "enum": ["buy_watch", "watch", "avoid", "not_enough_data"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "thesis": {"type": "string"},
        "key_evidence": {"type": "array", "items": CLAIM_SCHEMA},
        "key_risks": {"type": "array", "items": RISK_SCHEMA},
        "conflicts": {"type": "array", "items": {"type": "string"}},
        "required_checks": {"type": "array", "items": {"type": "string"}},
    },
}

TRADER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["action", "entry_plan", "stop_loss", "target_logic", "position_size_logic", "not_order_instruction"],
    "properties": {
        "action": {"type": "string", "enum": ["watch", "buy_watch", "avoid", "not_enough_data"]},
        "entry_plan": {"type": "string"},
        "stop_loss": {"type": "string"},
        "target_logic": {"type": "string"},
        "position_size_logic": {"type": "string"},
        "not_order_instruction": {"type": "boolean"},
    },
}

RISK_REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["role", "risk_level", "blockers", "cautions", "required_checks", "confidence"],
    "properties": {
        "role": {"type": "string", "enum": ["aggressive", "neutral", "conservative"]},
        "risk_level": {"type": "string", "enum": ["low", "medium", "high", "unknown"]},
        "blockers": {"type": "array", "items": RISK_SCHEMA},
        "cautions": {"type": "array", "items": RISK_SCHEMA},
        "required_checks": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
}

PORTFOLIO_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "final_action",
        "final_rating",
        "headline",
        "summary",
        "core_evidence",
        "core_risks",
        "strategy_table",
        "data_quality",
        "next_checks",
        "confidence",
    ],
    "properties": {
        "final_action": {"type": "string", "enum": ["watch", "buy_watch", "avoid", "not_enough_data"]},
        "final_rating": {"type": "string"},
        "headline": {"type": "string"},
        "summary": {"type": "string"},
        "core_evidence": {"type": "array", "items": CLAIM_SCHEMA},
        "core_risks": {"type": "array", "items": RISK_SCHEMA},
        "strategy_table": {"type": "array", "items": STRATEGY_ASSESSMENT_SCHEMA},
        "data_quality": {"type": "object", "additionalProperties": False, "required": ["missing", "warnings", "notes", "llm_error", "risk_level"], "properties": {"missing": {"type": "array", "items": {"type": "string"}}, "warnings": {"type": "array", "items": {"type": "string"}}, "notes": {"type": "array", "items": {"type": "string"}}, "llm_error": {"type": "string"}, "risk_level": {"type": "string"}}},
        "next_checks": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
}

SCAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["rows", "caveats"],
    "properties": {
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["symbol", "name", "final_action", "summary", "evidence", "risks", "confidence"],
                "properties": {
                    "symbol": {"type": "string"},
                    "name": {"type": "string"},
                    "final_action": {"type": "string"},
                    "summary": {"type": "string"},
                    "evidence": {"type": "array", "items": CLAIM_SCHEMA},
                    "risks": {"type": "array", "items": RISK_SCHEMA},
                    "confidence": {"type": "number"},
                },
            },
        },
        "caveats": {"type": "array", "items": {"type": "string"}},
    },
}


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
        "market_analyst": ANALYST_SCHEMA,
        "news_sentiment_analyst": ANALYST_SCHEMA,
        "theme_peer_analyst": RELATED_STOCK_SCHEMA,
        "strategy_analyst": STRATEGY_ANALYST_SCHEMA,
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
