# HARNESS V2 ROADMAP — 매매기법 서브에이전트 하네스 완성도 업그레이드

이 문서는 구현 스펙이다. 풀 파이프라인 실측 테스트(에이전트 11개 실행, 마찰 보고 ~40건)에서 도출·확정됐다. §W1~§W4를 순서대로 그대로 구현한다. "구현 재량" 표기가 있는 곳만 재량.

배경 — 이 저장소에는 Claude Code 서브에이전트 하네스가 있다. 매매기법 문서(`docs/*_매매.md` 등)를 지식 원본, 로컬 웹서버(`127.0.0.1:18765`) API를 데이터 소스로 삼아 종목을 기법별로 판정한다. 구성:
- `.claude/agents/technique-specialist.md` — 기법 전문가 템플릿
- `.claude/agents/market-context-analyst.md` — 시황 게이트(favorable/neutral/defensive/frozen)
- `.claude/agents/risk-gatekeeper.md` — 무포지션/금지/광기 심사, 거부권
- `.claude/skills/technique-analysis/SKILL.md` (+ `references/technique-map.md`) — 판정 방법론
- `.claude/skills/market-data-api/SKILL.md` — API 사용법·단위 규칙
- `.claude/skills/technique-scan/SKILL.md` — 오케스트레이터
- `CLAUDE.md` — 하네스 포인터 + 변경 이력

---

## §0. 완성도 규칙 (전 작업 준수)

### §0-1 완성도
- stub·TODO·placeholder·"예시로 일부만" 금지. 각 §Wn의 명시 항목을 **하나도 빠짐없이** 구현한다.
- 규칙을 추가할 땐 규칙만 넣지 말고 그 규칙이 참조하는 표·경로·파일이 실제로 존재하게 만든다(끊긴 참조 금지).
- md 편집도 "완성"의 대상이다. 수정한 스킬/정의가 서로를 가리키는 경로·규칙 번호가 깨지면 미완성으로 본다.

### §0-2 스코프
- 각 §Wn의 "대상 파일"에 나열된 파일만 수정·생성한다. 그 외 파일 수정 금지.
- **`docs/*_매매.md` 와 `docs/manjoo_strategy_rules.md`(기법 지식 원본)는 절대 수정 금지.** 이 로드맵(`docs/HARNESS_V2_ROADMAP.md`)도 수정 금지(읽기 전용 스펙).
- git 커밋 금지. 브라우저 실행 금지.

### §0-3 무창작 + 증빙
- 기법 지식·수치를 창작하지 않는다. 이 문서에 명시된 규칙·수치만 반영한다.
- 모든 완료 주장은 **실동작 증빙**을 첨부한다. "동작할 것" "될 것"으로 대체 금지. 증빙 형식:
  - md 편집(§W1~§W3): §0-4의 grep 체크리스트 **실제 출력 원문**.
  - 백엔드(§W4): 수정 전/후 **curl 실응답 원문**(빈 응답→JSON 등 변화가 보이게), 서버 재시작 후 재조회 응답 원문, pytest 결과 **수치 원문**.

### §0-4 검증 (보고 전 전량 통과)
아래를 모두 실행하고 출력을 보고에 붙인다. 하나라도 실패면 보고하지 말고 고친다.

md 스테이지 grep 체크리스트(각 줄이 매치되어야 함):
```bash
grep -q "chart.periods" .claude/skills/market-data-api/SKILL.md
grep -q "symbol=005930" .claude/skills/market-data-api/SKILL.md
grep -q "소스 신뢰 위계" .claude/skills/market-data-api/SKILL.md
grep -q "관찰 대기" .claude/skills/technique-analysis/SKILL.md
grep -q "구조형" .claude/skills/technique-analysis/SKILL.md
grep -q "core_axis" .claude/skills/technique-analysis/references/technique-map.md
grep -q "00_snapshot" .claude/skills/technique-scan/SKILL.md
grep -q "00_snapshot" .claude/agents/technique-specialist.md
grep -q "neutral-guarded" .claude/agents/market-context-analyst.md
grep -q "3요소 AND" .claude/agents/risk-gatekeeper.md
test -f .claude/skills/technique-analysis/references/calendar.md
```
백엔드 스테이지:
```bash
PYTHONIOENCODING=utf-8 PYTHONPATH="src;." python -m pytest tests/test_web_ui.py tests/test_search_router.py -q   # 기존 122개 + 신규 전부 통과
curl -s -G "http://127.0.0.1:18765/api/theme-quotes" --data-urlencode "theme=반도체" | head -c 200
curl -s "http://127.0.0.1:18765/api/market-turnover" | head -c 300
```
셀프 리뷰: 수정한 모든 md를 다시 읽어 상호 참조(파일 경로·규칙 번호)가 깨지지 않았는지 확인. `SKILL.md` 본문이 500줄을 넘으면 세부를 `references/`로 분리한다.

