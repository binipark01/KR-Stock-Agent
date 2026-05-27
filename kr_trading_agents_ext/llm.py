from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass

from .prompts import build_llm_prompt
from .schemas import AnalysisResult


@dataclass(frozen=True)
class LLMConfig:
    command: str | None = None
    timeout_seconds: int = 120
    enabled: bool = False

    @classmethod
    def from_env(cls) -> "LLMConfig":
        command = os.environ.get("KR_TRADING_AGENTS_LLM_CMD")
        enabled = os.environ.get("KR_TRADING_AGENTS_USE_LLM", "").lower() in {"1", "true", "yes", "on"}
        return cls(command=command, enabled=enabled and bool(command))


def maybe_enrich_with_llm(result: AnalysisResult, config: LLMConfig | None = None) -> str | None:
    """선택적 LLM 재검토.

    환경변수 KR_TRADING_AGENTS_USE_LLM=1 및 KR_TRADING_AGENTS_LLM_CMD가 있을 때만 실행한다.
    실패해도 기본 파이프라인 결과는 유지한다.
    """

    config = config or LLMConfig.from_env()
    if not config.enabled or not config.command:
        return None
    prompt = build_llm_prompt(result)
    try:
        completed = subprocess.run(
            config.command,
            input=prompt,
            text=True,
            shell=True,
            capture_output=True,
            timeout=config.timeout_seconds,
            check=False,
        )
    except Exception as exc:  # pragma: no cover - 외부 명령 의존
        return f"LLM 재검토 실패: {type(exc).__name__}: {exc}"
    output = (completed.stdout or completed.stderr or "").strip()
    if completed.returncode != 0:
        return f"LLM 재검토 실패(returncode={completed.returncode}): {output[:800]}"
    return output[:4000]
