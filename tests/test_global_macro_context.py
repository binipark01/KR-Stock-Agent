from __future__ import annotations

import json
from unittest.mock import Mock, patch

from kr_trading_agents_ext.adapters import build_evidence_from_sources
from kr_trading_agents_ext.evidence_normalizer import normalize_evidence
from src.kr.market.global_context import build_global_macro_context, fetch_yahoo_macro_quote


def test_build_global_macro_context_normalizes_major_inputs():
    raw = {
        "NQ=F": {"price": 18200.0, "previous_close": 18000.0, "currency": "USD"},
        "^IXIC": {"price": 101.0, "previous_close": 100.0, "currency": "USD"},
        "SPY": {"price": 201.0, "previous_close": 200.0, "currency": "USD"},
        "^DJI": {"price": 300.0, "previous_close": 300.0, "currency": "USD"},
        "SOXX": {"price": 153.0, "previous_close": 150.0, "currency": "USD"},
        "KRW=X": {"price": 1340.0, "previous_close": 1350.0, "currency": "KRW"},
        "^TNX": {"price": 4.55, "previous_close": 4.50},
        "CL=F": {"price": 79.0, "previous_close": 80.0, "currency": "USD"},
        "^VIX": {"price": 15.0, "previous_close": 16.0},
    }

    context = build_global_macro_context(lambda symbol: raw.get(symbol), collected_at="2026-05-29T09:00:00+09:00")

    assert context["mode"] == "global_macro_context"
    assert context["macro_regime"] == "risk_on"
    assert context["instruments"]["nasdaq_futures"]["change_pct"] == 1.1111
    assert context["instruments"]["nasdaq"]["change_pct"] == 1.0
    assert context["instruments"]["sox"]["change_pct"] == 2.0
    assert context["instruments"]["usdkrw"]["change_pct"] == -0.7407
    assert context["groups"]["us_equity"]["with_change_pct"] == 4
    assert not context["warnings"]


def test_global_macro_context_flows_into_normalized_evidence():
    macro_context = build_global_macro_context(
        lambda symbol: {
            "^IXIC": {"price": 101.0, "previous_close": 100.0},
            "KRW=X": {"price": 1340.0, "previous_close": 1350.0},
            "^VIX": {"price": 15.0, "previous_close": 16.0},
        }.get(symbol),
        collected_at="2026-05-29T09:00:00+09:00",
    )

    evidence = build_evidence_from_sources(
        {
            "symbol": "005930",
            "name": "삼성전자",
            "global_macro_context": macro_context,
            "technical": {"pct_change": 1.2},
        },
        {},
    )

    assert evidence is not None
    normalized = normalize_evidence(evidence)
    fact_ids = {item["id"] for item in normalized["facts"]}

    assert "global_macro.regime" in fact_ids
    assert "global_macro.nasdaq.change_pct" in fact_ids
    assert "global_macro.usdkrw.price" in fact_ids
    assert "global_macro_context" not in normalized["missing"]
    assert normalized["raw_sections"]["global_macro_context"]["macro_regime"] == "risk_on"
    assert "global:macro_context" in normalized["source_trace"]


def test_yahoo_macro_quote_uses_intraday_include_prepost_chart():
    payload = {
        "chart": {
            "result": [
                {
                    "meta": {
                        "currency": "USD",
                        "exchangeName": "NYQ",
                        "regularMarketPrice": 64.98,
                        "chartPreviousClose": 76.46,
                        "regularMarketTime": 1777492802,
                        "marketState": "PRE",
                    },
                    "timestamp": list(range(1777550800, 1777550800 + 16 * 60, 60)),
                    "indicators": {
                        "quote": [
                            {
                                "close": [64.8, 64.9, 65.0, 65.1, 65.2, 65.3, 65.4, 65.5, 65.6, 65.7, 65.8, 65.9, 66.0, 66.02, 66.05, 66.1],
                                "volume": [100] * 16,
                            }
                        ]
                    },
                }
            ],
            "error": None,
        }
    }
    response = Mock()
    response.read.return_value = json.dumps(payload).encode("utf-8")
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)

    seen_urls: list[str] = []

    def fake_urlopen(request, timeout=0):
        seen_urls.append(request.full_url)
        return response

    with patch("src.kr.market.global_context.urlopen", side_effect=fake_urlopen):
        quote = fetch_yahoo_macro_quote("OKLO")

    assert quote is not None
    assert "interval=1m" in seen_urls[0]
    assert "includePrePost=true" in seen_urls[0]
    assert quote["source"] == "yahoo_chart_quote"
    assert quote["price"] == 66.1
    assert round(quote["change_pct"], 2) == 1.72
    assert quote["pct_change_1m"] == 0.08
    assert quote["session_label"] == "pre_market"