### §0-5 환경
- 파이썬 실행·서브프로세스에 `PYTHONIOENCODING=utf-8` 필수(한국어 Windows cp949). 파일 읽기는 `open(path, encoding="utf-8")`.
- 서버 재시작은 §W4에서만: `powershell -ExecutionPolicy Bypass -File scripts/start_web_ui.ps1` 후 `curl http://127.0.0.1:18765/api/health` 200 확인.

---

## §W1. 데이터 신뢰 계층 — market-data-api 스킬 정오표 + 소스 위계

대상 파일: `.claude/skills/market-data-api/SKILL.md`

### §W1-1 실측 확인된 오류 정정 (전부 에이전트 실측 보고)
1. **chart 파생값 경로**: "응답 summary" → 정확히 **`응답루트.chart.periods.{period}.summary`** (candles는 `chart.periods.{period}.candles`). top-level엔 `chart`·`tick`·`warnings`만. `day_range_position_pct`는 일봉 summary에만 있고 분봉에선 null임 명시.
2. **supply/recent·supply/history 파라미터**: `?code=005930`은 오류("6자리 종목코드가 필요합니다"). 실제는 **`?symbol=005930`**. 표 예시 정정.
3. **theme-quotes 응답 필드명 표**: 등락률 `pct`, 가격 `price`, 거래대금 `amount`(억원), 시총 `marketCap`.
4. **단위표 확장**: chart candle `trading_value` = **백만원**(실측 교차검증: 삼성전자 9,581,962백만 = 9.58조). theme-quotes `amount` = **억원**. flow-periods `amount_unit: null → 백만원`(실측 재확인, 유지).
5. **program 1d 신뢰 불가**: `&program=1`의 1d program이 0으로 오는 경우 있음(실제 -1.95조인데 0). **"최신일 프로그램 방향은 `/api/supply/recent?symbol=`(ka90013) 병행 확인"** 규칙 추가.
6. **flow row 신선도 검증**: 6주 전 시드 혼입 가능(`latest: 2026.06.01`, 가격 362,500 vs 실제 296,000). **"flow row의 `latest`·가격을 chart 종가와 대조, 어긋나면 정성 신호(badge/side)만 사용"**.
7. **huke-terminal 워밍업**: 첫 호출 `live_status: fallback_seed/refreshing` 가능 → **"refreshing이면 1회 재조회"**.
8. **cp949 함정**: `curl -o` 저장 파일을 파이썬으로 읽을 때 `open(path, encoding='utf-8')` 필수 명시.
9. **프리마켓 시각 판별**: `market-chart/tick`의 `latest_time`을 현재 시각과 비교해 당일/전일 세션 판별(전일이면 "전일 배경" 라벨).

### §W1-2 소스 신뢰 위계 표 신설 (핵심 — 7개 에이전트 반복 신고)
새 섹션 "소스 신뢰 위계 (상충 시 채택 규칙)"으로 추가:

| 등급 | 소스 | 사용 |
| --- | --- | --- |
| 1 | chart candles·flow-periods(ka10059)·supply/recent(ka90013) 실측 시계열 | 정량 판정 근거 인용 가능 |
| 2 | theme-quotes / quote_status=`verified`(naver·toss) | 정량 판정 근거 인용 가능 |
| 3 (참고만) | huke theme_map treemap·flow row 중 seed/needs_quote/refreshing, rank_scan 시드 | 정성 신호만(테마 구성·badge). pct/amount 수치 인용 금지 |

규칙 2줄: "동일 지표가 등급 다른 소스에서 **방향까지 상충**하면 무조건 상위 등급 채택 + 근거에 '하위 소스와 상충(시드 아티팩트 의심)' 명시." / "테마 등락은 theme-quotes(등급 2) 우선, theme_map treemap(등급 3)은 교차검증 대상."

---

## §W2. 판정 프레임 v2 — technique-analysis 스킬

