# KR Stock Agent

Dedicated Korean/KRX stock agent. Runs standalone from this repository; no source monorepo checkout is required at runtime.

## KR TradingAgents 확장

TradingAgents식 종합 분석 계층은 기존 `src/` 수집기를 재사용하되 별도 폴더에 구현되어 있다.

```text
kr_trading_agents_ext/
```

주요 mode:

- `krx_agent_analyze`: 단일 종목 종합 분석
- `krx_agent_brief`: 단일 종목 브리프
- `krx_agent_scan`: 랭킹/후보군 종합 스캔

예시:

```powershell
python -m src.main --mode krx_agent_analyze --json '{"symbols":["005930"]}'
python -m kr_trading_agents_ext.cli --fixture kr_trading_agents_ext/fixtures/sample_evidence.json
```

기본 결과는 리포트 전용이며 주문 실행 기능은 포함하지 않는다.

## 로컬 웹 UI

추가 의존성 없이 표준 라이브러리만으로 실행한다.

Windows에서는 아래 스크립트가 포트 정리, `KIWOOM_ENV_FILE`, `PYTHONPATH`, 로그, 헬스체크를 한 번에 처리한다.

```powershell
.\scripts\restart_web_ui.ps1
```

처음 옮긴 PC에서는 `config\kiwoom.env.example`을 `config\kiwoom.env`로 복사한 뒤 키를 채운다.

기본값:

- URL: `http://127.0.0.1:18765`
- Kiwoom env: `<repo>\config\kiwoom.env` (로컬 비밀 파일, Git 제외)
- Python path: `<repo>\src;<repo>`를 앞에 붙이고 기존 `PYTHONPATH`는 뒤에 보존
- 로그: `logs\web_ui_18765.log`, `logs\web_ui_18765.err.log`

수동 실행이나 디버깅이 필요하면:

```powershell
.\scripts\start_web_ui.ps1 -Foreground
.\scripts\start_web_ui.ps1 -Port 8787 -Restart
.\scripts\stop_web_ui.ps1
```

환경변수를 직접 지정해서 실행할 수도 있다.

```powershell
$env:KIWOOM_ENV_FILE=(Resolve-Path .\config\kiwoom.env).Path
$env:KR_TRADING_AGENTS_LLM_MODEL='gpt-5.5'
$env:KR_TRADING_AGENTS_LLM_REASONING_EFFORT='low'
$env:KR_TRADING_AGENTS_LLM_SPEED='fast'
$env:KR_TRADING_AGENTS_LLM_MAX_WORKERS='6'
python -m src.web_ui
```

브라우저에서 `http://127.0.0.1:18765`를 열고 종목명, 종목코드, 또는 조건을 입력하면
종목 분석 또는 조건 스캔을 자동 판단하고, 종목별 단기 매매기법의 좋음/나쁨/부족 근거와 진입·무효 기준을 표로 확인할 수 있다.

LLM 기본값은 `gpt-5.5` + Fast service tier + reasoning `low` + 6개 동시실행이다.

포트 변경:

```powershell
python -m src.web_ui --port 8787
```

