from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src.kr.search_router import _call_llm_router, _llm_router_command, resolve_search_route


class SearchRouterTests(unittest.TestCase):
    def test_common_alias_routes_to_symbol_analysis(self):
        route = resolve_search_route("한화에어로 어때?", use_live_lookup=False, use_llm_router=False)

        self.assertEqual(route["mode"], "krx_agent_analyze")
        self.assertEqual(route["symbols"], ["012450"])
        self.assertEqual(route["method"], "alias")

    def test_scan_intent_does_not_fetch_full_stock_list(self):
        with patch("src.kr.search_router.fetch_kiwoom_stock_list") as mocked:
            route = resolve_search_route("수급 상위 후보 찾아줘", use_live_lookup=True, use_llm_router=False)

        mocked.assert_not_called()
        self.assertEqual(route["mode"], "krx_agent_scan")
        self.assertEqual(route["symbols"], [])

    def test_live_stock_list_finds_partial_name_when_alias_is_missing(self):
        rows = [
            {"code": "123456", "name": "새종목바이오", "market": "10"},
            {"code": "654321", "name": "다른테스트", "market": "0"},
        ]
        with patch("src.kr.search_router.fetch_kiwoom_stock_list", return_value=rows):
            route = resolve_search_route("새종목 어때?", use_live_lookup=True, use_llm_router=False)

        self.assertEqual(route["mode"], "krx_agent_analyze")
        self.assertEqual(route["symbols"], ["123456"])
        self.assertEqual(route["method"], "kiwoom_stock_list")

    def test_official_stock_name_beats_short_common_alias(self):
        rows = [
            {"code": "005930", "name": "삼성전자", "market": "0"},
            {"code": "009150", "name": "삼성전기", "market": "0"},
        ]
        with patch("src.kr.search_router.fetch_kiwoom_stock_list", return_value=rows):
            route = resolve_search_route("삼성전기", use_live_lookup=True, use_llm_router=False)

        self.assertEqual(route["mode"], "krx_agent_analyze")
        self.assertEqual(route["symbols"], ["009150"])
        self.assertEqual(route["candidates"][0]["name"], "삼성전기")
        self.assertEqual(route["method"], "kiwoom_stock_list")

    def test_exact_common_name_does_not_include_preferred_share_partial(self):
        rows = [
            {"code": "009150", "name": "삼성전기", "market": "0"},
            {"code": "009155", "name": "삼성전기우", "market": "0"},
        ]
        with patch("src.kr.search_router.fetch_kiwoom_stock_list", return_value=rows):
            route = resolve_search_route("삼성전기", use_live_lookup=True, use_llm_router=False)

        self.assertEqual(route["symbols"], ["009150"])

    def test_exact_short_alias_survives_live_partial_matches(self):
        rows = [
            {"code": "005930", "name": "삼성전자", "market": "0"},
            {"code": "000810", "name": "삼성화재", "market": "0"},
            {"code": "009150", "name": "삼성전기", "market": "0"},
        ]
        with patch("src.kr.search_router.fetch_kiwoom_stock_list", return_value=rows):
            route = resolve_search_route("삼성", use_live_lookup=True, use_llm_router=False)

        self.assertEqual(route["mode"], "krx_agent_analyze")
        self.assertEqual(route["symbols"], ["005930"])
        self.assertEqual(route["method"], "alias")
        self.assertEqual(route["candidates"][0]["name"], "삼성전자")

    def test_llm_router_is_first_decision_maker_when_enabled(self):
        rows = [
            {"code": "005930", "name": "삼성전자", "market": "0"},
            {"code": "009150", "name": "삼성전기", "market": "0"},
        ]
        with patch("src.kr.search_router.fetch_kiwoom_stock_list", return_value=rows), patch(
            "src.kr.search_router._call_llm_router",
            return_value={"mode": "krx_agent_analyze", "symbols": ["009150"], "reason": "LLM이 삼성전기로 판단"},
        ) as llm:
            route = resolve_search_route("삼성전기 봐줘", use_live_lookup=True, use_llm_router=True)

        llm.assert_called_once()
        self.assertEqual(route["method"], "llm_router")
        self.assertTrue(route["llm_router_attempted"])
        self.assertEqual(route["symbols"], ["009150"])
        self.assertEqual(route["reason"], "LLM이 삼성전기로 판단")

    def test_llm_router_can_override_short_common_alias(self):
        rows = [
            {"code": "005930", "name": "삼성전자", "market": "0"},
            {"code": "000810", "name": "삼성화재", "market": "0"},
            {"code": "009150", "name": "삼성전기", "market": "0"},
        ]
        with patch("src.kr.search_router.fetch_kiwoom_stock_list", return_value=rows), patch(
            "src.kr.search_router._call_llm_router",
            return_value={"mode": "krx_agent_analyze", "symbols": ["009150"], "reason": "LLM이 문맥상 삼성전기로 판단"},
        ) as llm:
            route = resolve_search_route("삼성 쪽에서 전기부품 보는 거", use_live_lookup=True, use_llm_router=True)

        candidates = llm.call_args.args[1]
        self.assertNotIn("alias", {item.get("source") for item in candidates})
        self.assertEqual(route["method"], "llm_router")
        self.assertEqual(route["symbols"], ["009150"])

    def test_llm_router_scan_decision_clears_symbols(self):
        with patch(
            "src.kr.search_router._call_llm_router",
            return_value={"mode": "krx_agent_scan", "symbols": ["005930"], "reason": "LLM이 후보 스캔으로 판단"},
        ):
            route = resolve_search_route("수급 좋은 후보 찾아줘", use_live_lookup=False, use_llm_router=True)

        self.assertEqual(route["method"], "llm_router")
        self.assertEqual(route["mode"], "krx_agent_scan")
        self.assertEqual(route["symbols"], [])

    def test_llm_scan_decision_is_not_overridden_by_candidates(self):
        rows = [
            {"code": "005930", "name": "삼성전자", "market": "0"},
            {"code": "009150", "name": "삼성전기", "market": "0"},
        ]
        with patch("src.kr.search_router.fetch_kiwoom_stock_list", return_value=rows), patch(
            "src.kr.search_router._call_llm_router",
            return_value={"mode": "krx_agent_scan", "symbols": [], "reason": "mock empty"},
        ):
            route = resolve_search_route("삼성", use_live_lookup=True, use_llm_router=True)

        self.assertEqual(route["mode"], "krx_agent_scan")
        self.assertEqual(route["symbols"], [])
        self.assertEqual(route["method"], "llm_router")

    def test_llm_router_failure_warning_does_not_leak_cli_output(self):
        warnings: list[str] = []
        noisy = "OpenAI Codex v0.133.0\nsession id: abc\nuser\n{\"payload\": true}"

        with patch("src.kr.search_router._llm_router_command", return_value=(["codex"], False)), patch(
            "src.kr.search_router.subprocess.run",
            return_value=SimpleNamespace(returncode=1, stderr=noisy, stdout=""),
        ):
            result = _call_llm_router("삼화콘덴서", [], warnings=warnings)

        self.assertIsNone(result)
        self.assertEqual(warnings, ["LLM 라우터 실패로 기본 검색 매칭 사용"])
        self.assertNotIn("OpenAI Codex", "\n".join(warnings))
        self.assertNotIn("session id", "\n".join(warnings))

    def test_llm_router_command_uses_shell_string_on_windows(self):
        with patch("src.kr.search_router.shutil.which", return_value="C:\\bin\\codex.cmd"), patch(
            "src.kr.search_router.os.name",
            "nt",
        ), patch.dict("src.kr.search_router.os.environ", {}, clear=True):
            command, use_shell = _llm_router_command()

        self.assertIsInstance(command, str)
        self.assertTrue(use_shell)
        self.assertIn("gpt-5.5", command)
        self.assertIn('model_reasoning_effort=\\"low\\"', command)
        self.assertIn('service_tier=\\"priority\\"', command)

    def test_llm_router_model_can_be_overridden(self):
        with patch("src.kr.search_router.shutil.which", return_value="C:\\bin\\codex.cmd"), patch(
            "src.kr.search_router.os.name",
            "nt",
        ), patch.dict("src.kr.search_router.os.environ", {"KR_STOCK_AGENT_LLM_ROUTER_MODEL": "custom-model"}, clear=True):
            command, use_shell = _llm_router_command()

        self.assertIsInstance(command, str)
        self.assertTrue(use_shell)
        self.assertIn("custom-model", command)

    def test_llm_router_model_can_be_overridden_from_runtime_context(self):
        with patch("src.kr.search_router.shutil.which", return_value="C:\\bin\\codex.cmd"), patch(
            "src.kr.search_router.os.name",
            "nt",
        ), patch.dict("src.kr.search_router.os.environ", {"KR_STOCK_AGENT_LLM_ROUTER_MODEL": "env-model"}, clear=True):
            command, use_shell = _llm_router_command("gpt-5.3-codex-spark")

        self.assertIsInstance(command, str)
        self.assertTrue(use_shell)
        self.assertIn("gpt-5.3-codex-spark", command)
        self.assertNotIn("env-model", command)

    def test_llm_router_reasoning_effort_can_be_overridden_from_runtime_context(self):
        with patch("src.kr.search_router.shutil.which", return_value="C:\\bin\\codex.cmd"), patch(
            "src.kr.search_router.os.name",
            "nt",
        ), patch.dict("src.kr.search_router.os.environ", {}, clear=True):
            command, use_shell = _llm_router_command("gpt-5.5", "high")

        self.assertIsInstance(command, str)
        self.assertTrue(use_shell)
        self.assertIn('model_reasoning_effort=\\"high\\"', command)


if __name__ == "__main__":
    unittest.main()
