# LLM-first 국장 TradingAgents 구현 메모

작성일: 2026-05-27

## 기본 흐름

웹 UI/API의 종목 분석 기본 경로는 `analysis_engine="llm"`이다.

```text
검색어
→ LLM router
→ Kiwoom/Naver 원자료 수집
→ evidence_normalizer
→ LLM analyst team
→ bull/bear debate
→ research manager
→ trader
→ aggressive/neutral/conservative risk managers
→ portfolio manager
→ UI/Markdown
```

## 핵심 변경

- `kr_trading_agents_ext/llm_pipeline.py`: LLM-first agent graph 중심.
- `kr_trading_agents_ext/llm_client.py`: Codex CLI/테스트 fake client 공통 인터페이스.
- `kr_trading_agents_ext/llm_schemas.py`: structured output schema와 검증.
- `kr_trading_agents_ext/evidence_normalizer.py`: 원자료를 source_refs 가능한 fact/raw section으로 정리.
- `kr_trading_agents_ext/llm_agents/*`: agent별 prompt/task 호출.
- `kr_trading_agents_ext/mode_adapter.py`: `analysis_engine=llm`이면 `run_llm_analysis()` 사용, `legacy`면 기존 `run_analysis()` 사용.
- `src/web_ui.py`: `llm_trading_agents_result`를 우선 표시.

## 기존 rule 코드의 역할

기존 `strategies.py`, `manjoo_strategies.py`, `analysts/*.py`, `managers/*.py`는 기본 최종 판단자가 아니다.
LLM-first 경로에서는 `feature_hints`/체크리스트로만 들어가고, 핵심 근거·리스크·전략 판정·최종 판단은 LLM structured output에서 나온다.

## 실행 옵션

```powershell
$env:KIWOOM_ENV_FILE="D:\Agents\stock-research-agent\config\kiwoom.env"
$env:KR_TRADING_AGENTS_ANALYSIS_ENGINE="llm"
$env:KR_TRADING_AGENTS_LLM_MODEL="gpt-5.5"
$env:KR_STOCK_AGENT_LLM_ROUTER_MODEL="gpt-5.5"
$env:KR_TRADING_AGENTS_LLM_REASONING_EFFORT="low"
$env:KR_TRADING_AGENTS_LLM_SPEED="fast"
$env:KR_TRADING_AGENTS_LLM_TIMEOUT="180"
$env:KR_TRADING_AGENTS_LLM_MAX_WORKERS="6"
python -m src.web_ui
```

기본값은 `gpt-5.5`, `model_reasoning_effort=low`, `service_tier=priority(Fast)`, 동시실행 `6`이다. `gpt-5.3-codex-spark` quota가 소진되면 agent가 연쇄 실패할 수 있어 기본 모델에서는 제외했다.

legacy 비교가 필요할 때만:

```json
{"analysis_engine":"legacy"}
```

## 검증 결과

- 전체 테스트: `python -m pytest -q tests kr_trading_agents_ext	ests` → 113 passed.
- 실제 Kiwoom/Naver 삼성전기 `009150` 수집 성공.
- 실제 Codex CLI `flow_analyst` structured output 성공.
- 실제 전체 LLM graph smoke 성공:
  - trace 14 agents
  - final_action `watch`
  - final_rating `관망`
  - core evidence refs 존재
  - core risk refs/unknown 존재
  - strategy table 생성