대상 파일: `.claude/skills/technique-analysis/SKILL.md`, `.claude/skills/technique-analysis/references/technique-map.md`, `.claude/skills/technique-analysis/references/calendar.md`(신규)

### §W2-1 verdict 상태 5종
기존 4종(적합/관찰/부적합/자료부족)에 **"관찰 대기(세션 미도래)"** 추가. 정의: "기법 트리거 시각(동시호가 15:20~30, 시가베팅 개장 직후 등)이 아직 안 와 당일 판정 원천 불가. 자료부족(데이터 실패)과 구분, 트리거 시각 이후 재실행 권고." verdict 규칙 0순위 삽입: "세션 종속 기법 + 트리거 세션 미도래 + 사전조건만 판정 가능 → 사전 스크리닝 결과에 '관찰 대기' 병기."

### §W2-2 UNKNOWN 4분류
§4 축별 판정에 세분화: **데이터형**(조회 실패), **구조형**(API 원천 미제공: 호가·체결강도·뉴스·이벤트 캘린더), **타이밍형**(세션 미도래로 아직 없는 값), **프로세스형**(손절 계획 등 트레이더 사전계획). verdict 표엔 `UNKNOWN(구조형)`처럼 유형 병기.

### §W2-3 자료부족 분모 + 핵심 축
§5 규칙 3 교체: "**데이터형 UNKNOWN**이 5축 롤업 기준 절반 이상 → 자료부족. 구조형·타이밍형·프로세스형은 분모 제외(미확인 사항에만 기재)." 규칙 3.5 신설: "**핵심 축(core_axis)**이 FAIL이면 다른 축 PASS와 무관하게 verdict 상한 '부적합'. 확인 가능한 핵심 조건이 명확히 FAIL이면 UNKNOWN 개수와 무관하게 부적합 가능."

`technique-map.md`에 **core_axis 열 추가**(값 그대로): 돌파=chart / 수급=flow / 시세초입=catalyst / 짝꿍=catalyst(대장·테마 구조) / 종가베팅=flow / 동시호가=execution / 시가베팅=catalyst / 투매잡기=chart / 특수이벤트=catalyst.

### §W2-4 hard blocker 스코프·모드
§2에 추가: (a) blocker **스코프** 구분 — 전역 vs 하위전략(투매잡기 "2차 투매 금지"는 신고가첫투매만 차단), 하위전략 스코프는 해당 하위전략 판정만 상한. (b) 진단(무포지션) 모드에선 **상태형 blocker**('개인 단독 수급' 등)만 발동, **행위형 blocker**(물타기·불타기·추격)는 '진입 시 경고'로만 표기. (c) 폴백: "명시 '금지/제외' 섹션이 없으면 '나쁜/피한다/손절/제외' 어휘 조건을 blocker로 승격"(수급_매매.md 대응).

### §W2-5 다중 서브전략 매트릭스
표준 verdict 스키마에 선택 섹션: "문서가 복수 독립 하위전략을 담으면(투매잡기 4·특수이벤트 6·수급 3) 종목 섹션에 **하위전략별 판정 행**(`하위전략 | 판정 | 근거`) 추가, 최상단은 '가장 유리한 하위전략 기준 + 어느 것인지 명시'로 롤업."

### §W2-6 게이트 연동
§5 규칙 2 확장: "게이트 defensive/frozen → 공격형 상한 '관찰'(유지). 게이트가 **neutral + 조건부 방어 권고**(neutral-guarded)여도 공격형 상한 '관찰' 적용." 규칙 신설: "**시황 축 위임** — sentiment 축은 게이트 파일 판정·근거를 상속 기재, 종목 단위 지수·시장 재판정 금지(이중판정 방지). 게이트의 신뢰도 플래그('모의 피드 의심' 등)도 상속 표기." verdict 예시 근거를 "20D 순매수액 +282억 / 현재 연속 +5일(기간 무관)"처럼 분리 표기로 수정(streak 오독 방지).

