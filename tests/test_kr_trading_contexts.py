from __future__ import annotations

from kr_trading_agents_ext.adapters import build_evidence_from_sources
from kr_trading_agents_ext.evidence_normalizer import build_feature_hints, normalize_evidence


def test_contexts_are_preserved_and_normalized_into_facts() -> None:
    evidence = build_evidence_from_sources(
        {
            "symbol": "005930",
            "name": "삼성전자",
            "technical": {"current_price": 80000, "change_pct": 2.5, "trading_value": 100_000_000_000},
            "market_context": {"indices": {"kospi": {"change_pct": 0.5}, "kosdaq": {"change_pct": 1.0}}},
            "news": [{"title": "삼성전자 공급계약 기대", "source": "fixture", "date": "20260528"}],
            "disclosure_context": {"status": "ok", "source": "fixture:dart", "risk_flags": ["전환사채: 전환청구권행사"], "latest_titles": ["전환청구권행사"], "blocker_count": 0},
            "liquidity_context": {"status": "ok", "source": "fixture:liquidity", "trading_value": 100_000_000_000, "spread_pct": 0.12, "bid_ask_ratio": 1.4, "executable_hint": "liquid"},
            "catalyst_context": {"status": "ok", "source": "fixture:catalyst", "sentiment_hint": "positive", "positive_keywords": ["공급계약"], "negative_keywords": ["전환사채"]},
            "fundamental_context": {"status": "ok", "source": "fixture:fundamental", "metrics": {"revenue": 1000, "operating_profit": 100, "net_income": 80, "per": 12.3, "pbr": 1.1}},
            "overhang_context": {"status": "ok", "source": "fixture:overhang", "flags": ["전환청구권행사"], "severity": "medium"},
            "relative_strength_context": {"status": "ok", "source": "fixture:relative", "symbol_change_pct": 2.5, "market_gap_pctp": 1.5, "flags": ["시장 대비 강함"]},
            "after_hours_context": {"status": "ok", "source": "fixture:after", "after_hours_change_pct": 0.8, "after_hours_volume": 10000},
            "memory_context": {"status": "ok", "source": "fixture:memory", "previous": {"final_action": "watch", "final_rating": "관망"}},
        }
    )

    assert evidence is not None
    normalized = normalize_evidence(evidence)
    fact_ids = {item["id"] for item in normalized["facts"]}

    assert evidence.related_stock_context["items"]
    assert any(item.get("symbol") == "000660" or item.get("code") == "000660" for item in evidence.related_stock_context["items"])
    assert normalized["raw_sections"]["disclosure_context"]["status"] == "ok"
    assert normalized["raw_sections"]["related_stock_context"]["items"]
    assert "related_stock.top_candidates" in fact_ids
    assert "liquidity.spread_pct" in fact_ids
    assert "catalyst.negative_keywords" in fact_ids
    assert "fundamental.operating_profit" in fact_ids
    assert "overhang.severity" in fact_ids
    assert "relative_strength.market_gap_pctp" in fact_ids
    assert "after_hours.change_pct" in fact_ids
    assert "memory.previous_rating" in fact_ids


def test_rule_reports_are_exposed_as_llm_hints() -> None:
    evidence = build_evidence_from_sources(
        {
            "symbol": "005930",
            "name": "삼성전자",
            "technical": {"current_price": 80000, "change_pct": 2.0, "trading_value": 50_000_000_000},
            "news": [{"title": "삼성전자 AI 반도체 공급계약", "source": "fixture"}],
        }
    )

    assert evidence is not None
    hints = build_feature_hints(evidence)

    assert hints["rule_reports"]
    assert hints["domain_contexts"]["catalyst"]["status"] in {"ok", "insufficient_inputs"}
    assert "related_stock" in hints["domain_contexts"]
    assert "flow" in hints["domain_checklists"]


def test_flow_inputs_context_only_normalizes_raw_actor_fields() -> None:
    evidence = build_evidence_from_sources(
        {
            "symbol": "005930",
            "name": "삼성전자",
            "symbol_flow": {
                "program_net_buy_qty": 210_000,
                "program_net_buy_amt": 12_000,
                "program_net_buy_amt_unit": "million_krw",
                "foreign_net_buy_qty": 160_000,
                "foreign_net_buy_amt": 8_000,
                "foreign_net_buy_amt_unit": "million_krw",
                "institution_net_buy_qty": -8_000,
                "institution_net_buy_amt": -200,
                "institution_net_buy_amt_unit": "million_krw",
                "individual_net_buy_qty": -362_000,
                "individual_net_buy_amt": -19_800,
                "individual_net_buy_amt_unit": "million_krw",
                "requested_date": "20260529",
                "flow_freshness": {
                    "program": {"time": "101500", "source": "ka90013", "data_date": "20260529"},
                    "foreign": {"time": "101500", "source": "ka10059", "data_date": "20260529"},
                    "institution": {"time": "101500", "source": "ka10059", "data_date": "20260529"},
                    "individual": {"time": "101500", "source": "ka10059", "data_date": "20260529"},
                },
            },
            "technical": {"current_price": 80_000, "change_pct": 3.2, "trading_value": 80_000_000_000, "volume": 1_000_000},
        }
    )

    assert evidence is not None
    normalized = normalize_evidence(evidence)
    fact_ids = {item["id"] for item in normalized["facts"]}
    flow_inputs = normalized["raw_sections"]["flow_inputs"]
    actors = {item["actor"]: item for item in flow_inputs["actors"]}

    assert "bias" not in flow_inputs
    assert "score" not in flow_inputs
    assert "aligned_buy_actors" not in flow_inputs
    assert actors["program"]["net_buy_side"] == "buy"
    assert actors["program"]["amount_million_krw"] == 12_000
    assert actors["program"]["trading_value_share_pct"] == 15.0
    assert actors["foreign"]["net_buy_side"] == "buy"
    assert actors["individual"]["net_buy_side"] == "sell"
    assert "flow.inputs.actor_count" in fact_ids

    hints = build_feature_hints(evidence)
    assert hints["flow_inputs"]["actors"][0]["actor"] == "program"
    assert "score" not in hints["flow_inputs"]
    assert hints["domain_contexts"]["flow_inputs"]["actors"]


