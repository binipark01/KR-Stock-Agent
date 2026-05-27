# kr_trading_agents_ext

기존 `kr-stock-agent` 코드를 수정하지 않고 새 폴더에 추가한 한국장용 TradingAgents식 분석 계층입니다.

## 목표

- 가격/수급은 Kiwoom SOR 기준 원자료로 묶고, 뉴스/테마/조건검색 원자료를 `EvidenceBundle`에 추가한다.
- 여러 분석 에이전트가 같은 원자료를 해석한다.
- Bull/Bear 토론, Research Manager, Trader, Risk Manager, Portfolio Manager 순서로 최종 리포트를 만든다.
- 주문 실행은 포함하지 않는다. 이 모듈은 리포트 전용이다.

## 현재 구현 범위

```text
kr_trading_agents_ext/
  adapters.py          # fixture/live evidence 생성
  schemas.py           # 상태/결과 dataclass
  pipeline.py          # 순차 에이전트 파이프라인
  formatters.py        # Markdown/JSON 변환
  cli.py               # 독립 실행 CLI
  analysts/            # flow/news/theme/condition/technical 분석
  researchers/         # bull/bear 케이스
  managers/            # research/risk/portfolio 판단
  trader.py            # 매매 시나리오
  strategies.py        # 국장 매매기법 15종 평가
  manjoo_strategies.py # 공개 자료 기반 단타 기준 평가
  fixtures/            # 샘플 원자료
  tests/               # 독립 테스트
```

## 구현된 매매기법

- 수급 추종
- 테마/대장주
- 거래대금 돌파
- 눌림목
- 장초반 시가 돌파
- 종가베팅
- 시간외 단일가
- VI 변동성
- 상한가 따라잡기
- 낙폭과대 반등
- 뉴스/공시 모멘텀
- 실적/컨센서스
- ETF/섹터 로테이션
- 호가/스캘핑
- 신규상장/공모주

## 단기 매매기법 매칭

공개로 확인 가능한 비법노트/도서 목차 기반 단기매매 원칙을 별도 신호로 평가한다. 이 신호는 주문 지시가 아니라 `EvidenceBundle` 원자료가 출처 기반 단기 매매 조건에 얼마나 맞는지 점수화한다.

- 종목선정 필터: 호가창 두께, 거래대금, 변동성, 테마 단서
- 시장상태/비중조절: 코스닥/시장 거래대금으로 공격·방어 강도 조절
- 장전 뉴스/관심종목: 08시 전후 뉴스·특징주·시간외 강세 확인
- 주도테마/당일 주도주: 하루~이틀 주도 테마와 상위권 종목
- 짝꿍매매: 대장주 20~29% 강세/상한가 진입과 2~3등 후속주 조건
- 상따/시간외 갭: 재료 첫날 대장주 상한가·시간외 강세
- 빠른호가/VI 실행환경: 체결량·VI 가격·실시간 차트·잔량 균형
- 돌파/라운드피겨: 전고점·라운드피겨 돌파와 거래대금
- 낙주/낙폭과대: 과매도 반등 후보와 타이트 손절
- 종가베팅: 고가권 종가, 수급 유지, 다음날 시초가 확인
- 신규상장 관심: 상장 초기 변동성과 거래대금
- 광기 필터: 과열 구간은 단타 전용으로 보유시간 제한

상세 근거와 필드 매핑은 `docs/manjoo_strategy_rules.md`에 정리했다.

## 실행 예시

저장소 루트에서:

```powershell
python -m kr_trading_agents_ext.cli --fixture kr_trading_agents_ext/fixtures/sample_evidence.json
```

JSON 출력:

```powershell
python -m kr_trading_agents_ext.cli --fixture kr_trading_agents_ext/fixtures/sample_evidence.json --json
```

저장:

```powershell
python -m kr_trading_agents_ext.cli --fixture kr_trading_agents_ext/fixtures/sample_evidence.json --save
```

기존 수집기를 읽기 전용으로 호출하는 실험 경로:

```powershell
python -m kr_trading_agents_ext.cli --live --symbol 005930
```

`--live`는 Kiwoom 가격/수급과 뉴스 수집 환경에 따라 실패할 수 있으며, 실패 내용은 `warnings`로 남기도록 설계했다.

## 기존 에이전트 mode 연결

이제 기존 `src.main.build_response()`에서도 새 mode를 사용할 수 있다.

```powershell
python -m src.main --mode krx_agent_analyze --json "{`"symbols`":[`"005930`"]}"
```

외부 API 없이 이미 모아둔 원자료로 실행:

```powershell
python -m src.main --json "{`"mode`":`"krx_agent_analyze`",`"evidence`":{...}}"
```

후보 스캔:

```powershell
python -m src.main --mode krx_agent_scan --json "{`"trade_candidates`":[...]}"
```

## 선택적 LLM 재검토

기본 파이프라인은 규칙 기반으로 항상 동작한다. 추가로 외부 LLM 재검토를 쓰려면:

```powershell
$env:KR_TRADING_AGENTS_USE_LLM="1"
$env:KR_TRADING_AGENTS_LLM_CMD="codex exec -"
python -m kr_trading_agents_ext.cli --fixture kr_trading_agents_ext/fixtures/sample_evidence.json --use-llm
```

LLM 실패는 치명 오류가 아니며 기본 결과는 유지된다.

## 기존 코드 영향 방지 원칙

- 기존 `src/` 파일을 수정하지 않는다.
- 기존 mode/router에 아직 연결하지 않는다.
- 라이브 호출은 `adapters.build_live_evidence()`를 명시적으로 호출할 때만 수행한다.
- 주문 API, 계좌 API, 실거래 기능은 포함하지 않는다.
- secret/token/appkey를 출력하지 않는다.

## 다음 구현 단계

1. `EvidenceBundle`에 실제 Kiwoom 응답 필드 매핑 보강
2. 기존 `src/kr/mode_handlers.py`에 연결하기 전, 이 폴더 안 테스트를 충분히 고정
3. 한글 깨짐 문자열 정리 후 mode/router 통합
4. 필요하면 LangGraph는 마지막 단계에서만 도입


