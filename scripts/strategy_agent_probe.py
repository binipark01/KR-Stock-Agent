from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kr_trading_agents_ext.llm_agents.strategy_probe import run_strategy_probe
from kr_trading_agents_ext.llm_client import CodexCLIClient


def main() -> int:
    parser = argparse.ArgumentParser(description="Run strategy specialist output quality probes.")
    parser.add_argument("--scenario", choices=("happy", "edge", "mixed"), required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--real", action="store_true", help="Use the configured Codex LLM client instead of deterministic fixture output.")
    args = parser.parse_args()

    client = CodexCLIClient.from_env() if bool(args.real) else None
    result = run_strategy_probe(str(args.scenario), client=client)
    output_path = Path(str(args.output))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    failures = result.get("failures") or []
    quality = result.get("quality") or {}
    print(
        f"scenario={result['scenario']} total_calls={result['total_calls']} "
        f"agent_count={result['agent_count']} quality_score={quality.get('score')} "
        f"quality_passed={quality.get('passed')} failures={len(failures)} output={output_path}"
    )
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
