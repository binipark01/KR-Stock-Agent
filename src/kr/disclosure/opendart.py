from __future__ import annotations

import json
import os
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

KST = timezone(timedelta(hours=9))
OPENDART_BASE = "https://opendart.fss.or.kr/api"
DEFAULT_CACHE = Path(__file__).resolve().parents[3] / "data" / "opendart_corp_codes.json"

Fetcher = Callable[[str, Mapping[str, Any] | None], Any]

DILUTION_KEYWORDS = ["유상증자", "무상증자", "증자", "신주", "증권신고서", "지분증권"]
CONVERTIBLE_KEYWORDS = ["전환사채", "CB", "신주인수권", "BW", "교환사채", "EB", "전환청구권", "전환가액"]
OVERHANG_KEYWORDS = ["보호예수", "의무보유", "전매제한", "대량보유", "주식등의대량보유", "임원ㆍ주요주주", "주요주주", "최대주주", "매도"]
BLOCKER_KEYWORDS = ["감사의견", "감사보고서", "의견거절", "한정", "거래정지", "상장폐지", "관리종목", "횡령", "배임", "소송", "회생", "파산", "불성실공시", "투자경고", "투자위험"]
POSITIVE_KEYWORDS = ["단일판매", "공급계약", "수주", "영업양수", "합병", "자기주식취득", "배당", "무상증자"]


def _now_kst() -> datetime:
    return datetime.now(KST)


def _api_key(value: str | None = None) -> str:
    return str(value or os.environ.get("OPENDART_API_KEY") or os.environ.get("DART_API_KEY") or "").strip()