### §W2-7 이벤트 캘린더 최소본 (신규 파일)
`references/calendar.md` 신설, 규칙성 일정만: 옵션만기(매월 둘째 목) / 선물만기·쿼드러플위칭(3·6·9·12월 둘째 목) / 배당락(12월 결산 연말 배당락일 — 연도별 확인 필요 명시) / KOSPI200 정기 리밸런싱(6·12월 선물만기 부근 — 정확 날짜 확인 필요 명시). 상단에 "여기 없는 일정(실적 발표·단기과열 지정)은 UNKNOWN(구조형)이 정상". `technique-map.md`의 event_timing·동시호가 행 비고에 "일정은 references/calendar.md 우선" + "catalyst 축이 캘린더 의존인 기법은 캘린더로 확인 안 되는 이벤트에 verdict 상한 '관찰'" 추가.

---

## §W3. 오케스트레이터·에이전트 정의 v2

대상 파일: `.claude/skills/technique-scan/SKILL.md`, `.claude/agents/technique-specialist.md`, `.claude/agents/market-context-analyst.md`, `.claude/agents/risk-gatekeeper.md`, `CLAUDE.md`

### §W3-1 스냅샷 고정 프로토콜 (최우선 — 게이트키퍼가 데이터 드리프트 실측: 18분 새 close 296,000→291,000)
`technique-scan` Phase 0에 추가 — Phase 1 시작 전 오케스트레이터가 핵심 데이터를 **1회 조회해 `_workspace/00_snapshot/`에 저장**:
- `chart_daily.json` ← `/api/chart?symbol={code}&period=daily&daily_scope=1&chart_venue=krx&visible_count=300`
- `flow_periods.json` ← `/api/flow-periods?codes={code}&basis=amount&program=1`
- `supply_recent.json` ← `/api/supply/recent?symbol={code}`
- `market_tick.json` ← `/api/market-chart/tick`
- `huke_terminal.json` ← `/api/huke-terminal?live=1` (refreshing이면 1회 재조회 후 저장)
- `theme_quotes_{테마}.json` ← 대상 소속 테마 (§W4-1 인코딩 규약)
- `snapshot_meta.md` ← 조회 시각(KST)·대상·세션 상태

전문가·게이트 프롬프트에 스냅샷 경로 전달. `technique-specialist.md`·`market-context-analyst.md`·`risk-gatekeeper.md` 작업 원칙에 추가: "**스냅샷 우선** — `_workspace/00_snapshot/`이 있으면 1차 소스로 사용(전 에이전트 동일 데이터 보장), 없는 것만 API 직조회 + 조회 시각 명시."

### §W3-2 세션 인지
`technique-scan` Phase 0: 현재 KST로 세션 판별해 `snapshot_meta.md` 기록 + 전문가 주입. 세션표: 08:00~09:00 장전, 09:00~15:20 정규장, 15:20~15:30 마감동시호가, 15:30~16:00 장후, 16:00~익일08:00 시간외/프리마켓, 주말·공휴일 휴장. 세션 종속 기법(시가베팅·동시호가·종가베팅)이 트리거 밖이면 "**사전 스크리닝 모드** — 당일 진입 판정 불가, '관찰 대기' 체계(§W2-1) 사용" 프롬프트 명시.

### §W3-3 짝꿍 대상 규칙
`technique-scan` Phase 2: "짝꿍을 대장주로 진단 요청받으면 스냅샷 테마 데이터에서 같은 테마 2·3등주를 **진입 후보로 확장**해 전달(대장='신호원', 후속주='진입 판정 대상'). 후속주 특정 불가면 '대장 신호 판정만' 명시."

### §W3-4 에이전트 정의 보강
`market-context-analyst.md`: (a) **교차검증 의무화** — "theme_map(시드) 주도 테마·대장 등락은 theme-quotes(verified)로 교차검증, 상충 시 verified 채택+시드 강등, **신뢰도 플래그**('데이터 정합성: 시드-실측 상충, 모의 피드 의심') 게이트 파일 명시." (b) 출력 스키마에 **neutral-guarded** 지원 — "neutral이라도 방어 근거 있으면 '기법 판정 지침'에 '조건부 방어 권고(공격형 상한 관찰)' 명시, §W2-6과 매핑." (c) "지수 `latest_time`이 전일이면 '전일 배경' 라벨, 당일 지수로 취급 금지." (d) 시장 거래대금은 §W4-2 신규 엔드포인트를 1차 소스로(생기기 전엔 '원자료 없음 → neutral' 유지).

