from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.trading_journal import JournalEntryNotFound, JournalStorageError, JournalStore
from src.trading_journal_models import JournalValidationError


JournalValue = str | int | float | list[str] | None


def valid_entry(**overrides: JournalValue) -> dict[str, JournalValue]:
    payload: dict[str, JournalValue] = {
        "date": "2026-07-16",
        "symbol": "005930",
        "symbol_name": "삼성전자",
        "side": "buy",
        "outcome": "closed",
        "thesis": "수급과 거래대금이 함께 개선된 구간",
        "strategy": "돌파",
        "entry_price": 70000,
        "exit_price": 71000,
        "quantity": 10,
        "pnl_amount": 10000,
        "pnl_rate": 1.43,
        "review": "계획한 가격에서 분할 진입",
        "lesson": "장 초반 추격은 피한다",
        "next_plan": "전고점 지지 여부를 확인한다",
        "tags": ["반도체", "수급"],
    }
    payload.update(overrides)
    return payload


class TradingJournalStoreTests(unittest.TestCase):
    def test_create_and_query_month_builds_calendar_summary(self) -> None:
        with TemporaryDirectory() as directory:
            store = JournalStore(Path(directory) / "journal.json")

            first = store.create(valid_entry())
            second = store.create(
                valid_entry(
                    symbol="000660",
                    symbol_name="SK하이닉스",
                    pnl_amount=-5000,
                    pnl_rate=-0.8,
                )
            )
            result = store.query(month="2026-07")

        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(len(result["entries"]), 2)
        self.assertEqual(result["days"]["2026-07-16"]["entry_count"], 2)
        self.assertEqual(result["days"]["2026-07-16"]["symbol_count"], 2)
        self.assertEqual(result["days"]["2026-07-16"]["pnl_amount"], 5000.0)
        self.assertEqual(result["summary"]["day_count"], 1)
        self.assertEqual(result["summary"]["win_count"], 1)
        self.assertEqual(result["summary"]["loss_count"], 1)

    def test_update_preserves_identity_and_created_at(self) -> None:
        with TemporaryDirectory() as directory:
            store = JournalStore(Path(directory) / "journal.json")
            created = store.create(valid_entry())

            updated = store.update(
                str(created["id"]),
                valid_entry(date="2026-07-17", thesis="종가까지 수급이 유지되어 보유"),
            )
            selected = store.query(date="2026-07-17")

        self.assertEqual(updated["id"], created["id"])
        self.assertEqual(updated["created_at"], created["created_at"])
        self.assertEqual(updated["date"], "2026-07-17")
        self.assertEqual(selected["entries"], [updated])

    def test_delete_removes_entry_and_missing_id_is_typed_error(self) -> None:
        with TemporaryDirectory() as directory:
            store = JournalStore(Path(directory) / "journal.json")
            created = store.create(valid_entry())

            deleted = store.delete(str(created["id"]))
            result = store.query(month="2026-07")
            with self.assertRaises(JournalEntryNotFound):
                store.delete(str(created["id"]))

        self.assertEqual(deleted["id"], created["id"])
        self.assertEqual(result["entries"], [])

    def test_invalid_entry_reports_fields_without_writing_file(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "journal.json"
            store = JournalStore(path)

            with self.assertRaises(JournalValidationError) as caught:
                store.create(
                    valid_entry(
                        date="2026-02-30",
                        symbol="삼성전자",
                        thesis=" ",
                        quantity=-1,
                    )
                )

        self.assertIn("date", caught.exception.fields)
        self.assertIn("symbol", caught.exception.fields)
        self.assertIn("thesis", caught.exception.fields)
        self.assertIn("quantity", caught.exception.fields)
        self.assertFalse(path.exists())

    def test_corrupt_storage_is_not_silently_overwritten(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "journal.json"
            path.write_text("{broken", encoding="utf-8")
            store = JournalStore(path)

            with self.assertRaises(JournalStorageError):
                store.create(valid_entry())
            stored_text = path.read_text(encoding="utf-8")

        self.assertEqual(stored_text, "{broken")

    def test_concurrent_creates_preserve_every_entry(self) -> None:
        with TemporaryDirectory() as directory:
            store = JournalStore(Path(directory) / "journal.json")

            with ThreadPoolExecutor(max_workers=6) as executor:
                futures = [
                    executor.submit(
                        store.create,
                        valid_entry(symbol_name=f"종목 {index}", thesis=f"근거 {index}"),
                    )
                    for index in range(12)
                ]
                created = [future.result() for future in futures]
            result = store.query(month="2026-07")
            on_disk = json.loads((Path(directory) / "journal.json").read_text(encoding="utf-8"))

        self.assertEqual(len({entry["id"] for entry in created}), 12)
        self.assertEqual(len(result["entries"]), 12)
        self.assertEqual(len(on_disk["entries"]), 12)


if __name__ == "__main__":
    unittest.main()
