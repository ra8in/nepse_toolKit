"""Unit tests for Neon PostgreSQL persistence, schema migration, and snapshot upserts."""

from __future__ import annotations

import datetime as dt
import re
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

import pytest

from api import db
from api.dividends import DividendService, DividendStore


class _FakeCursor:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self._rows: list[dict[str, Any]] = []

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self.state["queries"].append((sql, params))
        normalized = " ".join(sql.split())

        if normalized.startswith("INSERT INTO companies "):
            rows = []
            for idx in range(0, len(params), 2):
                symbol = params[idx]
                cid = self.state["company_ids"].setdefault(symbol, len(self.state["company_ids"]) + 1)
                rows.append({"id": cid, "symbol": symbol})
            self._rows = rows
        elif normalized.startswith("INSERT INTO fiscal_years "):
            rows = []
            for idx in range(0, len(params), 2):
                fy_bs = params[idx]
                fid = self.state["fy_ids"].setdefault(fy_bs, len(self.state["fy_ids"]) + 1)
                rows.append({"id": fid, "fy_bs": fy_bs})
            self._rows = rows
        elif normalized.startswith("INSERT INTO corporate_actions "):
            cols_match = re.search(r"INSERT INTO corporate_actions \(([^)]+)\)\s+VALUES", normalized)
            assert cols_match is not None
            col_count = len([c.strip() for c in cols_match.group(1).split(",") if c.strip()])
            row_groups = re.findall(r"\((?:%s(?:,\s*%s)*)\)", normalized)
            assert row_groups, "Expected bulk placeholder tuples"
            for group in row_groups:
                assert group.count("%s") == col_count
            assert len(params) == col_count * len(row_groups)

            # Ensure no duplicate (company_id, dedup_key) within one INSERT statement
            seen_batch_keys: set[tuple[int, str]] = set()
            for i in range(0, len(params), col_count):
                row_params = params[i : i + col_count]
                batch_key = (row_params[0], row_params[15])
                assert batch_key not in seen_batch_keys, f"Duplicate batch key {batch_key}"
                seen_batch_keys.add(batch_key)
            self._rows = []
        elif normalized.startswith("SELECT batch_cursor, total_companies"):
            self._rows = [self.state["sync_state"]]
        elif normalized.startswith("SELECT c.symbol"):
            self._rows = list(self.state["selected_actions"])
        elif normalized.startswith("UPDATE sync_state SET last_reload_at"):
            self._rows = [{"id": 1}] if self.state.get("allow_reserve", True) else []
        elif normalized.startswith("SELECT GREATEST"):
            self._rows = [{"remaining": self.state.get("remaining_cooldown", 0)}]
        else:
            self._rows = []

    def fetchall(self) -> list[dict[str, Any]]:
        return self._rows

    def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _FakeConnection:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state

    def __enter__(self) -> _FakeConnection:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self.state)

    def execute(self, sql: str, params: Any = None) -> _FakeCursor:
        cur = _FakeCursor(self.state)
        cur.execute(sql, params)
        return cur


