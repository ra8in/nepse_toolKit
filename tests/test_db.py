"""Unit tests for Neon PostgreSQL persistence, schema migration, and snapshot upserts."""

from __future__ import annotations

import datetime as dt
import re
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

import pytest

from api import db
from api.dividends import DatabaseUnavailableError, DividendService, DividendStore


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
        elif normalized.startswith("INSERT INTO sync_state ( id, batch_cursor,"):
            self.state["sync_state"]["batch_cursor"] = params[0]
            self.state["sync_state"]["total_companies"] = params[1]
            self.state["sync_state"]["last_full_success_at"] = params[2]
            self._rows = [dict(self.state["sync_state"])]
        elif normalized.startswith("INSERT INTO sync_state (id, last_full_success_at"):
            self.state["sync_state"]["last_full_success_at"] = params[0]
            self._rows = [dict(self.state["sync_state"])]
        elif normalized.startswith("DELETE FROM corporate_actions AS ca"):
            self.state["cleanup_params"].append(params)
            self._rows = []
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
        "cleanup_params": [],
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

    monkeypatch.setenv(
        "DATABASE_URL",
        "psql 'postgresql://user:pass@ep-pooler.us-east-1.aws.neon.tech/neondb?sslmode=require'",
    )
    assert db._resolve_database_url(prefer_direct=False).startswith("postgresql://user:pass@ep-pooler")


def test_migrate_database_runs_schema_with_direct_connection(monkeypatch):
    state = _patch_fake_db(monkeypatch)
    db.migrate_database()

    assert state["connect_kwargs"] == [{"prefer_direct": True}]
    assert any("CREATE TABLE IF NOT EXISTS corporate_actions" in sql for sql, _ in state["queries"])
    assert any("INSERT INTO schema_migrations" in sql for sql, _ in state["queries"])


def test_save_snapshot_matches_columns_and_deduplicates(monkeypatch):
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

def test_load_dividend_snapshot_formats_rows(monkeypatch):
    state = _patch_fake_db(monkeypatch)
    # Untouched empty sync_state + no actions -> None
    state["sync_state"] = {
        "batch_cursor": 0,
        "total_companies": 0,
        "last_full_success_at": None,
    }
    assert db.load_dividend_snapshot() is None

    # Progressed sync_state with 0 actions -> preserves batch_cursor and last_updated
    state["sync_state"] = {
        "batch_cursor": 25,
        "total_companies": 240,
        "last_full_success_at": dt.datetime(2026, 12, 9, 5, 0, tzinfo=dt.timezone.utc),
    }
    empty_progressed = db.load_dividend_snapshot()
    assert empty_progressed is not None
    assert empty_progressed["items"] == []
    assert empty_progressed["batch_cursor"] == 25
    assert empty_progressed["total_companies"] == 240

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


def test_save_snapshot_preserves_cursor_and_guards_status_and_duplicates(monkeypatch):
    state = _patch_fake_db(monkeypatch)
    saved = db.save_dividend_snapshot(
        {
            "last_updated": "2026-12-09T06:00:00+00:00",
            "batch_cursor": 0,
            "total_companies": 0,
            "items": [
                # Approved dividend + right followed by lower-status proposed duplicate & right-only duplicate
                {
                    "symbol": "NABIL",
                    "company_name": "Nabil Bank Limited",
                    "fiscal_year": "2082-2083",
                    "bonus_percent": 10.0,
                    "cash_percent": 5.0,
                    "right_percent": 50.0,
                    "status": "approved",
                    "source_kind": "corporate_action",
                    "announcement_date": "2026-12-01",
                },
                {
                    "symbol": "NABIL",
                    "company_name": "NABIL",
                    "fiscal_year": "2082-2083",
                    "bonus_percent": 10.0,
                    "cash_percent": 5.0,
                    "right_percent": 50.0,
                    "status": "proposed",
                    "source_kind": "disclosure",
                    "announcement_date": "2026-12-01",
                },
                {
                    "symbol": "NABIL",
                    "company_name": "NABIL",
                    "fiscal_year": "2082-2083",
                    "bonus_percent": 0.0,
                    "cash_percent": 0.0,
                    "right_percent": 50.0,
                    "status": "proposed",
                    "source_kind": "disclosure",
                    "announcement_date": "2026-12-01",
                },
            ],
        },
        update_cursor=False,
    )

    # update_cursor=False keeps existing sync_state cursor/total_companies intact
    assert saved["batch_cursor"] == 25
    assert saved["total_companies"] == 240
    # Combined + duplicate right collapse into 1 dividend + 1 right = 2 rows
    assert saved["items_saved"] == 2
    # FY-enriched rows trigger cleanup of any obsolete fiscal_year_id IS NULL duplicates
    assert len(state["cleanup_params"]) == 1

    company_sql = next(sql for sql, _ in state["queries"] if "INSERT INTO companies" in sql)
    assert "EXCLUDED.name <> EXCLUDED.symbol" in company_sql

    action_sql, action_params = next(
        (sql, params) for sql, params in state["queries"] if "INSERT INTO corporate_actions" in sql
    )
    assert "CASE corporate_actions.status WHEN 'approved' THEN 3" in action_sql
    # Proposed duplicate did not overwrite approved status/amounts/source_kind
    assert action_params[4] == Decimal("10.0")
    assert action_params[8] == "approved"
    assert action_params[9] == "corporate_action"


