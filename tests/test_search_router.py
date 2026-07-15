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

    def test_inverse_query_includes_etf_and_ranks_product_first(self):
        # "인버스" 검색 의도면 ETF 목록도 후보에 넣고, 인버스 상품을 기초자산보다 위로 올린다.
        stock_rows = [{"code": "000660", "name": "SK하이닉스", "market": "0"}]
        etf_rows = [{"code": "580011", "name": "삼성 SK하이닉스 인버스 ETN", "market": "ETF"}]
        with patch("src.kr.search_router.fetch_kiwoom_stock_list", return_value=stock_rows), patch(
            "src.kr.search_router.fetch_kiwoom_etf_list", return_value=etf_rows
        ) as etf:
            route = resolve_search_route("하이닉스 인버스", use_live_lookup=True, use_llm_router=False)

        etf.assert_called_once()
        self.assertEqual(route["symbols"][0], "580011")
        self.assertEqual(route["candidates"][0]["code"], "580011")
        self.assertEqual(route["candidates"][0]["source"], "kiwoom_etf_list")

    def test_clean_code_accepts_alphanumeric_krx_short_codes(self):
        # 단일종목 ETN/ETF는 6자리 영숫자 단축코드(영문 포함)를 쓴다. 예: 0197X0.
        from src.kr.search_router import _clean_code
        self.assertEqual(_clean_code("0197X0"), "0197X0")
        self.assertEqual(_clean_code("005930"), "005930")
        self.assertEqual(_clean_code("A005930"), "005930")
        self.assertEqual(_clean_code("INVERS"), "")  # 숫자 없는 영단어는 코드로 오인 안 함

    def test_single_stock_inverse_in_main_list_ranks_first(self):
        # 단일종목 인버스(영숫자코드)가 메인 목록에 있을 때, '이닉스' 부분문자열·광역 인버스보다 위로.
        stock_rows = [
            {"code": "000660", "name": "SK하이닉스", "market": "0"},
            {"code": "452400", "name": "이닉스", "market": "0"},
            {"code": "114800", "name": "KODEX 인버스", "market": "0"},
            {"code": "0197X0", "name": "SOL SK하이닉스선물단일종목인버스2X", "market": "0"},
        ]
        with patch("src.kr.search_router.fetch_kiwoom_stock_list", return_value=stock_rows), patch(
            "src.kr.search_router.fetch_kiwoom_etf_list", return_value=[]
        ):
            route = resolve_search_route("하이닉스 인버스", use_live_lookup=True, use_llm_router=False)
        self.assertEqual(route["candidates"][0]["code"], "0197X0")
        self.assertEqual(route["symbols"][0], "0197X0")
        self.assertNotEqual(route["candidates"][0]["code"], "452400")  # 부분문자열 오매칭 아님

    def test_category_etf_query_prefers_themed_etf_over_substring_garbage(self):
        # "반도체 ETF": 'etf'는 타입어 → 이름 매칭 제외. '미국ETF산업'(etf substring) 오매칭 차단,
        # 실제 ETF 상품을 일반 주식보다 위로.
        stock_rows = [
            {"code": "042700", "name": "한미반도체", "market": "0", "product": False},
            {"code": "091160", "name": "KODEX 반도체", "market": "0", "product": True},
            {"code": "0000A0", "name": "KODEX 미국ETF산업Top10 Indxx", "market": "0", "product": True},
        ]
        with patch("src.kr.search_router.fetch_kiwoom_stock_list", return_value=stock_rows), patch(
            "src.kr.search_router.fetch_kiwoom_etf_list", return_value=[]
        ):
            route = resolve_search_route("반도체 ETF", use_live_lookup=True, use_llm_router=False)
        codes = [c.get("code") for c in route["candidates"]]
        self.assertEqual(route["candidates"][0]["code"], "091160")  # KODEX 반도체
        self.assertNotIn("0000A0", codes)  # 미국ETF산업 오매칭 없음

    def test_gobbeoseu_maps_to_two_times_inverse(self):
        # 곱버스 = 인버스 2X. 상품명에 '곱버스'가 없어도 인버스+2X 상품을 찾는다.
        stock_rows = [
            {"code": "252670", "name": "KODEX 200선물인버스2X", "market": "0", "product": True},
            {"code": "000660", "name": "SK하이닉스", "market": "0", "product": False},
        ]
        with patch("src.kr.search_router.fetch_kiwoom_stock_list", return_value=stock_rows), patch(
            "src.kr.search_router.fetch_kiwoom_etf_list", return_value=[]
        ):
            route = resolve_search_route("곱버스", use_live_lookup=True, use_llm_router=False)
        self.assertEqual(route["candidates"][0]["code"], "252670")

    def test_normalize_stock_row_flags_etf_etn_products(self):
        from src.kr.search_router import _normalize_stock_row
        self.assertTrue(_normalize_stock_row({"code": "0197X0", "name": "SOL ...", "marketName": "ETF"})["product"])
        self.assertTrue(_normalize_stock_row({"code": "500061", "name": "신한 ... ETN", "marketName": "ETN"})["product"])
        self.assertFalse(_normalize_stock_row({"code": "005930", "name": "삼성전자", "marketName": "거래소"})["product"])

    def test_plain_stock_query_does_not_fetch_etf_list(self):
        # 일반 종목 검색에선 ETF 목록을 불러오지 않는다(성능/동작 보존).
        stock_rows = [{"code": "000660", "name": "SK하이닉스", "market": "0"}]
        with patch("src.kr.search_router.fetch_kiwoom_stock_list", return_value=stock_rows), patch(
            "src.kr.search_router.fetch_kiwoom_etf_list", return_value=[]
        ) as etf:
            route = resolve_search_route("하이닉스", use_live_lookup=True, use_llm_router=False)

        etf.assert_not_called()
        self.assertEqual(route["symbols"], ["000660"])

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

    def test_llm_router_drops_hallucinated_code_outside_candidates(self):
        # LLM이 영숫자 코드 0197X0를 019790으로 변형(환각)하면 폐기하고 결정적 폴백을 쓰게 한다.
        warnings: list[str] = []
        with patch("src.kr.search_router._llm_router_command", return_value=(["codex"], False)), patch(
            "src.kr.search_router.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout='{"mode":"krx_agent_analyze","symbols":["019790"],"reason":"ok"}', stderr=""),
        ):
            result = _call_llm_router("하이닉스 인버스", [{"code": "0197X0", "name": "SOL SK하이닉스선물단일종목인버스2X"}], warnings=warnings)
        self.assertIsNone(result)  # 환각 → None → 폴백
        self.assertIn("LLM 라우터가 후보 밖 코드를 반환해 기본 검색 매칭 사용", warnings)

    def test_llm_router_keeps_alphanumeric_candidate_code(self):
        # 후보의 영숫자 코드(0197X0)를 그대로 반환하면 정상 수용.
        with patch("src.kr.search_router._llm_router_command", return_value=(["codex"], False)), patch(
            "src.kr.search_router.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout='{"mode":"krx_agent_analyze","symbols":["0197X0"],"reason":"ok"}', stderr=""),
        ):
            result = _call_llm_router("하이닉스 인버스", [{"code": "0197X0", "name": "SOL SK하이닉스선물단일종목인버스2X"}])
        self.assertIsNotNone(result)
        self.assertEqual(result["symbols"], ["0197X0"])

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

    def test_llm_router_sends_utf8_stdin_for_korean_queries(self):
        captured_kwargs = {}

        def fake_run(*args, **kwargs):
            captured_kwargs.update(kwargs)
            return SimpleNamespace(
                returncode=0,
                stdout='{"mode":"krx_agent_analyze","symbols":["005930"],"reason":"ok"}',
                stderr="",
            )

        with patch("src.kr.search_router._llm_router_command", return_value=(["codex"], False)), patch(
            "src.kr.search_router.subprocess.run",
            side_effect=fake_run,
        ):
            result = _call_llm_router("삼성", [{"code": "005930", "name": "삼성전자"}])

        if result is None:
            self.fail("LLM router returned no decision")
        self.assertEqual(result["symbols"], ["005930"])
        self.assertEqual(captured_kwargs.get("encoding"), "utf-8")

    def test_llm_router_failure_fallback_keeps_short_common_alias(self):
        rows = [
            {"code": "000810", "name": "삼성화재", "market": "0"},
            {"code": "005930", "name": "삼성전자", "market": "0"},
            {"code": "009150", "name": "삼성전기", "market": "0"},
        ]
        with patch("src.kr.search_router.fetch_kiwoom_stock_list", return_value=rows), patch(
            "src.kr.search_router._call_llm_router",
            return_value=None,
        ) as llm:
            route = resolve_search_route("삼성", use_live_lookup=True, use_llm_router=True)

        candidates = llm.call_args.args[1]
        self.assertNotIn("alias", {item.get("source") for item in candidates})
        self.assertEqual(route["symbols"], ["005930"])
        self.assertEqual(route["method"], "alias")
        self.assertEqual(route["candidates"][0]["name"], "삼성전자")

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