def _patch_fake_db(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {
        "queries": [],
        "connect_kwargs": [],
        "company_ids": {},
        "fy_ids": {},
        "sync_state": {
            "batch_cursor": 25,
            "total_companies": 240,
            "last_full_success_at": dt.datetime(2026, 12, 9, 5, 0, tzinfo=dt.timezone.utc),
        },
        "selected_actions": [],
        "allow_reserve": True,
        "remaining_cooldown": 0,
    }

    @contextmanager
    def fake_connect(*, prefer_direct: bool = False):
        state["connect_kwargs"].append({"prefer_direct": prefer_direct})
        yield _FakeConnection(state)

    monkeypatch.setattr(db, "_connect", fake_connect)
    return state


def test_database_url_resolution_prefers_direct_for_migrations(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL_UNPOOLED", raising=False)
    monkeypatch.delenv("POSTGRES_URL_NON_POOLING", raising=False)
    assert db.database_configured() is False

    monkeypatch.setenv("DATABASE_URL", "postgres://user:pass@ep-pooler.us-east-1.aws.neon.tech/neondb")
    monkeypatch.setenv("DATABASE_URL_UNPOOLED", "postgres://user:pass@ep-direct.us-east-1.aws.neon.tech/neondb")
    assert db.database_configured() is True
    assert "ep-pooler" in db._resolve_database_url(prefer_direct=False)
    assert "ep-direct" in db._resolve_database_url(prefer_direct=True)


def test_migrate_database_runs_schema_with_direct_connection(monkeypatch):
    state = _patch_fake_db(monkeypatch)
    db.migrate_database()

    assert state["connect_kwargs"] == [{"prefer_direct": True}]
    assert any("CREATE TABLE IF NOT EXISTS corporate_actions" in sql for sql, _ in state["queries"])
    assert any("INSERT INTO schema_migrations" in sql for sql, _ in state["queries"])


def test_save_and_seed_bundled_snapshot_match_columns_and_deduplicate(monkeypatch):
    state = _patch_fake_db(monkeypatch)
    saved = db.save_dividend_snapshot(
        {
            "last_updated": "2026-12-09T05:00:00+00:00",
            "batch_cursor": 5,
            "total_companies": 240,
            "items": [
                {
                    "symbol": "USHL",
                    "company_name": "Upper Syange Hydropower Limited",
                    "fiscal_year": None,
                    "bonus_percent": 0.0,
                    "cash_percent": 0.0,
                    "right_percent": 100.0,
                    "status": "proposed",
                    "announcement_date": "2026-11-24",
                    "headline": "Right proposal",
                },
                {
                    "symbol": "USHL",
                    "company_name": "Upper Syange Hydropower Limited",
                    "fiscal_year": None,
                    "bonus_percent": 0.0,
                    "cash_percent": 0.0,
                    "right_percent": 100.0,
                    "status": "agm_notice",
                    "announcement_date": "2026-11-24",
                    "book_close_date": "2026-12-02",
                    "headline": "Right AGM notice",
                },
                {
                    "symbol": "NABIL",
                    "company_name": "Nabil Bank Limited",
                    "fiscal_year": "2082/83",
                    "bonus_percent": 10.0,
                    "cash_percent": 5.0,
                    "right_percent": 20.0,
                    "ltp": 520.0,
                    "status": "approved",
                },
            ],
        }
    )

    # Duplicate FY-less USHL collapses to 1 row; NABIL splits into 1 dividend + 1 right = 3 rows
    assert saved["items_saved"] == 3
    assert saved["source"] == "neon"

    state["queries"].clear()
    seeded_count = db.seed_bundled_snapshot()
    assert seeded_count >= 500


def test_load_dividend_snapshot_formats_rows(monkeypatch):
    state = _patch_fake_db(monkeypatch)
    assert db.load_dividend_snapshot() is None

    state["selected_actions"] = [
        {
            "symbol": "GVL",
            "company_name": "Green Ventures Limited",
            "fiscal_year": "2082-2083",
            "bonus_percent": Decimal("20.0000"),
            "cash_percent": Decimal("1.0526"),
            "cash_is_per_share": False,
            "right_percent": None,
            "book_close_date": dt.date(2026, 12, 15),
            "last_trading_day": dt.date(2026, 12, 14),
            "announcement_date": dt.date(2026, 12, 8),
            "announcement_time": "10:24",
            "ltp": Decimal("548.00"),
            "status": "agm_notice",
            "source_kind": "disclosure",
            "headline": "GVL AGM Notice 82-83 [GVL]",
        }
    ]
    loaded = db.load_dividend_snapshot()
    assert loaded is not None
    assert loaded["source"] == "neon"
    assert loaded["batch_cursor"] == 25
    assert loaded["items"][0]["status_label"] == "AGM Notice"
    assert loaded["items"][0]["bonus_percent"] == 20.0
    assert loaded["items"][0]["right_percent"] == 0.0
    assert loaded["items"][0]["ltp"] == 548.0


@pytest.mark.anyio
async def test_dividend_store_falls_back_cleanly_when_neon_load_fails(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://user:pass@ep-pooler/neondb")
    monkeypatch.setattr(
        "api.dividends.load_dividend_snapshot",
        lambda: (_ for _ in ()).throw(RuntimeError("relation corporate_actions does not exist")),
    )
    store = DividendStore(cache_ttl_seconds=0)
    data = await store.load()
    assert len(data["items"]) > 0
    assert data["source"] != "neon"

    service = DividendService(store=store)
    monkeypatch.setattr(
        "api.dividends.get_reload_cooldown_remaining",
        lambda _seconds: (_ for _ in ()).throw(RuntimeError("relation sync_state does not exist")),
    )
    assert await service._get_cooldown_remaining() == 0
