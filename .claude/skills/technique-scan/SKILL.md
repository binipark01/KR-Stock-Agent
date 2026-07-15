---
name: technique-scan
description: 매매기법 하네스 오케스트레이터. 종목을 기법 관점으로 진단하거나 기법 조건에 맞는 후보를 스캔한다. 트리거 — "기법 진단/분석", "~를 종가베팅(돌파/수급/짝꿍/시세초입 등) 관점으로 봐줘", "오늘 돌파(수급/종가베팅) 후보 찾아/스캔해줘", "전체 기법으로 진단", "기법 진단 다시/재실행/업데이트/보완", "아까 판정 이전 결과 기반으로 개선". 단순 시세/수급 숫자 질문이나 웹 UI 코드 수정 작업에는 사용하지 말 것.
---

# 기법 스캔 오케스트레이터

매매기법 문서(docs/*.md) 기반 전문가 서브에이전트들을 조율한다.
**실행 모드: 서브 에이전트 하이브리드** (파이프라인 + Phase 2 팬아웃). 전문가 간 실시간 토론이 불필요하고 공유물(스냅샷·시황 게이트)은 파일로 전달되므로 팀 모드를 쓰지 않는다.

## Phase 0: 컨텍스트 확인 + 스냅샷 고정
1. 서버 확인: `curl -s http://127.0.0.1:18765/api/health` — 실패 시 `scripts/start_web_ui.ps1`로 기동(브라우저 금지).
2. 요청 파싱:
   - **진단 모드**: 종목이 지정됨 ("삼성전자 종가베팅 관점") → 종목 코드 확정(모호하면 `/api/huke-terminal?query=...`로 검색), 기법 목록 확정(미지정이면 현재 KST 세션에 맞는 기법을 `technique-analysis` 스킬의 `references/technique-map.md`에서 선별하고 사용자에게 목록 공지)
   - **스캔 모드**: 기법이 주어지고 종목이 없음 ("오늘 돌파 후보") → Phase 2 전에 후보 풀 압축 필요
3. 세션 판별 후 `_workspace/00_snapshot/snapshot_meta.md`에 기록:
   - 08:00~09:00 장전
   - 09:00~15:20 정규장
   - 15:20~15:30 마감동시호가
   - 15:30~16:00 장후
   - 16:00~익일08:00 시간외/프리마켓
   - 주말·공휴일 휴장
   - 세션 종속 기법(시가베팅·동시호가·종가베팅)이 트리거 밖이면 **사전 스크리닝 모드**로 명시하고 `관찰 대기` 체계를 사용한다.
4. `_workspace/` 확인:
   - 존재 + 부분 수정 요청("수급 판정만 다시") → 해당 전문가만 재호출(부분 재실행)
   - 존재 + 새 대상 → `_workspace_prev/`로 이동 후 새 실행
   - 없음 → `mkdir` 후 초기 실행
5. Phase 1 시작 전 핵심 데이터를 1회 조회해 `_workspace/00_snapshot/`에 저장한다.
   - `chart_daily.json` ← `/api/chart?symbol={code}&period=daily&daily_scope=1&chart_venue=krx&visible_count=300`
   - `flow_periods.json` ← `/api/flow-periods?codes={code}&basis=amount&program=1`
   - `supply_recent.json` ← `/api/supply/recent?symbol={code}`
   - `market_tick.json` ← `/api/market-chart/tick`
   - `market_turnover.json` ← `/api/market-turnover`
   - `huke_terminal.json` ← `/api/huke-terminal?live=1` (`live_status: refreshing`이면 1회 재조회 후 저장)
   - `theme_quotes_{테마}.json` ← `curl -s -G "http://127.0.0.1:18765/api/theme-quotes" --data-urlencode "theme={테마}"`
   - `snapshot_meta.md` ← 조회 시각(KST)·대상·세션 상태·미조회 사유

## Phase 1: 시황 게이트 (순차)
`market-context-analyst` 에이전트 정의(.claude/agents/market-context-analyst.md)를 읽어 Agent 도구로 스폰(`model: "opus"`). 프롬프트에 `_workspace/00_snapshot/` 경로를 전달한다. 산출물: `_workspace/01_market_gate.md`.

## Phase 2: 기법 판정 (팬아웃, 병렬)
- **스캔 모드 전처리** (오케스트레이터 본인이 수행): snapshot의 `huke_terminal.json`·수급·테마맵에서 기법의 1차 조건(technique-map의 핵심 API 축)으로 후보를 **최대 10종목**으로 압축. 압축 근거를 `_workspace/00_scan_pool.md`에 기록.
- **짝꿍 대상 규칙**: 짝꿍을 대장주로 진단 요청받으면 스냅샷 테마 데이터에서 같은 테마 2·3등주를 **진입 후보로 확장**해 전달한다. 대장=신호원, 후속주=진입 판정 대상. 후속주 특정 불가면 "대장 신호 판정만" 명시.
- `technique-specialist` 에이전트 정의를 읽고, 기법당 1개 인스턴스를 Agent 도구로 스폰:
  - 프롬프트에 포함: 에이전트 정의 전문 + 기법명/문서 경로 + 모드·대상(종목 또는 후보 풀) + `_workspace/00_snapshot/` 경로 + `_workspace/01_market_gate.md` 경로 + 출력 경로 `_workspace/02_{영문키}_verdict.md`
  - `model: "opus"`, `run_in_background: true`로 병렬. **동시 최대 4개** — 기법이 더 많으면 배치로 나눠 실행.
- 전원 완료 대기 후 verdict 파일 수집.

## Phase 3: 리스크 게이트 (순차)
`risk-gatekeeper` 스폰(`model: "opus"`). 입력: `_workspace/00_snapshot/` + `_workspace/` 전체. 산출물: `_workspace/03_risk_gate.md`.

## Phase 4: 종합 보고 (오케스트레이터 본인)
최종 보고 형식:
1. **결론 한 줄** (리스크 게이트 오버레이 반영 — 게이트 발동 시 "신규 진입 보류"가 최상단)
2. 시황 게이트 상태 + 근거 요약
3. 기법별 판정표: `기법 | 종목 | 판정 | 핵심 근거 1줄 | blocker`
4. 미확인 사항(UNKNOWN) 모음 — "다음 확인" 형태
5. 면책: 리서치·관찰용 판정이며 주문 지시가 아님
중간 파일(`_workspace/`)은 보존한다(감사 추적·부분 재실행용).

## 에러 핸들링
| 상황 | 처리 |
|---|---|
| 서버 기동 실패 | 즉시 중단, 사용자에게 보고 |
| 전문가 1명 실패 | 1회 재스폰, 재실패 시 해당 기법 누락으로 보고서에 명시 |
| 종목 코드 해석 불가 | 후보 목록 제시하고 사용자에게 확인 |
| 판정 상충(기법 간) | 정상 — 기법마다 관점이 다름. 삭제하지 말고 병기 |

## 테스트 시나리오
- 정상: "삼성전자 수급 매매 관점으로 진단해줘" → Phase 0~4, `_workspace/00_snapshot/` 생성, 판정표 1종목×1기법 + 게이트 2종
- 에러: 서버 미기동 상태에서 "돌파 후보 스캔" → Phase 0에서 기동 시도 → 실패 시 중단 보고
