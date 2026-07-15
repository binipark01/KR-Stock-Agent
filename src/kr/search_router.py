from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any, Iterable

try:
    from ..watchlists import SYMBOL_ALIASES, normalize_symbol
    from .flow.common import normalize_krx_code
    from .kiwoom.client import build_kiwoom_data_client
    from .kiwoom.collectors import call_market_tr
except ImportError:  # direct script execution
    from watchlists import SYMBOL_ALIASES, normalize_symbol
    from kr.flow.common import normalize_krx_code
    from kr.kiwoom.client import build_kiwoom_data_client
    from kr.kiwoom.collectors import call_market_tr


SCAN_WORDS = (
    "후보",
    "찾",
    "발굴",
    "스캔",
    "랭킹",
    "상위",
    "조건검색",
    "종목 추천",
    "종목 골라",
    "돌파 종목",
    "신고가 종목",
)

# 상품명에 실제로 등장하는 키워드(이름 매칭/가중에 사용). 예: "KODEX 인버스", "TIGER 레버리지".
NAME_INTENT_WORDS: tuple[str, ...] = ("인버스", "레버리지", "곱버스")
# 카테고리(타입) 키워드: 상품 유니버스를 포함시키는 트리거로만 쓰고, 이름 매칭/가중에는 쓰지 않는다.
# ("etf"/"etn"은 거의 모든 상품명에 안 들어가고, 들어간 소수("미국ETF산업")는 오매칭을 유발하기 때문.)
CATEGORY_INTENT_WORDS: tuple[str, ...] = ("etf", "etn")
# 인버스/레버리지/ETF/ETN 등 "상품" 검색 의도 키워드(유니버스 트리거용).
PRODUCT_INTENT_WORDS: tuple[str, ...] = NAME_INTENT_WORDS + CATEGORY_INTENT_WORDS
# 이름에 그대로 안 나오는 별칭 → 상품명에 실제 들어가는 어휘로 확장. 예: 곱버스 = 인버스 2X.
INTENT_SYNONYMS: dict[str, tuple[str, ...]] = {"곱버스": ("인버스", "2x")}

COMMON_KRX_ALIASES: dict[str, tuple[str, ...]] = {
    "005930": ("삼성", "삼전", "삼성전자"),
    "000660": ("하이닉스", "sk하이닉스", "에스케이하이닉스"),
    "005380": ("현대차", "현대자동차"),
    "000270": ("기아", "기아차"),
    "012330": ("현대모비스",),
    "035720": ("카카오",),
    "035420": ("네이버", "naver"),
    "068270": ("셀트리온",),
    "207940": ("삼성바이오로직스", "삼바"),
    "005490": ("포스코홀딩스", "posco홀딩스"),
    "012450": ("한화에어로", "한화에어로스페이스"),
    "042660": ("한화오션",),
    "064350": ("현대로템",),
}

_STOCK_LIST_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_ETF_LIST_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_STOCK_LIST_TTL_SECONDS = 60 * 60 * 6
PROJECT_ROOT = Path(__file__).resolve().parents[2]
LLM_ROUTER_SCHEMA = Path(__file__).with_name("llm_router_schema.json")


def _compact(value: Any) -> str:
    return re.sub(r"[\s_\-./(){}\[\]·,]+", "", str(value or "").strip().lower())


def _tokens(value: Any) -> list[str]:
    return re.findall(r"[0-9A-Za-z가-힣]+", str(value or "").lower())


def _clean_code(value: Any) -> str:
    text = str(value or "").strip().upper()
    if not text:
        return ""
    if text.startswith("A") and len(text) >= 7 and text[1:7].isdigit():
        return text[1:7]
    match = re.search(r"(?<!\d)(\d{6})(?!\d)", text)
    if match:
        return match.group(1)
    normalized = normalize_krx_code(text)
    if re.fullmatch(r"\d{6}", normalized):
        return normalized
    # KRX 단축코드: 단일종목 ETN/ETF/ELW 등은 6자리 영숫자(영문 포함). 예: 0197X0(SOL SK하이닉스…인버스2X).
    # 숫자를 1개 이상 요구해 일반 영어 단어(INVERS 등)는 코드로 오인하지 않는다.
    if re.fullmatch(r"[0-9A-Z]{6}", text) and any(ch.isdigit() for ch in text):
        return text
    return ""


