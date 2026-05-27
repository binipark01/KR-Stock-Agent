from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .adapters import build_live_evidence, evidence_from_json
from .formatters import result_to_dict, result_to_markdown
from .llm import maybe_enrich_with_llm
from .pipeline import run_analysis
from .schemas import AnalysisConfig
from .storage import save_result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="독립형 한국장 TradingAgents식 분석 파이프라인")
    parser.add_argument("--fixture", help="Evidence JSON 파일 경로")
    parser.add_argument("--symbol", help="라이브 원자료 수집 대상 6자리 종목코드")
    parser.add_argument("--live", action="store_true", help="기존 kr-stock-agent 수집기를 읽기 전용으로 호출")
    parser.add_argument("--json", action="store_true", help="JSON으로 출력")
    parser.add_argument("--save", action="store_true", help="data/reports 또는 --report-dir에 JSON/Markdown 저장")
    parser.add_argument("--report-dir", help="리포트 저장 폴더")
    parser.add_argument("--use-llm", action="store_true", help="환경변수로 설정한 외부 LLM 명령으로 재검토")
    parser.add_argument("--horizon", default="swing", help="매매 시간축: intraday/swing/position")
    parser.add_argument("--risk-profile", default="normal", help="위험 성향: conservative/normal/aggressive")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = AnalysisConfig(horizon=args.horizon, risk_profile=args.risk_profile)

    if args.fixture:
        evidence = evidence_from_json(args.fixture)
    elif args.live and args.symbol:
        evidence = build_live_evidence(args.symbol)
    else:
        print("--fixture 또는 --live --symbol 중 하나가 필요합니다.", file=sys.stderr)
        return 2

    result = run_analysis(evidence, config=config)
    if args.use_llm:
        result.llm_commentary = maybe_enrich_with_llm(result)
    paths = save_result(result, report_dir=args.report_dir, horizon=config.horizon) if args.save else {}
    if args.json:
        payload = result_to_dict(result)
        if paths:
            payload["report_paths"] = paths
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(result_to_markdown(result))
        if paths:
            print("저장 경로:")
            for key, path in paths.items():
                print(f"- {key}: {path}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
