from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeAlias, TypeGuard

from .llm_schemas import LLMOutputError, extract_json_object, validate_llm_payload

FakeResponseFactory: TypeAlias = Callable[[str, str, dict[str, Any]], dict[str, Any]]


def _is_fake_response_map(value: object) -> TypeGuard[dict[str, Any]]:
    return isinstance(value, dict)


def _is_fake_response_factory(value: object) -> TypeGuard[FakeResponseFactory]:
    return callable(value)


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
        cancel_requested: Callable[[], bool] | None = None,
    ) -> None:
        self.command = command
        self.model = model or os.environ.get("KR_TRADING_AGENTS_LLM_MODEL") or "gpt-5.5"
        self.reasoning_effort = reasoning_effort or os.environ.get("KR_TRADING_AGENTS_LLM_REASONING_EFFORT") or "low"
        self.service_tier = service_tier if service_tier is not None else _default_service_tier()
        self.cwd = Path(cwd) if cwd else Path(__file__).resolve().parents[1]
        self.timeout_seconds = timeout_seconds
        self.use_shell = use_shell
        self.cancel_requested = cancel_requested
        self._process_lock = threading.RLock()
        self._processes: set[subprocess.Popen[str]] = set()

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

    def cancel(self) -> None:
        with self._process_lock:
            processes = list(self._processes)
        for process in processes:
            self._terminate_process(process)

    def _is_cancel_requested(self) -> bool:
        return bool(self.cancel_requested and self.cancel_requested())

    def _register_process(self, process: subprocess.Popen[str]) -> None:
        with self._process_lock:
            self._processes.add(process)

    def _unregister_process(self, process: subprocess.Popen[str]) -> None:
        with self._process_lock:
            self._processes.discard(process)

    def _terminate_process(self, process: subprocess.Popen[str]) -> None:
        if process.poll() is not None:
            return
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                )
            except OSError:
                process.kill()
            return
        process.terminate()

    def invoke_json(self, *, agent: str, prompt: str, schema: dict[str, Any], timeout: int | None = None) -> dict[str, Any]:
        schema_file = tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=f".{agent}.schema.json", delete=False)
        try:
            json.dump(schema, schema_file, ensure_ascii=False)
            schema_file.close()
            command, use_shell = self._build_command(schema_file.name)
            if self._is_cancel_requested():
                raise LLMCallError(f"{agent}: LLM 호출 취소됨")
            try:
                creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
                process = subprocess.Popen(
                    command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    shell=use_shell,
                    cwd=str(self.cwd),
                    creationflags=creationflags,
                )
                self._register_process(process)
                try:
                    output, stderr = process.communicate(input=prompt, timeout=timeout or self.timeout_seconds)
                except subprocess.TimeoutExpired as exc:
                    self._terminate_process(process)
                    raise LLMCallError(f"{agent}: LLM timeout: 호출 시간이 초과되었습니다.") from exc
                finally:
                    self._unregister_process(process)
            except LLMCallError:
                raise
            except Exception as exc:  # pragma: no cover - 외부 CLI 의존
                raise LLMCallError(f"{agent}: LLM 실행 실패: {type(exc).__name__}: {exc}") from exc
            if self._is_cancel_requested():
                raise LLMCallError(f"{agent}: LLM 호출 취소됨")
            output = (output or "").strip()
            if process.returncode != 0:
                err = (stderr or output or "").strip()
                raise LLMCallError(f"{agent}: LLM returncode={process.returncode}: {err[:800]}")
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

    _responder: FakeResponseFactory | None
    _responses: dict[str, Any]

    def __init__(self, responses: dict[str, Any] | FakeResponseFactory) -> None:
        self._responses = {}
        if _is_fake_response_map(responses):
            self._responder = None
            self._responses.update(responses)
        elif _is_fake_response_factory(responses):
            self._responder = responses
        else:
            raise TypeError("FakeLLMClient responses must be a dict or callable")
        self.calls: list[str] = []

    def invoke_json(self, *, agent: str, prompt: str, schema: dict[str, Any], timeout: int | None = None) -> dict[str, Any]:
        self.calls.append(agent)
        if self._responder is not None:
            data = self._responder(agent, prompt, schema)
        else:
            raw = self._responses[agent]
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
