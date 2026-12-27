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
        elif normalized.startswith("UPDATE companies AS c"):
            row_groups = re.findall(r"\((?:%s(?:,\s*%s)*)\)", normalized)
            assert row_groups, "Expected bulk profile VALUES tuples"
            for group in row_groups:
                assert group.count("%s") == 8
            assert len(params) == 8 * len(row_groups)
            self.state.setdefault("profile_updates", []).append((sql, params))
            self._rows = []
        elif normalized.startswith("SELECT GREATEST"):
            self._rows = [{"remaining": self.state.get("remaining_cooldown", 0)}]
        elif normalized.startswith("SELECT synced_at FROM nepse_holiday_years"):
            synced_at = self.state.get("holiday_synced_at")
            self._rows = [{"synced_at": synced_at}] if synced_at is not None else []
        elif normalized.startswith("SELECT holiday_date, description FROM nepse_holidays"):
            self._rows = list(self.state.get("selected_holidays", []))
        elif normalized.startswith("SELECT ad_year, synced_at FROM nepse_holiday_years"):
            self._rows = list(self.state.get("holiday_year_sync_rows", []))
        elif normalized.startswith("INSERT INTO market_indices "):
            cols_match = re.search(r"INSERT INTO market_indices \(([^)]+)\)\s+VALUES", normalized)
            assert cols_match is not None
            col_count = len([c.strip() for c in cols_match.group(1).split(",") if c.strip()])
            row_groups = re.findall(r"\((?:%s(?:,\s*%s)*)\)", normalized)
            assert row_groups, "Expected bulk market_indices VALUES tuples"
            for group in row_groups:
                assert group.count("%s") == col_count
            assert len(params) == col_count * len(row_groups)
            rows = []
            index_map = self.state.setdefault("market_index_ids", {})
            for idx in range(0, len(params), col_count):
                nepse_id = params[idx]
                db_id = index_map.setdefault(nepse_id, len(index_map) + 1)
                rows.append({"id": db_id, "nepse_index_id": nepse_id})
            self._rows = rows
        elif normalized.startswith("INSERT INTO index_history "):
            cols_match = re.search(r"INSERT INTO index_history \(([^)]+)\)\s+VALUES", normalized)
            assert cols_match is not None
            col_count = len([c.strip() for c in cols_match.group(1).split(",") if c.strip()])
            row_groups = re.findall(r"\((?:%s(?:,\s*%s)*)\)", normalized)
            assert row_groups, "Expected bulk index_history VALUES tuples"
            assert len(params) == col_count * len(row_groups)
            self._rows = []
        elif normalized.startswith("SELECT mi.id, mi.nepse_index_id"):
            self._rows = list(self.state.get("selected_market_indices", []))
        elif normalized.startswith("SELECT mi.nepse_index_id, mi.name"):
            self._rows = list(self.state.get("selected_index_history", []))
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
    assert any("CREATE TABLE IF NOT EXISTS companies" in sql and "DEFAULT 100" not in sql for sql, _ in state["queries"])
    assert any("CREATE TABLE IF NOT EXISTS corporate_actions" in sql for sql, _ in state["queries"])
    assert any("CREATE TABLE IF NOT EXISTS nepse_holidays" in sql for sql, _ in state["queries"])
    assert any("CREATE TABLE IF NOT EXISTS nepse_holiday_years" in sql for sql, _ in state["queries"])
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
            "face_value": Decimal("100.00"),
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
        },
        {
            "symbol": "SHL",
            "company_name": "Soaltee Hotel Limited",
            "face_value": Decimal("10.00"),
            "fiscal_year": "2082-2083",
            "bonus_percent": Decimal("10.0000"),
            "cash_percent": Decimal("26.8400"),
            "cash_is_per_share": False,
            "right_percent": None,
            "book_close_date": None,
            "last_trading_day": None,
            "announcement_date": dt.date(2026, 12, 7),
            "announcement_time": None,
            "ltp": Decimal("510.00"),
            "status": "proposed",
            "source_kind": "disclosure",
            "headline": "SHL Dividend [SHL]",
        },
    ]
    loaded = db.load_dividend_snapshot()
    assert loaded is not None
    assert loaded["source"] == "neon"
    assert loaded["batch_cursor"] == 25
    assert loaded["items"][0]["status_label"] == "AGM Notice"
    assert loaded["items"][0]["face_value"] == 100.0
    assert loaded["items"][0]["bonus_percent"] == 20.0
    assert loaded["items"][0]["right_percent"] == 0.0
    assert loaded["items"][0]["ltp"] == 548.0
    assert loaded["items"][1]["face_value"] == 10.0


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
    for env_key in (
        "UPSTASH_REDIS_REST_URL",
        "UPSTASH_REDIS_REST_TOKEN",
        "KV_REST_API_URL",
        "KV_REST_API_TOKEN",
    ):
        monkeypatch.delenv(env_key, raising=False)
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
    monkeypatch.setattr(db, "sync_nepse_holidays", lambda: {"holidays_saved": 41, "years_synced": [2026]})
    summary = db.sync_database(batch_size=50)
    # ceil(120 / 50) == 3 batches
    assert calls == [50, 50, 50]
    assert summary["batches_run"] == 3
    assert summary["total_items"] == 15
    assert summary["total_companies"] == 120
    assert summary["holidays_synced"] == 41


