from __future__ import annotations

from pathlib import Path


_ASSET_DIRECTORY = Path(__file__).resolve().parent / "web_assets"
TRADING_JOURNAL_CSS = (_ASSET_DIRECTORY / "trading-journal.css").read_bytes()
TRADING_JOURNAL_JS = (_ASSET_DIRECTORY / "trading-journal.js").read_bytes()
