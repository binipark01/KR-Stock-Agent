from __future__ import annotations

from typing import Any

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

MARKET_GATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["state", "reasons"],
    "properties": {
        "state": {"type": "string", "enum": ["favorable", "neutral", "defensive", "frozen"]},
        "reasons": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    },
}

MARKET_ANALYST_SCHEMA: dict[str, Any] = {
    **ANALYST_SCHEMA,
    "required": [*ANALYST_SCHEMA["required"], "market_gate"],
    "properties": {
        **ANALYST_SCHEMA["properties"],
        "market_gate": MARKET_GATE_SCHEMA,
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
        "why_bad_or_missing": {"type": "array", "items": RISK_SCHEMA, "minItems": 1},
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

STRATEGY_SPECIALIST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["report", "strategy_assessments"],
    "properties": {
        "report": ANALYST_SCHEMA,
        "strategy_assessments": {"type": "array", "items": STRATEGY_ASSESSMENT_SCHEMA, "minItems": 1, "maxItems": 1},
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

NO_POSITION_GATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["triggered", "reasons"],
    "properties": {
        "triggered": {"type": "boolean"},
        "reasons": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    },
}

TRADER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "action",
        "entry_plan",
        "stop_loss",
        "target_logic",
        "position_size_logic",
        "not_order_instruction",
        "no_position_gate",
    ],
    "properties": {
        "action": {"type": "string", "enum": ["watch", "buy_watch", "avoid", "not_enough_data"]},
        "entry_plan": {"type": "string"},
        "stop_loss": {"type": "string"},
        "target_logic": {"type": "string"},
        "position_size_logic": {"type": "string"},
        "not_order_instruction": {"type": "boolean"},
        "no_position_gate": NO_POSITION_GATE_SCHEMA,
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

