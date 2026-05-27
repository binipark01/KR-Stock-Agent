import argparse
import json
from typing import Any

try:
    from .request_modes import infer_mode
    from .kr.mode_handlers import build_krx_mode_response
    from .kr.search_router import infer_query_symbols
except ImportError:
    from request_modes import infer_mode
    from kr.mode_handlers import build_krx_mode_response
    from kr.search_router import infer_query_symbols

KRX_SYMBOL_ALIASES = {
    "005930": ("삼성전자", "삼성"),
    "000660": ("SK하이닉스", "하이닉스"),
    "005380": ("현대차", "현대자동차"),
    "012330": ("현대모비스",),
    "000270": ("기아",),
}
KRX_MODES = ['krx_flow_snapshot', 'krx_flow_watch', 'krx_flow_rank_scan', 'krx_flow_rank_watch', 'krx_major_flow_watch', 'krx_theme_leader_scan', 'krx_session_flow_watch', 'krx_condition_scan', 'krx_symbol_flow_v2', 'krx_symbol_brief', 'krx_agent_brief', 'krx_agent_analyze', 'krx_agent_scan']

def parse_request_payload(raw_request: str) -> dict[str, Any]:
    text = raw_request.strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    return {"request": text}

def infer_symbols(request: str, provided_symbols: list[str] | None = None, *, use_live_lookup: bool = False) -> list[str]:
    return infer_query_symbols(request, provided_symbols=provided_symbols, use_live_lookup=use_live_lookup)

def build_response(request: str, runtime_context: dict | None = None, explicit_mode: str | None = None) -> dict[str, Any]:
    runtime_context = runtime_context or {}
    payload = parse_request_payload(request)
    request_text = str(payload.get("request") or request).strip() or "국장 수급 확인"
    requested_mode = explicit_mode or payload.get("mode")
    mode = infer_mode(request_text, explicit_mode=requested_mode)
    use_live_symbol_search = str(payload.get("use_live_symbol_search") or "").strip().lower() in {"1", "true", "yes", "y", "on"}
    symbols = infer_symbols(request_text, provided_symbols=payload.get("symbols"), use_live_lookup=use_live_symbol_search)
    if not requested_mode and symbols and mode == "krx_theme_leader_scan":
        mode = "krx_agent_analyze"
    response = build_krx_mode_response(mode, payload, runtime_context, request_text, symbols)
    if response is not None:
        return response
    response = build_krx_mode_response("krx_theme_leader_scan", payload, runtime_context, request_text, symbols)
    if response is not None:
        return response
    return {"summary":"KR stock agent: 지원 모드를 찾지 못했습니다.","focus":[f"mode={mode}",f"request={request_text}"],"next_actions":["국장/수급/테마/종목코드가 포함된 요청으로 다시 실행"]}

def main() -> None:
    parser = argparse.ArgumentParser(description="KR stock agent")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--context-json", default="{}")
    parser.add_argument("--mode", choices=KRX_MODES, default=None)
    parser.add_argument("request", nargs="*")
    args = parser.parse_args()
    request = " ".join(args.request).strip() or "국장 수급 확인"
    payload = build_response(request, runtime_context=json.loads(args.context_json), explicit_mode=args.mode)
    if args.as_json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(payload.get("summary", ""))
        for title, key in [("핵심 포인트", "focus"), ("다음 확인", "next_actions")]:
            items = payload.get(key) or []
            if items:
                print(title + ":")
                for item in items:
                    print(f"- {item}")

if __name__ == "__main__":
    main()
