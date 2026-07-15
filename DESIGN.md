# Design

## Source of truth
- Status: Draft
- Last refreshed: 2026-05-30
- Primary product surfaces:
  - `src/web_ui.py` 단일 페이지 웹 UI
  - 종목 입력 → 원자료 수집 → LLM 멀티 에이전트 리서치 → 사용자용 판단 화면
- Evidence reviewed:
  - `src/web_ui.py`
  - `tests/test_web_ui.py`
  - `kr_trading_agents_ext/llm_pipeline.py`

## Brand
- Personality: 전문 리서치 데스크, 빠른 판단, 과장 없는 근거 중심.
- Trust signals: Kiwoom SOR 기준 가격, 수급/공시/재료/차트/리스크 근거 분리, LLM trace와 데이터 품질 공개.
- Avoid: 매수 지시처럼 보이는 표현, 룰 점수 과시, 긴 원문을 한 화면에 모두 펼치는 리포트형 배치.

## Product goals
- Goals:
  - 종목을 물어봤을 때 한 화면에서 “최종 판단, 차트, 수급, 핵심 근거/리스크, 에이전트별 관점”을 빠르게 훑게 한다.
  - 세부 근거는 접어서 화면 밀도를 높인다.
  - 와이드 모니터에서 좌우 공간을 적극 활용한다.
- Non-goals:
  - 자동 주문 실행 UI.
  - 픽셀 단위 디자인 시스템 구축.
- Success signals:
  - 창 크기에 따라 페이지 폭과 좌우 컬럼이 유동적으로 변한다.
  - 1060px 이상 화면에서 차트/에이전트/요약 패널이 동시에 보인다.
  - 긴 리포트와 세부 근거는 기본 접힘 상태로 제공된다.
  - 기존 API/렌더링 id는 유지되어 기존 기능이 깨지지 않는다.

## Personas and jobs
- Primary personas:
  - 국장 종목을 빠르게 점검하는 개인 투자자/리서치 사용자.
  - 수급·테마·공시·차트 충돌점을 한 번에 보고 싶은 사용자.
- User jobs:
  - 종목명/코드/자연어 질문 입력.
  - LLM 에이전트 판단 흐름 확인.
  - 근거/리스크/미확인을 필요할 때만 펼쳐 확인.
- Key contexts of use:
  - 장중 빠른 확인.
  - 장후/주말 리서치 정리.
  - 나중에 자동매매 레이어를 붙이기 전 정보계 판단 검증.

## Information architecture
- Primary navigation:
  - 단일 페이지, 상단 기능 탭, 홈 검색/분석 대시보드.
  - `매매일지`는 분석 결과와 분리된 독립 탭으로 제공한다.
- Core routes/screens:
  - `/` 웹 UI
  - `/api/analyze`, `/api/analyze/job`, `/api/chart`, `/api/chart/tick`
  - `/api/trading-journal`, `/api/trading-journal/{entry_id}`
- Content hierarchy:
  1. 검색/분석 입력 + 사용할 LLM 모델/추론 수준 설정
  2. 좌측: 차트 → 에이전트 리서치 → 찬반 토론/전략
  3. 우측: 종목/최종 판단 → 수급 → 핵심 근거/리스크 → 관련주/시나리오/리스크/품질
  4. 전체 markdown 리포트는 접힘 보조 영역

## Design principles
- Principle 1: “한눈에 판단, 클릭하면 근거”
  - 기본 화면에는 요약과 상태만 보이고, 근거/리스크/미확인은 `details`로 접는다.
- Principle 2: “와이드 화면은 리서치 데스크처럼”
  - 1440px 이상에서 2열 대시보드로 차트와 판단 패널을 동시에 보여준다.
- Tradeoffs:
  - 모바일에서는 1열로 쌓는다.
  - 우측 패널은 sticky로 유지하지만, 너무 긴 콘텐츠는 본문 흐름을 방해하지 않게 카드화한다.

## Visual language
- Color: 기존 어두운 남색 계열 유지, 판단 색은 green/yellow/red/gray.
- Typography: 시스템 sans-serif, 핵심 수치와 카드 제목은 굵게.
- Spacing/layout rhythm: 12~18px 간격, 카드 내부는 12~16px.
- Shape/radius/elevation: 기존 14~18px radius와 은은한 border 유지.
- Motion: 현재는 최소화. 로딩/실시간 차트만 상태 변화.
- Imagery/iconography: 별도 아이콘 없이 텍스트/배지 중심.

## Components
- Existing components to reuse:
  - `.panel`, `.card`, `.supply-card`, `.agent-card`, `.decision-card`, `.detail-toggle`
- New/changed components:
  - `.app-shell`: 와이드 컨테이너
  - `.dashboard-layout`: 좌측 본문 + 우측 판단 패널
  - `.dashboard-main`, `.dashboard-side`
  - `.quick-read-grid`: 핵심 근거/리스크 압축 카드
  - `.report-disclosure`: 전체 리포트 접힘 영역
  - 모델 입력: 기본 `gpt-5.5`, 후보 `gpt-5.3-codex-spark`, 커스텀 모델명 허용
  - 추론 수준 선택: `minimal`, `low`, `medium`, `high`
  - `.journal-workspace`: 월간 캘린더 + 선택일 기록 편집 영역
  - `.journal-calendar`: 7열 월간 날짜 grid, 기록 수·실현 손익 상태 표시
  - `.journal-day-list`: 선택 날짜의 복수 기록 목록과 편집/삭제 명령
  - `.journal-form`: 종목·판단·체결·복기·다음 계획을 저장하는 단일 편집 폼