def test_weekend_flow_date_gap_is_latest_completed_trading_day_context() -> None:
    evidence = build_evidence_from_sources(
        {
            "symbol": "005930",
            "name": "삼성전자",
            "collected_at": "2026-05-30T20:13:23+09:00",
            "symbol_flow": {
                "requested_date": "20260530",
                "program_net_buy_qty": 210_000,
                "program_net_buy_amt": 12_000,
                "program_net_buy_amt_unit": "million_krw",
                "foreign_net_buy_qty": -160_000,
                "foreign_net_buy_amt": -8_000,
                "foreign_net_buy_amt_unit": "million_krw",
                "flow_freshness": {
                    "program": {"source": "ka90013", "data_date": "20260529", "basis": "REST latest row"},
                    "foreign": {"source": "ka10059", "data_date": "20260529", "basis": "REST latest row"},
                },
                "data_dates": {"ka90013": "20260529", "ka10059": "20260529"},
            },
            "technical": {"current_price": 80_000, "change_pct": 1.2, "trading_value": 80_000_000_000},
        }
    )

    assert evidence is not None
    normalized = normalize_evidence(evidence)
    session_context = normalized["raw_sections"]["market_session_context"]
    flow_inputs = normalized["raw_sections"]["flow_inputs"]
    joined_notes = " ".join(flow_inputs["data_notes"])
    fact_ids = {item["id"] for item in normalized["facts"]}

    assert session_context["status"] == "non_trading_day"
    assert session_context["expected_flow_data_date"] == "20260529"
    assert session_context["flow_data_date_status"] == "latest_completed_trading_day_ok"
    assert session_context["acceptable_latest_completed_flow"] is True
    assert "data_date=20260529, requested_date=20260530" not in joined_notes
    assert "최신 완료 거래일" not in joined_notes
    assert "data.market_session_status" in fact_ids
    assert "data.flow_data_date_status" in fact_ids


def test_preopen_market_context_uses_latest_completed_reference_when_empty() -> None:
    evidence = build_evidence_from_sources(
        {
            "symbol": "090710",
            "name": "휴림로봇",
            "collected_at": "2026-06-02T02:16:56+09:00",
            "symbol_flow": {
                "requested_date": "20260602",
                "program_net_buy_qty": 704_986,
                "foreign_net_buy_qty": 934_506,
                "institution_net_buy_qty": -153_733,
                "individual_net_buy_qty": -776_529,
                "flow_freshness": {
                    "program": {"source": "ka90013", "data_date": "20260601", "basis": "latest completed row"},
                    "foreign": {"source": "ka10059", "data_date": "20260601", "basis": "latest completed row"},
                    "institution": {"source": "ka10059", "data_date": "20260601", "basis": "latest completed row"},
                    "individual": {"source": "ka10059", "data_date": "20260601", "basis": "latest completed row"},
                },
                "data_dates": {"ka90013": "20260601", "ka10059": "20260601"},
            },
            "technical": {"current_price": 11_170, "change_pct": 6.99, "minute_latest_label": "06/01 15:35"},
            "market_context": {},
            "after_hours_context": {},
        }
    )

    assert evidence is not None
    assert evidence.market_context["status"] == "latest_completed_fallback"
    assert evidence.market_context["session_status"] == "pre_open"
    assert evidence.market_context["data_date"] == "20260601"
    assert evidence.market_context["latest_completed_reference"]["price"] == 11_170
    assert evidence.after_hours_context["status"] == "latest_completed_regular_session_reference"
    assert evidence.after_hours_context["data_date"] == "20260601"
    assert "derived:latest_completed_market_context" in evidence.source_trace
    assert "derived:latest_completed_after_hours_context" in evidence.source_trace

    normalized = normalize_evidence(evidence)
    assert "market_context" not in normalized["missing"]
    assert "after_hours_context" not in normalized["missing"]
    assert normalized["raw_sections"]["market_context"]["status"] == "latest_completed_fallback"
    assert normalized["raw_sections"]["after_hours_context"]["status"] == "latest_completed_regular_session_reference"
