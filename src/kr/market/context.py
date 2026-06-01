"""Kiwoom 기반 한국장 시장 컨텍스트 수집기.

주문/계좌 API를 호출하지 않고, 시장/업종 read-only TR만 사용한다.
macro_market_analyst가 종목 단독 데이터와 시장 전체 분위기를 분리해서
해석할 수 있도록 compact context를 만든다.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from ..kiwoom.collectors import TRCallResult, call_market_tr


MARKET_CONTEXT_SPECS: tuple[tuple[str, str, str], ...] = (
    ("sector_index", "ka20003", "전업종지수"),
    ("sector_investor", "ka10051", "업종별 투자자 순매수"),
    ("sector_program", "ka10010", "업종 프로그램"),
    ("market_investor", "ka10063", "장중 투자자별 매매"),
)


ROW_KEY_CANDIDATES: dict[str, tuple[str, ...]] = {
    "sector_index": (
        "all_stk_indx",
        "all_sector_index",
        "sector_index",
        "upjong_index",
        "업종지수",
        "list",
        "items",
        "output",
    ),
    "sector_investor": (
        "inds_invsr_netprps",
        "sector_investor",
        "upjong_investor",
        "업종별투자자",
        "list",
        "items",
        "output",
    ),
    "sector_program": (
        "inds_prm",
        "sector_program",
        "upjong_program",
        "업종프로그램",
        "list",
        "items",
        "output",
    ),
    "market_investor": (
        "opmr_invsr_trde",
        "market_investor",
        "investor_flow",
        "list",
        "items",
        "output",
    ),
}


def _first(row: Mapping[str, Any], keys: Iterable[str], default: Any = "") -> Any:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return value
    return default


def _to_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    text = str(value).strip().replace(",", "").replace("+", "").replace("%", "")
    try:
        return float(text)
    except ValueError:
        return None


def _to_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    text = str(value).strip().replace(",", "")
    sign = -1 if text.startswith("-") else 1
    text = text.replace("+", "").replace("-", "")
    try:
        return sign * int(float(text))
    except ValueError:
        return None


def _extract_rows(result: TRCallResult, section_key: str) -> list[Any]:
    if result.rows:
        return list(result.rows)
    for key in ROW_KEY_CANDIDATES.get(section_key, ()):
        value = result.data.get(key)
        if isinstance(value, list):
            return list(value)
    for value in result.data.values():
        if isinstance(value, list):
            return list(value)
    return []


def _normalize_index_row(row: Mapping[str, Any]) -> dict[str, Any]:
    name = str(
        _first(
            row,
            (
                "name",
                "index_name",
                "sector_name",
                "inds_nm",
                "upjong_nm",
                "stk_nm",
                "업종명",
                "지수명",
            ),
        )
    )
    return {
        "code": str(_first(row, ("code", "index_code", "sector_code", "inds_cd", "upjong_cd", "stk_cd", "업종코드"))),
        "name": name,
        "current": _to_float(_first(row, ("current", "index", "price", "cur_prc", "now_prc", "현재가", "지수"))),
        "change": _to_float(_first(row, ("change", "pred_pre", "chg", "전일대비"))),
        "change_pct": _to_float(_first(row, ("change_pct", "flu_rt", "chg_rt", "등락률"))),
        "volume": _to_int(_first(row, ("volume", "trde_qty", "거래량"))),
        "trading_value": _to_int(_first(row, ("trading_value", "trde_prica", "acc_trde_prica", "거래대금"))),
        "raw": dict(row),
    }


def _normalize_flow_row(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "code": str(_first(row, ("code", "sector_code", "inds_cd", "upjong_cd", "stk_cd", "업종코드"))),
        "name": str(_first(row, ("name", "sector_name", "inds_nm", "upjong_nm", "stk_nm", "업종명"))),
        "foreign": _to_int(_first(row, ("foreign", "for_netprps", "frgn_net_buy", "외국인"))),
        "institution": _to_int(_first(row, ("institution", "orgn_netprps", "inst_net_buy", "기관"))),
        "individual": _to_int(_first(row, ("individual", "indv_netprps", "개인"))),
        "program": _to_int(_first(row, ("program", "prm_netprps", "program_net_buy", "프로그램"))),
        "net_buy_amount": _to_int(_first(row, ("net_buy_amount", "netprps_amt", "순매수금액"))),
        "net_buy_quantity": _to_int(_first(row, ("net_buy_quantity", "netprps_qty", "순매수수량"))),
        "raw": dict(row),
    }


def _normalize_rows(section_key: str, rows: list[Any], limit: int) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for row in rows[:limit]:
        if not isinstance(row, Mapping):
            continue
        if section_key == "sector_index":
            normalized.append(_normalize_index_row(row))
        else:
            normalized.append(_normalize_flow_row(row))
    return normalized


def _section_from_result(section_key: str, label: str, result: TRCallResult, limit: int) -> dict[str, Any]:
    raw_rows = _extract_rows(result, section_key)
    rows = _normalize_rows(section_key, raw_rows, limit)
    status = result.status
    if result.return_code not in (None, 0, "0"):
        status = "error"
    elif not rows:
        status = "empty"
    return {
        "label": label,
        "api_id": result.api_id,
        "endpoint": result.endpoint,
        "status": status,
        "return_code": result.return_code,
        "return_msg": result.return_msg,
        "row_count": len(rows),
        "rows": rows,
        "collected_at": result.collected_at,
        "source": result.source,
        "env": result.env,
    }


def _index_key(row: Mapping[str, Any]) -> str:
    text = f"{row.get('code', '')} {row.get('name', '')}".lower()
    if "kosdaq" in text or "코스닥" in text or str(row.get("code")) in {"101", "201"}:
        return "kosdaq"
    if "kospi" in text or "코스피" in text or str(row.get("code")) in {"001", "100"}:
        return "kospi"
    return ""


def _pick_major_indices(rows: list[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    indices: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = _index_key(row)
        if key and key not in indices:
            indices[key] = {k: v for k, v in row.items() if k != "raw"}
    return indices


def _market_regime(indices: Mapping[str, Mapping[str, Any]]) -> str:
    changes = [v.get("change_pct") for v in indices.values() if isinstance(v.get("change_pct"), (int, float))]
    if not changes:
        return "unknown"
    avg = sum(float(item) for item in changes) / len(changes)
    if avg >= 1.0:
        return "risk_on"
    if avg <= -1.0:
        return "risk_off"
    return "mixed"


def build_krx_market_context(client: Any, *, limit: int = 20) -> dict[str, Any]:
    """한국장 전체 분위기/업종 흐름을 read-only TR로 수집한다."""

    sections: dict[str, dict[str, Any]] = {}
    source = "kiwoom"
    env = getattr(getattr(client, "config", None), "normalized_env", "unknown")
    base_url = getattr(getattr(client, "config", None), "rest_base_url", "")
    collected_at = ""
    warnings: list[str] = []

    for section_key, api_id, label in MARKET_CONTEXT_SPECS:
        try:
            result = call_market_tr(client, api_id)
            source = result.source
            env = result.env
            base_url = result.base_url
            collected_at = collected_at or result.collected_at
            sections[section_key] = _section_from_result(section_key, label, result, limit)
        except Exception as exc:  # pragma: no cover - 외부 API/환경 의존
            sections[section_key] = {
                "label": label,
                "api_id": api_id,
                "status": "unavailable",
                "rows": [],
                "row_count": 0,
                "error": type(exc).__name__,
                "error_message": str(exc),
            }
            warnings.append(f"{label} 수집 실패: {type(exc).__name__}: {exc}")

    index_rows = (sections.get("sector_index") or {}).get("rows") or []
    indices = _pick_major_indices(index_rows)
    return {
        "mode": "krx_market_context",
        "source": source,
        "env": env,
        "base_url": base_url,
        "collected_at": collected_at,
        "sections": sections,
        "indices": indices,
        "market_regime": _market_regime(indices),
        "warnings": warnings,
    }


__all__ = ["MARKET_CONTEXT_SPECS", "build_krx_market_context"]