`risk-gatekeeper.md`: (a) 스킬 참조를 파일 경로로 — "`.claude/skills/market-data-api/SKILL.md`를 Read로 직접 읽어라"(미등록 오인 방지). (b) 무포지션 판정 — "**확정 충족 3개 이상 발동**, '심사 불가(데이터 없음)'는 충족 계상 금지(안전 과계상 금지), 단 심사 불가 과반이면 '게이트 신뢰 낮음' 명시." (c) 광기 필터 — "상승률 20%+ · 거래대금 1000억+ · 급등/상한가/VI/과열 — **3요소 AND** 발동, 부분충족은 '광기 경계' 참고만." (d) "프리마켓/세션 미도래 실행은 **사전 스크리닝 오버레이**, 개장 후 재호출과 구분" 명시.

### §W3-5 CLAUDE.md
변경 이력 테이블에 1행 추가(날짜 2026-07-08, 대상 파일들, 사유 "풀 파이프라인 실측 테스트 마찰 ~40건 반영").

---

## §W4. 앱 백엔드 (유일한 코드 작업)

대상 파일: `src/web_ui.py`, `tests/test_web_ui.py`, `.claude/skills/market-data-api/SKILL.md`(엔드포인트 등록). 그 외 src 파일은 조사(읽기)만.

### §W4-1 theme-quotes / theme-supply 빈 응답 진단·수정
증상(에이전트 실측): `GET /api/theme-quotes?theme=반도체`·`/api/theme-supply?theme=반도체`가 **빈 바디(비-JSON)** 반환한 사례. 다른 에이전트는 정상 응답 — **한글 URL 인코딩 문제 가능성 높음**(Git Bash/cp949에서 percent-encoding 없이 raw 바이트 전송).
작업: (1) 재현 — `curl -s "...theme=반도체"`(raw) vs `curl -s -G "..." --data-urlencode "theme=반도체"`(encoded) 비교. (2) **서버 결함이면 수정** — 어떤 인코딩(utf-8/cp949 percent, raw)이 와도 테마명 관대 디코드, 매칭 실패 시 빈 바디 아닌 **JSON 에러**(`{"error":"unknown theme","available":[...]}`) 반환, `_send_json` 밖에서 죽는 지점 방어. (3) **클라이언트 문제로 판명되면** — 서버는 "빈 바디 대신 JSON 에러" 보장만, 스킬에 호출 규약 명시: `curl -s -G "http://127.0.0.1:18765/api/theme-quotes" --data-urlencode "theme=반도체"`. (4) 계약 테스트(tests/test_web_ui.py): percent-encoded 한글 테마로 JSON 응답 오는지 + 알 수 없는 테마에서 JSON 에러 오는지.

### §W4-2 시장 총거래대금 노출 (시황 게이트 1차 지표 — 현재 상시 판정 불가)
목적: 게이트 1차 기준 "코스닥 거래대금 10/12/8/5조 구간" 판정 원자료 제공.
작업: (1) 소스 탐색 — `src/kr/flow/rankings.py`·`rank_scan.py`에 시장 거래대금(예: `market_turnover`, kosdaq_trading_value) 수집이 있는지, tick/차트에 거래대금 필드가 있는지 확인(manjoo_strategy_rules.md의 `rankings.kosdaq_trading_value` 참조 — 개념은 이미 있음). (2) 소스 있으면 `GET /api/market-turnover` 신설 — `{"kospi":{"trading_value_won":...,"unit":"won","as_of":...},"kosdaq":{...},"source":"..."}`. 조 단위 환산은 클라 몫(서버 원 단위+unit). (3) **소스 정말 없으면** 같은 엔드포인트가 `{"available":false,"reason":"..."}` 반환 — 하네스가 "원자료 없음"을 API로 확정 가능하게. **불확실 프록시를 진짜인 척 반환 금지.** (4) 계약 테스트 추가 + 스킬 엔드포인트 표 등록(단위 규칙) + `market-context-analyst.md` 1차 소스 연결(§W3-4d).

---

## 보고 형식 (완료 후)
1. §Wn별 변경 파일 목록 + 핵심 변경 요약
2. §W4 진단 결과: theme-quotes 빈 응답 원인(서버/클라이언트), market-turnover 소스 유무·채택 방식
3. **§0-3 증빙**: §W4 수정 전/후 curl 실응답 원문, 서버 재시작 후 재조회 원문, pytest 수치 원문
4. **§0-4 검증**: grep 체크리스트 실제 출력 + pytest 수치 + 스모크 curl 출력 (전량)
5. 구현 재량으로 정한 사항 목록
