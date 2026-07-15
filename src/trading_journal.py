from __future__ import annotations

from datetime import date as CalendarDate, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import threading
from typing import Mapping, TypeAlias
from uuid import uuid4

try:
    from .trading_journal_models import JournalDraft, JournalEntry, JournalPayload, JournalValidationError, JournalValue
except ImportError:
    from trading_journal_models import JournalDraft, JournalEntry, JournalPayload, JournalValidationError, JournalValue


_MONTH_PATTERN = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])$")
_KST = timezone(timedelta(hours=9))
JsonResult: TypeAlias = str | int | float | bool | None | list["JsonResult"] | dict[str, "JsonResult"]


class JournalEntryNotFound(Exception):
    def __init__(self, entry_id: str) -> None:
        self.entry_id = entry_id
        super().__init__("journal entry not found")


class JournalStorageError(Exception):
    pass


class _DayStats:
    __slots__ = ("entry_count", "symbols", "pnl_amount", "win_count", "loss_count")

    def __init__(self) -> None:
        self.entry_count = 0
        self.symbols: set[str] = set()
        self.pnl_amount = 0.0
        self.win_count = 0
        self.loss_count = 0


def default_journal_path() -> Path:
    configured = os.environ.get("KR_STOCK_JOURNAL_PATH", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parents[1] / "data" / "trading_journal.json"


def _parse_month(value: str) -> str:
    month = value.strip()
    if not _MONTH_PATTERN.fullmatch(month):
        raise JournalValidationError({"month": "YYYY-MM 형식의 월이 필요합니다."})
    return month


def _parse_date(value: str) -> str:
    date_value = value.strip()
    try:
        if CalendarDate.fromisoformat(date_value).isoformat() != date_value:
            raise ValueError
    except ValueError as exc:
        raise JournalValidationError({"date": "유효한 YYYY-MM-DD 날짜가 필요합니다."}) from exc
    return date_value


class JournalStore:
    """Thread-safe JSON journal store; mutation is its documented purpose."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()

    def _load(self) -> list[JournalEntry]:
        if not self.path.exists():
            return []
        try:
            decoded = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise JournalStorageError("매매일지 저장 파일을 읽지 못했습니다.") from exc
        if not isinstance(decoded, dict) or decoded.get("version") != 1:
            raise JournalStorageError("매매일지 저장 파일 형식이 올바르지 않습니다.")
        raw_entries = decoded.get("entries")
        if not isinstance(raw_entries, list):
            raise JournalStorageError("매매일지 저장 파일 형식이 올바르지 않습니다.")
        entries: list[JournalEntry] = []
        for raw in raw_entries:
            if not isinstance(raw, dict):
                raise JournalStorageError("매매일지 저장 파일 형식이 올바르지 않습니다.")
            try:
                draft = JournalDraft.parse(raw)
                entry_id = str(raw.get("id") or "").strip()
                created_at = str(raw.get("created_at") or "").strip()
                updated_at = str(raw.get("updated_at") or "").strip()
                if not entry_id or not created_at or not updated_at:
                    raise JournalValidationError({"storage": "식별자와 저장 시각이 필요합니다."})
            except JournalValidationError as exc:
                raise JournalStorageError("매매일지 저장 파일 형식이 올바르지 않습니다.") from exc
            entries.append(JournalEntry(entry_id, created_at, updated_at, draft))
        return entries

    def _write(self, entries: list[JournalEntry]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_name(f".{self.path.name}.{uuid4().hex}.tmp")
        payload = {"version": 1, "entries": [entry.to_payload() for entry in entries]}
        try:
            temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temp_path.replace(self.path)
        except OSError as exc:
            raise JournalStorageError("매매일지를 저장하지 못했습니다.") from exc
        finally:
            temp_path.unlink(missing_ok=True)

    def create(self, payload: Mapping[str, JournalValue]) -> JournalPayload:
        draft = JournalDraft.parse(payload)
        now = datetime.now(_KST).isoformat(timespec="milliseconds")
        entry = JournalEntry(uuid4().hex, now, now, draft)
        with self._lock:
            entries = self._load()
            entries.append(entry)
            self._write(entries)
        return entry.to_payload()

    def update(self, entry_id: str, payload: Mapping[str, JournalValue]) -> JournalPayload:
        draft = JournalDraft.parse(payload)
        with self._lock:
            entries = self._load()
            for index, current in enumerate(entries):
                if current.id == entry_id:
                    updated = JournalEntry(
                        current.id,
                        current.created_at,
                        datetime.now(_KST).isoformat(timespec="milliseconds"),
                        draft,
                    )
                    entries[index] = updated
                    self._write(entries)
                    return updated.to_payload()
        raise JournalEntryNotFound(entry_id)

    def delete(self, entry_id: str) -> JournalPayload:
        with self._lock:
            entries = self._load()
            for index, current in enumerate(entries):
                if current.id == entry_id:
                    entries.pop(index)
                    self._write(entries)
                    return current.to_payload()
        raise JournalEntryNotFound(entry_id)

    def query(self, *, month: str = "", date: str = "") -> dict[str, JsonResult]:
        date_value = _parse_date(date) if date else ""
        month_value = date_value[:7] if date_value else _parse_month(month or datetime.now(_KST).strftime("%Y-%m"))
        with self._lock:
            entries = self._load()
        selected = [
            entry
            for entry in entries
            if (entry.draft.date == date_value if date_value else entry.draft.date.startswith(f"{month_value}-"))
        ]
        selected.sort(key=lambda entry: (entry.draft.date, entry.updated_at, entry.id), reverse=True)
        days: dict[str, _DayStats] = {}
        for entry in selected:
            day = days.setdefault(entry.draft.date, _DayStats())
            day.entry_count += 1
            day.symbols.add(entry.draft.symbol)
            if entry.draft.pnl_amount is not None:
                day.pnl_amount += entry.draft.pnl_amount
                if entry.draft.pnl_amount > 0:
                    day.win_count += 1
                elif entry.draft.pnl_amount < 0:
                    day.loss_count += 1
        normalized_days: dict[str, dict[str, JsonResult]] = {}
        for key, day in days.items():
            normalized_days[key] = {
                "entry_count": day.entry_count,
                "symbol_count": len(day.symbols),
                "pnl_amount": round(day.pnl_amount, 2),
                "win_count": day.win_count,
                "loss_count": day.loss_count,
            }
        return {
            "month": month_value,
            "date": date_value,
            "entries": [entry.to_payload() for entry in selected],
            "days": normalized_days,
            "summary": {
                "entry_count": len(selected),
                "day_count": len(normalized_days),
                "win_count": sum(int(day["win_count"]) for day in normalized_days.values()),
                "loss_count": sum(int(day["loss_count"]) for day in normalized_days.values()),
                "pnl_amount": round(sum(float(day["pnl_amount"]) for day in normalized_days.values()), 2),
            },
        }
