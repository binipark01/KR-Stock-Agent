---
name: market-data-api
description: KR Stock Agent 로컬 웹서버(127.0.0.1:18765) API로 시세·수급·테마·차트 실데이터를 조회하는 방법. 종목 데이터가 필요한 모든 분석 작업(기법 판정, 시황 게이트, 리스크 심사, 후보 스캔)에서 반드시 이 스킬의 엔드포인트 맵과 단위 규칙을 따를 것. 데이터를 추측하거나 외부 소스로 대체하지 말 것.
---

# 로컬 시장 데이터 API

## 서버 확인 (모든 작업의 첫 단계)
```bash
curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:18765/api/health
```
- 200이 아니면: `powershell -ExecutionPolicy Bypass -File D:/Agents/kr-stock-agent/scripts/start_web_ui.ps1` 로 기동 후 재확인(약 6초 대기). 그래도 실패면 작업을 중단하고 보고한다.
- **절대 브라우저를 열지 않는다.** curl로만 조회한다.

## 엔드포인트 맵

| 목적 | 호출 | 비고 |
|---|---|---|
| 터미널 종합(수급 순위·테마맵·발굴) | `GET /api/huke-terminal?query=&live=1` | `live_status: refreshing`이면 1회 재조회 후 사용. `flow.rows[]`는 시드 혼입 가능성이 있으므로 `latest`·가격을 chart 종가와 대조하고, 어긋나면 정성 신호(badge/side)만 사용한다. ETF 포함은 `&etf=1` |
| 종목별 기간 수급(핵심) | `GET /api/flow-periods?codes=005930,000660&basis=amount` | 기간 1d/5d/20d/60d/120d별 투자자(foreign/institution/individual/pension) 순매수 + `streaks`(기간 무관 현재 연속일) + `ratios`(수급비율%). `&program=1`은 느리고 최신일 1d program이 0으로 올 수 있으므로 최신 프로그램 방향은 `/api/supply/recent?symbol=005930` 병행 확인 |
| 테마 소속 종목 수급 | `GET /api/theme-supply?theme=반도체` | Git Bash/Windows에서는 `curl -s -G "http://127.0.0.1:18765/api/theme-supply" --data-urlencode "theme=반도체"` 사용. 모르는 테마는 JSON 에러와 `available` 목록 |
| 테마 시세 | `GET /api/theme-quotes?theme=반도체` / `GET /api/theme-quotes/batch?themes=a,b` | 필드: 등락률 `pct`, 가격 `price`, 거래대금 `amount`(억원), 시총 `marketCap`. 한글 theme는 `--data-urlencode` 권장 |
| 종목 차트 | `GET /api/chart?symbol=005930&period=daily&daily_scope=1&minute_scope=5&chart_venue=krx&visible_count=300` | top-level은 `chart`·`tick`·`warnings`. 캔들은 `chart.periods.{period}.candles`, 파생값은 **`chart.periods.{period}.summary`**. `day_range_position_pct`는 일봉 summary에만 있고 분봉은 null일 수 있음 |
| 지수 현재가 | `GET /api/market-chart/tick` | 코스피200·코스닥150·나스닥. `latest_time`이 현재 시각 대비 전일이면 "전일 배경"으로 라벨링하고 당일 지수처럼 취급하지 않는다 |
| 지수 차트 | `GET /api/market-chart?symbols=...&range=6mo` | |
| 시장 총거래대금 | `GET /api/market-turnover` | 서버는 원 단위(`unit: won`) 계약. 원자료가 없으면 `{available:false, reason:...}`로 확정 응답 |
| 시장/업종 수급 | `GET /api/industry-flow?period=1d` | **단위: 억원 (환산 금지)** |
| 최근 체결/수급 스냅샷 | `GET /api/supply/recent?symbol=005930` / `GET /api/supply/history?symbol=005930` | `code=`가 아니라 `symbol=`. `code=005930`은 오류 |
| 심층 LLM 분석(선택) | `POST /api/analyze` → `GET /api/analyze/job?job_id=...` | 느리고 LLM 비용 발생. 오케스트레이터가 명시 요청할 때만 |

## 소스 신뢰 위계 (상충 시 채택 규칙)

| 등급 | 소스 | 사용 |
| --- | --- | --- |
| 1 | chart candles·flow-periods(ka10059)·supply/recent(ka90013) 실측 시계열 | 정량 판정 근거 인용 가능 |
| 2 | theme-quotes / quote_status=`verified`(naver·toss) | 정량 판정 근거 인용 가능 |
| 3 (참고만) | huke theme_map treemap·flow row 중 seed/needs_quote/refreshing, rank_scan 시드 | 정성 신호만(테마 구성·badge). pct/amount 수치 인용 금지 |

- 동일 지표가 등급 다른 소스에서 **방향까지 상충**하면 무조건 상위 등급 채택 + 근거에 "하위 소스와 상충(시드 아티팩트 의심)" 명시.
- 테마 등락은 theme-quotes(등급 2) 우선, theme_map treemap(등급 3)은 교차검증 대상.

## 단위·해석 규칙 (실수 다발 지점 — 반드시 준수)
1. **industry-flow(ka10051) 금액 = 억원.** 추가 환산 금지 (키움 HTS [0797]과 동일 단위).
2. **flow-periods의 amounts(ka10059) = 백만원.** 억 표기하려면 ÷100. 응답의 `amount_unit` 필드를 확인하되, **null이면 백만원으로 간주**한다.
3. **chart candle `trading_value` = 백만원.** 예: 9,581,962백만 = 9.58조.
4. **theme-quotes `amount` = 억원.**
5. **연속일(streak)**: 부호가 방향(+매수/−매도), 절대값이 일수. 기간(1d 등)과 무관한 "현재 연속 흐름"이다.
6. **수급비율(ratio)** = 기간 순매수금액/거래대금×100 (%).
7. **모의 피드 주의**: Kiwoom 샌드박스라 절대 가격이 비현실적일 수 있다(예: 현대차 761,000원). **상대 비교·부호·비율은 유효**하므로 판정은 그것 기준으로 하고, 절대값이 이상하면 근거에 "모의 피드" 명시.
8. 종목 코드는 6자리. ETF/ETN 단축코드는 영숫자 6자리(예: 0197X0)도 유효.

## 조회 예시 (bash)
```bash
curl -s "http://127.0.0.1:18765/api/flow-periods?codes=005930&basis=amount" | python -c "import json,sys; d=json.load(sys.stdin); r=d['rows']['005930']; p=r['periods']['20d']; print(p['amounts'], p['streaks'], p['ratios'])"
curl -s -G "http://127.0.0.1:18765/api/theme-quotes" --data-urlencode "theme=반도체"
```
파이썬 후처리 시 `PYTHONIOENCODING=utf-8` 필수. `curl -o`로 저장한 JSON은 Python에서 `open(path, encoding='utf-8')`로 읽어 Windows cp949 함정을 피한다.
