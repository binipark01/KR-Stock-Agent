from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any


Number = int | float


def clamp(value: Number, low: Number, high: Number) -> Number:
    return max(low, min(high, value))


def to_number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, Mapping) or (isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))):
        return None
    if isinstance(value, (int, float)):
        if math.isnan(value) if isinstance(value, float) else False:
            return None
        return float(value)
    text = str(value).strip()
    if not text or text in {"-", "--", "N/A", "None"}:
        return None
    negative = text.startswith("(") and text.endswith(")")
    text = text.replace(",", "").replace("%", "").replace("원", "").replace("주", "")
    text = text.replace("+", "").replace("▲", "").replace("△", "")
    text = text.replace("−", "-").replace("▼", "-").replace("▽", "-")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    if not match:
        return None
    number = float(match.group(0))
    return -abs(number) if negative else number


def compact_symbol(symbol: str) -> str:
    return re.sub(r"\D", "", symbol or "")[:6]


def normalize_key(key: Any) -> str:
    return re.sub(r"[^0-9a-zA-Z가-힣_]", "", str(key)).lower()


def iter_mappings(value: Any) -> list[Mapping[str, Any]]:
    found: list[Mapping[str, Any]] = []
    if isinstance(value, Mapping):
        found.append(value)
        for child in value.values():
            found.extend(iter_mappings(child))
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for child in value:
            found.extend(iter_mappings(child))
    return found


def find_first_number(value: Any, key_candidates: Sequence[str]) -> float | None:
    candidates = [normalize_key(k) for k in key_candidates]
    for mapping in iter_mappings(value):
        for key, raw in mapping.items():
            nk = normalize_key(key)
            if any(candidate in nk for candidate in candidates):
                if isinstance(raw, Mapping) or (isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray))):
                    nested = find_first_number(raw, key_candidates)
                    if nested is not None:
                        return nested
                    continue
                number = to_number(raw)
                if number is not None:
                    return number
    return None


def find_first_text(value: Any, key_candidates: Sequence[str]) -> str | None:
    candidates = [normalize_key(k) for k in key_candidates]
    for mapping in iter_mappings(value):
        for key, raw in mapping.items():
            nk = normalize_key(key)
            if any(candidate in nk for candidate in candidates) and raw not in (None, ""):
                return str(raw)
    return None


def flatten_text(value: Any, *, limit: int = 12000) -> str:
    parts: list[str] = []
    for mapping in iter_mappings(value):
        for raw in mapping.values():
            if raw in (None, "", [], {}):
                continue
            if isinstance(raw, (Mapping, list, tuple)):
                continue
            parts.append(str(raw))
            if sum(len(part) for part in parts) >= limit:
                return " ".join(parts)[:limit]
    if not parts and value not in (None, "", [], {}):
        return str(value)[:limit]
    return " ".join(parts)[:limit]


def contains_any(text: str, keywords: Sequence[str]) -> list[str]:
    lowered = text.lower()
    return [keyword for keyword in keywords if keyword.lower() in lowered]


def stance_from_score(score: int) -> str:
    if score >= 35:
        return "positive"
    if score >= 12:
        return "slightly_positive"
    if score <= -35:
        return "negative"
    if score <= -12:
        return "slightly_negative"
    return "neutral"


def confidence_from_counts(evidence_count: int, risk_count: int = 0, *, base: float = 0.35) -> float:
    value = base + min(evidence_count, 6) * 0.08 - min(risk_count, 5) * 0.025
    return round(float(clamp(value, 0.15, 0.88)), 2)


def push_limited(items: list[str], value: str | None, *, limit: int = 8) -> None:
    if value and value not in items and len(items) < limit:
        items.append(value)


def pct_label(value: Any) -> str:
    number = to_number(value)
    if number is None:
        return "확인불가"
    return f"{number:.2f}%"


def signed_label(value: Any, unit: str = "") -> str:
    number = to_number(value)
    if number is None:
        return "확인불가"
    prefix = "+" if number > 0 else ""
    if abs(number) >= 1_000_000_000:
        return f"{prefix}{number / 1_000_000_000:.1f}십억{unit}"
    if abs(number) >= 1_000_000:
        return f"{prefix}{number / 1_000_000:.1f}백만{unit}"
    return f"{prefix}{number:,.0f}{unit}"