def _symbol_key_to_code(symbol: str) -> str:
    upper = str(symbol or "").strip().upper()
    if upper.endswith((".KS", ".KQ")):
        return _clean_code(upper.split(".", 1)[0])
    return _clean_code(upper)


def _candidate_name_from_aliases(code: str) -> str:
    for symbol, aliases in SYMBOL_ALIASES.items():
        if _symbol_key_to_code(symbol) != code:
            continue
        for alias in aliases:
            text = str(alias)
            if not text.isdigit() and any("가" <= ch <= "힣" for ch in text):
                return text
        for alias in aliases:
            text = str(alias)
            if not text.isdigit():
                return text
    for alias in COMMON_KRX_ALIASES.get(code, ()):
        if not alias.isdigit():
            return alias
    return code


def _add_candidate(
    candidates: dict[str, dict[str, Any]],
    *,
    code: str,
    name: str = "",
    source: str,
    matched: str = "",
    score: int,
    market: str = "",
) -> None:
    code = _clean_code(code)
    if not code:
        return
    candidate = {
        "code": code,
        "name": name or _candidate_name_from_aliases(code),
        "source": source,
        "matched": matched,
        "score": score,
        "market": market,
    }
    previous = candidates.get(code)
    if previous is None or score > int(previous.get("score") or 0):
        candidates[code] = candidate


def _merge_candidates(candidates: dict[str, dict[str, Any]], updates: dict[str, dict[str, Any]]) -> None:
    for item in updates.values():
        _add_candidate(
            candidates,
            code=str(item.get("code") or ""),
            name=str(item.get("name") or ""),
            source=str(item.get("source") or "search"),
            matched=str(item.get("matched") or ""),
            score=int(item.get("score") or 0),
            market=str(item.get("market") or ""),
        )


def _explicit_code_candidates(query: str) -> dict[str, dict[str, Any]]:
    candidates: dict[str, dict[str, Any]] = {}
    for code in re.findall(r"(?<!\d)(\d{6})(?!\d)", query):
        _add_candidate(candidates, code=code, source="explicit_code", matched=code, score=130)
    return candidates


def _iter_aliases() -> Iterable[tuple[str, str]]:
    for code, aliases in COMMON_KRX_ALIASES.items():
        for alias in aliases:
            yield code, alias
    for symbol, aliases in SYMBOL_ALIASES.items():
        code = _symbol_key_to_code(symbol)
        if not code:
            continue
        for alias in aliases:
            yield code, alias


def _alias_candidates(query: str) -> dict[str, dict[str, Any]]:
    qcompact = _compact(query)
    query_tokens = {_compact(token) for token in _tokens(query)}
    candidates = _explicit_code_candidates(query)
    for code, alias in _iter_aliases():
        acompact = _compact(alias)
        if not acompact:
            continue
        # 두 글자 별칭(예: 삼성/기아)은 "삼성전기" 같은 다른 정식 종목명 안에
        # 들어갈 수 있다. 그래서 짧은 별칭은 독립 토큰/정확 입력일 때만 인정한다.
        if len(acompact) <= 2 and qcompact != acompact and acompact not in query_tokens:
            continue
        if acompact in qcompact:
            score = 150 if qcompact == acompact else 100 + min(len(acompact), 20)
            _add_candidate(
                candidates,
                code=code,
                source="alias",
                matched=str(alias),
                score=score,
            )
    return candidates


def _first_value(row: dict[str, Any], keys: Iterable[str]) -> str:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _normalize_stock_row(row: dict[str, Any], market: str = "") -> dict[str, Any] | None:
    code = _clean_code(_first_value(row, ("code", "stk_cd", "stk_code", "symbol", "종목코드")))
    name = _first_value(row, ("name", "stk_nm", "stk_name", "종목명", "kor_name"))
    if not code or not name:
        return None
    market_name = _first_value(row, ("marketName", "market_name"))
    # ETF/ETN/ETN(변동성)/ETN(손실제한) 등은 "상품"으로 표시(카테고리 검색 시 가점).
    is_product = bool(re.match(r"ET[FN]", market_name.upper())) or market == "ETF"
    return {
        "code": code,
        "name": name,
        "market": market or _first_value(row, ("market", "mrkt_tp", "시장구분")),
        "product": is_product,
    }