def test_resolve_face_value_prefers_explicit_then_fallback():
    # Direct faceValue wins even when paidUpCapital / listedShares is skewed (e.g. BNHC)
    assert db.resolve_face_value(100.0, paid_up_capital=80_000_000, listed_shares=8_000_000) == Decimal("100.00")
    assert db.resolve_face_value("10", paid_up_capital=1_175_152_540, listed_shares=117_515_254) == Decimal("10.00")
    assert db.resolve_face_value(50, paid_up_capital=0, listed_shares=0) == Decimal("50.00")

    # Missing/non-positive faceValue falls back to paid_up_capital / listed_shares
    assert db.resolve_face_value(None, paid_up_capital=1_585_584_000, listed_shares=31_711_680) == Decimal("50.00")
    assert db.resolve_face_value(0, paid_up_capital=367_143_488, listed_shares=3_671_435) == Decimal("100.00")

    # Invalid / missing both returns None
    assert db.resolve_face_value(None, paid_up_capital=None, listed_shares=1000) is None
    assert db.resolve_face_value("NaN", paid_up_capital=1000, listed_shares=0) is None


def test_save_snapshot_preserves_explicit_face_value_and_partial_profiles(monkeypatch):
    state = _patch_fake_db(monkeypatch)
    saved = db.save_dividend_snapshot(
        {
            "last_updated": "2026-12-09T06:00:00+00:00",
            "batch_cursor": 10,
            "total_companies": 281,
            "items": [],
            "company_profiles": [
                {
                    "symbol": "BNHC",
                    "name": "Buddha Bhumi Nepal Hydropower Company Limited",
                    "nepse_security_id": 8032,
                    "nepse_company_id": 1645,
                    "face_value": "100.00",
                    "listed_shares": "8000000",
                    "paid_up_capital": "80000000",
                    "isin": "NPE392A00008",
                    "listing_date": "2022-01-16",
                },
                {
                    "symbol": "HATHY",
                    "name": "Hathway Investment Nepal Limited",
                    "nepse_security_id": 9213,
                    "nepse_company_id": 2845,
                    "face_value": None,
                    "listed_shares": "31711680",
                    "paid_up_capital": "1585584000",
                    "isin": "NPE461A00001",
                    "listing_date": "2023-10-10",
                },
                {
                    "symbol": "SHL",
                    "name": "Soaltee Hotel Limited",
                    "nepse_security_id": 147,
                    "nepse_company_id": 17,
                    "face_value": "10.00",
                    "listed_shares": None,
                    "paid_up_capital": "0",
                    "isin": "NPE168A00002",
                    "listing_date": None,
                },
            ],
        }
    )

    assert saved["company_profiles_saved"] == 3
    assert set(state["company_ids"]) == {"BNHC", "HATHY", "SHL"}
    update_sql, update_params = state["profile_updates"][0]
    assert "COALESCE(p.face_value::NUMERIC, c.face_value)" in update_sql
    # 8 cols per row: symbol(0), sec_id(1), comp_id(2), face_value(3), listed_shares(4), paid_up_capital(5), isin(6), listing_date(7)
    assert update_params[0] == "BNHC"
    assert update_params[3] == Decimal("100.00")
    assert update_params[8] == "HATHY"
    assert update_params[11] == Decimal("50.00")
    assert update_params[16] == "SHL"
    assert update_params[19] == Decimal("10.00")
    assert update_params[20] is None
    assert update_params[21] is None


