from __future__ import annotations

from dataclasses import dataclass
from datetime import date as CalendarDate
from enum import StrEnum
import math
import re
from typing import Mapping, TypeAlias, assert_never


JournalValue: TypeAlias = (
    str | int | float | bool | None | list["JournalValue"] | dict[str, "JournalValue"]
)
JournalPayload: TypeAlias = dict[str, JournalValue]
_SYMBOL_PATTERN = re.compile(r"^[0-9]{6}$")


class JournalSide(StrEnum):
    BUY = "buy"
    SELL = "sell"
    HOLD = "hold"
    WATCH = "watch"


class JournalOutcome(StrEnum):
    PLANNED = "planned"
    EXECUTED = "executed"
    SKIPPED = "skipped"
    CLOSED = "closed"
    UNKNOWN = "unknown"


class JournalValidationError(Exception):
    def __init__(self, fields: Mapping[str, str]) -> None:
        self.fields = dict(fields)
        super().__init__("invalid journal entry")


def _text(
    payload: Mapping[str, JournalValue],
    key: str,
    fields: dict[str, str],
    *,
    required: bool = False,
    maximum: int,
) -> str:
    raw = payload.get(key)
    value = raw.strip() if isinstance(raw, str) else ""
    if required and not value:
        fields[key] = "필수 입력입니다."
    elif len(value) > maximum:
        fields[key] = f"{maximum}자 이하로 입력하세요."
    return value


def _number(
    payload: Mapping[str, JournalValue],
    key: str,
    fields: dict[str, str],
    *,
    minimum: float,
    maximum: float,
) -> float | None:
    raw = payload.get(key)
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        fields[key] = "숫자로 입력하세요."
        return None
    if not math.isfinite(value) or value < minimum or value > maximum:
        fields[key] = f"{minimum:g} 이상 {maximum:g} 이하로 입력하세요."
    return value


def _integer(
    payload: Mapping[str, JournalValue],
    key: str,
    fields: dict[str, str],
    *,
    minimum: int,
    maximum: int,
) -> int | None:
    value = _number(payload, key, fields, minimum=minimum, maximum=maximum)
    if value is None:
        return None
    if not value.is_integer():
        fields[key] = "정수로 입력하세요."
    return int(value)


def _tags(payload: Mapping[str, JournalValue], fields: dict[str, str]) -> tuple[str, ...]:
    raw = payload.get("tags")
    match raw:
        case str() as text:
            candidates = text.split(",")
        case list() as values:
            candidates = [value for value in values if isinstance(value, str)]
            if len(candidates) != len(values):
                fields["tags"] = "태그는 문자열 목록이어야 합니다."
        case None:
            candidates = []
        case bool() | int() | float() | dict():
            candidates = []
            fields["tags"] = "태그는 문자열 목록이어야 합니다."
        case _:
            assert_never(raw)
    normalized = tuple(dict.fromkeys(value.strip() for value in candidates if value.strip()))
    if len(normalized) > 8 or any(len(value) > 30 for value in normalized):
        fields["tags"] = "태그는 8개까지, 각 30자 이하로 입력하세요."
    return normalized


@dataclass(frozen=True, slots=True)
class JournalDraft:
    date: str
    symbol: str
    symbol_name: str
    side: JournalSide
    outcome: JournalOutcome
    thesis: str
    strategy: str
    entry_price: float | None
    exit_price: float | None
    quantity: int | None
    pnl_amount: float | None
    pnl_rate: float | None
    review: str
    lesson: str
    next_plan: str
    tags: tuple[str, ...]

    @classmethod
    def parse(cls, payload: Mapping[str, JournalValue]) -> JournalDraft:
        fields: dict[str, str] = {}
        date_value = _text(payload, "date", fields, required=True, maximum=10)
        try:
            if CalendarDate.fromisoformat(date_value).isoformat() != date_value:
                fields["date"] = "YYYY-MM-DD 형식의 날짜가 필요합니다."
        except ValueError:
            fields["date"] = "유효한 날짜가 필요합니다."
        symbol = _text(payload, "symbol", fields, required=True, maximum=6)
        if symbol and not _SYMBOL_PATTERN.fullmatch(symbol):
            fields["symbol"] = "6자리 종목코드가 필요합니다."
        symbol_name = _text(payload, "symbol_name", fields, required=True, maximum=80)
        thesis = _text(payload, "thesis", fields, required=True, maximum=2000)
        strategy = _text(payload, "strategy", fields, maximum=80)
        review = _text(payload, "review", fields, maximum=2000)
        lesson = _text(payload, "lesson", fields, maximum=2000)
        next_plan = _text(payload, "next_plan", fields, maximum=2000)
        try:
            side = JournalSide(str(payload.get("side") or ""))
        except ValueError:
            side = JournalSide.WATCH
            fields["side"] = "매수, 매도, 보유, 관찰 중에서 선택하세요."
        try:
            outcome = JournalOutcome(str(payload.get("outcome") or ""))
        except ValueError:
            outcome = JournalOutcome.UNKNOWN
            fields["outcome"] = "계획, 실행, 건너뜀, 청산, 미확인 중에서 선택하세요."
        entry_price = _number(payload, "entry_price", fields, minimum=0.01, maximum=1_000_000_000_000)
        exit_price = _number(payload, "exit_price", fields, minimum=0.01, maximum=1_000_000_000_000)
        quantity = _integer(payload, "quantity", fields, minimum=1, maximum=99_999_999)
        pnl_amount = _number(payload, "pnl_amount", fields, minimum=-1_000_000_000_000_000, maximum=1_000_000_000_000_000)
        pnl_rate = _number(payload, "pnl_rate", fields, minimum=-100, maximum=100_000)
        if exit_price is not None and entry_price is None:
            fields["entry_price"] = "청산가를 기록하려면 진입가도 입력하세요."
        if quantity is not None and side not in {JournalSide.BUY, JournalSide.SELL}:
            fields["quantity"] = "수량은 매수 또는 매도 기록에만 입력할 수 있습니다."
        tags = _tags(payload, fields)
        if fields:
            raise JournalValidationError(fields)
        return cls(
            date=date_value,
            symbol=symbol,
            symbol_name=symbol_name,
            side=side,
            outcome=outcome,
            thesis=thesis,
            strategy=strategy,
            entry_price=entry_price,
            exit_price=exit_price,
            quantity=quantity,
            pnl_amount=pnl_amount,
            pnl_rate=pnl_rate,
            review=review,
            lesson=lesson,
            next_plan=next_plan,
            tags=tags,
        )


@dataclass(frozen=True, slots=True)
class JournalEntry:
    id: str
    created_at: str
    updated_at: str
    draft: JournalDraft

    def to_payload(self) -> JournalPayload:
        return {
            "id": self.id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "date": self.draft.date,
            "symbol": self.draft.symbol,
            "symbol_name": self.draft.symbol_name,
            "side": self.draft.side.value,
            "outcome": self.draft.outcome.value,
            "thesis": self.draft.thesis,
            "strategy": self.draft.strategy,
            "entry_price": self.draft.entry_price,
            "exit_price": self.draft.exit_price,
            "quantity": self.draft.quantity,
            "pnl_amount": self.draft.pnl_amount,
            "pnl_rate": self.draft.pnl_rate,
            "review": self.draft.review,
            "lesson": self.draft.lesson,
            "next_plan": self.draft.next_plan,
            "tags": list(self.draft.tags),
        }
