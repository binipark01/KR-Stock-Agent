from __future__ import annotations

from src.kr.disclosure.opendart import build_opendart_context, summarize_disclosures, summarize_financial_rows


def test_summarize_disclosures_classifies_blockers_and_overhang() -> None:
    summary = summarize_disclosures(
        [
            {"report_nm": "주요사항보고서(유상증자결정)", "rcept_dt": "20260528", "rcept_no": "1"},
            {"report_nm": "전환청구권행사", "rcept_dt": "20260527", "rcept_no": "2"},
            {"report_nm": "단일판매ㆍ공급계약체결", "rcept_dt": "20260526", "rcept_no": "3"},
            {"report_nm": "감사의견거절", "rcept_dt": "20260525", "rcept_no": "4"},
        ]
    )

    assert summary["status"] == "ok"
    assert summary["blocker_count"] == 1
    assert any("유상증자" in flag for flag in summary["risk_flags"])
    assert any("공급계약" in item for item in summary["catalysts"])
    assert len(summary["overhang_events"]) >= 2


def test_summarize_financial_rows_extracts_core_metrics() -> None:
    summary = summarize_financial_rows(
        [
            {"account_nm": "매출액", "thstrm_amount": "1,000"},
            {"account_nm": "영업이익", "thstrm_amount": "100"},
            {"account_nm": "당기순이익", "thstrm_amount": "80"},
            {"account_nm": "부채총계", "thstrm_amount": "400"},
            {"account_nm": "자본총계", "thstrm_amount": "200"},
        ]
    )

    assert summary["status"] == "ok"
    assert summary["metrics"]["revenue"] == 1000
    assert summary["metrics"]["operating_profit"] == 100
    assert summary["metrics"]["net_income"] == 80
    assert summary["debt_ratio_pct"] == 200


def test_build_opendart_context_without_key_is_safe(monkeypatch) -> None:
    monkeypatch.delenv("OPENDART_API_KEY", raising=False)
    monkeypatch.delenv("DART_API_KEY", raising=False)

    context = build_opendart_context("005930", name="삼성전자")

    assert context["status"] == "api_key_missing"
    assert context["disclosure_context"]["status"] == "api_key_missing"
    assert context["fundamental_context"]["metrics"] == {}
