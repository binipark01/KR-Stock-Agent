from __future__ import annotations

from kr_trading_agents_ext.llm_client import CodexCLIClient, LLMCallError


def test_codex_cli_defaults_to_fast_frontier_settings(monkeypatch) -> None:
    monkeypatch.delenv("KR_TRADING_AGENTS_LLM_MODEL", raising=False)
    monkeypatch.delenv("KR_TRADING_AGENTS_LLM_REASONING_EFFORT", raising=False)
    monkeypatch.delenv("KR_TRADING_AGENTS_LLM_SPEED", raising=False)
    monkeypatch.delenv("KR_TRADING_AGENTS_LLM_SERVICE_TIER", raising=False)

    client = CodexCLIClient()
    command, use_shell = client._build_command("schema.json")

    assert isinstance(use_shell, bool)
    assert client.model == "gpt-5.5"
    assert client.reasoning_effort == "low"
    assert client.service_tier == "priority"
    assert 'model_reasoning_effort=\\"low\\"' in command
    assert 'service_tier=\\"priority\\"' in command


def test_codex_cli_speed_can_be_disabled(monkeypatch) -> None:
    monkeypatch.setenv("KR_TRADING_AGENTS_LLM_SPEED", "off")
    monkeypatch.delenv("KR_TRADING_AGENTS_LLM_SERVICE_TIER", raising=False)

    client = CodexCLIClient()
    command, _ = client._build_command("schema.json")

    assert client.service_tier is None
    assert "service_tier" not in command


def test_codex_cli_sends_utf8_stdin_for_korean_prompts(monkeypatch) -> None:
    captured_kwargs = {}
    captured_processes = []

    class FakeProcess:
        pid = 1234
        returncode = 0

        def __init__(self) -> None:
            self.input = ""
            self.timeout = 0

        def communicate(self, input=None, timeout=None):
            self.input = input
            self.timeout = timeout
            return '{"ok":"yes"}', ""

        def poll(self):
            return self.returncode

    def fake_popen(*args, **kwargs):
        captured_kwargs.update(kwargs)
        process = FakeProcess()
        captured_processes.append(process)
        return process

    monkeypatch.setattr("kr_trading_agents_ext.llm_client.subprocess.Popen", fake_popen)
    client = CodexCLIClient(command=["codex"], timeout_seconds=3)

    result = client.invoke_json(
        agent="utf8_probe",
        prompt="삼성전자 수급 정리",
        schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["ok"],
            "properties": {"ok": {"type": "string"}},
        },
    )

    assert result == {"ok": "yes"}
    assert captured_kwargs["encoding"] == "utf-8"
    assert captured_processes[0].input == "삼성전자 수급 정리"


def test_codex_cli_cancel_terminates_running_process(monkeypatch) -> None:
    terminated_pids = []
    client_holder = {}

    class FakeProcess:
        pid = 5678
        returncode = 1

        def communicate(self, input=None, timeout=None):
            client_holder["client"].cancel()
            return "", "canceled"

        def poll(self):
            return None

    monkeypatch.setattr("kr_trading_agents_ext.llm_client.subprocess.Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setattr(
        "kr_trading_agents_ext.llm_client.CodexCLIClient._terminate_process",
        lambda self, process: terminated_pids.append(process.pid),
    )
    client = CodexCLIClient(command=["codex"], timeout_seconds=3)
    client_holder["client"] = client

    raised = False
    try:
        client.invoke_json(
            agent="cancel_probe",
            prompt="삼성전자 수급 정리",
            schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["ok"],
                "properties": {"ok": {"type": "string"}},
            },
        )
    except LLMCallError:
        raised = True

    assert raised
    assert terminated_pids == [5678]
