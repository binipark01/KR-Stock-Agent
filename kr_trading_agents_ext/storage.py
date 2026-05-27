from __future__ import annotations

import json
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from .formatters import result_to_dict, result_to_markdown
from .pipeline import run_analysis
from .schemas import AnalysisConfig, AnalysisResult, EvidenceBundle

KST = timezone(timedelta(hours=9))
DEFAULT_REPORT_DIR = Path(__file__).resolve().parents[1] / "data" / "reports" / "kr_trading_agents_ext"


def _safe_part(value: str | None, fallback: str = "unknown") -> str:
    text = str(value or fallback)
    text = re.sub(r"[^0-9A-Za-z가-힣._-]+", "_", text).strip("_")
    return text or fallback


def today_kst() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d")


def report_stem(symbol: str, as_of_date: str | None = None, horizon: str | None = None) -> str:
    return "_".join([
        _safe_part(symbol),
        _safe_part(as_of_date or today_kst()),
        _safe_part(horizon or "default"),
    ])


def save_result(
    result: AnalysisResult,
    *,
    report_dir: str | Path | None = None,
    horizon: str | None = None,
) -> dict[str, str]:
    root = Path(report_dir) if report_dir else DEFAULT_REPORT_DIR
    root.mkdir(parents=True, exist_ok=True)
    stem = report_stem(result.evidence.symbol, result.evidence.as_of_date, horizon)
    json_path = root / f"{stem}.json"
    md_path = root / f"{stem}.md"
    json_path.write_text(json.dumps(result_to_dict(result), ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(result_to_markdown(result), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}


def load_cached_result(
    symbol: str,
    *,
    as_of_date: str | None = None,
    horizon: str | None = None,
    report_dir: str | Path | None = None,
) -> dict[str, Any] | None:
    root = Path(report_dir) if report_dir else DEFAULT_REPORT_DIR
    path = root / f"{report_stem(symbol, as_of_date, horizon)}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8-sig"))


def run_save_and_format(
    evidence: EvidenceBundle,
    *,
    config: AnalysisConfig | None = None,
    save: bool = False,
    report_dir: str | Path | None = None,
) -> tuple[AnalysisResult, str, dict[str, str]]:
    config = config or AnalysisConfig()
    result = run_analysis(evidence, config=config)
    markdown = result_to_markdown(result)
    paths = save_result(result, report_dir=report_dir, horizon=config.horizon) if save else {}
    return result, markdown, paths