def _default_fetch_json(url: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
    query = urlencode({k: v for k, v in (params or {}).items() if v not in (None, "")})
    full_url = f"{url}?{query}" if query else url
    req = Request(full_url, headers={"User-Agent": "kr-stock-agent/1.0"})
    with urlopen(req, timeout=12) as response:  # nosec - read-only public API
        raw = response.read()
    return json.loads(raw.decode("utf-8"))


def _default_fetch_bytes(url: str, params: Mapping[str, Any] | None = None) -> bytes:
    query = urlencode({k: v for k, v in (params or {}).items() if v not in (None, "")})
    full_url = f"{url}?{query}" if query else url
    req = Request(full_url, headers={"User-Agent": "kr-stock-agent/1.0"})
    with urlopen(req, timeout=20) as response:  # nosec - read-only public API
        return response.read()


def _load_cache(path: Path = DEFAULT_CACHE) -> dict[str, dict[str, str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    return {str(k): dict(v) for k, v in data.items() if isinstance(v, Mapping)} if isinstance(data, Mapping) else {}


def _write_cache(data: Mapping[str, Mapping[str, str]], path: Path = DEFAULT_CACHE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")


def _parse_corp_zip(raw: bytes) -> dict[str, dict[str, str]]:
    with zipfile.ZipFile(BytesIO(raw)) as zf:
        xml_name = next((name for name in zf.namelist() if name.lower().endswith(".xml")), zf.namelist()[0])
        xml_raw = zf.read(xml_name)
    root = ET.fromstring(xml_raw)
    mapping: dict[str, dict[str, str]] = {}
    for item in root.findall(".//list"):
        stock_code = (item.findtext("stock_code") or "").strip()
        if not stock_code:
            continue
        mapping[stock_code] = {
            "corp_code": (item.findtext("corp_code") or "").strip(),
            "corp_name": (item.findtext("corp_name") or "").strip(),
            "stock_code": stock_code,
            "modify_date": (item.findtext("modify_date") or "").strip(),
        }
    return mapping


def resolve_corp_code(symbol: str, *, api_key: str | None = None, cache_path: Path = DEFAULT_CACHE, fetch_bytes: Callable[[str, Mapping[str, Any] | None], bytes] | None = None) -> dict[str, Any]:
    code = str(symbol or "").strip()
    if not code:
        return {"status": "missing_symbol"}
    cached = _load_cache(cache_path)
    if code in cached:
        return {"status": "ok", "source": "opendart:corp_code_cache", **cached[code]}
    key = _api_key(api_key)
    if not key:
        return {"status": "api_key_missing", "source": "opendart:corp_code", "symbol": code}
    fetch = fetch_bytes or _default_fetch_bytes
    raw = fetch(f"{OPENDART_BASE}/corpCode.xml", {"crtfc_key": key})
    mapping = _parse_corp_zip(raw)
    if mapping:
        cached.update(mapping)
        _write_cache(cached, cache_path)
    item = mapping.get(code)
    if not item:
        return {"status": "corp_code_not_found", "source": "opendart:corp_code", "symbol": code}
    return {"status": "ok", "source": "opendart:corp_code_download", **item}


def _contains(text: str, keywords: list[str]) -> list[str]:
    lowered = text.lower()
    return [kw for kw in keywords if kw.lower() in lowered]


def classify_disclosure(title: str) -> dict[str, Any]:
    text = str(title or "")
    hits = {
        "blockers": _contains(text, BLOCKER_KEYWORDS),
        "dilution": _contains(text, DILUTION_KEYWORDS),
        "convertibles": _contains(text, CONVERTIBLE_KEYWORDS),
        "overhang": _contains(text, OVERHANG_KEYWORDS),
        "positive": _contains(text, POSITIVE_KEYWORDS),
    }
    severity = "low"
    if hits["blockers"]:
        severity = "high"
    elif hits["dilution"] or hits["convertibles"] or hits["overhang"]:
        severity = "medium"
    return {"title": text, "hits": hits, "severity": severity, "risk_count": sum(len(v) for k, v in hits.items() if k != "positive")}


def summarize_disclosures(items: list[Mapping[str, Any]], *, source: str = "opendart:list") -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    risk_flags: list[str] = []
    catalysts: list[str] = []
    overhang_events: list[dict[str, Any]] = []
    latest_titles: list[str] = []
    for item in items:
        title = str(item.get("report_nm") or item.get("title") or item.get("name") or "").strip()
        if not title:
            continue
        latest_titles.append(title)
        classified = classify_disclosure(title)
        row = {
            "report_nm": title,
            "rcept_dt": item.get("rcept_dt") or item.get("date"),
            "rcept_no": item.get("rcept_no"),
            "corp_name": item.get("corp_name"),
            "stock_code": item.get("stock_code"),
            "severity": classified["severity"],
            "hits": classified["hits"],
            "source": source,
        }
        rows.append(row)
        for bucket in ("blockers", "dilution", "convertibles"):
            for hit in classified["hits"].get(bucket) or []:
                risk_flags.append(f"{hit}: {title}")
        for hit in classified["hits"].get("positive") or []:
            catalysts.append(f"{hit}: {title}")
        if classified["hits"].get("overhang") or classified["hits"].get("convertibles") or classified["hits"].get("dilution"):
            overhang_events.append(row)
    return {
        "status": "ok" if rows else "no_disclosures",
        "source": source,
        "items": rows[:30],
        "latest_titles": latest_titles[:10],
        "risk_flags": list(dict.fromkeys(risk_flags))[:20],
        "catalysts": list(dict.fromkeys(catalysts))[:12],
        "overhang_events": overhang_events[:20],
        "blocker_count": sum(1 for row in rows if row.get("severity") == "high"),
        "medium_risk_count": sum(1 for row in rows if row.get("severity") == "medium"),
    }


def fetch_disclosure_list(symbol: str, *, corp_code: str, api_key: str, days: int = 180, fetch_json: Fetcher | None = None, today: datetime | None = None) -> dict[str, Any]:
    now = today or _now_kst()
    start = now - timedelta(days=days)
    fetch = fetch_json or _default_fetch_json
    data = fetch(
        f"{OPENDART_BASE}/list.json",
        {
            "crtfc_key": api_key,
            "corp_code": corp_code,
            "bgn_de": start.strftime("%Y%m%d"),
            "end_de": now.strftime("%Y%m%d"),
            "sort": "date",
            "sort_mth": "desc",
            "page_count": "100",
        },
    )
    items = data.get("list") if isinstance(data, Mapping) else []
    summary = summarize_disclosures([dict(item) for item in (items or []) if isinstance(item, Mapping)], source="opendart:list")
    summary.update({"api_status": data.get("status"), "api_message": data.get("message"), "symbol": symbol, "corp_code": corp_code, "lookback_days": days, "collected_at": now.isoformat(timespec="seconds")})
    if data.get("status") not in {"000", None} and not items:
        summary["status"] = "api_no_data_or_error"
    return summary


def _num(value: Any) -> float | None:
    if value in (None, ""):
        return None
    text = str(value).replace(",", "").replace(" ", "")
    try:
        return float(text)
    except ValueError:
        return None


def summarize_financial_rows(rows: list[Mapping[str, Any]], *, source: str = "opendart:fnlttSinglAcntAll") -> dict[str, Any]:
    wanted = {
        "매출액": "revenue",
        "영업수익": "revenue",
        "영업이익": "operating_profit",
        "당기순이익": "net_income",
        "분기순이익": "net_income",
        "자산총계": "assets",
        "부채총계": "liabilities",
        "자본총계": "equity",
    }
    metrics: dict[str, Any] = {}
    picked: list[dict[str, Any]] = []
    for row in rows:
        account = str(row.get("account_nm") or "")
        mapped = next((target for key, target in wanted.items() if key in account), None)
        if not mapped or mapped in metrics:
            continue
        value = _num(row.get("thstrm_amount"))
        metrics[mapped] = value if value is not None else row.get("thstrm_amount")
        picked.append({"account_nm": account, "metric": mapped, "amount": metrics[mapped], "fs_nm": row.get("fs_nm"), "sj_nm": row.get("sj_nm"), "ord": row.get("ord")})
    debt_ratio = None
    if isinstance(metrics.get("liabilities"), (int, float)) and isinstance(metrics.get("equity"), (int, float)) and metrics.get("equity"):
        debt_ratio = round(float(metrics["liabilities"]) / float(metrics["equity"]) * 100, 2)
    return {
        "status": "ok" if metrics else "no_financial_metrics",
        "source": source,
        "metrics": metrics,
        "picked_accounts": picked,
        "debt_ratio_pct": debt_ratio,
    }


def fetch_financial_summary(*, corp_code: str, api_key: str, year: int | None = None, reprt_code: str = "11011", fs_div: str = "CFS", fetch_json: Fetcher | None = None) -> dict[str, Any]:
    now = _now_kst()
    bsns_year = str(year or (now.year - 1))
    fetch = fetch_json or _default_fetch_json
    data = fetch(
        f"{OPENDART_BASE}/fnlttSinglAcntAll.json",
        {
            "crtfc_key": api_key,
            "corp_code": corp_code,
            "bsns_year": bsns_year,
            "reprt_code": reprt_code,
            "fs_div": fs_div,
        },
    )
    rows = [dict(item) for item in (data.get("list") or []) if isinstance(item, Mapping)] if isinstance(data, Mapping) else []
    summary = summarize_financial_rows(rows)
    summary.update({"api_status": data.get("status") if isinstance(data, Mapping) else None, "api_message": data.get("message") if isinstance(data, Mapping) else None, "corp_code": corp_code, "bsns_year": bsns_year, "reprt_code": reprt_code, "fs_div": fs_div, "collected_at": now.isoformat(timespec="seconds")})
    if isinstance(data, Mapping) and data.get("status") not in {"000", None} and not rows:
        summary["status"] = "api_no_data_or_error"
    return summary


def build_opendart_context(symbol: str, *, name: str | None = None, api_key: str | None = None, days: int = 180, include_financials: bool = True, cache_path: Path = DEFAULT_CACHE, fetch_json: Fetcher | None = None, fetch_bytes: Callable[[str, Mapping[str, Any] | None], bytes] | None = None) -> dict[str, Any]:
    key = _api_key(api_key)
    if not key:
        return {
            "status": "api_key_missing",
            "symbol": symbol,
            "name": name,
            "source": "opendart",
            "disclosure_context": {"status": "api_key_missing", "source": "opendart:list", "items": [], "risk_flags": [], "latest_titles": [], "notes": ["OPENDART_API_KEY 또는 DART_API_KEY가 있으면 최근 공시를 자동 수집"]},
            "fundamental_context": {"status": "api_key_missing", "source": "opendart:fnlttSinglAcntAll", "metrics": {}, "notes": ["DART API key가 있으면 최근 사업보고서 재무제표를 수집"]},
            "overhang_context": {"status": "api_key_missing", "source": "opendart:list", "events": [], "flags": []},
        }
    corp = resolve_corp_code(symbol, api_key=key, cache_path=cache_path, fetch_bytes=fetch_bytes)
    if corp.get("status") != "ok":
        return {"status": corp.get("status"), "symbol": symbol, "name": name, "corp_lookup": corp, "source": "opendart"}
    disclosure = fetch_disclosure_list(symbol, corp_code=str(corp.get("corp_code")), api_key=key, days=days, fetch_json=fetch_json)
    fundamental = fetch_financial_summary(corp_code=str(corp.get("corp_code")), api_key=key, fetch_json=fetch_json) if include_financials else {"status": "skipped", "metrics": {}}
    overhang = {
        "status": "ok" if disclosure.get("overhang_events") else "no_overhang_events",
        "source": disclosure.get("source"),
        "events": disclosure.get("overhang_events") or [],
        "flags": [flag for flag in disclosure.get("risk_flags") or [] if any(kw in flag for kw in [*OVERHANG_KEYWORDS, *CONVERTIBLE_KEYWORDS, *DILUTION_KEYWORDS])],
        "collected_at": disclosure.get("collected_at"),
    }
    return {
        "status": "ok",
        "symbol": symbol,
        "name": name or corp.get("corp_name"),
        "source": "opendart",
        "corp_lookup": corp,
        "disclosure_context": disclosure,
        "fundamental_context": fundamental,
        "overhang_context": overhang,
    }