def test_load_local_env_defaults_handles_quotes_and_comments(tmp_path, monkeypatch):
    env_file = tmp_path / ".env.local"
    env_file.write_text(
        "\n".join(
            [
                '# comment',
                'TEST_ENV_QUOTED="postgres://user:pass#1@host/db"',
                "TEST_ENV_UNQUOTED=postgres://host/db # inline comment",
                "TEST_ENV_INNER_QUOTE=abc'def",
            ]
        ),
        encoding="utf-8",
    )
    for key in ("TEST_ENV_QUOTED", "TEST_ENV_UNQUOTED", "TEST_ENV_INNER_QUOTE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(db, "API_DIR", tmp_path / "api")

    db.load_local_env_defaults()
    assert db.os.environ["TEST_ENV_QUOTED"] == "postgres://user:pass#1@host/db"
    assert db.os.environ["TEST_ENV_UNQUOTED"] == "postgres://host/db"
    assert db.os.environ["TEST_ENV_INNER_QUOTE"] == "abc'def"
    for key in ("TEST_ENV_QUOTED", "TEST_ENV_UNQUOTED", "TEST_ENV_INNER_QUOTE"):
        monkeypatch.delenv(key, raising=False)


@pytest.mark.anyio
async def test_dividend_store_surfaces_neon_failures_without_file_fallback(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://user:pass@ep-pooler/neondb")
    monkeypatch.setattr("api.dividends.load_dividend_snapshot", lambda: None)
    store = DividendStore(cache_ttl_seconds=60)
    empty = await store.load()
    assert empty["items"] == []
    assert empty["source"] == "neon"
    assert empty["last_updated"] is None

    # Successful save invalidates stale memory cache
    monkeypatch.setattr(
        "api.dividends.save_dividend_snapshot",
        lambda snapshot, **_kwargs: {
            "last_updated": snapshot["last_updated"],
            "batch_cursor": 0,
            "total_companies": 0,
            "items_saved": 0,
            "source": "neon",
        },
    )
    await store.save({"last_updated": "2026-12-09T05:00:00+00:00", "items": []})
    assert store._memory_snapshot is None

    monkeypatch.setattr(
        "api.dividends.save_dividend_snapshot",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("write failed")),
    )
    with pytest.raises(DatabaseUnavailableError, match="Could not save dividend data to Neon"):
        await store.save({"last_updated": "2026-12-09T05:00:00+00:00", "items": []})

    monkeypatch.setattr(
        "api.dividends.load_dividend_snapshot",
        lambda: (_ for _ in ()).throw(RuntimeError("relation corporate_actions does not exist")),
    )
    store = DividendStore(cache_ttl_seconds=0)
    with pytest.raises(DatabaseUnavailableError, match="Could not read dividend data from Neon"):
        await store.load()

    service = DividendService(store=store)
    monkeypatch.setattr(
        "api.dividends.get_reload_cooldown_remaining",
        lambda _seconds: (_ for _ in ()).throw(RuntimeError("relation sync_state does not exist")),
    )
    with pytest.raises(DatabaseUnavailableError, match="Could not read the reload cooldown from Neon"):
        await service._get_cooldown_remaining()


def test_sync_database_runs_full_pass_across_batches(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://user:pass@ep-pooler/neondb")
    calls = []

    async def fake_run_scheduled_update(self, batch_size: int = 25):
        idx = len(calls)
        calls.append(batch_size)
        return {
            "status": "updated",
            "last_updated": "2026-12-09T06:00:00+00:00",
            "fetched_records": 5,
            "total_items": 5 * (idx + 1),
            "next_cursor": (idx + 1) * batch_size % 120,
            "total_companies": 120,
            "errors": 0,
            "source": "neon",
        }

    monkeypatch.setattr(DividendService, "run_scheduled_update", fake_run_scheduled_update)
    summary = db.sync_database(batch_size=50)
    # ceil(120 / 50) == 3 batches
    assert calls == [50, 50, 50]
    assert summary["batches_run"] == 3
    assert summary["total_items"] == 15
    assert summary["total_companies"] == 120