def fetch_kiwoom_stock_list(client: Any | None = None, *, ttl_seconds: int = _STOCK_LIST_TTL_SECONDS) -> list[dict[str, Any]]:
    """Kiwoom 공식 종목정보 리스트(ka10099)를 코스피/코스닥 기준으로 가져온다."""

    cache_key = f"{id(client) if client is not None else 'default'}"
    cached = _STOCK_LIST_CACHE.get(cache_key)
    now = time.time()
    if cached and now - cached[0] < ttl_seconds:
        return list(cached[1])

    client = client or build_kiwoom_data_client()
    rows: list[dict[str, Any]] = []
    for market in ("0", "10"):
        result = call_market_tr(client, "ka10099", {"mrkt_tp": market})
        for row in result.rows:
            if not isinstance(row, dict):
                continue
            normalized = _normalize_stock_row(row, market=market)
            if normalized:
                rows.append(normalized)
    _STOCK_LIST_CACHE[cache_key] = (now, rows)
    return list(rows)


def fetch_kiwoom_etf_list(client: Any | None = None, *, ttl_seconds: int = _STOCK_LIST_TTL_SECONDS) -> list[dict[str, Any]]:
    """Kiwoom ETF 전체 목록(ka40004 ETF전체시세)을 검색 후보용으로 가져온다.

    인버스/레버리지 같은 ETF 상품을 검색 결과에 포함시키기 위한 것. 자격증명/네트워크 문제로
    실패하면 빈 목록을 반환해 일반 종목 검색에는 영향이 없도록 한다.
    참고: 단일종목 인버스(예: "하이닉스 인버스")는 보통 ETN이며, ETN 전용 목록 TR은 별도 필요.
    """

    cache_key = f"{id(client) if client is not None else 'default'}"
    cached = _ETF_LIST_CACHE.get(cache_key)
    now = time.time()
    if cached and now - cached[0] < ttl_seconds:
        return list(cached[1])
    rows: list[dict[str, Any]] = []
    try:
        client = client or build_kiwoom_data_client()
        result = call_market_tr(client, "ka40004", {})
        for row in result.rows:
            if not isinstance(row, dict):
                continue
            normalized = _normalize_stock_row(row, market="ETF")
            if normalized:
                rows.append(normalized)
    except Exception:  # pragma: no cover - credentials/network dependent
        return []
    _ETF_LIST_CACHE[cache_key] = (now, rows)
    return list(rows)