def test_save_snapshot_persists_zero_percent_dividend_row(monkeypatch):
    state = _patch_fake_db(monkeypatch)
    saved = db.save_dividend_snapshot(
        {
            "last_updated": "2026-12-10T09:00:00+00:00",
            "batch_cursor": 0,
            "total_companies": 281,
            "items": [
                {
                    "symbol": "NMBMF",
                    "company_name": "NMB Microfinance Bittiya Sanstha Ltd.",
                    "fiscal_year": "2082-2083",
                    "bonus_percent": 0.0,
                    "cash_percent": 0.0,
                    "right_percent": 0.0,
                    "status": "proposed",
                    "source_kind": "disclosure",
                    "announcement_date": "2026-12-10",
                    "headline": "NMBMF Notice [NMBMF]",
                }
            ],
        },
        update_cursor=False,
    )
    assert saved["items_saved"] == 1
    _, action_params = next(
        (sql, params) for sql, params in state["queries"] if "INSERT INTO corporate_actions" in sql
    )
    assert action_params[2] == "dividend"
    assert action_params[4] == Decimal("0.0")
    assert action_params[5] == Decimal("0.0")
    assert action_params[7] is None


def test_save_and_load_nepse_holidays(monkeypatch):
    state = _patch_fake_db(monkeypatch)
    saved = db.save_nepse_holidays(
        2026,
        [
            {"id": 10, "holidayDate": "2026-12-25", "holidayDescription": "Christmas Day"},
            {"id": 10, "holidayDate": "2026-12-25", "holidayDescription": "Christmas Day"},
            {"id": 11, "holidayDate": "2026-12-30", "holidayDescription": "Tamu Lhosar"},
            {"id": 99, "holidayDate": "2027-01-11", "holidayDescription": "Prithvi Jayanti"},
        ],
    )
    assert saved["ad_year"] == 2026
    assert saved["holidays_saved"] == 2
    assert saved["source"] == "neon"
    assert any("INSERT INTO nepse_holidays" in sql for sql, _ in state["queries"])
    assert any("DELETE FROM nepse_holidays" in sql for sql, _ in state["queries"])
    assert any("INSERT INTO nepse_holiday_years" in sql for sql, _ in state["queries"])

    state["holiday_synced_at"] = dt.datetime(2026, 12, 25, 6, 0, tzinfo=dt.timezone.utc)
    state["selected_holidays"] = [
        {"holiday_date": dt.date(2026, 12, 25), "description": "Christmas Day"},
        {"holiday_date": dt.date(2026, 12, 30), "description": "Tamu Lhosar"},
    ]
    by_date, synced_at = db.load_nepse_holidays(2026)
    assert synced_at == dt.datetime(2026, 12, 25, 6, 0, tzinfo=dt.timezone.utc)
    assert by_date == {
        "2026-12-25": ["Christmas Day"],
        "2026-12-30": ["Tamu Lhosar"],
    }


def test_save_snapshot_cleans_cross_fy_duplicate_on_same_book_close(monkeypatch):
    state = _patch_fake_db(monkeypatch)
    db.save_dividend_snapshot(
        {
            "last_updated": "2026-12-27T06:00:00+00:00",
            "batch_cursor": 0,
            "total_companies": 281,
            "items": [
                {
                    "symbol": "MSHL",
                    "company_name": "Mid Solu Hydropower Limited",
                    "fiscal_year": "2082-2083",
                    "bonus_percent": 15.0,
                    "cash_percent": 0.789,
                    "right_percent": 0.0,
                    "book_close_date": "2026-12-29",
                    "last_trading_day": "2026-12-28",
                    "announcement_date": "2026-12-11",
                    "status": "agm_notice",
                    "source_kind": "agm",
                }
            ],
        },
        update_cursor=False,
    )
    delete_sql = next(
        sql for sql, _ in state["queries"] if "DELETE FROM corporate_actions AS ca" in sql
    )
    assert "ca.dedup_key <> v.dedup_key" in delete_sql
    assert "ca.book_close_date = v.book_close_date" in delete_sql
    assert "ABS(COALESCE(ca.bonus_percent, 0) - COALESCE(v.bonus_percent, 0)) <= 0.02" in delete_sql


