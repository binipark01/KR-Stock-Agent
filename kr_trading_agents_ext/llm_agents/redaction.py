from __future__ import annotations

import re
from typing import Any, Final

_REDACTED: Final = "<redacted>"
_SENSITIVE_KEY_PARTS: Final = (
    "apikey",
    "api_key",
    "appkey",
    "app_key",
    "secret",
    "token",
    "password",
    "credential",
    "authorization",
    "accesskey",
    "access_key",
    "refresh_token",
)
_SENSITIVE_ASSIGNMENT_RE: Final = re.compile(
    r"(?i)(api[_-]?key|app[_-]?key|secret|token|password|credential|authorization|access[_-]?key|refresh[_-]?token)"
    r"\s*[:=]\s*(?:(?:bearer|basic|digest|token)\s+)?[^\s,;]+"
)
_SENSITIVE_BEARER_RE: Final = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_RAW_SECRET_RE: Final = re.compile(
    r"(?i)\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,}|xox[baprs]-[A-Za-z0-9-]{16,})\b"
)
_LOCAL_PATH_RE: Final = re.compile(
    r"(?i)(?:[a-z]:\\[^\s,;]+|/(?:home|users|root|tmp|var|mnt|workspace|data)/[^\s,;]+)"
)
_SENSITIVE_PATH_RE: Final = re.compile(
    r"(?i)(?:[a-z]:\\|/)[^\s,;]*(?:\.env|credential|credentials|secret|token|key)[^\s,;]*"
)
_SENSITIVE_WORD_RE: Final = re.compile(
    r"(?i)(api[_-]?key|app[_-]?key|secret|token|password|credential|authorization|access[_-]?key|refresh[_-]?token)"
)


def sanitize_prompt_payload(value: Any) -> Any:
    match value:
        case dict():
            safe: dict[str, Any] = {}
            for key, child in value.items():
                text_key = str(key)
                safe[text_key] = _REDACTED if _is_sensitive_key(text_key) else sanitize_prompt_payload(child)
            return safe
        case list():
            return [sanitize_prompt_payload(item) for item in value]
        case tuple():
            return [sanitize_prompt_payload(item) for item in value]
        case str():
            return sanitize_public_text(value)
        case _:
            return value


def sanitize_public_text(text: str) -> str:
    redacted = _SENSITIVE_ASSIGNMENT_RE.sub(lambda match: f"{match.group(1)}={_REDACTED}", text)
    redacted = _SENSITIVE_BEARER_RE.sub(f"Bearer {_REDACTED}", redacted)
    redacted = _RAW_SECRET_RE.sub(_REDACTED, redacted)
    redacted = _LOCAL_PATH_RE.sub(_REDACTED, redacted)
    return _SENSITIVE_PATH_RE.sub(_REDACTED, redacted)


def has_sensitive_text(text: str) -> bool:
    return sanitize_public_text(text) != text or bool(_SENSITIVE_WORD_RE.search(text))


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    compact = lowered.replace("-", "_")
    return any(part in compact for part in _SENSITIVE_KEY_PARTS)