def _live_stock_candidates(query: str, *, client: Any | None = None, limit: int = 8) -> tuple[dict[str, dict[str, Any]], list[str]]:
    candidates: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    qcompact = _compact(query)
    intent_hits = [word for word in PRODUCT_INTENT_WORDS if word in qcompact]
    name_intent_hits = [word for word in NAME_INTENT_WORDS if word in qcompact]
    category_intent = any(word in qcompact for word in CATEGORY_INTENT_WORDS)
    # 카테고리어(etf/etn)는 타입 표시일 뿐이라 토큰에서 제외. 1글자 주제어(금/은)는 자금/금융/은행 등과
    # 오매칭이 심해 제외하고, 사용자는 '금현물'/'골드'처럼 2자 이상으로 검색한다.
    tokens = [token for token in _tokens(query) if len(token) >= 2 and _compact(token) not in CATEGORY_INTENT_WORDS]
    synonym_terms = [INTENT_SYNONYMS[a] for a in INTENT_SYNONYMS if a in qcompact]
    try:
        stock_rows = fetch_kiwoom_stock_list(client)
    except Exception as exc:  # pragma: no cover - credentials/network dependent
        return candidates, [f"Kiwoom 종목목록 조회 실패: {type(exc).__name__}: {exc}"]

    # 인버스/레버리지/ETF/ETN 검색 의도일 때만 ETF 목록을 후보에 추가한다(일반 검색엔 영향 없음).
    product_rows = list(stock_rows)
    if intent_hits:
        product_rows.extend(fetch_kiwoom_etf_list(client))

    for row in product_rows:
        code = str(row.get("code") or "")
        name = str(row.get("name") or "")
        ncompact = _compact(name)
        market = str(row.get("market") or "")
        source = "kiwoom_etf_list" if market == "ETF" else "kiwoom_stock_list"
        matched = ""
        score = 0
        if code and code in qcompact:
            matched = code
            score = 128
        elif ncompact and ncompact == qcompact:
            matched = name
            score = 150
        elif ncompact and ncompact in qcompact:
            # 이름이 쿼리 전체이거나 '온전한 토큰'과 일치할 때만 강매칭. 토큰 내부 부분문자열
            # (예: '이닉스'⊂'하이닉스')은 여기서 제외하고 아래 토큰 루프에서 약하게만 잡는다.
            token_set = {_compact(token) for token in tokens}
            if ncompact != qcompact and ncompact not in token_set:
                continue
            matched = name
            score = 122 + min(len(ncompact), 20)
        else:
            matched_tokens = 0
            for token in tokens:
                tcompact = _compact(token)
                # 카테고리어(etf/etn)는 타입 표시일 뿐 → 이름 매칭에서 제외(오매칭 방지).
                if tcompact in CATEGORY_INTENT_WORDS:
                    continue
                if ncompact and len(ncompact) <= 2 and ncompact in tcompact and ncompact != tcompact:
                    continue
                if tcompact and (tcompact in ncompact or ncompact in tcompact):
                    matched = token
                    score = max(score, 75 + min(len(tcompact), 20))
                    matched_tokens += 1
            # 여러 토큰을 동시에 만족하면(예: '하이닉스'+'인버스') 기초자산·광역상품보다 확실히 위로.
            if matched_tokens >= 2:
                score += 20 * (matched_tokens - 1)
        # 별칭 확장(곱버스 = 인버스 2X 등): 확장어를 모두 포함한 상품명에 점수.
        if synonym_terms and any(all(term in ncompact for term in terms) for terms in synonym_terms):
            matched = matched or name
            score = max(score, 120)
        # 이름에 실제로 나오는 의도어(인버스/레버리지/곱버스)가 이름에도 있으면 기초자산보다 위로.
        if score and name_intent_hits and any(word in ncompact for word in name_intent_hits):
            score += 45
        # 카테고리(ETF/ETN) 검색이면 실제 ETF/ETN 상품을 일반 주식보다 위로.
        if score and category_intent and row.get("product"):
            score += 30
        # 동점이면 일반 보통주(6자리 숫자코드)를 파생상품(영숫자코드 ETN/ETF)보다 우선.
        if score and code.isdigit() and len(code) == 6:
            score += 3
        if score:
            _add_candidate(
                candidates,
                code=code,
                name=name,
                source=source,
                matched=matched,
                score=score,
                market=market,
            )

    limited = dict(sorted(candidates.items(), key=lambda item: int(item[1].get("score") or 0), reverse=True)[:limit])
    return limited, warnings


def _ranked_candidates(candidates: dict[str, dict[str, Any]], limit: int = 8) -> list[dict[str, Any]]:
    return sorted(candidates.values(), key=lambda item: int(item.get("score") or 0), reverse=True)[:limit]


def _candidate_symbols(candidates: list[dict[str, Any]], max_symbols: int) -> list[str]:
    selected = candidates[:1] if candidates and int(candidates[0].get("score") or 0) >= 150 else candidates[:max_symbols]
    return [str(item.get("code") or "") for item in selected if item.get("code")]


