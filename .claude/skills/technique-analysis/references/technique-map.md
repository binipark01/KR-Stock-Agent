# 문서 ↔ 기법 매핑

| 기법 | 문서 | 영문키 | 공격형(aggressive) | core_axis | 주 세션 | 핵심 API | 비고 |
|---|---|---|---|---|---|---|---|
| 돌파 매매 | docs/돌파_매매.md | breakout | O | chart | 정규장 | flow-periods, chart, huke-terminal | chart 축 FAIL이면 부적합 상한 |
| 수급 매매 | docs/수급_매매.md | flow | X | flow | 정규장 | flow-periods(핵심), theme-supply | 수급 3개 하위전략은 하위전략별 판정 행 사용 |
| 시세 초입 매매 | docs/시세_초입_매매.md | early_theme | O | catalyst | 정규장 | huke-terminal(테마맵), theme-quotes, theme-supply | 재료 축은 theme-quotes로 교차검증 |
| 짝꿍 매매 | docs/짝꿍_매매.md | pair | O | catalyst | 정규장 | huke-terminal(테마맵 대장/후속), theme-quotes | 대장·테마 구조가 core_axis. 대장은 신호원, 2·3등 후속주가 진입 후보 |
| 종가베팅 매매 | docs/종가베팅_매매.md | closing_bet | △(게이트 민감) | flow | 14:30~15:30 | flow-periods, chart, huke-terminal | 트리거 전은 관찰 대기 |
| 동시호가 매매 | docs/동시호가_매매.md | closing_auction | △ | execution | 15:20~15:30/장전 | chart, market-chart/tick | 일정은 references/calendar.md 우선. 트리거 전은 관찰 대기 |
| 시가 베팅·오전장 | docs/시가_베팅_오전장_매매.md | opening_bet | O | catalyst | 08:00~10:00 | chart, huke-terminal, market-chart/tick | 트리거 전은 관찰 대기 |
| 투매 잡기·해지 테마 | docs/투매_잡기_해지_테마_매매.md | rebound_hedge | X(역발상) | chart | 정규장 | chart(낙폭/RSI), flow-periods | 4개 하위전략별 blocker 스코프 분리 |
| 특수 이벤트·상황별 | docs/특수_이벤트_상황별_매매.md | event_timing | △ | catalyst | 이벤트 캘린더 | huke-terminal, chart, calendar | 일정은 references/calendar.md 우선. 캘린더로 확인 안 되는 이벤트는 verdict 상한 관찰 |
| (게이트) 포지션 관리·금지 | docs/포지션_관리_금지_매매.md | risk_gate | — | sentiment | 상시 | risk-gatekeeper 전용 | |
| (수치 기준) 만쥬 룰 | docs/manjoo_strategy_rules.md | numeric_source | — | sentiment | 상시 | 시황 게이트·광기 필터 출처 | |

- `aggressive: O` = 시황 게이트 defensive/frozen/neutral-guarded 시 verdict 상한 "관찰". `△` = 게이트 frozen 또는 세션/이벤트 조건 충족 시만 상한.
- **재료(catalyst) 축 데이터 소스**: 전용 뉴스 API가 없다. `/api/huke-terminal`의 테마맵(테마 강도·거래대금 집중·소속 테마 등락)과 discovery 후보 신호로 정황 판정하고, `theme-quotes` verified 값으로 교차검증한다. 그것으로 부족하면 재료 축은 `UNKNOWN(구조형)`이 정상이다 — 가격 움직임에서 재료를 역추정해 PASS를 만들지 마라.
- 세션 시간대와 현재 시각이 맞지 않으면(예: 오전에 종가베팅 진단) 판정은 사전 스크리닝이며 "관찰 대기"를 사용한다.
- 새 기법 문서가 추가되면 이 표에 한 줄 추가하면 된다 (하네스 코드는 무수정).
