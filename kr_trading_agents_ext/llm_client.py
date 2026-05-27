from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping

from .llm_schemas import LLMOutputError, extract_json_object, validate_llm_payload


class LLMCallError(RuntimeError):
    """LLM 호출 자체가 실패했을 때 발생한다."""


class LLMClient:
    def invoke_json(self, *, agent: str, prompt: str, schema: dict[str, Any], timeout: int | None = None) -> dict[str, Any]:
        raise NotImplementedError


class CodexCLIClient(LLMClient):
    """로컬 Codex CLI 로그인 세션을 이용하는 JSON 전용 LLM client."""

    def __init__(
        self,
        *,
        command: str | list[str] | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        service_tier: str | None = None,
        cwd: str | Path | None = None,
        timeout_seconds: int = 180,
        use_shell: bool | None = None,
    ) -> None:
        self.command = command
        self.model = model or os.environ.get("KR_TRADING_AGENTS_LLM_MODEL") or "gpt-5.5"
        self.reasoning_effort = reasoning_effort or os.environ.get("KR_TRADING_AGENTS_LLM_REASONING_EFFORT") or "low"
        self.service_tier = service_tier if service_tier is not None else _default_service_tier()
        self.cwd = Path(cwd) if cwd else Path(__file__).resolve().parents[1]
        self.timeout_seconds = timeout_seconds
        self.use_shell = use_shell

    @classmethod
    def from_env(cls) -> "CodexCLIClient":
        command = os.environ.get("KR_TRADING_AGENTS_LLM_CMD")
        timeout = int(os.environ.get("KR_TRADING_AGENTS_LLM_TIMEOUT") or 180)
        return cls(command=command, timeout_seconds=timeout)

    def _build_command(self, schema_path: str) -> tuple[str | list[str], bool]:
        if self.command:
            if isinstance(self.command, str):
                command = self.command.replace("{schema}", schema_path).replace("{cwd}", str(self.cwd))
                return command, True if self.use_shell is None else bool(self.use_shell)
            return [str(part).replace("{schema}", schema_path).replace("{cwd}", str(self.cwd)) for part in self.command], bool(self.use_shell)
        command = [
            "codex",
            "exec",
            "--model",
            self.model,
            "-c",
            f'model_reasoning_effort="{self.reasoning_effort}"',
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "--cd",
            str(self.cwd),
            "--output-schema",
            schema_path,
            "-",
        ]
        if self.service_tier:
            command[6:6] = ["-c", f'service_tier="{self.service_tier}"']
        # Windows의 codex는 보통 npm이 만든 codex.ps1로 노출되어 CreateProcess(list)에서
        # 바로 실행되지 않는다. shell=True 문자열 경로로 실행해야 PowerShell/cmd 해석을 탄다.
        if os.name == "nt":
            return subprocess.list2cmdline(command), True
        return command, False

    def invoke_json(self, *, agent: str, prompt: str, schema: dict[str, Any], timeout: int | None = None) -> dict[str, Any]:
        schema_file = tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=f".{agent}.schema.json", delete=False)
        try:
            json.dump(schema, schema_file, ensure_ascii=False)
            schema_file.close()
            command, use_shell = self._build_command(schema_file.name)
            try:
                completed = subprocess.run(
                    command,
                    input=prompt,
                    text=True,
                    shell=use_shell,
                    capture_output=True,
                    timeout=timeout or self.timeout_seconds,
                    check=False,
                    cwd=str(self.cwd),
                )
            except Exception as exc:  # pragma: no cover - 외부 CLI 의존
                raise LLMCallError(f"{agent}: LLM 실행 실패: {type(exc).__name__}: {exc}") from exc
            output = (completed.stdout or "").strip()
            if completed.returncode != 0:
                err = (completed.stderr or output or "").strip()
                raise LLMCallError(f"{agent}: LLM returncode={completed.returncode}: {err[:800]}")
            data = extract_json_object(output)
            if not data:
                raise LLMCallError(f"{agent}: JSON object를 찾지 못함: {output[:500]}")
            try:
                return validate_llm_payload(data, schema, label=agent)
            except LLMOutputError:
                raise
        finally:
            try:
                Path(schema_file.name).unlink(missing_ok=True)
            except Exception:
                pass


class FakeLLMClient(LLMClient):
    """테스트용 deterministic client. 실제 운영 경로에서는 사용하지 않는다."""

    def __init__(self, responses: Mapping[str, Any] | Callable[[str, str, dict[str, Any]], dict[str, Any]]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def invoke_json(self, *, agent: str, prompt: str, schema: dict[str, Any], timeout: int | None = None) -> dict[str, Any]:
        self.calls.append(agent)
        if callable(self.responses):
            data = self.responses(agent, prompt, schema)
        else:
            raw = self.responses[agent]
            if isinstance(raw, list):
                if not raw:
                    raise LLMCallError(f"{agent}: fake response exhausted")
                data = raw.pop(0)
            else:
                data = raw
        if isinstance(data, Exception):
            raise data
        return validate_llm_payload(dict(data), schema, label=agent)


def _normalize_service_tier(value: str | None) -> str | None:
    text = str(value or "").strip().lower()
    if text in {"", "none", "off", "false", "0", "default", "normal", "standard", "auto"}:
        return None
    if text in {"fast", "priority"}:
        return "priority"
    return text


def _default_service_tier() -> str | None:
    explicit = os.environ.get("KR_TRADING_AGENTS_LLM_SERVICE_TIER")
    if explicit is not None:
        return _normalize_service_tier(explicit)
    return _normalize_service_tier(os.environ.get("KR_TRADING_AGENTS_LLM_SPEED") or "fast")


def build_default_llm_client(value: Any | None = None) -> LLMClient:
    if isinstance(value, LLMClient):
        return value
    return CodexCLIClient.from_env()