def _is_scan_intent(query: str) -> bool:
    return any(word in query for word in SCAN_WORDS)


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def _normalize_service_tier(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    if text in {"", "none", "off", "false", "0", "default", "normal", "standard", "auto"}:
        return None
    if text in {"fast", "priority"}:
        return "priority"
    return text


def _router_reasoning_effort() -> str:
    return str(
        os.environ.get("KR_STOCK_AGENT_LLM_ROUTER_REASONING_EFFORT")
        or os.environ.get("KR_TRADING_AGENTS_LLM_REASONING_EFFORT")
        or "low"
    ).strip()


def _safe_reasoning_effort(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in {"minimal", "low", "medium", "high"} else ""


def _router_service_tier() -> str | None:
    explicit = os.environ.get("KR_STOCK_AGENT_LLM_ROUTER_SERVICE_TIER")
    if explicit is None:
        explicit = os.environ.get("KR_TRADING_AGENTS_LLM_SERVICE_TIER")
    if explicit is not None:
        return _normalize_service_tier(explicit)
    return _normalize_service_tier(
        os.environ.get("KR_STOCK_AGENT_LLM_ROUTER_SPEED")
        or os.environ.get("KR_TRADING_AGENTS_LLM_SPEED")
        or "fast"
    )


def _llm_router_enabled(value: Any | None = None) -> bool:
    if value is not None:
        return _truthy(value)
    raw = os.environ.get("KR_STOCK_AGENT_USE_LLM_ROUTER")
    if raw is None:
        return True
    return _truthy(raw)


def _extract_json_object(text: str) -> dict[str, Any] | None:
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if not stripped.startswith("{") or not stripped.endswith("}"):
            continue
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("mode"):
            return data
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{1,79}$")


def _safe_model_name(value: Any) -> str:
    text = str(value or "").strip()
    return text if _MODEL_NAME_RE.match(text) else ""


def _llm_router_command(model: str | None = None, reasoning_effort: str | None = None) -> tuple[str | list[str] | None, bool]:
    command = os.environ.get("KR_STOCK_AGENT_LLM_ROUTER_CMD") or os.environ.get("KR_TRADING_AGENTS_LLM_CMD")
    if command:
        return command, True
    codex = shutil.which("codex")
    if not codex:
        return None, False
    model = _safe_model_name(model) or os.environ.get("KR_STOCK_AGENT_LLM_ROUTER_MODEL", "gpt-5.5")
    command = [
        codex,
        "exec",
        "--model",
        model,
        "-c",
        f'model_reasoning_effort="{_safe_reasoning_effort(reasoning_effort) or _router_reasoning_effort()}"',
        "--sandbox",
        "read-only",
        "--skip-git-repo-check",
        "--cd",
        str(PROJECT_ROOT),
        "--output-schema",
        str(LLM_ROUTER_SCHEMA),
        "-",
    ]
    service_tier = _router_service_tier()
    if service_tier:
        command[6:6] = ["-c", f'service_tier="{service_tier}"']
    if os.name == "nt":
        return subprocess.list2cmdline(command), True
    return command, False


def _public_llm_router_warning(error: str = "") -> str:
    text = str(error or "").lower()
    if "timeout" in text:
        return "LLM 라우터 시간 초과로 기본 검색 매칭 사용"
    return "LLM 라우터 실패로 기본 검색 매칭 사용"


def _call_llm_router(
    query: str,
    candidates: list[dict[str, Any]],
    *,
    requested_mode: str = "auto",
    model: str | None = None,
    reasoning_effort: str | None = None,
    timeout: int | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any] | None:
    command, use_shell = _llm_router_command(model, reasoning_effort)
    if not command:
        if warnings is not None:
            warnings.append("LLM 라우터 명령을 찾지 못해 fallback 라우팅 사용")
        return None
    timeout = timeout or int(os.environ.get("KR_STOCK_AGENT_LLM_ROUTER_TIMEOUT") or 60)
    prompt = {
        "role": "한국 주식 에이전트의 LLM-first 검색 라우터",
        "task": "사용자 자연어와 후보 목록을 해석해서 분석 모드와 종목코드를 결정한다. 후보 목록은 검색 결과일 뿐이고, 최종 선택은 자연어 문맥으로 판단한다. JSON만 출력한다.",
        "decision_guidance": [
            "사용자가 특정 회사/종목을 물었다고 판단하면 krx_agent_analyze를 선택하고 적절한 종목코드를 반환한다.",
            "symbols에는 반드시 후보 목록(candidates)의 code 값을 '그대로' 넣는다. 코드를 임의로 바꾸지 말 것.",
            "ETF/ETN 단일종목 상품은 코드에 영문이 포함될 수 있다(예: 0197X0). 이런 코드도 변형 없이 그대로 반환한다.",
            "사용자가 조건에 맞는 종목 발굴·후보군 생성을 요구한다고 판단하면 krx_agent_scan을 선택하고 symbols는 비운다.",
            "정확 종목명, 보통주/우선주 구분, 업종 단서, 사용자의 표현 의도를 함께 고려한다.",
            "후보가 비어 있어도 확신 가능한 상장 종목이면 네 지식으로 판단할 수 있고, 불확실하면 빈 symbols와 간단한 reason을 반환한다.",
        ],
        "schema": {"mode": "krx_agent_analyze|krx_agent_scan", "symbols": ["005930 또는 0197X0처럼 후보의 code 원형"], "reason": "짧은 한국어 판단 근거"},
        "requested_mode": requested_mode,
        "query": query,
        "candidates": candidates[:8],
    }
    try:
        completed = subprocess.run(
            command,
            input=json.dumps(prompt, ensure_ascii=False),
            text=True,
            encoding="utf-8",
            capture_output=True,
            shell=use_shell,
            timeout=timeout,
        )
    except Exception as exc:
        if warnings is not None:
            warnings.append(_public_llm_router_warning(f"{type(exc).__name__}: {exc}"))
        return None
    if completed.returncode != 0:
        if warnings is not None:
            output = (completed.stderr or completed.stdout or "").strip()
            warnings.append(_public_llm_router_warning(output))
        return None
    data = _extract_json_object(completed.stdout)
    if not data:
        if warnings is not None:
            warnings.append("LLM 라우터 응답에서 JSON 판단을 찾지 못해 fallback 라우팅 사용")
        return None
    mode = str(data.get("mode") or "").strip()
    if mode not in {"krx_agent_analyze", "krx_agent_scan"}:
        if warnings is not None:
            warnings.append(f"LLM 라우터 mode가 유효하지 않음: {mode}")
        return None
    symbols = [_clean_code(item) for item in (data.get("symbols") or [])]
    symbols = [item for item in symbols if item]
    if mode == "krx_agent_scan":
        symbols = []
    elif symbols:
        # LLM이 후보에 없는 코드를 만들어내면(예: 영숫자 0197X0를 019790으로 변형) 환각이므로 폐기하고
        # 결정적 검색 폴백을 쓰게 한다. 후보가 있을 때만 적용(후보가 비면 LLM 지식 판단을 존중).
        candidate_codes = {str(item.get("code")) for item in (candidates or []) if item.get("code")}
        if candidate_codes:
            in_set = [code for code in symbols if code in candidate_codes]
            if not in_set:
                if warnings is not None:
                    warnings.append("LLM 라우터가 후보 밖 코드를 반환해 기본 검색 매칭 사용")
                return None
            symbols = in_set
        mode = "krx_agent_analyze"
    return {"mode": mode, "symbols": symbols, "reason": str(data.get("reason") or "LLM 라우터 판단")}


def normalize_provided_symbols(values: Any) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, Iterable):
        return []
    result: list[str] = []
    for value in values:
        normalized = normalize_symbol(value)
        code = _clean_code(normalized or value)
        if code and code not in result:
            result.append(code)
    return result


def search_stock_candidates(
    query: str,
    *,
    client: Any | None = None,
    use_live_lookup: bool = True,
    include_aliases: bool = False,
    limit: int = 8,
) -> tuple[list[dict[str, Any]], list[str]]:
    candidates = _explicit_code_candidates(query)
    if include_aliases:
        _merge_candidates(candidates, _alias_candidates(query))
    warnings: list[str] = []
    if use_live_lookup:
        live_candidates, live_warnings = _live_stock_candidates(query, client=client, limit=limit)
        _merge_candidates(candidates, live_candidates)
        warnings.extend(live_warnings)
    return _ranked_candidates(candidates, limit=limit), warnings


def resolve_search_route(
    query: str,
    *,
    provided_symbols: Any = None,
    mode: str | None = "auto",
    runtime_context: dict[str, Any] | None = None,
    use_live_lookup: bool = True,
    use_llm_router: Any | None = None,
    client: Any | None = None,
    max_symbols: int = 3,
) -> dict[str, Any]:
    """검색어를 종목 분석/후보 스캔 요청으로 변환한다."""

    query = str(query or "").strip()
    requested_mode = str(mode or "auto").strip()
    if requested_mode not in {"auto", "krx_agent_analyze", "krx_agent_scan"}:
        requested_mode = "auto"
    runtime_context = runtime_context or {}
    client = client or runtime_context.get("kiwoom_client")
    scan_intent = _is_scan_intent(query)
    llm_enabled = _llm_router_enabled(use_llm_router)
    warnings: list[str] = []

    symbols = normalize_provided_symbols(provided_symbols)
    candidates: list[dict[str, Any]] = []
    method = "provided_symbols" if symbols else "none"

    if symbols:
        candidates = [
            {"code": code, "name": _candidate_name_from_aliases(code), "source": "provided_symbols", "matched": code, "score": 140}
            for code in symbols
        ]
    else:
        # 후보는 LLM 판단 자료일 뿐이다. 최종 mode/symbol 선택은 아래 LLM 라우터가
        # 먼저 수행하고, 실패했을 때만 fallback으로 이 후보를 사용한다.
        candidates, warnings = search_stock_candidates(
            query,
            client=client,
            use_live_lookup=bool(use_live_lookup and not scan_intent),
            include_aliases=not llm_enabled,
            limit=8,
        )

    llm_attempted = False
    llm_decision = None
    if not symbols and llm_enabled:
        llm_attempted = True
        router_model = runtime_context.get("llm_router_model") or runtime_context.get("llm_model")
        router_effort = runtime_context.get("llm_router_reasoning_effort") or runtime_context.get("llm_reasoning_effort")
        llm_decision = _call_llm_router(
            query,
            candidates,
            requested_mode=requested_mode,
            model=router_model,
            reasoning_effort=router_effort,
            warnings=warnings,
        )

    if llm_decision:
        selected_mode = llm_decision["mode"]
        symbols = list(dict.fromkeys(llm_decision.get("symbols") or []))
        method = "llm_router"
    else:
        if not symbols and llm_enabled:
            fallback_pool = {str(item.get("code") or ""): item for item in candidates if item.get("code")}
            _merge_candidates(fallback_pool, _alias_candidates(query))
            candidates = _ranked_candidates(fallback_pool, limit=8)
        symbols = _candidate_symbols(candidates, max_symbols)
        if candidates:
            method = str(candidates[0].get("source") or "search")
        selected_mode = requested_mode if requested_mode != "auto" else ("krx_agent_analyze" if symbols else ("krx_agent_scan" if scan_intent else None))

    if selected_mode == "krx_agent_scan":
        symbols = []

    reason = ""
    if llm_decision:
        reason = str(llm_decision.get("reason") or "")
    elif symbols:
        top = candidates[0] if candidates else {"code": symbols[0], "name": _candidate_name_from_aliases(symbols[0])}
        reason = f"{top.get('matched') or query} → {top.get('name') or top.get('code')}({top.get('code')}) 검색 매칭"
    elif selected_mode == "krx_agent_scan":
        reason = "후보/스캔 의도 문장으로 판단"
    else:
        reason = "종목/스캔 의도를 확정하지 못함"

    return {
        "query": query,
        "mode": selected_mode,
        "symbols": symbols,
        "method": method,
        "reason": reason,
        "candidates": candidates,
        "warnings": warnings,
        "scan_intent": scan_intent,
        "llm_router_enabled": llm_enabled,
        "llm_router_attempted": llm_attempted,
    }


def infer_query_symbols(query: str, provided_symbols: Any = None, *, use_live_lookup: bool = False) -> list[str]:
    route = resolve_search_route(query, provided_symbols=provided_symbols, use_live_lookup=use_live_lookup, use_llm_router=False)
    return list(route.get("symbols") or [])