- Variants and states:
  - pending/empty/error는 기존 문구와 id 유지.
  - 매매일지는 loading/empty/editing/saving/error 상태를 명시하고, 저장 실패 시 입력을 유지한다.
- Token/component ownership:
  - `src/web_ui.py`의 CSS 변수를 우선 사용.

## Accessibility
- Target standard: 실용적 WCAG AA 지향.
- Keyboard/focus behavior:
  - 입력/버튼/select/details 모두 키보드 접근 가능해야 한다.
  - 캘린더 날짜는 실제 `button`으로 구현하고 선택일·오늘·기록 유무를 색상 외 텍스트와 `aria-label`로도 전달한다.
  - 저장 오류는 `role="alert"`, 조회/저장 상태는 `aria-live`로 알린다.
- Contrast/readability:
  - 어두운 배경에서 본문 색상 대비 유지.
- Screen-reader semantics:
  - 주요 영역은 section/aside/details를 사용한다.
- Reduced motion and sensory considerations:
  - 강한 애니메이션 추가 금지.

## Responsive behavior
- Supported breakpoints/devices:
  - 창 크기에 따라 유동 확장되는 데스크톱/와이드 모니터 우선, 태블릿/모바일 1열 fallback.
- Layout adaptations:
  - 1060px 이상: 좌측 본문 + 우측 판단 패널.
  - 920px 이하: 기존처럼 1열.
  - 매매일지는 1060px 이상에서 캘린더와 편집 폼을 2열로, 920px 이하에서 1열로 쌓는다.
  - 월간 캘린더는 `repeat(7, minmax(0, 1fr))`로 구성하며 375px에서도 가로 스크롤 없이 날짜를 선택할 수 있어야 한다.
- Touch/hover differences:
  - details/버튼은 터치 가능 크기 유지.

## Interaction states
- Loading: 분석 중 문구와 partial 결과 유지.
- Empty: “결과 없음/분석 중/확인 부족” 기존 문구 유지.
- Error: 기존 `.error` 패널 유지.
- Success: 요약/차트/에이전트/리스크 패널 업데이트.
- Disabled: 분석 버튼 disabled 상태 유지.
- Journal success: 저장 후 선택일 목록과 월간 요약을 같은 서버 응답 기준으로 다시 그린다.
- Journal delete: 종목명과 날짜가 포함된 확인 후 삭제하며 실패하면 기존 항목을 유지한다.
- Offline/slow network, if applicable:
  - job polling 상태 메시지 유지.

## Content voice
- Tone: 짧고 구체적인 한국어.
- Terminology: LLM, Kiwoom SOR, DART, source_refs 등 필수 용어만 그대로 사용.
- Microcopy rules:
  - “매수”가 아니라 “조건부 관찰/판단/시나리오”.
  - “실시간” 표현은 실제 데이터 경로가 뒷받침될 때만.

## Implementation constraints
- Framework/styling system:
  - Python 문자열 내 정적 HTML/CSS/JS.
  - 별도 frontend framework 없음.
- Design-token constraints:
  - 기존 CSS 변수 유지.
  - 페이지 좌우 여백은 `--page-gutter: clamp(12px, 1.6vw, 28px)` 기준으로 창 크기에 맞춘다.
- Performance constraints:
  - 외부 번들 추가 금지.
  - DOM id 유지로 기존 JS/테스트 영향 최소화.
  - 매매일지 CSS/JS는 로컬 정적 자산으로 분리하고 탭이 처음 열릴 때만 월 데이터를 요청한다.
- Compatibility constraints:
  - `tests/test_web_ui.py`의 기존 id와 API wiring 유지.
  - 모델명은 공백 없는 안전한 식별자만 backend로 전달한다.
  - 추론 수준은 허용 목록(`minimal|low|medium|high`)만 backend로 전달한다.
- Test/screenshot expectations:
  - `python -m pytest tests/test_web_ui.py -q`
  - 가능하면 웹 UI 재시작 후 `/api/health` 확인.
  - 매매일지 CRUD·동시 저장·월간 집계 단위 테스트와 실제 HTTP 요청 검증.
  - 375px / 768px / 1280px에서 캘린더, 편집 폼, 선택일 목록을 실제 브라우저로 확인.

## Trading journal contract
- Storage: 기본 경로 `data/trading_journal.json`, `KR_STOCK_JOURNAL_PATH`로 재정의 가능. 임시 파일 후 원자적 교체하며 서버 동시 요청은 전용 lock으로 직렬화한다.
- Required entry fields: `date`, `symbol`, `symbol_name`, `side`, `outcome`, `thesis`.
- Optional entry fields: `strategy`, `entry_price`, `exit_price`, `quantity`, `pnl_amount`, `pnl_rate`, `review`, `lesson`, `next_plan`, `tags`.
- Calendar summary: 날짜별 기록 수, 종목 수, 계산 가능한 실현 손익, 승/패 수만 표시한다. 가격을 추정하거나 현재가로 손익을 재계산하지 않는다.
- Scope out: 자동 주문, 계좌/체결 동기화, 브로커 인증정보 저장, 외부 캘린더, LLM 자동 평가, 첨부 업로드, 다중 사용자 권한.

## Open questions
- [ ] 실제 주 사용 화면 폭이 1440px인지 4K인지 확인 필요 / owner: user / impact: 우측 패널 폭·차트 높이 조정.
- [ ] 에이전트 리서치 카드의 기본 펼침/접힘 선호 확인 필요 / owner: user / impact: 정보 밀도.