def test_save_and_load_market_indices_and_history(monkeypatch):
    state = _patch_fake_db(monkeypatch)
    saved = db.save_index_history(
        {
            58: [
                {
                    "id": 70445,
                    "businessDate": "2026-12-23",
                    "openIndex": 2566.35,
                    "highIndex": 2579.54,
                    "lowIndex": 2564.76,
                    "closingIndex": 2573.58,
                    "absChange": 4.82,
                    "percentageChange": 0.18,
                    "turnoverValue": 4248900271.4,
                    "turnoverVolume": 11749406,
                    "totalTransaction": 41613,
                    "fiftyTwoWeekHigh": 2960.4,
                    "fiftyTwoWeekLow": 2513.42,
                },
                {
                    "id": 70445,
                    "businessDate": "2026-12-23",
                    "closingIndex": 2573.58,
                },
            ],
            51: [
                {
                    "id": 70438,
                    "businessDate": "2026-12-23",
                    "openIndex": 1610.44,
                    "highIndex": 1637.92,
                    "lowIndex": 1610.44,
                    "closingIndex": 1637.79,
                    "turnoverVolume": 5691594,
                }
            ],
        }
    )
    assert saved == {"indices_saved": 2, "rows_saved": 2}
    assert any("INSERT INTO market_indices" in sql for sql, _ in state["queries"])
    assert any("INSERT INTO index_history" in sql for sql, _ in state["queries"])

    state["selected_market_indices"] = [
        {
            "id": 1,
            "nepse_index_id": 58,
            "name": "NEPSE Index",
            "slug": "nepse-index",
            "category": "index",
            "is_active": True,
            "latest_date": dt.date(2026, 12, 23),
            "history_count": 231,
        }
    ]
    indices = db.load_market_indices()
    assert indices == [
        {
            "nepse_index_id": 58,
            "name": "NEPSE Index",
            "slug": "nepse-index",
            "category": "index",
            "latest_date": "2026-12-23",
            "history_count": 231,
        }
    ]

    state["selected_index_history"] = [
        {
            "nepse_index_id": 58,
            "name": "NEPSE Index",
            "slug": "nepse-index",
            "category": "index",
            "business_date": dt.date(2026, 12, 23),
            "open": Decimal("2566.35"),
            "open_index": Decimal("2566.35"),
            "high_index": Decimal("2579.54"),
            "low_index": Decimal("2564.76"),
            "close_index": Decimal("2573.58"),
            "abs_change": Decimal("4.82"),
            "percent_change": Decimal("0.18"),
            "turnover_value": Decimal("4248900271.40"),
            "turnover_volume": 11749406,
            "total_transaction": 41613,
            "week_52_high": Decimal("2960.40"),
            "week_52_low": Decimal("2513.42"),
        }
    ]
    history = db.load_index_history(58, start_date="2026-12-01", limit=10)
    assert len(history) == 1
    assert history[0]["business_date"] == "2026-12-23"
    assert history[0]["open"] == 2566.35
    assert history[0]["high"] == 2579.54
    assert history[0]["low"] == 2564.76
    assert history[0]["close"] == 2573.58
    assert history[0]["volume"] == 11749406
    assert history[0]["transactions"] == 41613


def test_sync_nepse_indices_fetches_and_persists(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://fake")
    _patch_fake_db(monkeypatch)
    calls: list[tuple[int, str | None]] = []

    class _FakeNepse:
        def get_nepse_index(self):
            return [{"id": 58, "index": "NEPSE Index"}]

        def get_sub_indices(self):
            return [{"id": 51, "index": "Banking SubIndex"}]

        def get_index_history(self, index_id, *, start_date=None, end_date=None, size=500, limit=0, use_cache=False):
            calls.append((index_id, start_date))
            return [
                {
                    "id": 1000 + index_id,
                    "businessDate": "2026-12-23",
                    "openIndex": 100.0,
                    "highIndex": 110.0,
                    "lowIndex": 95.0,
                    "closingIndex": 105.0,
                    "turnoverVolume": 50000,
                }
            ]

    summary = db.sync_nepse_indices(index_ids=[58, 51], start_date="2026-01-01", nepse_client=_FakeNepse())
    assert summary == {
        "indices_checked": 2,
        "indices_saved": 2,
        "rows_saved": 2,
        "errors": [],
        "source": "neon",
    }
    assert sorted(calls) == [(51, "2026-01-01"), (58, "2026-01-01")]

